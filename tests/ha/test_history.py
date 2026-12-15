"""The undo history: recording, undo and redo through the WebSocket API, and storage."""

from datetime import timedelta
from typing import Any

import pytest
from homeassistant.auth.models import User
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.punch_clock.const import STORAGE_KEY_CONFIG, STORAGE_KEY_HISTORY

from helpers import (
    TAB,
    Client,
    CommandError,
    block,
    entity_action,
    receive_events,
    setup_integration,
    stored_config,
)


@pytest.fixture
async def client(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_storage: dict[str, Any]
) -> Client:
    hass_storage[STORAGE_KEY_CONFIG] = stored_config()
    await setup_integration(hass)
    return Client(await hass_ws_client(hass))


async def test_undo_and_redo(client: Client, hass_admin_user: User) -> None:
    early = {"tab_id": TAB, "day": 1, "start": 60, "duration": 30, "name": "Early"}
    await client.call("blocks/create", blocks=[early])
    history = await client.call("history/get")
    [entry] = history["undo"]
    assert entry["label"] == 'Added block "Early"'
    assert entry["user"] == hass_admin_user.name
    assert entry["tab_id"] == TAB
    assert history["redo"] == []

    result = await client.call("history/undo")
    assert result["undone"] == [entry]
    assert (await client.call("config/get"))["blocks"] == []
    assert await client.call("history/get") == {"undo": [], "redo": [entry]}

    result = await client.call("history/redo", entry_id=entry["id"])
    assert result["redone"] == [entry]
    assert [b["name"] for b in (await client.call("config/get"))["blocks"]] == ["Early"]


async def test_undo_several_changes_at_once(client: Client) -> None:
    for week_start in (0, 1, 2):
        await client.call("settings/update", changes={"week_start": week_start})
    oldest = (await client.call("history/get"))["undo"][-1]
    result = await client.call("history/undo", entry_id=oldest["id"])
    assert len(result["undone"]) == 3
    assert (await client.call("config/get"))["settings"]["week_start"] == 6
    assert len((await client.call("history/get"))["redo"]) == 3


async def test_nothing_to_undo_or_redo(client: Client) -> None:
    for command in ("history/undo", "history/redo"):
        with pytest.raises(CommandError) as err:
            await client.call(command)
        assert err.value.code == "not_found"
    await client.call("settings/update", changes={"week_start": 1})
    with pytest.raises(CommandError) as err:
        await client.call("history/undo", entry_id="h_unknown")
    assert err.value.code == "not_found"


async def test_subscription_pushes_the_history(client: Client) -> None:
    await client.call("subscribe")
    await receive_events(client, 3)
    await client.call("tabs/create", tab={"name": "Vacation"})
    pushed = [e for e in await receive_events(client, 3) if e["kind"] == "history"]
    assert [e["label"] for e in pushed[0]["history"]["undo"]] == ['Added tab "Vacation"']


async def test_undoing_a_tab_deletion_brings_back_its_entities(
    client: Client, hass: HomeAssistant
) -> None:
    tab = (await client.call("tabs/create", tab={"name": "Vacation"}))["tab"]
    await hass.async_block_till_done()
    await client.call("tabs/delete", tab_id=tab["id"])
    await hass.async_block_till_done()
    assert hass.states.get("switch.punch_clock_vacation_enabled") is None

    result = await client.call("history/undo")
    assert [e["label"] for e in result["undone"]] == ['Deleted tab "Vacation"']
    await hass.async_block_till_done()
    assert hass.states.get("switch.punch_clock_vacation_enabled").state == "on"  # type: ignore[union-attr]
    assert hass.states.get("binary_sensor.punch_clock_vacation_active") is not None


async def test_switches_are_not_recorded_and_survive_undo(
    client: Client, hass: HomeAssistant
) -> None:
    tab = (await client.call("tabs/create", tab={"name": "Vacation"}))["tab"]
    await client.call("tabs/update", tab_id=tab["id"], changes={"name": "Holiday"})
    await hass.async_block_till_done()
    for entity_id in ("switch.punch_clock_vacation_enabled", "switch.punch_clock_enabled"):
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": entity_id}, blocking=True
        )
    labels = [e["label"] for e in (await client.call("history/get"))["undo"]]
    assert labels == ['Renamed tab "Vacation" to "Holiday"', 'Added tab "Vacation"']

    await client.call("history/undo")
    config = await client.call("config/get")
    [restored] = [t for t in config["tabs"] if t["id"] == tab["id"]]
    assert restored["name"] == "Vacation"
    assert restored["enabled"] is False
    assert config["settings"]["enabled"] is False


async def test_history_is_kept_across_restarts(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_storage: dict[str, Any]
) -> None:
    hass_storage[STORAGE_KEY_CONFIG] = stored_config()
    entry = await setup_integration(hass)
    client = Client(await hass_ws_client(hass))
    await client.call("settings/update", changes={"week_start": 1})
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done()
    stored = hass_storage[STORAGE_KEY_HISTORY]["data"]
    assert stored["position"] == 1
    assert stored["entries"][0]["label"] == "Changed settings: first day of the week"

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await client.call("history/undo")
    assert (await client.call("config/get"))["settings"]["week_start"] == 6


async def test_invalid_stored_history_is_discarded(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    hass_storage[STORAGE_KEY_HISTORY] = {
        "version": 1,
        "minor_version": 1,
        "key": STORAGE_KEY_HISTORY,
        "data": {"position": 3, "entries": []},
    }
    await setup_integration(hass)
    client = Client(await hass_ws_client(hass))
    assert await client.call("history/get") == {"undo": [], "redo": []}
    assert "Discarded the stored undo history" in caplog.text


async def test_entity_rename_follows_into_the_history(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_storage: dict[str, Any]
) -> None:
    registry = er.async_get(hass)
    registry.async_get_or_create("climate", "demo", "thermostat", suggested_object_id="old")
    warm = entity_action("climate.old", temperature=20)
    hass_storage[STORAGE_KEY_CONFIG] = stored_config(
        blocks=[block("b_1", day=0, start=0, duration=60, actions=[warm])]
    )
    await setup_integration(hass)
    client = Client(await hass_ws_client(hass))
    await client.call("blocks/delete", block_id="b_1")

    # Only the history refers to the entity now.
    registry.async_update_entity("climate.old", new_entity_id="climate.new")
    await hass.async_block_till_done()

    await client.call("history/undo")
    [restored] = (await client.call("config/get"))["blocks"]
    assert restored["actions"][0]["entity_id"] == "climate.new"

"""The tools for AI assistants (llm.py), as Home Assistant's llm integration serves them.

Home Assistant's test time zone is US/Pacific. 2026-10-12 is a Monday, and 14:00 UTC is
07:00 PDT.
"""

import re
from datetime import datetime
from typing import Any

import probatio
import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.auth.models import User
from homeassistant.components.llm import async_get_tools
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

from custom_components.punch_clock.const import STORAGE_KEY_CONFIG
from custom_components.punch_clock.llm import SETTINGS_KEYS
from custom_components.punch_clock.logic.actions import DOMAIN_KEYS

from helpers import TAB, block, entity_action, setup_integration, stored_config

START = datetime.fromisoformat("2026-10-12T14:00:00+00:00")  # Monday 07:00 PDT
CLIMATE = "climate.house"
TOOLS = {
    "punch_clock__get_schedule": True,
    "punch_clock__get_status": True,
    "punch_clock__get_history": True,
    "punch_clock__edit_schedule": False,
    "punch_clock__undo": False,
    "punch_clock__redo": False,
    "punch_clock__reapply": False,
}
"""Each tool, and whether it only reads."""


class Assistant:
    """Calls Punch Clock's tools the way an AI assistant does, as the admin user."""

    def __init__(self, hass: HomeAssistant, tools: list[llm.Tool], context: llm.LLMContext) -> None:
        self.hass = hass
        self.tools = {tool.name: tool for tool in tools if tool.name.startswith("punch_clock__")}
        self.context = context
        self.calls: list[ServiceCall] = []

    async def call(self, name: str, **args: Any) -> llm.ToolResult:
        tool = self.tools[f"punch_clock__{name}"]
        return await tool.async_call(self.hass, llm.ToolInput(tool.name, args), self.context)

    async def ok(self, name: str, **args: Any) -> dict[str, Any]:
        result = await self.call(name, **args)
        assert not result.error, result.data
        await self.hass.async_block_till_done()
        return dict(result.data)

    async def error(self, name: str, **args: Any) -> str:
        result = await self.call(name, **args)
        assert result.error, result.data
        return str(result.data["error"])


def llm_context(user: User | None) -> llm.LLMContext:
    return llm.LLMContext(
        platform="test",
        context=Context(user_id=user.id if user else None),
        language="*",
        assistant="conversation",
        device_id=None,
    )


@pytest.fixture
async def ai(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    hass_admin_user: User,
    freezer: FrozenDateTimeFactory,
) -> Assistant:
    freezer.move_to(START)
    hass.states.async_set(
        CLIMATE,
        "heat",
        {"hvac_modes": ["off", "heat"], "min_temp": 7, "max_temp": 35, "temperature": 20},
    )
    warm = [entity_action(CLIMATE, temperature=21)]
    blocks = [
        {**block(f"b_{d}", day=d, start=390, duration=90, actions=warm, seq=d + 1), "name": "Warm"}
        for d in range(5)
    ]
    hass_storage[STORAGE_KEY_CONFIG] = stored_config(blocks=blocks)
    calls: list[ServiceCall] = []
    hass.services.async_register("climate", "set_temperature", calls.append)
    await setup_integration(hass)
    assert await async_setup_component(hass, "llm", {})
    context = llm_context(hass_admin_user)
    tools = await async_get_tools(hass, context, "homeassistant")
    assistant = Assistant(hass, tools.tools, context)
    assistant.calls = calls
    return assistant


async def test_tools(hass: HomeAssistant, ai: Assistant) -> None:
    assert {name: tool.annotations.read_only for name, tool in ai.tools.items()} == TOOLS
    for tool in ai.tools.values():
        assert tool.integration == "punch_clock"
        assert tool.description
        schema = probatio.to_openapi(
            tool.parameters, custom_serializer=llm.selector_serializer, openapi_version="3.1.0"
        )
        assert schema["type"] == "object"
    edit = ai.tools["punch_clock__edit_schedule"].parameters
    assert probatio.to_openapi(edit)["required"] == ["changes"]
    # Only the admin "Home Assistant" tool set has them, not "Device control" (Assist).
    assist = await async_get_tools(hass, ai.context, "assist")
    assert not [t for t in assist.tools if t.name.startswith("punch_clock__")]


async def test_get_schedule(ai: Assistant) -> None:
    schedule = await ai.ok("get_schedule")
    assert schedule["revision"] == 1
    [week] = schedule["tabs"]
    assert week["groups"] == [
        {
            "name": "Warm",
            "color": "#039be5",
            "times": ["Mon-Fri 06:30-08:00"],
            "actions": [{"entity_id": CLIMATE, "settings": {"temperature": 21}}],
        }
    ]
    assert (await ai.ok("get_schedule", tab="week"))["tabs"] == [week]
    assert await ai.error("get_schedule", tab="Home") == (
        'tab: there\'s no tab "Home"; the tabs are "Week"'
    )
    assert (await ai.error("get_schedule", tab=3)).startswith("Invalid arguments")


async def test_edit_undo_and_redo(
    hass: HomeAssistant, ai: Assistant, hass_admin_user: User
) -> None:
    result = await ai.ok(
        "edit_schedule",
        changes=[
            {
                "op": "update_group",
                "tab": "Week",
                "group": "Warm",
                "times": ["Mon-Fri 06:00-08:00"],
            },
            {
                "op": "add_group",
                "tab": "Week",
                "name": "Night",
                "times": ["daily 22:00-06:00"],
                "actions": [{"entity_id": CLIMATE, "settings": {"temperature": 17}}],
            },
        ],
        description="Earlier warm-up and a night setback",
        expected_revision=1,
    )
    assert result["changed"] is True
    assert result["revision"] == 2
    assert [r["times"] for r in result["results"]] == [
        ["Mon-Fri 06:00-08:00"],
        ["Mon-Sun 22:00-06:00"],
    ]
    entry = result["undo_entry"]
    assert entry["label"] == "Earlier warm-up and a night setback"
    assert entry["user"] == f"{hass_admin_user.name} via AI"
    assert entry["time"] == "2026-10-12T07:00:00-07:00"
    assert "warnings" not in result

    history = await ai.ok("get_history")
    assert history == {"undo": [entry], "redo": []}

    undone = await ai.ok("undo")
    assert undone["undone"] == [entry]
    assert undone["history"] == {"undo": [], "redo": [entry]}
    groups = (await ai.ok("get_schedule"))["tabs"][0]["groups"]
    assert [(g["name"], g["times"]) for g in groups] == [("Warm", ["Mon-Fri 06:30-08:00"])]

    redone = await ai.ok("redo", entry_id=entry["id"])
    assert redone["redone"] == [entry]
    groups = (await ai.ok("get_schedule"))["tabs"][0]["groups"]
    assert [g["name"] for g in groups] == ["Warm", "Night"]


async def test_edit_that_changes_nothing_isnt_recorded(ai: Assistant) -> None:
    change = {
        "op": "update_group",
        "tab": "Week",
        "group": "Warm",
        "times": ["Mon-Fri 06:30-08:00"],
    }
    result = await ai.ok("edit_schedule", changes=[change])
    assert result == {
        "changed": False,
        "revision": 1,
        "results": [{**change, "group": "Warm", "tab": "Week", "op": "update_group"}],
    }
    assert (await ai.ok("get_history"))["undo"] == []


async def test_edit_errors_change_nothing(ai: Assistant) -> None:
    bad_entity = {
        "op": "update_group",
        "tab": "Week",
        "group": "Warm",
        "actions": [{"entity_id": "climate.hose", "settings": {"temperature": 20}}],
    }
    assert await ai.error("edit_schedule", changes=[bad_entity]) == (
        'changes[0]: "climate.hose" isn\'t in Home Assistant; check the entity IDs'
    )
    assert "changed since revision 0" in await ai.error(
        "edit_schedule",
        changes=[{"op": "delete_group", "tab": "Week", "group": "Warm"}],
        expected_revision=0,
    )
    unknown = await ai.error(
        "edit_schedule", changes=[{"op": "delete_tab", "tab": "Week", "colour": "red"}]
    )
    assert unknown.startswith("Invalid arguments")
    schedule = await ai.ok("get_schedule")
    assert schedule["revision"] == 1
    assert (await ai.ok("get_history"))["undo"] == []


async def test_edit_warnings(ai: Assistant) -> None:
    result = await ai.ok(
        "edit_schedule",
        changes=[
            {
                "op": "update_group",
                "tab": "Week",
                "group": "Warm",
                "actions": [
                    {"entity_id": CLIMATE, "settings": {"hvac_mode": "cool", "temperature": 70}}
                ],
            }
        ],
    )
    assert result["warnings"] == [
        'climate.house doesn\'t offer hvac_mode "cool" (it offers off, heat), so Punch Clock '
        "would skip it",
        "climate.house accepts 7 to 35 °C, so 70 °C would be clamped (the schedule's "
        "temperatures are in °C)",
    ]


async def test_new_tab_gets_its_entities(hass: HomeAssistant, ai: Assistant) -> None:
    result = await ai.ok(
        "edit_schedule", changes=[{"op": "add_tab", "name": "Guests", "position": 1}]
    )
    assert result["results"][0]["position"] == 1
    assert hass.states.get("switch.punch_clock_guests_enabled") is not None
    assert [t["name"] for t in (await ai.ok("get_schedule"))["tabs"]] == ["Guests", "Week"]


async def test_get_status(ai: Assistant) -> None:
    status = await ai.ok("get_status")
    assert status["now"] == "Mon 07:00"
    assert status["scheduling"] is True
    assert status["active_blocks"] == ['"Warm" (Week, Mon 06:30-08:00)']
    assert status["values"] == [
        {
            "entity_id": CLIMATE,
            "setting": "temperature",
            "value": 21,
            "from": '"Warm" (Week, Mon 06:30-08:00)',
        }
    ]
    assert status["next_change"] == "2026-10-12T08:00:00-07:00"
    assert status["waiting_until_available"] == []
    assert status["paused"] == []
    assert status["recent_problems"] == []


async def test_reapply(hass: HomeAssistant, ai: Assistant) -> None:
    assert [call.data["temperature"] for call in ai.calls] == [21]  # at startup
    hass.states.async_set(CLIMATE, "heat", {"temperature": 19})  # changed by hand
    await ai.ok("reapply")
    assert [call.data["temperature"] for call in ai.calls] == [21, 21]

    await ai.ok(
        "edit_schedule", changes=[{"op": "update_settings", "settings": {"enabled": False}}]
    )
    assert await ai.error("reapply") == "scheduling is off; turn it on first (update_settings)"


async def test_not_loaded(hass: HomeAssistant, ai: Assistant) -> None:
    [entry] = hass.config_entries.async_entries("punch_clock")
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await ai.error("get_schedule") == "Punch Clock isn't loaded"


async def test_change_without_a_user(hass: HomeAssistant, ai: Assistant) -> None:
    ai.context = llm_context(None)
    result = await ai.ok(
        "edit_schedule", changes=[{"op": "delete_group", "tab": TAB, "group": "Warm"}]
    )
    assert result["undo_entry"]["user"] == "AI assistant"
    assert result["undo_entry"]["label"] == 'Deleted 5 "Warm" blocks'


def test_edit_tool_lists_every_setting_key() -> None:
    """The edit tool's description names each domain's setting keys (actions.DOMAIN_KEYS)."""
    listed: dict[str, set[str]] = {}
    for part in SETTINGS_KEYS.split("; "):
        domains, keys = part.split(": ", 1)
        names = {k.strip() for k in re.sub(r" ?(\(.*?\)|\{.*?\}|\[.*?\])", "", keys).split(",")}
        for domain in domains.split(", "):
            listed[domain] = names
    assert listed == {domain: set(keys) for domain, keys in DOMAIN_KEYS.items()}

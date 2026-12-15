"""Persistent storage for the schedule configuration, its undo history and runtime state."""

import logging
from collections.abc import Callable, Mapping
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONFIG_SAVE_DELAY,
    HISTORY_SAVE_DELAY,
    RUNTIME_SAVE_DELAY,
    SIGNAL_CONFIG_UPDATED,
    SIGNAL_HISTORY_UPDATED,
    STORAGE_KEY_CONFIG,
    STORAGE_KEY_HISTORY,
    STORAGE_KEY_RUNTIME,
    STORAGE_MINOR_VERSION,
    STORAGE_VERSION,
)
from .logic import history as hist, mutations
from .logic.model import Config, ConfigError, default_config, dump_config, parse_config
from .logic.refs import entity_references, rename_entity
from .logic.resolver import Key, key_from_str, key_to_str
from .logic.units import convert_desired

_LOGGER = logging.getLogger(__name__)


class _ConfigStore(Store[dict[str, Any]]):
    """Versioned store; add migrations here when the schema changes."""

    async def _async_migrate_func(
        self, old_major_version: int, old_minor_version: int, old_data: dict[str, Any]
    ) -> dict[str, Any]:
        return old_data


class PunchClockStore:
    """Holds the configuration, its undo history and the last-applied desired values."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._config_store = _ConfigStore(
            hass, STORAGE_VERSION, STORAGE_KEY_CONFIG, minor_version=STORAGE_MINOR_VERSION
        )
        self._runtime_store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, STORAGE_KEY_RUNTIME
        )
        self._history_store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, STORAGE_KEY_HISTORY
        )
        self.config: Config = default_config()
        self.history = hist.History()
        self.last_desired: dict[Key, Any] = {}

    async def async_load(self) -> None:
        data = await self._config_store.async_load()
        if data is None:
            self.config = default_config()
            self._config_store.async_delay_save(self._config_data, 0)
        else:
            self.config, problems = parse_config(data, strict=False)
            if problems:
                await self._async_backup(data, problems)
                self._config_store.async_delay_save(self._config_data, 0)

        if (stored := await self._history_store.async_load()) is not None:
            try:
                self.history = hist.parse_history(stored)
            except ConfigError as err:
                _LOGGER.warning("Discarded the stored undo history, which is invalid: %s", err)

        runtime = await self._runtime_store.async_load() or {}
        raw = runtime.get("last_desired", {})
        if isinstance(raw, Mapping):
            self.last_desired = {key_from_str(k): v for k, v in raw.items()}

    async def _async_backup(self, data: dict[str, Any], problems: list[str]) -> None:
        stamp = dt_util.utcnow().strftime("%Y%m%d%H%M%S")
        backup: Store[dict[str, Any]] = Store(
            self.hass, STORAGE_VERSION, f"{STORAGE_KEY_CONFIG}.bak-{stamp}"
        )
        await backup.async_save(data)
        _LOGGER.warning(
            "Dropped %d invalid item(s) from the stored schedule (original saved as %s): %s",
            len(problems),
            f"{STORAGE_KEY_CONFIG}.bak-{stamp}",
            "; ".join(problems),
        )

    @callback
    def _config_data(self) -> dict[str, Any]:
        return dump_config(self.config)

    @callback
    def _runtime_data(self) -> dict[str, Any]:
        return {"last_desired": {key_to_str(k): v for k, v in self.last_desired.items()}}

    @callback
    def _history_data(self) -> dict[str, Any]:
        return hist.dump_history(self.history)

    @callback
    def async_mutate[T](
        self,
        mutation: Callable[[Config], tuple[Config, T]],
        *,
        user: str | None = None,
        record: bool = True,
        label: str | None = None,
    ) -> T:
        """Apply a pure mutation, save it, and notify listeners.

        The mutation raises ConfigError without side effects if the edit is invalid. With
        ``record`` the change goes into the undo history, credited to ``user``, with
        ``label`` or else a label that describes it.
        """
        before = self.config
        config, result = mutation(before)
        entry = (
            hist.new_entry(
                before,
                config,
                time=dt_util.utcnow().isoformat(),
                user=user,
                name_of=self._entity_name,
                label=label,
            )
            if record
            else None
        )
        self._set_config(config)
        if entry is not None:
            self._set_history(hist.record(self.history, entry))
        return result

    @callback
    def async_undo(self, entry_id: str | None = None) -> list[hist.Entry]:
        """Undo the latest change, or every change back to and including ``entry_id``.

        Raises ConfigError without changing anything if it can't be undone.
        """
        history, config, undone = hist.undo(self.history, self.config, entry_id)
        self._set_config(config)
        self._set_history(history)
        return undone

    @callback
    def async_redo(self, entry_id: str | None = None) -> list[hist.Entry]:
        """Redo the latest undone change, or every one up to and including ``entry_id``."""
        history, config, redone = hist.redo(self.history, self.config, entry_id)
        self._set_config(config)
        self._set_history(history)
        return redone

    @callback
    def async_rename_entity(self, old: str, new: str) -> bool:
        """Follow an entity ID change in the schedule and its history. Returns whether either
        referred to the entity. Not recorded: undoing must not bring back the old ID."""
        in_config = old in entity_references(self.config)
        in_history = old in hist.entity_references(self.history)
        if in_config:
            self.async_mutate(
                lambda c: (mutations.bump(rename_entity(c, old, new)), None), record=False
            )
        if in_history:
            self._set_history(hist.rename_entity(self.history, old, new))
        return in_config or in_history

    @callback
    def _set_config(self, config: Config) -> None:
        old_unit = self.config.settings.temperature_unit
        self.config = config
        if (new_unit := config.settings.temperature_unit) != old_unit:
            # The stored temperatures were converted; convert the last-applied values
            # the same way so the engine doesn't see a transition.
            self.async_set_last_desired(convert_desired(self.last_desired, old_unit, new_unit))
        self._config_store.async_delay_save(self._config_data, CONFIG_SAVE_DELAY)
        async_dispatcher_send(self.hass, SIGNAL_CONFIG_UPDATED)

    @callback
    def _set_history(self, history: hist.History) -> None:
        self.history = history
        self._history_store.async_delay_save(self._history_data, HISTORY_SAVE_DELAY)
        async_dispatcher_send(self.hass, SIGNAL_HISTORY_UPDATED)

    def _entity_name(self, entity_id: str) -> str:
        state = self.hass.states.get(entity_id)
        return state.name if state is not None else entity_id

    @callback
    def async_set_last_desired(self, values: Mapping[Key, Any]) -> None:
        if values == self.last_desired:
            return
        self.last_desired = dict(values)
        self._runtime_store.async_delay_save(self._runtime_data, RUNTIME_SAVE_DELAY)

    async def async_remove(self) -> None:
        await self._config_store.async_remove()
        await self._runtime_store.async_remove()
        await self._history_store.async_remove()

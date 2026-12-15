"""Tools for AI assistants to read and change the schedule. See docs/ai-tools.md.

Home Assistant's ``llm`` integration loads this platform. From Home Assistant 2026.11 its
admin-only "Home Assistant" tool set includes these tools, which its MCP server and its
conversation agents offer. The views and edits are in logic/assistant.py.
"""

from abc import abstractmethod
from datetime import datetime
from typing import TYPE_CHECKING, Any, override

import voluptuous as vol
from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, llm
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .logic import assistant, history
from .logic.model import ConfigError
from .logic.resolver import resolve
from .logic.timemath import week_minute
from .logic.transitions import Mode

if TYPE_CHECKING:
    from . import PunchClockData

API_ID = getattr(llm, "LLM_API_HOME_ASSISTANT", "homeassistant")
"""The admin "Home Assistant" tool set (Home Assistant 2026.11 and later)."""

MAX_PROBLEMS = 5

READ = llm.ToolAnnotations(read_only=True, destructive=False, idempotent=True, open_world=False)
EDIT = llm.ToolAnnotations(read_only=False, destructive=True, idempotent=False, open_world=False)

SETTINGS_KEYS = (
    "climate: hvac_mode, preset_mode, temperature, temp_range {low, high}, fan_mode, "
    "swing_mode, swing_horizontal_mode, humidity; water_heater: state (on/off), "
    "operation_mode, temperature, away_mode (true/false); humidifier: state, mode, humidity; "
    "fan: state, percentage, preset_mode, oscillating, direction (forward/reverse); light: "
    "state, brightness_pct, color_temp_kelvin, rgb_color [r, g, b], effect; switch, "
    "input_boolean: state (on/off); lock: state (locked/unlocked); number, input_number: "
    "value; select, input_select: option; cover: state (open/closed), position, "
    "tilt_position; media_player: state, source, volume_level (0-1), is_volume_muted"
)
"""The setting keys of each domain (``actions.DOMAIN_KEYS``), for the edit tool."""


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: llm.LLMContext, api_id: str
) -> LLMTools | None:
    """Punch Clock's tools, in the admin "Home Assistant" tool set only."""
    if api_id != API_ID:
        return None
    return LLMTools(
        tools=[
            GetScheduleTool(),
            GetStatusTool(),
            GetHistoryTool(),
            EditScheduleTool(),
            UndoTool(),
            RedoTool(),
            ReapplyTool(),
        ]
    )


def _loaded(hass: HomeAssistant) -> PunchClockData | None:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    return entries[0].runtime_data if entries else None  # type: ignore[no-any-return]


def _local(value: datetime | str | None) -> str | None:
    """A UTC time or ISO string as an ISO string in Home Assistant's time zone."""
    if isinstance(value, str):
        value = dt_util.parse_datetime(value)
    if value is None:
        return None
    return dt_util.as_local(value).isoformat(timespec="seconds")


def _entry(entry: history.Entry) -> dict[str, Any]:
    summary = history.entry_summary(entry)
    return {
        "id": summary["id"],
        "label": summary["label"],
        "time": _local(summary["time"]),
        "user": summary["user"],
    }


def _history(data: PunchClockData) -> dict[str, Any]:
    entries = data.store.history.entries
    position = data.store.history.position
    return {
        "undo": [_entry(e) for e in reversed(entries[:position])],
        "redo": [_entry(e) for e in entries[position:]],
    }


async def _user(hass: HomeAssistant, llm_context: llm.LLMContext) -> str:
    """Who the undo history credits with an AI assistant's change."""
    context = llm_context.context
    user = await hass.auth.async_get_user(context.user_id) if context and context.user_id else None
    return f"{user.name} via AI" if user is not None and user.name else "AI assistant"


class PunchClockTool(llm.Tool):
    """A Punch Clock tool: validates its arguments and reports errors as tool errors."""

    integration = DOMAIN
    annotations = READ

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        user = await _user(hass, llm_context)
        # Nothing awaits from here on, so the schedule can't change while a tool works on it.
        data = _loaded(hass)
        if data is None:
            return llm.ToolResult(data={"error": "Punch Clock isn't loaded"}, error=True)
        try:
            args = self.parameters(tool_input.tool_args)
        except vol.Invalid as err:
            return llm.ToolResult(data={"error": f"Invalid arguments: {err}"}, error=True)
        try:
            return llm.ToolResult(data=self.call(hass, data, args, user))
        except ConfigError as err:
            return llm.ToolResult(data={"error": str(err)}, error=True)

    @abstractmethod
    def call(
        self, hass: HomeAssistant, data: PunchClockData, args: dict[str, Any], user: str
    ) -> dict[str, Any]:
        """Run the tool. Raises ConfigError for a request that can't be done."""


class GetScheduleTool(PunchClockTool):
    name = "punch_clock__get_schedule"
    title = "Get Punch Clock schedule"
    description = (
        "Read Punch Clock's weekly schedules: its settings and its tabs in priority order. "
        "A tab is a week of time blocks. It's active while it's enabled and its conditions "
        "are true. When active tabs set the same entity setting, the earlier tab wins. A "
        "tab's defaults apply while it's active and no active block in any tab sets that "
        "value. Blocks are listed in groups: blocks in a tab with the same name and color "
        "share their actions and conditions, so a group is one entry with all its times, "
        'such as "Mon-Fri 06:30-08:00" (a 24-hour clock; an end at or before the start is '
        "on the next day). An unnamed block is a group of its own, with a block_id. A block "
        "applies its actions while its time is on, its tab is active and its conditions are "
        "true; within a tab, the block that started most recently wins. variants lists "
        "blocks of a group that do something else. Temperatures are in "
        "settings.temperature_unit."
    )
    parameters = vol.Schema({vol.Optional("tab", description="Only this tab, by name or id."): str})

    @override
    def call(
        self, hass: HomeAssistant, data: PunchClockData, args: dict[str, Any], user: str
    ) -> dict[str, Any]:
        return assistant.schedule_view(data.store.config, args.get("tab"))


class GetStatusTool(PunchClockTool):
    name = "punch_clock__get_status"
    title = "Get Punch Clock status"
    description = (
        "What Punch Clock is doing now: which tabs and blocks are active, the value it wants "
        "for each entity setting and the block or tab default it comes from, the conditions "
        "that are false and what they saw, when the next block starts or ends, entities "
        "waiting to become available, entities paused after too many writes, and recent "
        "problems. When scheduling is off, nothing is written and the values are what it "
        "would set."
    )

    @override
    def call(
        self, hass: HomeAssistant, data: PunchClockData, args: dict[str, Any], user: str
    ) -> dict[str, Any]:
        config = data.store.config
        engine = data.engine
        now = week_minute(dt_util.utcnow().astimezone(dt_util.get_default_time_zone()))
        view = assistant.status_view(
            config, resolve(config, now, engine.lookup), now, engine.lookup
        )
        status = engine.status()
        view["next_change"] = _local(engine.next_boundary)
        view["waiting_until_available"] = status["pending"]
        view["paused"] = [
            {"entity_id": s["entity_id"], "until": _local(s["until"])} for s in status["suppressed"]
        ]
        view["recent_problems"] = [
            {**problem, "time": _local(problem["time"])}
            for problem in status["errors"][:MAX_PROBLEMS]
        ]
        if not engine.started:
            view["note"] = "Punch Clock starts once Home Assistant has started."
        return view


class GetHistoryTool(PunchClockTool):
    name = "punch_clock__get_history"
    title = "Get Punch Clock change history"
    description = (
        "The recent changes to Punch Clock's schedule, newest first, with who made them and "
        "when (undo), and the undone changes that can be redone, next first (redo). Pass an "
        "entry's id to punch_clock__undo or punch_clock__redo."
    )

    @override
    def call(
        self, hass: HomeAssistant, data: PunchClockData, args: dict[str, Any], user: str
    ) -> dict[str, Any]:
        return _history(data)


_CHANGE = vol.Schema(
    {
        vol.Required("op", description="The operation."): vol.In(list(assistant.OPERATIONS)),
        vol.Optional("tab", description="A tab's name or id."): str,
        vol.Optional("group", description="A group's name, in tab."): str,
        vol.Optional(
            "group_color", description="The group's color, if two groups share its name."
        ): str,
        vol.Optional("block_id", description="An unnamed block, instead of tab and group."): str,
        vol.Optional(
            "name", description="A new group's or tab's name, or a new name for one."
        ): str,
        vol.Optional("color", description='The group\'s color, such as "#039be5".'): str,
        vol.Optional("times", description='Such as ["Mon-Fri 06:30-08:00"].'): [str],
        vol.Optional("actions", description="What the group's blocks set or call."): [dict],
        vol.Optional("conditions", description="When the group or tab may run."): dict,
        vol.Optional("enabled", description="Whether the tab is on."): bool,
        vol.Optional("defaults", description="The tab's default entity values."): [dict],
        vol.Optional("position", description="The tab's place; 1 is the highest priority."): int,
        vol.Optional("settings", description="The settings to change."): dict,
    }
)


class EditScheduleTool(PunchClockTool):
    name = "punch_clock__edit_schedule"
    title = "Change Punch Clock schedule"
    annotations = EDIT
    description = (
        "Change Punch Clock's schedule (read it with punch_clock__get_schedule first). The "
        "changes are applied in order, all or nothing, as one entry in the undo history, so "
        "punch_clock__undo takes them all back.\n"
        "Operations (op):\n"
        "- add_group: tab, name, times, actions, and optionally color and conditions. Adds "
        "one block per day and time, all with that name and color.\n"
        "- update_group: the group (tab and group, plus group_color if two groups share its "
        "name, or block_id for an unnamed block) and any of name, color, times, actions and "
        "conditions. times replaces all of the group's times. actions and conditions apply "
        "to every block of the group.\n"
        "- delete_group: the group, as for update_group.\n"
        "- add_tab: name, and optionally enabled (default true), conditions, defaults and "
        "position.\n"
        "- update_tab: tab, and any of name, enabled, conditions and defaults.\n"
        "- delete_tab: tab. Its blocks are deleted too.\n"
        "- duplicate_tab: tab, and optionally name and enabled. Copies the tab and its "
        "blocks right after it, turned off unless enabled is true.\n"
        "- move_tab: tab and position (1 is the highest priority).\n"
        "- update_settings: settings, with any of enabled (scheduling on or off), "
        'temperature_unit ("°C" or "°F"; changing it converts every temperature), '
        "week_start (a day; display only), time_format (auto, 12 or 24), debounce_seconds, "
        "notify_failures, notify_target (a notify service such as mobile_app_pixel_6, or "
        "null for every phone) and notify_priority (low, normal, high or critical).\n"
        "Formats:\n"
        '- times: such as ["Mon-Fri 06:30-08:00", "Sat,Sun 08:00-10:00", "Fri 22:00-06:00"]. '
        "Days are Mon to Sun, ranges, lists, daily, weekdays or weekends. A 24-hour clock; an "
        "end at or before the start is on the next day, and 24:00 is midnight.\n"
        '- actions: a list of {"entity_id": ..., "settings": {...}} or {"service": '
        '"script.turn_on", "target": {"entity_id": [...]}, "data": {...}}. defaults are '
        "entity actions only.\n"
        f"- settings keys by domain: {SETTINGS_KEYS}. Temperatures are in the schedule's "
        "unit (settings.temperature_unit).\n"
        '- conditions: {"mode": "all" or "any", "items": [...]}, where each item is '
        '{"entity_id": ..., "attribute": (optional), "operator": "is", "is_not", "gt" or '
        '"lt", "value": ...} or a nested group. {} means no conditions. A condition on a '
        "missing or unavailable entity is false.\n"
        "Entity IDs must exist. The result lists what each change did, and warnings about "
        "values an entity doesn't offer, temperatures outside its range and blocks that now "
        "overlap and set the same thing."
    )
    parameters = vol.Schema(
        {
            vol.Required("changes", description="The changes, applied in order."): [_CHANGE],
            vol.Optional(
                "description",
                description=(
                    "A short summary for the undo history, such as "
                    '"Start the weekday warm-up at 06:00".'
                ),
            ): vol.All(str, vol.Length(max=100)),
            vol.Optional(
                "expected_revision",
                description=(
                    "The revision you read. If the schedule has changed since, nothing is "
                    "changed and you get an error."
                ),
            ): int,
        }
    )

    @override
    def call(
        self, hass: HomeAssistant, data: PunchClockData, args: dict[str, Any], user: str
    ) -> dict[str, Any]:
        store = data.store
        registry = er.async_get(hass)

        def exists(entity_id: str) -> bool:
            return hass.states.get(entity_id) is not None or entity_id in registry.entities

        edit = assistant.apply_changes(
            store.config,
            args["changes"],
            exists=exists,
            lookup=data.engine.lookup,
            ha_unit=hass.config.units.temperature_unit,
            expected_revision=args.get("expected_revision"),
        )
        result: dict[str, Any] = {"changed": edit.changed}
        if edit.changed:
            store.async_mutate(
                lambda _: (edit.config, None), user=user, label=args.get("description")
            )
            entries = store.history.entries
            result["undo_entry"] = _entry(entries[store.history.position - 1])
        result["revision"] = store.config.revision
        result["results"] = edit.results
        if edit.warnings:
            result["warnings"] = edit.warnings
        return result


_ENTRY_ID = vol.Schema(
    {
        vol.Optional(
            "entry_id",
            description="An entry id from punch_clock__get_history. Without it, only one change.",
        ): str
    }
)


class UndoTool(PunchClockTool):
    name = "punch_clock__undo"
    title = "Undo a Punch Clock change"
    annotations = EDIT
    description = (
        "Undo the latest change to Punch Clock's schedule, whoever made it, or every change "
        "back to and including entry_id. Only what those changes touched goes back; later "
        "changes to other things are kept. If the result wouldn't be a valid schedule, "
        "nothing changes and you get an error."
    )
    parameters = _ENTRY_ID

    @override
    def call(
        self, hass: HomeAssistant, data: PunchClockData, args: dict[str, Any], user: str
    ) -> dict[str, Any]:
        undone = data.store.async_undo(args.get("entry_id"))
        return {
            "undone": [_entry(e) for e in undone],
            "revision": data.store.config.revision,
            "history": _history(data),
        }


class RedoTool(PunchClockTool):
    name = "punch_clock__redo"
    title = "Redo a Punch Clock change"
    annotations = EDIT
    description = (
        "Redo the latest undone change to Punch Clock's schedule, or every undone change up "
        "to and including entry_id. Making a new change after undoing means the undone "
        "changes can't be redone."
    )
    parameters = _ENTRY_ID

    @override
    def call(
        self, hass: HomeAssistant, data: PunchClockData, args: dict[str, Any], user: str
    ) -> dict[str, Any]:
        redone = data.store.async_redo(args.get("entry_id"))
        return {
            "redone": [_entry(e) for e in redone],
            "revision": data.store.config.revision,
            "history": _history(data),
        }


class ReapplyTool(PunchClockTool):
    name = "punch_clock__reapply"
    title = "Reapply Punch Clock schedule"
    annotations = llm.ToolAnnotations(
        read_only=False, destructive=False, idempotent=True, open_world=False
    )
    description = (
        "Set every value the schedule wants now that its entity doesn't have, for example "
        "after something was changed by hand. Otherwise Punch Clock only writes a value "
        "when the value it wants changes."
    )

    @override
    def call(
        self, hass: HomeAssistant, data: PunchClockData, args: dict[str, Any], user: str
    ) -> dict[str, Any]:
        if not data.store.config.settings.enabled:
            raise ConfigError("", "scheduling is off; turn it on first (update_settings)")
        if not data.engine.started:
            raise ConfigError("", "Punch Clock hasn't started yet")
        data.engine.evaluate(Mode.REENABLE, "reapply")
        return {"result": "Punch Clock is setting the values its entities don't have."}

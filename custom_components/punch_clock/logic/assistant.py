"""The schedule as AI assistants read and change it, through the tools in llm.py.

The panel's block groups are the unit here. Blocks in a tab with the same name and color
share their actions and conditions, so a group is shown once with all its times, such as
"Mon-Fri 06:30-08:00" (see weektimes.py), and changed as a whole. Actions and conditions
are shown without their IDs, and the same forms are accepted back.

Changes come as a list of operations that ``apply_changes`` applies in order, all or
nothing, with the pure edits in mutations.py. The result is one new revision, which the
store records as one entry in the undo history.
"""

import json
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from . import mutations
from .actions import domain_of
from .conditions import actual_value, evaluate, evaluate_condition
from .history import diff
from .model import (
    DAYS_PER_WEEK,
    MAX_ACTIONS,
    MAX_NAME_LENGTH,
    MINUTES_PER_DAY,
    Action,
    Block,
    Condition,
    Config,
    ConfigError,
    EntityAction,
    Group,
    Settings,
    Tab,
    dump_action,
    dump_group,
    parse_action,
    parse_group,
)
from .mutations import NotFoundError
from .refs import entity_references
from .resolver import SERVICE_PREFIX, Key, Resolution, Source, block_values, is_service_key
from .state import Lookup
from .timemath import since_start
from .units import convert_temperature
from .weektimes import DAYS, When, clock, format_times, format_when, parse_times

PALETTE = (
    "#039be5",
    "#f4511e",
    "#33b679",
    "#8e24aa",
    "#f6bf26",
    "#e67c73",
    "#3f51b5",
    "#0b8043",
    "#d50000",
    "#616161",
    "#ef6c00",
    "#7986cb",
)
"""The panel's block colors (``PALETTE`` in frontend/src/logic/model.ts)."""

MAX_WARNINGS = 10

# Required and optional fields of each operation.
OPERATIONS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "add_group": (
        frozenset({"tab", "name", "times", "actions"}),
        frozenset({"color", "conditions"}),
    ),
    "update_group": (
        frozenset(),
        frozenset(
            {"tab", "group", "group_color", "block_id"}
            | {"name", "color", "times", "actions", "conditions"}
        ),
    ),
    "delete_group": (frozenset(), frozenset({"tab", "group", "group_color", "block_id"})),
    "add_tab": (frozenset({"name"}), frozenset({"enabled", "conditions", "defaults", "position"})),
    "update_tab": (frozenset({"tab"}), frozenset({"name", "enabled", "conditions", "defaults"})),
    "delete_tab": (frozenset({"tab"}), frozenset()),
    "duplicate_tab": (frozenset({"tab"}), frozenset({"name", "enabled"})),
    "move_tab": (frozenset({"tab", "position"}), frozenset()),
    "update_settings": (frozenset({"settings"}), frozenset()),
}

# The attribute listing the values an entity offers for a setting, per domain and key.
OPTION_LISTS: dict[tuple[str, str], str] = {
    ("climate", "hvac_mode"): "hvac_modes",
    ("climate", "preset_mode"): "preset_modes",
    ("climate", "fan_mode"): "fan_modes",
    ("climate", "swing_mode"): "swing_modes",
    ("climate", "swing_horizontal_mode"): "swing_horizontal_modes",
    ("water_heater", "operation_mode"): "operation_list",
    ("humidifier", "mode"): "available_modes",
    ("fan", "preset_mode"): "preset_modes",
    ("light", "effect"): "effect_list",
    ("select", "option"): "options",
    ("input_select", "option"): "options",
    ("media_player", "source"): "source_list",
}
_TEMPERATURE_DOMAINS = frozenset({"climate", "water_heater"})


# ---------------------------------------------------------------------------
# Compact forms of actions and conditions
# ---------------------------------------------------------------------------


def condition_view(group: Group) -> dict[str, Any] | None:
    """A condition tree without IDs, or None when there are no conditions."""
    return _group_view(group) if group.items else None


def _group_view(group: Group) -> dict[str, Any]:
    return {
        "mode": group.mode,
        "items": [
            _group_view(item) if isinstance(item, Group) else _condition_view(item)
            for item in group.items
        ],
    }


def _condition_view(condition: Condition) -> dict[str, Any]:
    view: dict[str, Any] = {"entity_id": condition.entity_id}
    if condition.attribute is not None:
        view["attribute"] = condition.attribute
    view["operator"] = condition.operator
    view["value"] = condition.value
    return view


def action_view(action: Action) -> dict[str, Any]:
    """An action without its ID: ``{entity_id, settings}`` or ``{service, target, data}``."""
    if isinstance(action, EntityAction):
        return {"entity_id": action.entity_id, "settings": dict(action.settings)}
    view: dict[str, Any] = {"service": action.service}
    if action.target:
        view["target"] = dict(action.target)
    if action.data:
        view["data"] = dict(action.data)
    return view


def _actions_view(actions: Iterable[Action]) -> list[dict[str, Any]]:
    return [action_view(a) for a in actions]


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigError(path, "must be an object")
    return value


def _list(value: Any, path: str) -> Sequence[Any]:
    if not isinstance(value, list | tuple):
        raise ConfigError(path, "must be a list")
    return value


def actions_input(data: Any, path: str, *, entity_only: bool = False) -> list[dict[str, Any]]:
    """Validate actions in the compact form and return them in the stored form.

    An action with ``service`` is a service action; any other is an entity action.
    """
    items = _list(data, path)
    if len(items) > MAX_ACTIONS:
        raise ConfigError(path, f"at most {MAX_ACTIONS} actions are allowed")
    actions: list[dict[str, Any]] = []
    for i, item in enumerate(items):
        m = dict(_mapping(item, f"{path}[{i}]"))
        m.setdefault("type", "service" if "service" in m else "entity")
        if entity_only and m["type"] != "entity":
            raise ConfigError(f"{path}[{i}]", "a tab's defaults can only set entities")
        actions.append(dump_action(parse_action(m, f"{path}[{i}]")))
    return actions


def conditions_input(data: Any, path: str) -> dict[str, Any]:
    """Validate a condition tree in the compact form and return it in the stored form.

    An item with ``items`` is a nested group. An empty object means no conditions.
    """
    return dump_group(parse_group(_typed_group(_mapping(data, path)), path))


def _typed_group(m: Mapping[str, Any]) -> dict[str, Any]:
    items = m.get("items", [])
    typed: Any = items
    if isinstance(items, list | tuple):
        typed = [
            _typed_group(item)
            if isinstance(item, Mapping) and ("items" in item or item.get("type") == "group")
            else {"type": "condition", **item}
            if isinstance(item, Mapping)
            else item
            for item in items
        ]
    return {**m, "type": "group", "items": typed}


# ---------------------------------------------------------------------------
# Reading the schedule
# ---------------------------------------------------------------------------


def _group_key(block: Block) -> tuple[str, str, str] | None:
    """What makes blocks a group (frontend ``groupMembers``); unnamed blocks never group."""
    name = block.name.strip()
    return (block.tab_id, name, block.color.lower()) if name else None


def _week_order(block: Block) -> tuple[int, int]:
    return block.week_start, block.seq


def _when(block: Block) -> When:
    return block.day, block.start, block.duration


def block_groups(config: Config, tab_id: str) -> list[list[Block]]:
    """A tab's blocks grouped as the panel groups them, in week order."""
    members: dict[object, list[Block]] = {}
    for block in config.blocks:
        if block.tab_id == tab_id:
            members.setdefault(_group_key(block) or block.id, []).append(block)
    groups = [sorted(blocks, key=_week_order) for blocks in members.values()]
    return sorted(groups, key=lambda g: (_week_order(g[0]), g[0].name))


def _behavior(block: Block) -> str:
    return json.dumps(
        [_actions_view(block.actions), condition_view(block.conditions)], sort_keys=True
    )


def by_behavior(blocks: Sequence[Block]) -> list[list[Block]]:
    """A group's blocks by what they do (actions and conditions), the most common first."""
    behaviors: dict[str, list[Block]] = {}
    for block in blocks:
        behaviors.setdefault(_behavior(block), []).append(block)
    return sorted(behaviors.values(), key=len, reverse=True)


def group_view(blocks: Sequence[Block]) -> dict[str, Any]:
    """One group: its name and color, all its times, and what its blocks do.

    An unnamed block is a group of its own, identified by its ``block_id``. If some blocks
    of a group do something else than the rest, they're listed under ``variants``.
    """
    first = blocks[0]
    view: dict[str, Any] = {"name": first.name.strip()}
    if not view["name"]:
        view["block_id"] = first.id
    view["color"] = first.color
    view["times"] = format_times(_when(b) for b in blocks)
    main, *others = by_behavior(blocks)
    view["actions"] = _actions_view(main[0].actions)
    if (conditions := condition_view(main[0].conditions)) is not None:
        view["conditions"] = conditions
    variants: list[dict[str, Any]] = []
    for members in others:
        variant: dict[str, Any] = {
            "times": format_times(_when(b) for b in members),
            "actions": _actions_view(members[0].actions),
        }
        if (conditions := condition_view(members[0].conditions)) is not None:
            variant["conditions"] = conditions
        variants.append(variant)
    if variants:
        view["variants"] = variants
    return view


def tab_view(config: Config, tab: Tab) -> dict[str, Any]:
    view: dict[str, Any] = {
        "id": tab.id,
        "name": tab.name,
        "position": config.tabs.index(tab) + 1,
        "enabled": tab.enabled,
    }
    if (conditions := condition_view(tab.conditions)) is not None:
        view["conditions"] = conditions
    if tab.defaults:
        view["defaults"] = _actions_view(tab.defaults)
    view["groups"] = [group_view(g) for g in block_groups(config, tab.id)]
    return view


def settings_view(settings: Settings) -> dict[str, Any]:
    """The settings, in the form ``update_settings`` accepts."""
    return {
        "enabled": settings.enabled,
        "temperature_unit": settings.temperature_unit,
        "week_start": DAYS[settings.week_start],
        "time_format": settings.time_format,
        "debounce_seconds": settings.debounce_seconds,
        "notify_failures": settings.notify_failures,
        "notify_target": settings.notify_target,
        "notify_priority": settings.notify_priority,
    }


def schedule_view(config: Config, tab: str | None = None) -> dict[str, Any]:
    """The whole schedule, or one tab of it, in priority order."""
    tabs = config.tabs if tab is None else (find_tab(config, tab, "tab"),)
    return {
        "revision": config.revision,
        "settings": settings_view(config.settings),
        "tabs": [tab_view(config, t) for t in tabs],
    }


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


def _json_value(value: Any) -> Any:
    return value if value is None or isinstance(value, str | int | float | bool) else str(value)


def failing_conditions(group: Group, lookup: Lookup) -> list[dict[str, Any]]:
    """The conditions of a tree that are false now, with the value each one saw."""
    failing: list[dict[str, Any]] = []
    for item in group.items:
        if isinstance(item, Group):
            if not evaluate(item, lookup):
                failing.append({"mode": item.mode, "items": failing_conditions(item, lookup)})
        elif not evaluate_condition(item, lookup):
            failing.append({**_condition_view(item), "actual": _seen(item, lookup)})
    return failing


def _seen(condition: Condition, lookup: Lookup) -> Any:
    """The value a condition compared, or why there was none."""
    known, actual = actual_value(condition, lookup)
    if known:
        return _json_value(actual)
    state = lookup(condition.entity_id)
    if state is None:
        return "(no such entity)"
    if condition.attribute is None or not state.available:
        return state.state
    return "(no such attribute)"


def _block_label(config: Config, block: Block) -> str:
    tab = config.tab(block.tab_id)
    where = f"{tab.name if tab else '?'}, {format_when(*_when(block))}"
    name = block.name.strip()
    return f'"{name}" ({where})' if name else f"unnamed block {block.id} ({where})"


def _source_label(config: Config, source: Source) -> str:
    if source.kind == "default":
        tab = config.tab(source.tab_id)
        return f'default of tab "{tab.name if tab else "?"}"'
    block = config.block(source.block_id or "")
    return _block_label(config, block) if block else "a deleted block"


def _value_view(config: Config, key: Key, value: Any, source: Source) -> dict[str, Any]:
    if is_service_key(key):
        view = {"service": value["service"]}
        if value.get("target"):
            view["target"] = value["target"]
        if value.get("data"):
            view["data"] = value["data"]
        return {**view, "from": _source_label(config, source)}
    return {
        "entity_id": key[0],
        "setting": key[1],
        "value": value,
        "from": _source_label(config, source),
    }


def status_view(
    config: Config,
    resolution: Resolution,
    now: int,
    lookup: Lookup,
) -> dict[str, Any]:
    """What's active at week minute ``now``, the values it wants and why."""
    tabs: list[dict[str, Any]] = []
    for tab in config.tabs:
        state = resolution.tabs.get(tab.id)
        met = state.conditions_met if state else False
        view: dict[str, Any] = {
            "name": tab.name,
            "id": tab.id,
            "enabled": tab.enabled,
            "conditions_met": met,
            "active": tab.enabled and met,
        }
        if not met:
            view["failing_conditions"] = failing_conditions(tab.conditions, lookup)
        tabs.append(view)

    active: list[str] = []
    waiting: list[dict[str, Any]] = []
    for block in sorted(config.blocks, key=_week_order):
        block_state = resolution.blocks.get(block.id)
        tab_state = resolution.tabs.get(block.tab_id)
        if block_state is None or not block_state.in_window:
            continue
        if tab_state is None or not tab_state.active:
            continue
        if block_state.active:
            active.append(_block_label(config, block))
        else:
            waiting.append(
                {
                    "block": _block_label(config, block),
                    "failing_conditions": failing_conditions(block.conditions, lookup),
                }
            )

    values = [
        _value_view(config, key, desired.value, desired.source)
        for key, desired in sorted(resolution.desired.items())
    ]
    view = {
        "now": week_minute_text(now),
        "scheduling": config.settings.enabled,
        "tabs": tabs,
        "active_blocks": active,
        "blocks_waiting_for_conditions": waiting,
        "values": values,
    }
    if not waiting:
        del view["blocks_waiting_for_conditions"]
    return view


# ---------------------------------------------------------------------------
# Finding tabs and groups
# ---------------------------------------------------------------------------


def _quoted(names: Iterable[str], limit: int = 25) -> str:
    items = [f'"{n}"' for n in names]
    if not items:
        return "none"
    more = len(items) - limit
    return ", ".join(items[:limit]) + (f" and {more} more" if more > 0 else "")


def find_tab(config: Config, ref: str, path: str) -> Tab:
    """A tab by its ID, or by its name (ignoring case)."""
    if not isinstance(ref, str):
        raise ConfigError(path, "must be a tab's name or ID")
    if (tab := config.tab(ref)) is not None:
        return tab
    wanted = ref.strip().casefold()
    matches = [t for t in config.tabs if t.name.strip().casefold() == wanted]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise NotFoundError(
            path, f'there\'s no tab "{ref}"; the tabs are {_quoted(t.name for t in config.tabs)}'
        )
    ids = ", ".join(t.id for t in matches)
    raise ConfigError(path, f'several tabs are named "{ref}"; give the tab\'s ID instead ({ids})')


def _group_names(config: Config, tab: Tab) -> str:
    names = dict.fromkeys(b.name.strip() for b in config.blocks if b.tab_id == tab.id)
    return _quoted(n for n in names if n)


def find_group(config: Config, change: Mapping[str, Any], path: str) -> tuple[Tab, list[Block]]:
    """The tab and blocks of the group a change names, by ``block_id`` or ``tab`` + ``group``."""
    if (block_id := change.get("block_id")) is not None:
        block = config.block(block_id) if isinstance(block_id, str) else None
        if block is None:
            raise NotFoundError(f"{path}.block_id", f"there's no block {block_id}")
        tab = config.tab(block.tab_id)
        assert tab is not None
        if "tab" in change and find_tab(config, change["tab"], f"{path}.tab").id != tab.id:
            raise ConfigError(f"{path}.block_id", f'block {block_id} is in tab "{tab.name}"')
        key = _group_key(block)
        members = [b for b in config.blocks if key is not None and _group_key(b) == key]
        return tab, sorted(members or [block], key=_week_order)

    if "tab" not in change:
        raise ConfigError(f"{path}.tab", "is required")
    tab = find_tab(config, change["tab"], f"{path}.tab")
    name = change.get("group")
    if not isinstance(name, str) or not name.strip():
        raise ConfigError(f"{path}.group", "is required (or block_id, for an unnamed block)")
    named = [b for b in config.blocks if b.tab_id == tab.id and b.name.strip()]
    candidates = [b for b in named if b.name.strip() == name.strip()] or [
        b for b in named if b.name.strip().casefold() == name.strip().casefold()
    ]
    color = change.get("group_color")
    if isinstance(color, str):
        candidates = [b for b in candidates if b.color.lower() == color.strip().lower()]
    if not candidates:
        raise NotFoundError(
            f"{path}.group",
            f'tab "{tab.name}" has no group "{name}"'
            + (f" with color {color}" if color else "")
            + f"; its groups are {_group_names(config, tab)}",
        )
    keys = sorted({k for b in candidates if (k := _group_key(b)) is not None})
    if len(keys) > 1:
        found = ", ".join(f'"{n}" ({c})' for _, n, c in keys)
        raise ConfigError(
            f"{path}.group",
            f"several groups match: {found}; give the exact name and group_color",
        )
    return tab, sorted(candidates, key=_week_order)


# ---------------------------------------------------------------------------
# Changes
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Edit:
    """The result of ``apply_changes``."""

    config: Config
    changed: bool
    results: list[dict[str, Any]]
    warnings: list[str]


def apply_changes(
    config: Config,
    changes: Sequence[Mapping[str, Any]],
    *,
    exists: Callable[[str], bool] = lambda _: True,
    lookup: Lookup = lambda _: None,
    ha_unit: str | None = None,
    expected_revision: int | None = None,
) -> Edit:
    """Apply a list of changes in order, all or nothing, as one new revision.

    ``exists`` tells whether an entity exists: a change may only add references to
    entities that do. ``lookup`` and ``ha_unit`` (Home Assistant's temperature unit) are
    used for warnings about values an entity doesn't offer. Raises ConfigError, with a
    path such as ``changes[2].times[0]``, and changes nothing if any change is invalid.
    """
    if expected_revision is not None and expected_revision != config.revision:
        raise ConfigError(
            "expected_revision",
            f"the schedule has changed since revision {expected_revision} (it's now "
            f"revision {config.revision}); read it again before changing it",
        )
    if not changes:
        raise ConfigError("changes", "must not be empty")
    before = config
    results: list[dict[str, Any]] = []
    for i, change in enumerate(changes):
        path = f"changes[{i}]"
        refs = entity_references(config)
        config, result = _apply(config, _mapping(change, path), path)
        missing = sorted(e for e in entity_references(config) - refs if not exists(e))
        if missing:
            raise ConfigError(
                path,
                f"{_quoted(missing)} {'isn' if len(missing) == 1 else 'aren'}'t in Home "
                "Assistant; check the entity IDs",
            )
        results.append(result)
    changed = diff(before, config) is not None
    config = replace(config, revision=before.revision + 1)
    warnings = [
        *option_warnings(before, config, lookup, ha_unit),
        *conflict_warnings(before, config),
    ]
    if len(warnings) > MAX_WARNINGS:
        warnings = [*warnings[:MAX_WARNINGS], f"and {len(warnings) - MAX_WARNINGS} more warnings"]
    return Edit(config, changed, results, warnings)


def _apply(config: Config, change: Mapping[str, Any], path: str) -> tuple[Config, dict[str, Any]]:
    op = change.get("op")
    if op not in OPERATIONS:
        raise ConfigError(f"{path}.op", f"must be one of {', '.join(OPERATIONS)}")
    required, optional = OPERATIONS[op]
    if missing := sorted(required - set(change)):
        raise ConfigError(path, f"{op} needs {', '.join(missing)}")
    if unknown := sorted(set(change) - required - optional - {"op"}):
        allowed = ", ".join(sorted(required | optional))
        raise ConfigError(path, f"{op} doesn't take {', '.join(unknown)} (it takes {allowed})")
    match op:
        case "add_group":
            return _add_group(config, change, path)
        case "update_group":
            return _update_group(config, change, path)
        case "delete_group":
            return _delete_group(config, change, path)
        case "add_tab":
            return _add_tab(config, change, path)
        case "update_tab":
            return _update_tab(config, change, path)
        case "delete_tab":
            tab = find_tab(config, change["tab"], f"{path}.tab")
            count = sum(1 for b in config.blocks if b.tab_id == tab.id)
            config = _at(path, lambda: mutations.delete_tab(config, tab.id))
            return config, {"op": op, "tab": tab.name, "deleted_blocks": count}
        case "duplicate_tab":
            return _duplicate_tab(config, change, path)
        case "move_tab":
            return _move_tab(config, change, path)
        case _:
            return _update_settings(config, change, path)


def _at[T](path: str, edit: Callable[[], T]) -> T:
    """Run a mutation, giving its errors the change's path."""
    try:
        return edit()
    except ConfigError as err:
        raise type(err)(f"{path}.{err.path}" if err.path else path, err.message) from err


def _text(change: Mapping[str, Any], key: str, path: str) -> str:
    value = change[key]
    if not isinstance(value, str):
        raise ConfigError(f"{path}.{key}", "must be a string")
    return value.strip()


def _name(change: Mapping[str, Any], path: str, *, allow_empty: bool = False) -> str:
    name = _text(change, "name", path)
    if not name and not allow_empty:
        raise ConfigError(f"{path}.name", "must not be empty")
    if len(name) > MAX_NAME_LENGTH:
        raise ConfigError(f"{path}.name", f"must be at most {MAX_NAME_LENGTH} characters")
    return name


def _color(change: Mapping[str, Any], path: str) -> str:
    color = _text(change, "color", path).lower()
    if len(color) != 7 or color[0] != "#" or any(c not in "0123456789abcdef" for c in color[1:]):
        raise ConfigError(f"{path}.color", 'must be a color like "#039be5"')
    return color


def _unused_color(config: Config, tab_id: str) -> str:
    used = {b.color.lower() for b in config.blocks if b.tab_id == tab_id}
    unused = [c for c in PALETTE if c not in used]
    return unused[0] if unused else PALETTE[len(used) % len(PALETTE)]


def _name_taken(config: Config, tab_id: str, name: str, ignore: Iterable[Block] = ()) -> bool:
    skip = {b.id for b in ignore}
    wanted = name.casefold()
    return any(
        b.tab_id == tab_id and b.id not in skip and b.name.strip().casefold() == wanted
        for b in config.blocks
    )


def _times(change: Mapping[str, Any], path: str) -> list[When]:
    whens = parse_times(_list(change["times"], f"{path}.times"), f"{path}.times")
    if not whens:
        raise ConfigError(f"{path}.times", "must not be empty")
    return whens


def _result(config: Config, op: str, tab: Tab, name: str, blocks: Iterable[str]) -> dict[str, Any]:
    ids = set(blocks)
    members = [b for b in config.blocks if b.id in ids]
    return {
        "op": op,
        "tab": tab.name,
        "group": name,
        "times": format_times(_when(b) for b in sorted(members, key=_week_order)),
    }


def _add_group(
    config: Config, change: Mapping[str, Any], path: str
) -> tuple[Config, dict[str, Any]]:
    tab = find_tab(config, change["tab"], f"{path}.tab")
    name = _name(change, path)
    if _name_taken(config, tab.id, name):
        raise ConfigError(
            f"{path}.name",
            f'tab "{tab.name}" already has a group named "{name}"; change it with '
            "update_group, or choose another name",
        )
    whens = _times(change, path)
    color = _color(change, path) if "color" in change else _unused_color(config, tab.id)
    actions = actions_input(change["actions"], f"{path}.actions")
    if not actions:
        raise ConfigError(f"{path}.actions", "must not be empty")
    conditions = (
        conditions_input(change["conditions"], f"{path}.conditions")
        if "conditions" in change
        else None
    )
    shared: dict[str, Any] = {"tab_id": tab.id, "name": name, "color": color, "actions": actions}
    if conditions is not None:
        shared["conditions"] = conditions
    items = [
        {**shared, "day": day, "start": start, "duration": duration}
        for day, start, duration in whens
    ]
    config, created = _at(path, lambda: mutations.create_blocks(config, items))
    result = _result(config, "add_group", tab, name, (b.id for b in created))
    return config, {**result, "color": color}


def _pair(old: Sequence[Block], new: Sequence[When]) -> tuple[list[tuple[Block, When]], list[When]]:
    """Match a group's blocks to its new times, keeping blocks whose time is unchanged.

    The rest pair up on the same day where they can, then in week order. Returns the pairs
    and the new times left over; blocks left over aren't in any pair.
    """
    pairs: list[tuple[Block, When]] = []
    blocks = list(old)
    whens: list[When] = []
    for when in new:
        same = next((b for b in blocks if _when(b) == when), None)
        if same is None:
            whens.append(when)
        else:
            blocks.remove(same)
            pairs.append((same, when))
    left: list[When] = []
    for when in whens:
        on_day = [b for b in blocks if b.day == when[0]]
        if on_day:
            block = min(on_day, key=lambda b: abs(b.start - when[1]))
            blocks.remove(block)
            pairs.append((block, when))
        else:
            left.append(when)
    left.sort(key=lambda w: (w[0], w[1]))
    rest = sorted(blocks, key=_week_order)
    pairs.extend(zip(rest, left, strict=False))
    return pairs, left[len(rest) :]


def _update_group(
    config: Config, change: Mapping[str, Any], path: str
) -> tuple[Config, dict[str, Any]]:
    tab, members = find_group(config, change, path)
    first = members[0]
    shared: dict[str, Any] = {}
    name = first.name.strip()
    if "name" in change:
        name = _name(change, path, allow_empty=True)
        renamed = name and name.casefold() != first.name.strip().casefold()
        if renamed and _name_taken(config, tab.id, name, members):
            raise ConfigError(
                f"{path}.name",
                f'tab "{tab.name}" already has a group named "{name}"; choose another name',
            )
        shared["name"] = name
    if "color" in change:
        shared["color"] = _color(change, path)
    if "actions" in change:
        shared["actions"] = actions_input(change["actions"], f"{path}.actions")
    if "conditions" in change:
        shared["conditions"] = conditions_input(change["conditions"], f"{path}.conditions")

    if "times" in change:
        pairs, extra = _pair(members, _times(change, path))
    else:
        pairs, extra = [(b, _when(b)) for b in members], []
    if not name and len(pairs) + len(extra) > 1:
        raise ConfigError(
            f"{path}.name", "a group with more than one time needs a name, which its blocks share"
        )
    paired = {b.id for b, _ in pairs}
    gone = [b.id for b in members if b.id not in paired]

    updates: list[tuple[str, Mapping[str, Any]]] = []
    for block, (day, start, duration) in pairs:
        fields = {**_differences(block, shared), "day": day, "start": start, "duration": duration}
        if any(_stored(block, k) != v for k, v in fields.items()):
            updates.append((block.id, fields))
    # Added blocks do what most of the group does, unless the change says otherwise.
    model = by_behavior(members)[0][0]
    template = {
        "tab_id": tab.id,
        "name": name,
        "color": shared.get("color", first.color),
        "actions": shared.get("actions", [dump_action(a) for a in model.actions]),
        "conditions": shared.get("conditions", dump_group(model.conditions)),
    }
    created_items = [{**template, "day": d, "start": s, "duration": n} for d, s, n in extra]

    if gone:
        config = _at(path, lambda: mutations.delete_blocks(config, gone))
    if updates:
        config, _ = _at(path, lambda: mutations.update_blocks(config, updates))
    created: list[Block] = []
    if created_items:
        config, created = _at(path, lambda: mutations.create_blocks(config, created_items))
    ids = [*paired, *(b.id for b in created)]
    result = _result(config, "update_group", tab, name, ids)
    if not name:
        result["block_id"] = ids[0]
    return config, result


def _stored(block: Block, key: str) -> Any:
    """A block field in the stored form, to compare with a change."""
    match key:
        case "actions":
            return [dump_action(a) for a in block.actions]
        case "conditions":
            return dump_group(block.conditions)
        case _:
            return getattr(block, key)


def _differences(block: Block, shared: Mapping[str, Any]) -> dict[str, Any]:
    """The shared fields that would change what the block is or does (IDs aside)."""
    fields: dict[str, Any] = {}
    for key, value in shared.items():
        if key == "actions":
            same = _actions_view(block.actions) == _actions_view(
                parse_action(a, "a") for a in value
            )
        elif key == "conditions":
            same = condition_view(block.conditions) == condition_view(parse_group(value))
        else:
            same = _stored(block, key) == value
        if not same:
            fields[key] = value
    return fields


def _delete_group(
    config: Config, change: Mapping[str, Any], path: str
) -> tuple[Config, dict[str, Any]]:
    tab, members = find_group(config, change, path)
    result = _result(config, "delete_group", tab, members[0].name.strip(), (b.id for b in members))
    config = _at(path, lambda: mutations.delete_blocks(config, [b.id for b in members]))
    return config, result


def _tab_name(config: Config, change: Mapping[str, Any], path: str, ignore: str = "") -> str:
    name = _name(change, path)
    if any(t.name.strip().casefold() == name.casefold() and t.id != ignore for t in config.tabs):
        raise ConfigError(f"{path}.name", f'there\'s already a tab named "{name}"')
    return name


def _tab_fields(change: Mapping[str, Any], path: str) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if "enabled" in change:
        if not isinstance(change["enabled"], bool):
            raise ConfigError(f"{path}.enabled", "must be true or false")
        fields["enabled"] = change["enabled"]
    if "conditions" in change:
        fields["conditions"] = conditions_input(change["conditions"], f"{path}.conditions")
    if "defaults" in change:
        fields["defaults"] = actions_input(change["defaults"], f"{path}.defaults", entity_only=True)
    return fields


def _position(config: Config, change: Mapping[str, Any], path: str) -> int:
    position = change["position"]
    if (
        not isinstance(position, int)
        or isinstance(position, bool)
        or not 1 <= position <= len(config.tabs)
    ):
        raise ConfigError(f"{path}.position", f"must be a number from 1 to {len(config.tabs)}")
    return position


def _moved(config: Config, tab_id: str, position: int, path: str) -> Config:
    order = [t.id for t in config.tabs if t.id != tab_id]
    order.insert(position - 1, tab_id)
    return _at(path, lambda: mutations.reorder_tabs(config, order))


def _add_tab(config: Config, change: Mapping[str, Any], path: str) -> tuple[Config, dict[str, Any]]:
    name = _tab_name(config, change, path)
    fields = {"name": name, **_tab_fields(change, path)}
    config, tab = _at(path, lambda: mutations.create_tab(config, fields))
    if "position" in change:
        config = _moved(config, tab.id, _position(config, change, path), path)
    position = [t.id for t in config.tabs].index(tab.id) + 1
    return config, {"op": "add_tab", "tab": tab.name, "id": tab.id, "position": position}


def _update_tab(
    config: Config, change: Mapping[str, Any], path: str
) -> tuple[Config, dict[str, Any]]:
    tab = find_tab(config, change["tab"], f"{path}.tab")
    fields = _tab_fields(change, path)
    if "name" in change:
        fields["name"] = _tab_name(config, change, path, ignore=tab.id)
    config, updated = _at(path, lambda: mutations.update_tab(config, tab.id, fields))
    return config, {"op": "update_tab", "tab": updated.name, "id": tab.id}


def _duplicate_tab(
    config: Config, change: Mapping[str, Any], path: str
) -> tuple[Config, dict[str, Any]]:
    tab = find_tab(config, change["tab"], f"{path}.tab")
    fields = _tab_fields(change, path)
    if "name" in change:
        fields["name"] = _tab_name(config, change, path)
    config, (copy, blocks) = _at(path, lambda: mutations.duplicate_tab(config, tab.id))
    if fields:
        config, copy = _at(path, lambda: mutations.update_tab(config, copy.id, fields))
    return config, {
        "op": "duplicate_tab",
        "tab": copy.name,
        "id": copy.id,
        "enabled": copy.enabled,
        "blocks": len(blocks),
    }


def _move_tab(
    config: Config, change: Mapping[str, Any], path: str
) -> tuple[Config, dict[str, Any]]:
    tab = find_tab(config, change["tab"], f"{path}.tab")
    position = _position(config, change, path)
    config = _moved(config, tab.id, position, path)
    return config, {"op": "move_tab", "tab": tab.name, "position": position}


def _update_settings(
    config: Config, change: Mapping[str, Any], path: str
) -> tuple[Config, dict[str, Any]]:
    settings = dict(_mapping(change["settings"], f"{path}.settings"))
    if isinstance(day := settings.get("week_start"), str):
        names = [d.casefold() for d in DAYS]
        if day.strip()[:3].casefold() not in names:
            raise ConfigError(f"{path}.settings.week_start", "must be a day, such as Mon")
        settings["week_start"] = names.index(day.strip()[:3].casefold())
    config = _at(path, lambda: mutations.update_settings(config, settings))
    return config, {"op": "update_settings", "settings": settings_view(config.settings)}


# ---------------------------------------------------------------------------
# Warnings
# ---------------------------------------------------------------------------


def _changed_entity_actions(before: Config, after: Config) -> Iterator[EntityAction]:
    """Entity actions in blocks and tab defaults that are new or changed."""
    old_blocks = {b.id: b for b in before.blocks}
    for block in after.blocks:
        old = old_blocks.get(block.id)
        if old is None or old.actions != block.actions:
            yield from (a for a in block.actions if isinstance(a, EntityAction))
    old_tabs = {t.id: t for t in before.tabs}
    for tab in after.tabs:
        old_tab = old_tabs.get(tab.id)
        if old_tab is None or old_tab.defaults != tab.defaults:
            yield from tab.defaults


def option_warnings(
    before: Config, after: Config, lookup: Lookup, ha_unit: str | None
) -> list[str]:
    """Values in new or changed actions that the entity doesn't offer or accept now."""
    unit = after.settings.temperature_unit
    warnings: dict[str, None] = {}
    for action in _changed_entity_actions(before, after):
        state = lookup(action.entity_id)
        if state is None or not state.available:
            continue
        domain = domain_of(action.entity_id)
        for key, value in action.settings.items():
            attribute = OPTION_LISTS.get((domain, key))
            options = state.attributes.get(attribute) if attribute else None
            if isinstance(options, list | tuple) and value not in options:
                offered = ", ".join(str(o) for o in options)
                warnings[
                    f'{action.entity_id} doesn\'t offer {key} "{value}" (it offers {offered}), '
                    "so Punch Clock would skip it"
                ] = None
        if domain in _TEMPERATURE_DOMAINS and ha_unit:
            temperatures = [action.settings.get("temperature")]
            if isinstance(band := action.settings.get("temp_range"), Mapping):
                temperatures += [band.get("low"), band.get("high")]
            lo, hi = state.attributes.get("min_temp"), state.attributes.get("max_temp")
            for value in temperatures:
                if not isinstance(value, int | float) or not isinstance(lo, int | float):
                    continue
                if not isinstance(hi, int | float):
                    continue
                converted = convert_temperature(value, unit, ha_unit)
                if not lo <= converted <= hi:
                    warnings[
                        f"{action.entity_id} accepts {_num(lo)} to {_num(hi)} {ha_unit}, so "
                        f"{_num(value)} {unit} would be clamped (the schedule's temperatures "
                        f"are in {unit})"
                    ] = None
    return list(warnings)


def _num(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)


def _overlap(a: Block, b: Block) -> bool:
    return (
        since_start(b.week_start, a.week_start) < a.duration
        or since_start(a.week_start, b.week_start) < b.duration
    )


def _shared_keys(a: Block, b: Block) -> set[Key]:
    """What two blocks of a tab both set while they overlap (blocks of one group aside)."""
    same_group = _group_key(a) is not None and _group_key(a) == _group_key(b)
    if a.tab_id != b.tab_id or same_group or not _overlap(a, b):
        return set()
    return set(block_values(a)) & set(block_values(b))


def _keys_text(keys: Iterable[Key]) -> str:
    """Setting keys as "climate.house hvac_mode and temperature, script.turn_on"."""
    by_target: dict[str, list[str]] = {}
    for key in sorted(keys):
        if is_service_key(key):
            by_target.setdefault(key[0].split("|", 1)[0].removeprefix(SERVICE_PREFIX), [])
        else:
            by_target.setdefault(key[0], []).append(key[1])
    return ", ".join(
        f"{target} {' and '.join(settings)}" if settings else target
        for target, settings in by_target.items()
    )


def _group_id(block: Block) -> object:
    """What a block's group is known by: its name and color, or the block for unnamed ones."""
    return _group_key(block) or block.id


def _blocks_label(blocks: Sequence[Block]) -> str:
    """Some blocks of one group, as "Warm" (Mon-Fri 06:30-08:00)."""
    times = ", ".join(format_times(_when(b) for b in sorted(blocks, key=_week_order)))
    name = blocks[0].name.strip()
    return f'"{name}" ({times})' if name else f"unnamed block {blocks[0].id} ({times})"


def conflict_warnings(before: Config, after: Config) -> list[str]:
    """Groups of a tab whose blocks now overlap and set the same thing, and didn't before.

    While both run, the one that started most recently wins (docs/semantics.md).
    """
    old = {b.id: b for b in before.blocks}
    touched = [b for b in after.blocks if old.get(b.id) != b]
    seen: set[frozenset[str]] = set()
    # Per pair of groups and what they both set: the first group's ID and the overlapping
    # blocks of each group.
    found: dict[frozenset[object], tuple[str, object, list[Block], list[Block]]] = {}
    for block in sorted(touched, key=_week_order):
        for other in sorted(after.blocks, key=_week_order):
            pair = frozenset({block.id, other.id})
            if other.id == block.id or pair in seen:
                continue
            seen.add(pair)
            keys = _shared_keys(block, other)
            was_a, was_b = old.get(block.id), old.get(other.id)
            if keys and was_a is not None and was_b is not None:
                keys -= _shared_keys(was_a, was_b)
            if not keys:
                continue
            what = _keys_text(keys)
            a, b = sorted((block, other), key=_week_order)
            key = frozenset({_group_id(a), _group_id(b), what})
            _, first_id, firsts, seconds = found.setdefault(key, (what, _group_id(a), [], []))
            if _group_id(a) != first_id:
                a, b = b, a
            firsts.extend(x for x in (a,) if x not in firsts)
            seconds.extend(x for x in (b,) if x not in seconds)
    warnings: list[str] = []
    for what, _, first, second in found.values():
        tab = after.tab(first[0].tab_id)
        warnings.append(
            f"{_blocks_label(first)} and {_blocks_label(second)} in tab "
            f'"{tab.name if tab else "?"}" overlap and both set {what}; while both run, the '
            "one that started most recently wins"
        )
    return warnings


def week_minute_text(wm: int) -> str:
    """A week minute as "Mon 06:30"."""
    day, minute = divmod(wm % (DAYS_PER_WEEK * MINUTES_PER_DAY), MINUTES_PER_DAY)
    return f"{DAYS[day]} {clock(minute)}"

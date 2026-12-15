"""Undo history: the recorded changes to the schedule, so they can be undone and redone.

Each entry keeps the tabs, blocks and settings that one change touched, as they were
before and after it. Undoing an entry moves those objects back to their "before" state
field by field: a field the entry didn't change keeps its current value, so a change that
isn't recorded (a tab turned on or off by its switch entity) survives undoing an earlier
one. See docs/semantics.md, "Undo history".
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from typing import Any

from .describe import DAY_NAMES, clock
from .model import (
    MAX_BLOCKS,
    MAX_TABS,
    MINUTES_PER_DAY,
    Block,
    Config,
    ConfigError,
    EntityAction,
    Settings,
    Tab,
    dump_block,
    dump_settings,
    dump_tab,
    new_id,
    parse_block,
    parse_settings,
    parse_tab,
)
from .mutations import LimitError, NotFoundError, bump
from .refs import block_references, rename_in_block, rename_in_tab, tab_references

MAX_ENTRIES = 50
RANGE = " \u2013 "
"""Between the start and end of a time range: an en dash with spaces, as in the panel."""

type NameOf = Callable[[str], str]
"""An entity's friendly name, used in labels for unnamed blocks."""


class HistoryError(ConfigError):
    """A change can't be undone or redone: the schedule has changed in a way that conflicts."""


@dataclass(frozen=True, slots=True)
class Side:
    """The objects one change touched, as they were on one side of it (before or after).

    ``settings`` and ``tab_order`` are None when the change left them alone. In ``tabs``
    and ``blocks`` an ID maps to None when the object didn't exist on this side.
    """

    settings: Settings | None = None
    tab_order: tuple[str, ...] | None = None
    tabs: Mapping[str, Tab | None] = field(default_factory=dict)
    blocks: Mapping[str, Block | None] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Entry:
    id: str
    time: str
    """When the change was made, as an ISO 8601 timestamp."""
    label: str
    """What the change did, in plain language: 'Deleted block "Morning"'."""
    user: str | None
    """The name of the Home Assistant user who made the change."""
    before: Side
    after: Side


@dataclass(frozen=True, slots=True)
class History:
    entries: tuple[Entry, ...] = ()
    """Oldest first."""
    position: int = 0
    """How many entries are applied: ``entries[:position]`` can be undone, the rest redone."""


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------


def diff(before: Config, after: Config) -> tuple[Side, Side] | None:
    """The objects a change touched, before and after it, or None if it changed nothing."""
    old_tabs = {t.id: t for t in before.tabs}
    new_tabs = {t.id: t for t in after.tabs}
    tab_ids = [
        i for i in dict.fromkeys((*old_tabs, *new_tabs)) if old_tabs.get(i) != new_tabs.get(i)
    ]
    old_blocks = {b.id: b for b in before.blocks}
    new_blocks = {b.id: b for b in after.blocks}
    block_ids = [
        i
        for i in dict.fromkeys((*old_blocks, *new_blocks))
        if old_blocks.get(i) != new_blocks.get(i)
    ]
    settings = before.settings != after.settings
    order = tuple(old_tabs) != tuple(new_tabs)
    if not (settings or order or tab_ids or block_ids):
        return None
    return (
        Side(
            settings=before.settings if settings else None,
            tab_order=tuple(old_tabs) if order else None,
            tabs={i: old_tabs.get(i) for i in tab_ids},
            blocks={i: old_blocks.get(i) for i in block_ids},
        ),
        Side(
            settings=after.settings if settings else None,
            tab_order=tuple(new_tabs) if order else None,
            tabs={i: new_tabs.get(i) for i in tab_ids},
            blocks={i: new_blocks.get(i) for i in block_ids},
        ),
    )


def new_entry(
    before: Config,
    after: Config,
    *,
    time: str,
    user: str | None = None,
    name_of: NameOf | None = None,
    label: str | None = None,
) -> Entry | None:
    """The history entry for a change, or None if it changed nothing.

    Its label describes the change (``describe_change``) unless ``label`` is given.
    """
    sides = diff(before, after)
    if sides is None:
        return None
    label = label or describe_change(before, after, name_of)
    return Entry(new_id("h"), time, label, user, sides[0], sides[1])


def record(history: History, entry: Entry, limit: int = MAX_ENTRIES) -> History:
    """Add a change. Changes that were undone can no longer be redone after this."""
    entries = (*history.entries[: history.position], entry)[-limit:]
    return History(entries=entries, position=len(entries))


# ---------------------------------------------------------------------------
# Undo and redo
# ---------------------------------------------------------------------------


def undo(
    history: History, config: Config, entry_id: str | None = None
) -> tuple[History, Config, list[Entry]]:
    """Undo the latest change, or every change back to and including ``entry_id``.

    Returns the new history and config (as a new revision) and the undone entries, newest
    first. Raises NotFoundError if there's nothing to undo, or HistoryError (both
    ConfigErrors) without changing anything if the result wouldn't be a valid schedule.
    """
    position = history.position
    if position == 0:
        raise NotFoundError("entry_id", "there's nothing to undo")
    index = (
        position - 1 if entry_id is None else _find(history.entries[:position], entry_id, "undo")
    )
    undone = list(reversed(history.entries[index:position]))
    for entry in undone:
        config = _move(config, entry.after, entry.before)
    _check(config, "undo")
    return replace(history, position=index), bump(config), undone


def redo(
    history: History, config: Config, entry_id: str | None = None
) -> tuple[History, Config, list[Entry]]:
    """Redo the latest undone change, or every undone change up to and including ``entry_id``.

    Returns the new history and config and the redone entries, oldest first.
    """
    position = history.position
    pending = history.entries[position:]
    if not pending:
        raise NotFoundError("entry_id", "there's nothing to redo")
    last = position if entry_id is None else position + _find(pending, entry_id, "redo")
    redone = list(history.entries[position : last + 1])
    for entry in redone:
        config = _move(config, entry.before, entry.after)
    _check(config, "redo")
    return replace(history, position=last + 1), bump(config), redone


def _find(entries: Sequence[Entry], entry_id: str, verb: str) -> int:
    for i, entry in enumerate(entries):
        if entry.id == entry_id:
            return i
    raise NotFoundError("entry_id", f"there's no change '{entry_id}' to {verb}")


def _merge[T: (Settings, Tab, Block)](current: T, source: T, target: T) -> T:
    """``current`` with each field that differs between ``source`` and ``target`` set as in
    ``target``. Fields the change didn't touch keep their current values."""
    changes = {
        f.name: getattr(target, f.name)
        for f in fields(target)
        if getattr(source, f.name) != getattr(target, f.name)
    }
    return replace(current, **changes) if changes else current


def _apply[T: (Tab, Block)](
    objects: dict[str, T], key: str, source: T | None, target: T | None
) -> None:
    current = objects.get(key)
    if target is None:
        objects.pop(key, None)
    elif current is None or source is None:
        objects[key] = target
    else:
        objects[key] = _merge(current, source, target)


def _move(config: Config, source: Side, target: Side) -> Config:
    """Move the objects an entry touched from their ``source`` state to their ``target`` state."""
    settings = config.settings
    if source.settings is not None and target.settings is not None:
        settings = _merge(settings, source.settings, target.settings)

    tabs = {t.id: t for t in config.tabs}
    for tab_id, tab in target.tabs.items():
        _apply(tabs, tab_id, source.tabs.get(tab_id), tab)
    order = [t.id for t in config.tabs if t.id in tabs]
    if target.tab_order is not None:
        wanted = [i for i in target.tab_order if i in tabs]
        order = wanted + [i for i in order if i not in wanted]
    order += [i for i in tabs if i not in order]

    blocks = {b.id: b for b in config.blocks}
    restored = False
    for block_id, block in target.blocks.items():
        restored = restored or (block is not None and block_id not in blocks)
        _apply(blocks, block_id, source.blocks.get(block_id), block)
    ordered = list(blocks.values())
    if restored:
        # Blocks are kept in creation order; put the restored ones back where they were.
        ordered.sort(key=lambda b: b.seq)

    return replace(
        config,
        seq=max(config.seq, max((b.seq for b in ordered), default=0)),
        settings=settings,
        tabs=tuple(tabs[i] for i in order),
        blocks=tuple(ordered),
    )


def _check(config: Config, verb: str) -> None:
    if not config.tabs:
        raise HistoryError("", f"can't {verb} this: no tabs would be left")
    if len(config.tabs) > MAX_TABS:
        raise LimitError("tabs", f"can't {verb} this: at most {MAX_TABS} tabs are allowed")
    if len(config.blocks) > MAX_BLOCKS:
        raise LimitError("blocks", f"can't {verb} this: at most {MAX_BLOCKS} blocks are allowed")
    tab_ids = {t.id for t in config.tabs}
    if any(b.tab_id not in tab_ids for b in config.blocks):
        raise HistoryError("", f"can't {verb} this: its tab has been deleted")


# ---------------------------------------------------------------------------
# Entity renames
# ---------------------------------------------------------------------------


def entity_references(history: History) -> set[str]:
    """Every entity ID used by the tabs and blocks kept in the history."""
    found: set[str] = set()
    for entry in history.entries:
        for side in (entry.before, entry.after):
            for tab in side.tabs.values():
                if tab is not None:
                    tab_references(tab, found)
            for block in side.blocks.values():
                if block is not None:
                    block_references(block, found)
    return found


def rename_entity(history: History, old: str, new: str) -> History:
    """Follow an entity ID change, so undoing never brings back the old ID."""
    if old not in entity_references(history):
        return history

    def side(s: Side) -> Side:
        return replace(
            s,
            tabs={i: None if t is None else rename_in_tab(t, old, new) for i, t in s.tabs.items()},
            blocks={
                i: None if b is None else rename_in_block(b, old, new) for i, b in s.blocks.items()
            },
        )

    entries = tuple(replace(e, before=side(e.before), after=side(e.after)) for e in history.entries)
    return replace(history, entries=entries)


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------

SETTING_NAMES: dict[str, str] = {
    "enabled": "scheduling",
    "week_start": "first day of the week",
    "debounce_seconds": "condition delay",
    "temperature_unit": "temperature unit",
    "time_format": "clock",
    "notify_failures": "failure notifications",
    "notify_target": "notification phone",
    "notify_priority": "notification priority",
}


def _entity_id(entity_id: str) -> str:
    return entity_id


def block_label(block: Block, name_of: NameOf = _entity_id) -> str:
    """What the panel calls a block: its name, or what its first action acts on."""
    if block.name.strip():
        return block.name.strip()
    if not block.actions:
        return "New block"
    first = block.actions[0]
    return name_of(first.entity_id) if isinstance(first, EntityAction) else first.service


def describe_change(before: Config, after: Config, name_of: NameOf | None = None) -> str:
    """A short plain-language description of a change, such as 'Deleted block "Morning"'."""
    name = name_of or _entity_id
    old_tabs = {t.id: t for t in before.tabs}
    new_tabs = {t.id: t for t in after.tabs}
    old_blocks = {b.id: b for b in before.blocks}
    new_blocks = {b.id: b for b in after.blocks}
    added = [b for b in after.blocks if b.id not in old_blocks]
    removed = [b for b in before.blocks if b.id not in new_blocks]
    parts: list[str] = []

    for tab in (t for t in after.tabs if t.id not in old_tabs):
        count = sum(b.tab_id == tab.id for b in added)
        parts.append(
            f'Added tab "{tab.name}"' + (f" with {_count(count, 'block')}" if count else "")
        )
    for tab in (t for t in before.tabs if t.id not in new_tabs):
        count = sum(b.tab_id == tab.id for b in removed)
        parts.append(
            f'Deleted tab "{tab.name}"' + (f" and its {_count(count, 'block')}" if count else "")
        )
    # Blocks of added or deleted tabs are described with their tab.
    added = [b for b in added if b.tab_id in old_tabs]
    removed = [b for b in removed if b.tab_id in new_tabs]

    changed_tabs: list[tuple[Tab, Tab]] = []
    changed_blocks: list[tuple[Block, Block]] = []
    unit = after.settings.temperature_unit
    if before.settings.temperature_unit != unit:
        # A new unit rewrites every scheduled temperature, as part of this one change.
        parts.append(f"Changed the temperature unit to {unit}")
    else:
        changed_tabs = [
            (old_tabs[t.id], t) for t in after.tabs if t.id in old_tabs and old_tabs[t.id] != t
        ]
        changed_blocks = [
            (old_blocks[b.id], b)
            for b in after.blocks
            if b.id in old_blocks and old_blocks[b.id] != b
        ]
    parts.extend(_tab_change(old, new) for old, new in changed_tabs)
    if [i for i in old_tabs if i in new_tabs] != [i for i in new_tabs if i in old_tabs]:
        parts.append("Reordered tabs")
    if (settings := _settings_change(before.settings, after.settings)) is not None:
        parts.append(settings)
    if added:
        parts.append(_blocks("Added", added, name))
    if removed:
        parts.append(_blocks("Deleted", removed, name))
    if changed_blocks:
        parts.append(_changed_blocks(changed_blocks, after.settings, name))

    if not parts:
        return "Changed the schedule"
    if len(parts) > 3:
        parts = [*parts[:2], f"{len(parts) - 2} more changes"]
    return "; ".join([parts[0], *(p[0].lower() + p[1:] for p in parts[1:])])


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _changed_fields(old: Tab | Block, new: Tab | Block) -> set[str]:
    return {f.name for f in fields(old) if getattr(old, f.name) != getattr(new, f.name)}


def _tab_change(old: Tab, new: Tab) -> str:
    changed = _changed_fields(old, new)
    if changed == {"enabled"}:
        return f'Turned tab "{new.name}" {"on" if new.enabled else "off"}'
    if changed == {"name"}:
        return f'Renamed tab "{old.name}" to "{new.name}"'
    return f'Changed tab "{new.name}"'


def _settings_change(old: Settings, new: Settings) -> str | None:
    changed = [
        n for n in SETTING_NAMES if n != "temperature_unit" and getattr(old, n) != getattr(new, n)
    ]
    if not changed:
        return None
    if changed == ["enabled"]:
        return f"Turned scheduling {'on' if new.enabled else 'off'}"
    return "Changed settings: " + ", ".join(SETTING_NAMES[n] for n in changed)


def _blocks(verb: str, blocks: Sequence[Block], name_of: NameOf) -> str:
    labels = {block_label(b, name_of) for b in blocks}
    if len(blocks) == 1:
        return f'{verb} block "{labels.pop()}"'
    if len(labels) == 1:
        return f'{verb} {len(blocks)} "{labels.pop()}" blocks'
    return f"{verb} {len(blocks)} blocks"


def _changed_blocks(
    pairs: Sequence[tuple[Block, Block]], settings: Settings, name_of: NameOf
) -> str:
    if len(pairs) > 1:
        return _blocks("Changed", [new for _, new in pairs], name_of)
    old, new = pairs[0]
    label = block_label(new, name_of)
    if _changed_fields(old, new) <= {"day", "start", "duration"}:
        twelve = settings.time_format == "12"
        end = (new.start + new.duration) % MINUTES_PER_DAY
        when = f"{DAY_NAMES[new.day]} {clock(new.start, twelve)}{RANGE}{clock(end, twelve)}"
        return f'Changed the time of "{label}" to {when}'
    return f'Changed block "{label}"'


# ---------------------------------------------------------------------------
# What clients see
# ---------------------------------------------------------------------------


def entry_summary(entry: Entry) -> dict[str, Any]:
    """An entry without its data: ``tab_id`` is the one tab it touched, if just one."""
    tab_ids: set[str] = set()
    for side in (entry.before, entry.after):
        tab_ids.update(side.tabs)
        tab_ids.update(b.tab_id for b in side.blocks.values() if b is not None)
    return {
        "id": entry.id,
        "label": entry.label,
        "time": entry.time,
        "user": entry.user,
        "tab_id": next(iter(tab_ids)) if len(tab_ids) == 1 else None,
    }


def summary(history: History) -> dict[str, Any]:
    """``undo``: the changes that can be undone, newest first. ``redo``: the undone
    changes that can be redone, the next one first."""
    return {
        "undo": [entry_summary(e) for e in reversed(history.entries[: history.position])],
        "redo": [entry_summary(e) for e in history.entries[history.position :]],
    }


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


def dump_history(history: History) -> dict[str, Any]:
    return {"position": history.position, "entries": [_dump_entry(e) for e in history.entries]}


def _dump_entry(entry: Entry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "time": entry.time,
        "label": entry.label,
        "user": entry.user,
        "before": _dump_side(entry.before),
        "after": _dump_side(entry.after),
    }


def _dump_side(side: Side) -> dict[str, Any]:
    return {
        "settings": None if side.settings is None else dump_settings(side.settings),
        "tab_order": None if side.tab_order is None else list(side.tab_order),
        "tabs": {i: None if t is None else dump_tab(t) for i, t in side.tabs.items()},
        "blocks": {i: None if b is None else dump_block(b) for i, b in side.blocks.items()},
    }


def parse_history(data: Any) -> History:
    """Parse a stored history. Raises ConfigError if any part of it is invalid."""
    m = _object(data, "history")
    raw = m.get("entries", [])
    if not isinstance(raw, list):
        raise ConfigError("history.entries", "must be a list")
    entries = [_parse_entry(e, f"history.entries[{i}]") for i, e in enumerate(raw)]
    position = m.get("position", len(entries))
    if not isinstance(position, int) or isinstance(position, bool):
        raise ConfigError("history.position", "must be a whole number")
    if not 0 <= position <= len(entries):
        raise ConfigError("history.position", "is out of range")
    if (extra := len(entries) - MAX_ENTRIES) > 0:
        entries = entries[extra:]
        position = max(0, position - extra)
    return History(entries=tuple(entries), position=position)


def _object(data: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(data, Mapping):
        raise ConfigError(path, "must be an object")
    return data


def _text(m: Mapping[str, Any], key: str, path: str, *, optional: bool = False) -> Any:
    value = m.get(key)
    if value is None and optional:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"{path}.{key}", "must be text")
    return value


def _parse_entry(data: Any, path: str) -> Entry:
    m = _object(data, path)
    return Entry(
        id=_text(m, "id", path),
        time=_text(m, "time", path),
        label=_text(m, "label", path),
        user=_text(m, "user", path, optional=True),
        before=_parse_side(m.get("before"), f"{path}.before"),
        after=_parse_side(m.get("after"), f"{path}.after"),
    )


def _parse_side(data: Any, path: str) -> Side:
    m = _object(data, path)
    settings = m.get("settings")
    order = m.get("tab_order")
    if order is not None and (
        not isinstance(order, list) or not all(isinstance(i, str) for i in order)
    ):
        raise ConfigError(f"{path}.tab_order", "must be a list of tab IDs")
    tabs = _object(m.get("tabs", {}), f"{path}.tabs")
    blocks = _object(m.get("blocks", {}), f"{path}.blocks")
    return Side(
        settings=None if settings is None else parse_settings(settings, f"{path}.settings"),
        tab_order=None if order is None else tuple(order),
        tabs={
            str(i): None if t is None else parse_tab(t, f"{path}.tabs.{i}", tab_id=str(i))
            for i, t in tabs.items()
        },
        blocks={
            str(i): None if b is None else parse_block(b, f"{path}.blocks.{i}", block_id=str(i))
            for i, b in blocks.items()
        },
    )

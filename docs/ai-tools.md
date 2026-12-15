# Tools for AI assistants

Punch Clock gives AI assistants tools to read its schedules and change them. Home Assistant
2026.11 and later offer them in their admin-only **Home Assistant** tool set, which Home
Assistant's MCP server and its conversation agents use. So an assistant such as Claude, connected
through the Model Context Protocol, can answer "what's the bedroom set to tonight?" and make
changes like "start the weekday warm-up at 6:00".

The tools are in [`llm.py`](../custom_components/punch_clock/llm.py). What they read and change is
in [`logic/assistant.py`](../custom_components/punch_clock/logic/assistant.py) and
[`logic/weektimes.py`](../custom_components/punch_clock/logic/weektimes.py).

## Setting it up

- **Home Assistant 2026.11 or later.** Earlier versions don't have the Home Assistant tool set,
  so they offer none of these tools. Punch Clock still works there.
- **Model Context Protocol server integration**: choose the **Home Assistant** tool set (or
  *Expose all AI tools*). That tool set requires an administrator, so the MCP client must use an
  administrator's token.
- **Read-only mode** in the MCP server keeps only the reading tools: `get_schedule`,
  `get_status` and `get_history`.
- **New tools:** an MCP client reads the tool list when it connects. After installing or
  updating Punch Clock, restart the client (for Claude Desktop, quit it fully and open it again).

## The tools

| Tool | Reads or changes | What it does |
|---|---|---|
| `punch_clock__get_schedule` | reads | The settings and the tabs in priority order, with their conditions, default values and block groups. `tab` limits it to one tab. |
| `punch_clock__get_status` | reads | What's active now, each value Punch Clock wants and the block or default it comes from, false conditions and what they saw, the next change, entities waiting to become available or paused, and recent problems. |
| `punch_clock__get_history` | reads | The changes that can be undone (newest first) and redone, with who made them and when. |
| `punch_clock__edit_schedule` | changes | A list of changes, applied in order, all or nothing (below). |
| `punch_clock__undo` | changes | Undoes the latest change, or every change back to an entry from `get_history`. |
| `punch_clock__redo` | changes | Redoes the latest undone change, or every one up to an entry. |
| `punch_clock__reapply` | changes | Sets every value the schedule wants now that its entity doesn't have, like **Apply schedule now** in the panel's settings. |

Each tool's description in `llm.py` is what the assistant reads, so it states the rules and
formats below briefly. Errors come back as tool errors with the place of the problem, such as
`changes[1].times[0]: "Mon 25:00-26:00": needs an hour from 0 to 23`, so the assistant can
fix its request.

## How the schedule looks to an assistant

`get_schedule` returns compact JSON: a schedule with 5 tabs and 111 blocks is about 6.5 KB this
way, against 44 KB as stored.

- **Groups, not blocks.** Blocks in a tab with the same name and color are a group that shares
  its actions and conditions, as in the panel. A group is one entry with its name, color, all its
  times, its actions and its conditions. An unnamed block is a group of its own, with a
  `block_id`. If some blocks of a group do something else, they're listed under `variants`.
- **Times** are written as days and a start and end on a 24-hour clock:
  `"Mon-Fri 06:30-08:00"`, `"Sat,Sun 08:00-10:00"`, `"Fri 22:00-06:00"`. An end at or before
  the start is on the next day, `24:00` is midnight, and an end equal to the start means 24
  hours. Days with the same start and end are combined. The edit tool also accepts full day
  names, `daily`, `weekdays`, `weekends`, ranges that wrap around the week (`Fri-Mon`), and
  times such as `6:30` or `6pm`.
- **Actions** are `{"entity_id", "settings"}` or `{"service", "target", "data"}`, and
  **conditions** are `{"mode": "all" | "any", "items": [...]}`, where an item is
  `{"entity_id", "attribute", "operator", "value"}` or a nested group. IDs are left out.
- **Tabs** have their `position` in priority order (1 is the highest) and their `id`. A tab is
  named by its name (ignoring case) or its ID.
- **Settings** are in the form `update_settings` takes, with `week_start` as a day name.
  Temperatures are in `settings.temperature_unit`.

## Changes

`edit_schedule` takes `changes`, an optional `description`, and an optional
`expected_revision` (the `revision` from `get_schedule`: if the schedule has changed since,
nothing changes).

| `op` | Fields |
|---|---|
| `add_group` | `tab`, `name`, `times`, `actions`; optional `color` (else a palette color the tab doesn't use yet) and `conditions`. |
| `update_group` | The group: `tab` and `group` (its name), plus `group_color` if two groups share the name; or `block_id`. Then any of `name`, `color`, `times`, `actions`, `conditions`. |
| `delete_group` | The group, as for `update_group`. |
| `add_tab` | `name`; optional `enabled` (default true), `conditions`, `defaults`, `position`. |
| `update_tab` | `tab`, and any of `name`, `enabled`, `conditions`, `defaults`. |
| `delete_tab` | `tab`. Its blocks are deleted too. |
| `duplicate_tab` | `tab`; optional `name` and `enabled`. The copy goes right after the tab and is off unless `enabled` is true. |
| `move_tab` | `tab`, `position`. |
| `update_settings` | `settings`: any of `enabled`, `temperature_unit`, `week_start`, `time_format`, `debounce_seconds`, `notify_failures`, `notify_target`, `notify_priority`. |

- **Groups stay groups.** `times` replaces all of a group's times. Blocks whose time doesn't
  change keep their IDs; the rest are moved (on the same day where possible), added or deleted.
  `actions` and `conditions` apply to every block of the group. A group with more than one time
  needs a name, and a tab can't have two groups with the same name, so an edit never merges
  groups by accident.
- **Tab names are unique** for the same reason.
- **Entities must exist.** A change can only add references to entities that Home Assistant
  knows, as a state or in the entity registry. References that are already in the schedule
  don't have to exist.
- **Validation** is the same as for the panel (`model.parse_*` and `mutations`), including the
  per-domain setting keys in [settings-keys.md](settings-keys.md) and the size limits.
- **Warnings** come with the result, without stopping the change: a value an entity doesn't
  offer right now (from its `hvac_modes`, `options` and similar), a temperature outside the
  entity's `min_temp` and `max_temp` once converted to Home Assistant's unit, and groups that now
  overlap and set the same thing (while both run, the one that started most recently wins).
- **No change, no entry.** A list of changes that leaves the schedule as it was returns
  `"changed": false` and adds nothing to the history.

## Undo

Each `edit_schedule` call that changes something is **one** entry in the undo history, however
many changes it has (see [semantics](semantics.md#undo-history)). Its label is the
`description` if the assistant gave one, and otherwise describes the change, as for the panel.
It's credited to "*user* via AI", where *user* is the Home Assistant user the assistant acts
for. The panel's History lists it like any other change, so it can be undone there too, and
the assistant can undo changes made in the panel with `punch_clock__undo`.

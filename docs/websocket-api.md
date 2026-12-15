# WebSocket API

The panel talks to the integration through these Home Assistant WebSocket commands.
By default they require an administrator; the **Only administrators can use Punch
Clock** option turns that off. Errors use the codes `not_loaded`, `not_found`,
`invalid_format`, `limit_exceeded` and `unauthorized`.

The payload shapes match [`frontend/src/types.ts`](../frontend/src/types.ts) and the
model in [`logic/model.py`](../custom_components/punch_clock/logic/model.py). The
server validates every write in full and rejects it without changing anything if any
part is invalid.

| Command | Request fields | Result |
|---|---|---|
| `punch_clock/info` | – | `{version, time_zone, temperature_unit}` |
| `punch_clock/config/get` | – | the full `Config` |
| `punch_clock/subscribe` | – | see below |
| `punch_clock/settings/update` | `changes`: partial `Settings` | `{settings}` |
| `punch_clock/tabs/create` | `tab`: `{name, enabled?, conditions?, defaults?}` | `{tab}` (added as the last tab) |
| `punch_clock/tabs/update` | `tab_id`, `changes` | `{tab}` |
| `punch_clock/tabs/delete` | `tab_id` | `{}`, and the tab's blocks are deleted too |
| `punch_clock/tabs/duplicate` | `tab_id` | `{tab, blocks}`: a copy of the tab and its blocks, turned off, named `<name> copy` (or `copy 2` and so on if taken), right after it, with new IDs throughout |
| `punch_clock/tabs/reorder` | `order`: every tab ID | `{}` |
| `punch_clock/blocks/create` | `blocks`: list of blocks without `id`/`seq` | `{blocks}` (all or nothing) |
| `punch_clock/blocks/update` | `block_id`, `changes` | `{block}` |
| `punch_clock/blocks/update_many` | `updates`: list of `{block_id, changes}` | `{blocks}` (all or nothing, one revision) |
| `punch_clock/blocks/delete` | `block_id` | `{}` |
| `punch_clock/blocks/delete_many` | `block_ids` | `{}` (all or nothing) |
| `punch_clock/conditions/evaluate` | `conditions`: a condition group | an explanation tree: `{id, type, result, items, known?, actual?}` |
| `punch_clock/reapply` | – | `{}`. Writes every desired value that an entity doesn't currently have. |
| `punch_clock/history/get` | – | `History` (see below) |
| `punch_clock/history/undo` | `entry_id?` | `{undone}`: the entries undone, newest first. Undoes the latest change, or every change back to and including `entry_id`. |
| `punch_clock/history/redo` | `entry_id?` | `{redone}`: the entries redone, oldest first. Redoes the latest undone change, or every one up to and including `entry_id`. |
| `punch_clock/notify/phones` | – | `{phones: [{service, name}]}`: every `notify.mobile_app_*` service, with its phone's name in Home Assistant, sorted by name |
| `punch_clock/notify/test` | – | `{sent, failed: [{service, error}]}`, after sending a sample failure notification with the saved `notify_target` and `notify_priority`. `not_found` if there's no phone to send to. |

The server assigns the IDs of new tabs and blocks. When blocks are created, the nested
condition and action IDs are always regenerated, so duplicated blocks never share IDs.

The server doesn't know about block groups. The panel treats blocks in one tab with the same
name and color as a group, and saves or deletes a group with `blocks/update_many` or
`blocks/delete_many`.

## Undo history

Every command above that changes the schedule is recorded in the undo history, credited to the
connection's user, unless it changed nothing. The rules are in
[semantics.md](semantics.md#undo-history).

`History` is `{undo, redo}`. `undo` lists the changes that can be undone, newest first, so
`undo[0]` is what `history/undo` undoes. `redo` lists the undone changes, the next one to redo
first. Each `HistoryEntry` is:

- `id`
- `label`: what the change did, such as `Deleted block "Morning"`
- `time`: an ISO 8601 timestamp
- `user`: the Home Assistant user's name, or null
- `tab_id`: the tab the change touched, if it touched just one, else null

`history/undo` and `history/redo` fail with `not_found` when there's nothing to undo or redo, or
`entry_id` isn't in the list they work on. If the result wouldn't be a valid schedule, they
fail with `invalid_format` or `limit_exceeded` and change nothing.

## Subscription

`punch_clock/subscribe` returns an empty result, then sends events:

- `{"kind": "config", "config": Config}` right away and after every change.
- `{"kind": "status", "status": Status}` right away and after every evaluation.
- `{"kind": "history", "history": History}` right away and after every change to the undo
  history.

`Status` contains:

- `enabled`, `started`, `evaluated_at`, `next_boundary`
- `tabs`: `{tab_id: {enabled, conditions_met, active}}`
- `blocks`: `{block_id: {in_window, conditions_met, active}}` for every block. The
  conditions are evaluated even outside a block's time window, so the panel can mark
  blocks that wouldn't run right now.
- `desired`: `[{entity_id, key, value, source: {kind, tab_id, block_id}}]`
- `pending`: entities waiting to become available
- `suppressed`: entities whose writes are paused by the write budget
- `errors`: the most recent problems, newest first

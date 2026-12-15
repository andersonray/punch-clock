# Punch Clock runtime semantics

This document defines exactly what Punch Clock does at runtime. The pure logic in
`custom_components/punch_clock/logic/` implements it, and the tests in `tests/pure/` check it.

## Concepts

- **Tab**: a full week of time blocks. Tabs are ordered; the leftmost tab has the highest
  priority. Each tab has an *enabled* flag, *conditions*, and *default values*.
- **Block**: a time range on one day of the week (it may run past midnight into the next
  day), with a name, a color, a list of *actions*, and *conditions*.
- **Action**: either an *entity action* (an entity plus the settings to apply, such as
  `{"hvac_mode": "heat", "temperature": 68}`), or a *service action* (a raw service call
  with a target and data).
- **Default values**: entity actions on a tab that apply while the tab is active and no active
  block, in that tab or any other, sets the same entity and setting (see "Desired state").
- **Setting key**: one unit of desired state for an entity, e.g. `climate.house` +
  `temperature`. Some keys are compound (`temp_range: {low, high}`) because their parts must
  be set together. See `settings-keys.md`.

## Time model

- All times are wall-clock times in Home Assistant's configured time zone (not the
  browser's).
- `day` is 0 = Monday … 6 = Sunday (Python's `weekday()`). The *week start* setting only
  changes the display order of the columns; it never changes stored data.
- A block stores `start` (minute of the day, 0–1439) and `duration` (1–1440 minutes). If
  `start + duration > 1440`, the block runs past midnight into the next day. A block that
  starts on Sunday and runs past midnight continues on Monday.
- The *week minute* is `wm = day * 1440 + hour * 60 + minute` (0–10079).
- A block is **in its window** when `(wm − (day * 1440 + start)) mod 10080 < duration`.

### Daylight saving time

Membership is decided by the local wall clock, so:

- **Spring forward** (local times that don't exist): a block starting in the skipped hour
  starts at the moment of the transition. For a block from 02:30 to 04:00 on a day when
  02:00 jumps to 03:00, the block is active from 03:00 to 04:00.
- **Fall back** (local times that happen twice): a block in the repeated hour is active
  during both passes.

## Conditions

A condition tree is a **group** (`all` or `any`) that holds conditions and nested groups,
up to 6 levels deep.

A condition compares one entity's state, or one of its attributes, against a value:

| Operator | Meaning |
|---|---|
| `is` | If both sides parse as finite numbers, they are compared numerically. Otherwise the strings must match exactly. Booleans become `true`/`false`. |
| `is_not` | The negation of `is`, under the same rules. |
| `gt` / `lt` | Both sides must parse as finite numbers; if either doesn't, the condition is **false**. |

**Conditions fail closed.** If the entity doesn't exist, the attribute is missing, or the
state is `unavailable` / `unknown`, the condition is **false** for every operator, including
`is_not`. The exception: `is` / `is_not` with the literal value `unavailable` or `unknown`
compares against the raw state, so you can deliberately test for an unavailable entity.

An **empty group is true** in both modes; the UI labels it "Always".

## Activity

- A tab is **active** when it is enabled and its conditions are true.
- A block is **active** when it is in its window, its tab is active, and its conditions are
  true.
- When the master switch (`switch.punch_clock_enabled`) is off, activity is still computed
  and shown, but nothing is written.

## Desired state

For every setting key used by any action or default, the desired value is:

1. Go through the **active tabs in tab order**, leftmost first. In each tab, look at its
   **active blocks** that set the key. If any exist, the winner is:
   1. the block that **started most recently**, i.e. the smallest
      `(wm − block_start) mod 10080`;
   2. then the **shorter** block;
   3. then the **newer** block (higher `seq`).

   The first tab with a winning block decides the value.
2. Otherwise, take the **default value** from the first active tab (in tab order) that has a
   default for that key.
3. Otherwise there is **no desired value**, and Punch Clock leaves the entity alone.

If two actions in the same block set the same key, the later action in the list wins.

## Writing (transitions)

Punch Clock remembers the last desired value it acted on for every key (`last_desired`,
persisted across restarts).

A key **transitions** when its new desired value is not empty and differs from
`last_desired`. For every entity that has at least one transitioning key, Punch Clock
writes:

- the transitioning keys, and
- every other desired key of that entity whose current value differs from the desired
  value.

So a transition brings the whole entity to its desired state. This matters for thermostats
that load a different setpoint when the mode changes. Between transitions, **manual changes
are respected**: Punch Clock never fights a change somebody made by hand. A key whose
desired value becomes empty is dropped from `last_desired` and causes no write.

### Modes

| Mode | When | Rule |
|---|---|---|
| normal | timer boundary, condition change, config edit, tab switch | Write as described above. |
| startup | Home Assistant start, integration reload | A restart is not a transition. For each key, skip it if its desired value equals the persisted `last_desired`. Otherwise write it only if the entity's current value differs. |
| re-enable | master switch turned back on | Write every desired key whose current value differs. |

**Service actions** have no readable current state. Their desired value is the call itself,
and they fire each time they transition. In practice that is every time their block becomes
the winner.

## Re-evaluation triggers

Desired state is recomputed on:

- the next block start or end boundary (a timer; no polling);
- a state change of any entity used in a condition, filtered to the state or a referenced
  attribute and debounced (2 s by default; the first change is handled immediately, and a
  burst after it is merged);
- configuration edits, and toggling the master switch or a tab switch;
- startup and time zone changes;
- a target entity becoming available while a write to it is pending;
- a 15-minute safety tick, which is idempotent.

## Temperature units

- Scheduled temperatures (climate `temperature` and `temp_range`, water heater `temperature`)
  are stored in the unit chosen in Punch Clock's settings: `settings.temperature_unit`, °C by
  default.
- Entities report and accept temperatures in Home Assistant's unit. When writing and when
  checking whether an entity already has the desired value, Punch Clock converts from the
  schedule's unit to Home Assistant's, then clamps and rounds to the entity's limits and step.
- Changing `settings.temperature_unit` converts every stored temperature, rounded to one
  decimal, so a schedule keeps its meaning. The remembered last-applied values are converted
  the same way, so the unit change itself is not a transition and doesn't undo manual changes.
- Conditions are not converted. They compare against the entity's raw values, which are in
  Home Assistant's unit.

## Errors and safety

- Values are clamped to the entity's live min/max and rounded to its step. Enum values that
  aren't in the entity's current option list are skipped and recorded as a problem. Values
  left out by the combination rules in [settings-keys.md](settings-keys.md#combination-rules)
  (for example, off wins) are expected, not problems.
- If a target entity is unavailable when it should be written, the write is kept as
  *pending* and done as soon as the entity becomes available, provided the value is still
  desired. Waiting isn't a problem, so it isn't recorded in Activity, but it does send a failure
  notification when those are on.
- Service call errors are recorded as problems. They are not retried.
- Problems show in the panel's status, in Activity (see below) and as warnings in Home
  Assistant's log. They can also send a phone notification (see "Failure notifications").
- **Write budget:** at most 6 writes per entity per 10 minutes. Above that, writes to that
  entity pause for 10 minutes and a Repairs issue is raised. This contains a schedule whose
  conditions keep flipping.
- The editor warns when a condition references an entity that the schedule itself controls,
  because that can create a feedback loop.

## Failure notifications

When **Notify a phone when a scheduled value can't be set** is on (`settings.notify_failures`,
off by default), a write that can't be made sends a phone notification through the Home
Assistant app right away.

- **When:** a service call raises an error; the entity doesn't offer a value; the write budget
  pauses an entity's writes; or the entity isn't available (its state is `unavailable` or
  `unknown`, or it doesn't exist). An offline device shows up in Home Assistant as unavailable
  entities. The write to an entity that isn't available still waits as pending (see "Errors and
  safety"), and the notification says it will be set when it's available again. When the entity
  comes back, the write is made without another notification. A write with several problems
  sends **one** notification that lists them all. While an entity's writes are paused, the writes
  refused don't notify again.
- **Where:** `settings.notify_target` is one phone's notify service, such as
  `mobile_app_pixel_6`. When it's null (the default), the notification goes to every
  `notify.mobile_app_*` service. These are the app's per-phone services. mobile_app also has notify entities, but those
  take only a title and a message. If the chosen service doesn't exist (the phone was renamed or
  removed), a warning is logged instead.
- **What it says:** the title names the entity, "Punch Clock couldn't set Hall", or the service,
  "Punch Clock couldn't call script.turn_on". The message names the block, its tab, its day and
  its times (or the tab default) with the values it wanted, then each problem on a line of its
  own:

  ```text
  Morning warm-up (Winter tab, Mon 06:30 to 08:00) wanted heat, 21 °C.
  climate.set_temperature failed: Unable to connect
  ```

  For an entity that isn't available, the last line is "It's unavailable, so Punch Clock will
  set it when it's available again."

- **How it looks:** orange (`#FF9800`) with an `mdi:alert` icon. Android shows both; an iPhone
  shows the app's icon. The tag `punch_clock_<entity>` makes a newer problem with an entity
  replace the older one, the group `punch_clock` keeps them together, and tapping one opens
  Punch Clock.
- **Priority** (`settings.notify_priority`):

  | Priority | Android | iPhone |
  |---|---|---|
  | `low` | Channel "Punch Clock (low priority)", importance low: no sound or pop-up | Passive: delivered silently |
  | `normal` | Channel "Punch Clock", importance default | Active |
  | `high` (default) | Channel "Punch Clock (high priority)", importance high (pops up), and `priority: high` with `ttl: 0` for delivery at once | Time-sensitive: breaks through Focus |
  | `critical` | The app's `alarm_stream` channel, which plays the alarm sound even on silent, with `priority: high` and `ttl: 0` | Critical, with the critical sound: plays even on silent, once the app is allowed to send critical alerts |

  Android fixes a channel's importance when the channel is created, so each of the first three
  priorities has its own channel. A channel's sound and pop-up can then be changed in the app's notification settings.
- **Activity history:** each failure notification also adds an entry to Punch Clock's own
  Activity, titled "Punch Clock", with the notification's text on one line and the entity ID
  added: "Punch Clock · couldn't set Hall (climate.hall). Morning warm-up (Winter tab, Mon 06:30
  to 08:00) wanted heat, 21 °C. climate.set_temperature failed: Unable to connect." The entry
  belongs to the master switch, so it shows in the switch's Activity and when Activity is
  filtered by the Punch Clock device. (The Activity panel turns a device into its entities.)
  It's added whether or not a phone gets the notification, so the history stays complete. The
  failing entity's own Activity is unchanged: it shows the problem entries described in
  "Activity view and events", and nothing for a write that waits for it to be available.
- A notification that can't be sent is logged as a warning. It isn't a problem, so it can't
  notify again.

## Activity view and events

Punch Clock records each write and each problem in Home Assistant's **Activity** view (the
logbook), which keeps entries as long as history (10 days by default).

- **A write to an entity** adds one entry, titled with the entity's name: "Hall · Punch Clock
  set heat, 21 °C (Morning warm-up)". It lists only the values actually sent, each with the
  block it came from (its name, or for an unnamed block its day and start time) or "default
  for *tab*". Unless the clock alone caused the write, a reason follows: "because conditions
  changed", "because the schedule changed", "because Punch Clock was turned back on", "when
  Punch Clock started", "now that it's available" or "because Home Assistant's settings
  changed".
- **A service action** adds an entry titled "Punch Clock": "called script.turn_on for Bedtime
  (Evening)".
- **A problem** adds "Hall · Punch Clock had a problem: …", or for a service action "Punch
  Clock · had a problem with script.turn_on: …".
- **A failure notification** adds "Punch Clock · couldn't set Hall (climate.hall). …" to the
  master switch's Activity (see "Failure notifications").
- Nothing is recorded when no write is needed: the entity already has the value, or a manual
  change is being respected.

The entries are `logbook_entry` events carrying the entity's `entity_id`. That is what puts them
in the entity's own Activity too: when Activity is filtered to an entity, Home Assistant leaves
out other integrations' own events but keeps logbook entries. Each write runs in a context of its
own, shared by its entry, its `punch_clock_applied` event and its service calls, with the entry
first. So the entity's resulting state change isn't credited to the bare service call (such as
`climate.set_hvac_mode`); the Punch Clock entry just before it explains it.

For automations, Punch Clock also fires these events. They don't appear in Activity themselves.

| Event | When | Data |
|---|---|---|
| `punch_clock_applied` | For each write, just before its service calls | `entity_id`, `name` and `settings` (the values sent, in the schedule's unit) with `temperature_unit`; for a service action, `service`, `target` and `service_data` instead (`entity_id` is null). Always `sources` and `reason`. |
| `punch_clock_problem` | For each problem | `entity_id` and `name`, or `service`; `message` |

Each item of `sources` has `kind` (`block` or `default`), `tab_id`, `tab`, `block_id`, `block`,
`label` (as shown in Activity) and `keys` (the settings it set). `reason` is one of `schedule`,
`periodic` (the 15-minute safety tick), `condition`, `config`, `enabled`, `startup`,
`available` or `core_config`.

## Undo history

Punch Clock records the changes made to the schedule so they can be undone and redone
(`logic/history.py`).

- **What's recorded.** Each command of the WebSocket API that changes the schedule (everything
  the panel does, including turning a tab or scheduling on or off there) is one entry, with a
  plain-language label such as `Deleted block "Morning"`, the time and the user's name. A
  command that changes nothing isn't recorded. Each call of the AI assistants' edit tool is one
  entry too, however many changes it makes, labelled with the assistant's description if it
  gave one and credited to "*user* via AI" (see [ai-tools.md](ai-tools.md#undo)).
- **What isn't.** Turning the master switch or a tab's switch on or off from Home Assistant
  (a dashboard, an automation, a voice assistant), so undo never fights an automation; and
  following an entity ID change (below).
- **How much.** The newest 50 entries, kept across restarts in `.storage/punch_clock.history`.
  A stored history that isn't valid is discarded, with a warning in the log. Making a change
  after undoing drops the undone entries, which can no longer be redone.
- **Undo and redo.** Undo reverts the newest applied entry, or every applied entry back to and
  including a chosen one. Redo reapplies the next undone entry, or every one up to and
  including a chosen one. Each undo or redo is one new revision of the schedule, which the
  engine evaluates like any other edit.
- **Field by field.** An entry keeps the tabs, blocks and settings that the change touched, as
  they were before and after it. Undoing sets each field that the change touched back to its
  earlier value and leaves the other fields as they are now. So if an automation turns a tab
  off after you rename it, undoing the rename leaves the tab off. Redo works the same way in
  the other direction.
- **Deleted tabs and blocks** come back with their IDs and in their original order, and a
  tab's switch and binary sensor are created again (with default entity IDs: changes made to
  the deleted entities in Home Assistant are gone). The block counter never goes back, so new
  blocks never reuse a number.
- **Temperature unit.** Changing the unit is one entry that includes every converted
  temperature, so undoing it restores the unit and the exact earlier values.
- **Conflicts.** If the result of an undo or redo wouldn't be a valid schedule (a block in a
  tab that no longer exists, no tabs at all, or more than the limits), nothing changes and the
  command fails.
- **Entity ID changes.** When an entity's ID changes, the history follows it just as the
  schedule does, so undoing never brings back the old ID.

## Entities

| Entity | Meaning |
|---|---|
| `switch.punch_clock_enabled` | Master switch. When off, nothing is written. |
| `switch.punch_clock_<tab>_enabled` | The tab's enabled flag. |
| `binary_sensor.punch_clock_<tab>_active` | On when the tab is enabled and its conditions are true. Attributes: active blocks, conditions met, next change. |

# Punch Clock

A weekly scheduler for [Home Assistant](https://www.home-assistant.io/) that sets entity values on
a calendar.

![The week calendar, with a group of morning blocks open in the editor](docs/images/screenshot.png)

## What it does

- **Week calendar panel** in the Home Assistant sidebar. Drag on a day to create a time block,
  drag its edges to change its times, then click it to edit it at 1-minute resolution. Show the
  whole week or one day at a time. The panel follows your Home Assistant theme, light or dark.
- **Entity actions.** Each block sets any number of entities to chosen values: thermostat mode,
  temperature and fan mode, light brightness and color, cover position, select options, and more.
  There is also a generic "call any service" action.
- **Conditions.** Blocks run only when their conditions are true. Conditions are nested ALL/ANY
  groups of *entity is / is not / greater than / less than value*.
- **Multiple week tabs.** Each tab is a separate week schedule with its own conditions, such as
  "Workweek", "Vacation" or "Guests". Every tab whose conditions are true runs at the same time,
  and the leftmost tab wins when two tabs conflict. Duplicate a tab to start a variant of it.
- **Default values.** Each tab can have per-entity values to fall back to when no running block,
  in any tab, is setting them.
- **Block groups.** Blocks in a tab with the same name and color are a group: they share their
  actions and conditions, and each has its own day and times. Edit any of them to change them all.
- **Copying blocks.** *Duplicate* copies a block to other days or tabs. The *eyedropper* applies
  another block's actions and conditions to the selected one and groups the two.
- **Entity filter.** Show only the blocks that set the entities you pick.
- **Undo and history.** Undo and redo any change to the schedule, or go back to an earlier
  point in the history of changes, which lists when and who made each one.
- **Exposed entities.** A master switch, a switch per tab, and a binary sensor per tab, for use in
  automations and dashboards.
- **Activity entries.** Everything Punch Clock sets, and any problem it runs into, shows in Home
  Assistant's Activity view and in the entity's own Activity, with the block it came from.
- **Failure notifications.** Optionally, a phone notification from the Home Assistant app when a
  scheduled value can't be set, naming the entity, the block and what went wrong.
- **AI assistants.** With Home Assistant 2026.11 or later, an AI assistant connected through Home
  Assistant's MCP server can read the schedules and change them. You can undo its changes like
  any others.

Punch Clock respects manual changes. It only writes a value when the scheduled value changes, so
adjusting the thermostat by hand during a block sticks until the next scheduled change. The exact
rules are in [docs/semantics.md](docs/semantics.md).

## Installation

### HACS

[![Open Punch Clock in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=andersonray&repository=punch-clock&category=integration)

1. Use the button above, or in HACS open the menu, choose **Custom repositories**, and add
   `https://github.com/andersonray/punch-clock` with the **Integration** category.
2. Install **Punch Clock**, then restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration** and choose **Punch Clock**.

### Manual

1. Download `punch_clock.zip` from the latest
   [release](https://github.com/andersonray/punch-clock/releases).
2. Extract it into `<config>/custom_components/punch_clock/`. `manifest.json` must end up directly
   inside that folder.
3. Restart Home Assistant and add the integration as described above.

Requires Home Assistant 2026.3 or newer.

## Using it

Open **Punch Clock** in the sidebar.

### The calendar

- **Create a block.** With a mouse, drag down a day column. On a touch screen, press and hold,
  then drag. For a block that runs past midnight, carry on into the next day's column (or up
  into the previous day's). The **+ Block** button adds a one-hour block at the next full hour.
  Each day column keeps a strip on its right free, so you can always drag out a new block next
  to existing ones.
- **Change a block's times in the calendar.** With a mouse, drag a block's top or bottom edge to
  move its start or stop time, into the next or previous day's column to cross midnight. The
  change is saved right away, unless the block is open in the editor with unsaved changes: then
  it joins them, and **Save** keeps it. Press Esc during a drag to cancel it.
- **Which blocks would run.** A hatched block won't run right now. Blocks whose own conditions
  aren't met also show a crossed-out filter icon. When a whole tab isn't running (turned off, or
  its conditions are false), all its blocks are hatched, and the ones without the icon are those
  that would run once the tab is running again.
- **Filter by entity.** The row above the calendar has a chip for each entity the tab's blocks
  set (or target with a service call), with how many blocks do. Pick one or more to show only
  the blocks that act on them; **Show all** clears the filter. The block you're editing always
  stays visible.
- **One day at a time.** Click a day's name above the calendar to show only that day, which
  leaves more room when blocks overlap. The arrows beside the name, Shift+scroll, or swiping left
  or right on a touch screen go to the next and previous day. Click the name again, or **Week**,
  to see the whole week.

![The calendar showing only the porch light and garage door blocks](docs/images/filter.png)

![The one-day view of Friday, with overlapping blocks side by side](docs/images/one-day.png)

### Editing a block

- **Edit a block.** Click it. The editor sets the name, color, day, start and stop times (a stop
  earlier than the start ends the next day), actions and conditions. A new color, day or time
  shows in the calendar right away, and a new name once you leave the name field, but nothing is
  kept until you click **Save**. If you click away with unsaved changes, you can save them,
  discard them, or go back. To make the editor wider or narrower, drag the divider between it
  and the calendar (double-click the divider to reset it).
- **Times.** Click a start or stop time to pick it on a clock dial, which opens over the editor:
  choose the hour, then the minute (the keyboard icon lets you type it instead).
- **Actions.** Pick an entity, then tick each value the block should set. The values on offer
  depend on what the entity supports.
- **Conditions.** Add conditions and nested groups, and choose whether *all* or *any* must
  match. Each condition shows whether it's true right now. The value box suggests the entity's
  possible values; its dropdown always lists all of them, with the ones matching what you've
  typed at the top.
- **Duplicate** (copy icon) copies a block to any days you pick, optionally into another tab. The
  copies have the same name and color, so in the same tab they join the block's group.
- **Eyedropper** (pipette icon): click it, then click another block to copy that block's
  name, color, actions and conditions into the one you're editing (and the rest of its group).
  In the same tab, the two then form one group, all highlighted, with every block's times in
  the editor. If that would replace a name, actions or conditions, it asks you first. Press Esc
  to cancel.

<p>
  <img src="docs/images/editor.png" width="400" align="top"
    alt="The actions and conditions of a block: a light and a fan, and two conditions, one of them false right now">
  <img src="docs/images/time-picker.png" width="400" align="top"
    alt="The clock dial for picking a start time, open over the editor">
</p>

### Block groups

Blocks in the same tab with the same name and color are a group, for doing the same thing at
different times on different days. The screenshot at the top shows one: the *Morning warm-up*
group, with its Tuesday block selected.

- **Selecting.** Clicking a block highlights its whole group, and the editor lists the day, start
  and stop of each block. Click the background of a row to select that block: its row and its
  block in the calendar are highlighted (the rest of the group is outlined with dashes), the
  calendar scrolls to it, and the one-day view switches to its day.
- **Editing.** Changes to the name, color, actions and conditions apply to every block of the
  group when you save. **Add a time** adds another block to the group, with the selected row's
  start and stop on the next day (or the next one without a time starting then); it's created
  when you save.
- **Splitting.** To take a block out of its group, click the split icon at the start of its row:
  it gets the name with a number added ("Morning 1") and a new color, and opens on its own.
- **Joining.** If you save a block with the name and color of another group, it asks whether to
  replace the block's actions and conditions with the group's and join it; cancel to pick
  another name or color instead.
- **Deleting.** The trash icon at the bottom of the editor asks whether to delete just the
  selected block or the whole group. To delete one particular block, click the trash icon under
  its row's split icon; after you confirm, the rest of the group stays open with any unsaved
  changes.

### Tabs

- **Tabs.** Use **+** to add a tab. The **⋮** menu edits the tab's name, conditions and default
  values, duplicates it, turns it on or off, reorders it, or deletes it. You can also drag tabs
  to reorder them. The dot on each tab is green while the tab is active.
- **Default values.** When you add one, the entities that the tab's blocks set are listed first.
- **Duplicate tab** copies the tab, with its conditions, default values and all its blocks, into
  a new tab right after it. The copy starts turned off, so it doesn't change anything until
  you've made your changes and turned it on.

<p>
  <img src="docs/images/tab-menu.png" width="320" align="top"
    alt="The tab menu, with Duplicate tab highlighted">
  <img src="docs/images/tab-defaults.png" width="480" align="top"
    alt="Adding a default value to a tab: the entities its blocks set are listed first">
</p>

Each tab gets `switch.punch_clock_<tab>_enabled` and `binary_sensor.punch_clock_<tab>_active`.
`switch.punch_clock_enabled` pauses all scheduling.

To see what Punch Clock did and why, open **Activity** in the sidebar, or the **Activity** tab of
an entity's dialog. Each write reads like *Hall: Punch Clock set heat, 21 °C (Morning warm-up)*,
followed by the reason when it's something other than the clock (for example, *because conditions
changed*). Problems read like *Hall: Punch Clock had a problem: …*. For automations, Punch Clock
also fires `punch_clock_applied` and `punch_clock_problem` events; see
[docs/semantics.md](docs/semantics.md#activity-view-and-events).

### Undo and history

The undo arrow in the toolbar undoes the last change to the schedule, and the redo arrow puts it
back. Point at them to see what they'll undo or redo. Ctrl+Z undoes, and Ctrl+Shift+Z or Ctrl+Y
redoes (⌘ on a Mac), except while you're typing in a field. After you delete a block or a tab, the
message at the bottom of the screen has an **Undo** button too.

The clock icon opens **History**: the last 50 changes, newest first, with when and who made each
one. Undoing an older change also undoes the ones made after it. On a phone, open History from
the settings. The history is kept when Home Assistant restarts.

Undo covers everything you change in Punch Clock: blocks, tabs, default values, conditions and
settings. Turning Punch Clock's switches on or off from Home Assistant, such as in an automation
or on a dashboard, isn't recorded, and undoing an earlier change leaves those switches as they
are. If the block editor has unsaved changes, undo asks before discarding them. The details are in
[docs/semantics.md](docs/semantics.md#undo-history).

### AI assistants

With Home Assistant 2026.11 or later, AI assistants can read and change Punch Clock's schedules
through Home Assistant's AI tools. To use them with an assistant such as Claude:

1. Set up Home Assistant's **Model Context Protocol Server** integration with the **Home
   Assistant** tool set, which needs an administrator, and connect the assistant to it.
2. Restart the assistant after installing or updating Punch Clock, so it sees the new tools.
3. Ask things like "What does Punch Clock set the bedroom to tonight?" or "Move the weekday
   morning warm-up to 6:00."

Each request that changes the schedule is one change in History, credited to you "via AI", so
you can undo it in the panel or ask the assistant to undo it. The assistant can only use
entities that exist, and it's warned about values an entity doesn't offer and blocks that
overlap. The details are in [docs/ai-tools.md](docs/ai-tools.md).

### Settings

The gear icon opens the settings: first day of the week; units (Celsius or Fahrenheit for
scheduled temperatures, and a 12- or 24-hour clock); hour height; a list of recent problems; and
the history of changes.
Scheduled temperatures are stored in the unit you choose and converted to Home Assistant's unit
when they're set. Changing the unit converts the temperatures already in your schedules.

Under **Notifications**, turn on **Notify a phone when a scheduled value can't be set** to get a
notification from the Home Assistant app whenever Punch Clock can't set a value: the entity is
unavailable (Punch Clock still sets it when it's back), a service call fails, the entity doesn't
offer the value, or too many writes pause an entity. The orange notification, with a warning
icon, names the entity, the block (with its tab, day and times) or tab default behind the value,
and what went wrong. It goes to every phone unless you pick one, at high priority (pops up on
the screen; on an iPhone it also breaks through Focus) unless you pick low, normal or critical
(sounds like an alarm, even on silent). **Send a test notification** shows what it looks like.
Each failure is also listed in Punch Clock's own Activity, so filtering Activity by the Punch
Clock device shows the history of values it couldn't set. It's off by default. See
[docs/semantics.md](docs/semantics.md#failure-notifications).

### On a phone

The calendar opens on today. Swipe left or right for the next or previous day, or tap **Week**
to see the whole week, which scrolls sideways. The editor takes up the whole screen; its
eyedropper steps aside so you can tap the block to copy from, and comes back once you have.

<p>
  <img src="docs/images/phone-day.png" width="300" alt="The one-day view on a phone">
  <img src="docs/images/phone-editor.png" width="300" alt="The block editor on a phone">
</p>

## Development

See [docs/development.md](docs/development.md).

## License

[MIT](LICENSE)

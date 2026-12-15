# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Punch Clock is a Home Assistant **custom integration** (`custom_components/punch_clock`, domain
`punch_clock`) with its own **sidebar panel** (Lit + TypeScript in `frontend/`). It runs weekly
schedules that set entity values. Users drag time blocks onto a week calendar; each block has entity
actions and nested ALL/ANY conditions, and week "tabs" carry their own conditions and default
values. It's distributed through HACS as a release zip (`hacs.json` uses `zip_release`), from the
`andersonray/punch-clock` repo added as a custom repository.

The runtime rules are specified in `docs/semantics.md`: activity, tab priority, the same-tab
tiebreak, defaults, transitions, DST and temperature units. That file is the contract for
`logic/`, so keep the two in sync. `docs/settings-keys.md` and `docs/websocket-api.md` describe the
per-domain setting keys and the panel's WebSocket API, and `docs/ai-tools.md` the tools for AI
assistants.

## Commands

Home Assistant Core doesn't run on Windows, and Windows Python here has no `tzdata`. Run **all
Python** in WSL, using the uv-managed Python 3.14 venv at `~/.venvs/punch-clock` (created by
`scripts/setup`). From a Windows shell, wrap commands like this:
`wsl -e bash -lc 'cd "/mnt/o/other/Punch Clock" && <command>'`.

```bash
V=~/.venvs/punch-clock/bin
scripts/setup                                   # create/update the venv (needs uv)
scripts/lint                                    # ruff format --check, ruff check, mypy --strict on logic/
$V/ruff format . && $V/ruff check --fix .       # auto-fix
$V/python -m pytest tests/pure -q               # pure logic, no Home Assistant
$V/python -m pytest tests/ha -q                 # against a real HA core (pytest-homeassistant-custom-component)
$V/python -m pytest tests/pure/test_resolver.py::test_leftmost_tab_wins -q   # one test
scripts/develop                                 # dev HA on http://localhost:8123 with the demo integration
```

- Run `tests/pure` and `tests/ha` as **separate** pytest invocations. `tests/pure/conftest.py`
  puts the integration directory on `sys.path` and imports `logic` as a top-level package, so the
  HA-importing `__init__.py` never loads. `tests/ha` imports `custom_components.punch_clock...`.
- mypy is strict and covers only `logic/`. `scripts/lint` runs it from inside
  `custom_components/punch_clock` with `-p logic`; otherwise mypy follows the HA layer and reports
  false positives from HA's implicit re-exports and its voluptuous→probatio aliasing.

Frontend (works in Windows or WSL, Node 24):

```bash
cd frontend
npm ci --ignore-scripts
npm test                                        # vitest (happy-dom)
npx vitest run test/panel.test.ts -t "dial"     # one file / test name pattern
npm run lint && npm run typecheck
npm run build      # -> custom_components/punch_clock/frontend/punch-clock-panel.js (gitignored)
npm run watch      # rebuild on change; refresh the browser (no HA restart needed)
```

Python changes need a dev HA restart. HA's own Restart works, because `scripts/develop` starts
`hass` again when it exits with code 100. The dev instance's config lives in `~/.punch-clock-dev/config`
(override with `PUNCH_CLOCK_HA_CONFIG`) and symlinks back to this repo. **The user also uses this
instance:** never delete or reset tabs, blocks or settings that a script didn't create itself.

## Architecture

### Python: a pure core plus a thin HA layer

`custom_components/punch_clock/logic/` must never import Home Assistant (it uses relative imports
only). Every decision is made there:

- `model.py`: immutable dataclasses (`Config`, `Tab`, `Block`, `Group`/`Condition`,
  `EntityAction`/`ServiceAction`, `Settings`) with `parse_*`, which validates and raises
  `ConfigError(path, msg)`, and `dump_*`. `parse_config(strict=False)` drops bad items instead of
  failing (used when loading storage).
- `mutations.py`: every edit the API can make, as a pure `Config -> Config` function that bumps
  `revision`. Changing `settings.temperature_unit` converts every stored temperature (`units.py`).
- `resolver.py`: config + week minute + state lookup → tab/block activity and the desired value per
  `(entity_id, setting)` key. Generic service actions use synthetic `service:...` keys.
- `history.py`: the undo history. Each entry keeps the tabs, blocks and settings one change
  touched, before and after it. Undo and redo move them back field by field, so changes that
  aren't recorded (the switch entities) survive. It also writes each entry's label
  (`Deleted block "Morning"`) and follows entity renames.
- `transitions.py`: which desired values to actually write, given `last_desired`, in `NORMAL`,
  `STARTUP` or `REENABLE` mode. Values are written only when they change, so manual changes are
  respected.
- `actions.py`: per-domain setting keys (`DOMAIN_KEYS`), whether an entity already matches a value,
  and ordered service-call plans (e.g. climate `set_hvac_mode` before `set_temperature`; "off"
  suppresses the rest).
- `timemath.py`: wall-clock "minute of the week" (Monday 00:00 = 0) in HA's time zone, midnight
  and week wrap, and DST-aware boundary instants.
- `describe.py`: the plain-language Activity messages ("Punch Clock set heat, 21 °C (Morning
  warm-up)") and the `sources` data naming the block or tab default behind each value.
- `assistant.py`: the schedule as AI assistants read and change it. Blocks are shown as the
  panel's groups with readable times (`weektimes.py`: `"Mon-Fri 06:30-08:00"` and back), without
  IDs. `apply_changes` applies a list of operations (`add_group`, `update_tab`, ...) in order,
  all or nothing, with the pure mutations, and returns warnings (values an entity doesn't offer,
  new overlaps).

The HA layer wires that core to Home Assistant:

- `store.py`: three `Store`s: the config, its undo history and the runtime `last_desired`.
  `async_mutate(fn, user=...)` applies a pure mutation, records it in the history, saves, and
  sends `SIGNAL_CONFIG_UPDATED` (and `SIGNAL_HISTORY_UPDATED`). The switch entities and entity
  renames pass `record=False`. `async_undo`/`async_redo` move through the history.
- `engine.py`: on the boundary timer, filtered and debounced state changes of condition entities,
  config changes, startup and a 15-minute safety tick, it resolves, plans the writes and calls
  services. Scheduled temperatures are converted from the schedule's unit to HA's unit right before
  matching and planning. It also keeps pending writes (for unavailable entities), a per-entity write
  budget (with a Repairs issue), recent errors, and the status published on
  `SIGNAL_STATUS_UPDATED`. Each write and problem gets an Activity entry, fired as a plain
  `logbook_entry` event: an integration's own described events would be missing from an entity's
  filtered Activity. Each write also fires `punch_clock_applied` in the same per-write context as
  its service calls (see "Activity view and events" in `docs/semantics.md`).
- `websocket_api.py`: the `punch_clock/*` commands. They're registered once in `async_setup`,
  because commands can't be unregistered; each handler looks up the loaded entry and enforces the
  `require_admin` option. Edits go through `_mutate`, which credits them to the user in the undo
  history. `subscribe` pushes config, status and history snapshots.
- `llm.py`: the `punch_clock__*` tools for AI assistants, a platform of HA's `llm` integration.
  They're only in the admin "Home Assistant" tool set (HA 2026.11 and later; earlier versions get
  none). Each tool validates its own arguments (HA doesn't) and returns errors as
  `ToolResult(error=True)`. An `edit_schedule` call is one `async_mutate`, so one undo entry,
  credited to "*user* via AI". The tests call the tools through `homeassistant.components.llm`,
  because the test harness is HA 2026.10.4, which has no admin tool set.
- `panel.py` serves the bundle as a static path (registered once per HA run) and registers the
  panel with a content hash in `module_url`. `switch.py` and `binary_sensor.py` provide the master
  switch plus per-tab entities, which are created and removed as tabs change (`entity.py`).

The flow of a change: WS command → `store.async_mutate(pure mutation)` → `SIGNAL_CONFIG_UPDATED` →
the engine re-evaluates, the tab entities sync, and subscribers get the new config → the engine
sends `SIGNAL_STATUS_UPDATED` → subscribers get the status.

### Frontend (`frontend/src`)

- **No decorators.** Components use `static properties` with `declare` fields and initialize them in
  the constructor. **No `ha-*` elements**, because they're lazy-loaded HA internals. The panel
  relies only on the `hass` object, HA's theme CSS variables (mapped to `--pc-*` in `styles.ts`) and
  the `hass-toggle-menu` event.
- `main.ts` defines every custom element, guarded with `customElements.get`. A new component must
  be added there (and to `HTMLElementTagNameMap` if tests query it).
- `panel/punch-clock-panel.ts` owns the state: config and status from the subscription, the active
  tab, the selection, eyedropper mode, dialogs and local prefs such as the editor width. The block
  editor edits a **draft** and emits `preview-changed` (name, color, day, times); the panel overlays
  that on the config it passes to the calendar (`viewConfig`, memoized), so unsaved edits show live.
  The week view ignores updates where only `hass` changed.
- **Block groups** exist only in the frontend: blocks in one tab with the same non-empty name and
  color (`model.blockGroup`). The editor edits the whole group: `_draft` holds the shared name,
  color, actions and conditions, `_whens` each block's day and times, and Save writes every changed
  block with one `blocks/update_many`. The eyedropper pulls the source's group in. Saving with
  another group's name and color asks to take that group's actions and conditions and join it
  (`joinMatchingGroup`). Splitting renames and recolors one block
  (`model.splitName`, `model.splitColor`). Times added with *Add a time* have `new_` IDs until
  Save creates their blocks; the panel draws them in the calendar from the preview.
- `src/logic/` mirrors parts of the backend: `capabilities.ts` ↔ `actions.DOMAIN_KEYS` (which
  settings the editor offers per domain), `time.segments` ↔ `timemath.segments`, and
  `model.findConflicts` ↔ the resolver's same-tab rules. `tests/fixtures/entities.json` is shared
  by pytest and vitest.
- `test/panel.test.ts` mounts the whole panel against a fake `hass` (`fakeHass`, `mount`) and
  drives real flows; extend it for UI behavior.

Adding a per-domain setting means changing `actions.py` (validator, matcher, planner),
`capabilities.ts`, `docs/settings-keys.md`, `SETTINGS_KEYS` in `llm.py` (and `OPTION_LISTS` in
`assistant.py` for a value from a list the entity offers), and the tests on both sides.

## Conventions and constraints

- `custom_components/punch_clock/manifest.json` `version` is the single source of truth. Vite
  injects it as `__PC_VERSION__`, and `release.yml` fails if the release tag `vX.Y.Z` doesn't match.
  Publishing a GitHub release builds the panel and attaches `punch_clock.zip`; the built bundle is
  never committed.
- The minimum HA version is 2026.3 (`hacs.json`), which requires Python ≥ 3.14.2. Code may rely on
  3.14 (deferred annotations, PEP 695 syntax), and ruff targets `py314`.
- Keep `import voluptuous as vol`. HA ≥ 2026.9 aliases it to probatio at runtime, and older
  versions use real voluptuous. Don't assert on validation error text in tests.
- CI (`.github/workflows`): `ci.yml` runs lint, mypy, both pytest suites and the frontend checks
  and build; `validate.yml` runs hassfest and the HACS action.
- Git: branch names use the `rca/` prefix. This repo's local `user.email` is the GitHub noreply
  address; don't change it.
- Headless Chrome screenshots of the panel are a useful visual check. Note that headless windows
  are at least 500 px wide, so test phone widths inside an iframe.

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from logic import history as hist
from logic.history import RANGE, History, HistoryError
from logic.model import Config, ConfigError
from logic.mutations import (
    NotFoundError,
    create_blocks,
    create_tab,
    delete_blocks,
    delete_tab,
    duplicate_tab,
    reorder_tabs,
    update_block,
    update_blocks,
    update_settings,
    update_tab,
)

from builders import act, block, config, tab

TIME = "2026-12-14T12:00:00+00:00"
RAY_HOME = {
    "type": "group",
    "mode": "all",
    "items": [{"type": "condition", "entity_id": "person.ray", "operator": "is", "value": "home"}],
}


def sample() -> Config:
    return config(
        tabs=(
            tab("t1", name="Week", defaults=(act("climate.house", temperature=20),)),
            tab("t2", name="Away"),
        ),
        blocks=(
            block(
                "b1", "t1", seq=1, day=0, start=360, actions=(act("climate.house", temperature=21),)
            ),
            block("b2", "t2", seq=2, day=1, start=420),
            block("b3", "t2", seq=3, day=2, start=420),
        ),
    )


def change(
    state: tuple[History, Config], mutation: Callable[[Config], Any], user: str | None = "Ray"
) -> tuple[History, Config]:
    """Apply a mutation and record it, as the store does."""
    history, before = state
    result = mutation(before)
    after = result[0] if isinstance(result, tuple) else result
    entry = hist.new_entry(before, after, time=TIME, user=user)
    return (hist.record(history, entry) if entry else history), after


def unrecorded(
    state: tuple[History, Config], mutation: Callable[[Config], Any]
) -> tuple[History, Config]:
    """Apply a mutation without recording it, as the switch entities do."""
    result = mutation(state[1])
    return state[0], result[0] if isinstance(result, tuple) else result


def without_revision(c: Config) -> Config:
    return Config(0, c.seq, c.settings, c.tabs, c.blocks)


def test_nothing_changed_records_nothing() -> None:
    c = sample()
    same, _ = update_block(c, "b1", {"name": "b1"})
    assert hist.diff(c, same) is None
    assert hist.new_entry(c, same, time=TIME) is None


def test_undo_and_redo_a_block_edit() -> None:
    start = sample()
    history, c = change((History(), start), lambda c: update_block(c, "b1", {"name": "Morning"}))
    assert history.position == 1
    entry = history.entries[0]
    assert entry.label == 'Changed block "Morning"'
    assert entry.user == "Ray"

    history, undone, entries = hist.undo(history, c)
    assert entries == [entry]
    assert history.position == 0
    assert undone.block("b1").name == "b1"  # type: ignore[union-attr]
    assert undone.revision == c.revision + 1
    assert without_revision(undone) == without_revision(start)

    history, redone, entries = hist.redo(history, undone)
    assert entries == [entry]
    assert history.position == 1
    assert redone.block("b1").name == "Morning"  # type: ignore[union-attr]
    assert redone.revision == undone.revision + 1


def test_undo_deleting_a_tab_restores_it_its_blocks_and_their_order() -> None:
    start = sample()
    history, c = change((History(), start), lambda c: delete_tab(c, "t2"))
    assert history.entries[0].label == 'Deleted tab "Away" and its 2 blocks'
    assert [t.id for t in c.tabs] == ["t1"]

    history, undone, _ = hist.undo(history, c)
    assert without_revision(undone) == without_revision(start)

    history, redone, _ = hist.redo(history, undone)
    assert [t.id for t in redone.tabs] == ["t1"]
    assert [b.id for b in redone.blocks] == ["b1"]


def test_undo_restores_deleted_blocks_in_creation_order() -> None:
    start = sample()
    history, c = change((History(), start), lambda c: delete_blocks(c, ["b1", "b2"]))
    history, c, _ = hist.undo(history, c)
    assert [b.id for b in c.blocks] == ["b1", "b2", "b3"]


def test_undo_creations() -> None:
    start = sample()
    state = change((History(), start), lambda c: create_tab(c, {"name": "Guests"}))
    state = change(state, lambda c: duplicate_tab(c, "t2"))
    state = change(
        state,
        lambda c: create_blocks(c, [{"tab_id": "t1", "day": 3, "start": 0, "duration": 30}]),
    )
    history, c = state
    labels = [e.label for e in history.entries]
    assert labels == [
        'Added tab "Guests"',
        'Added tab "Away copy" with 2 blocks',
        'Added block "New block"',
    ]
    assert c.seq == start.seq + 3

    history, c, undone = hist.undo(history, c, history.entries[0].id)
    assert [e.label for e in undone] == list(reversed(labels))
    # The block counter never goes back, so redone and new blocks never share a seq.
    assert without_revision(c) == replace(without_revision(start), seq=start.seq + 3)

    history, c, redone = hist.redo(history, c, history.entries[-1].id)
    assert [e.label for e in redone] == labels
    assert [t.name for t in c.tabs] == ["Week", "Away", "Away copy", "Guests"]
    assert len(c.blocks) == 6


def test_undo_keeps_changes_that_were_not_recorded() -> None:
    state = change((History(), sample()), lambda c: update_tab(c, "t2", {"name": "Holiday"}))
    # An automation turns the tab off through its switch entity: not recorded.
    history, c = unrecorded(state, lambda c: update_tab(c, "t2", {"enabled": False}))
    history, c, _ = hist.undo(history, c)
    t2 = c.tab("t2")
    assert t2 is not None
    assert t2.name == "Away"
    assert t2.enabled is False


def test_undo_restores_a_recorded_switch_change() -> None:
    state = change((History(), sample()), lambda c: update_tab(c, "t2", {"enabled": False}))
    state = change(state, lambda c: update_settings(c, {"enabled": False}))
    history, c = state
    assert [e.label for e in history.entries] == ['Turned tab "Away" off', "Turned scheduling off"]
    history, c, _ = hist.undo(history, c, history.entries[0].id)
    assert c.settings.enabled is True
    assert c.tab("t2").enabled is True  # type: ignore[union-attr]


def test_undo_a_temperature_unit_change_restores_every_temperature() -> None:
    start = sample()
    history, c = change(
        (History(), start), lambda c: update_settings(c, {"temperature_unit": "°F"})
    )
    assert history.entries[0].label == "Changed the temperature unit to °F"
    assert c.block("b1").actions[0].settings["temperature"] == pytest.approx(69.8)  # type: ignore[union-attr]
    history, c, _ = hist.undo(history, c)
    assert without_revision(c) == without_revision(start)


def test_new_change_after_undo_drops_the_redo_list() -> None:
    state = change((History(), sample()), lambda c: update_block(c, "b1", {"name": "One"}))
    state = change(state, lambda c: update_block(c, "b1", {"name": "Two"}))
    history, c, _ = hist.undo(*state)
    history, c = change((history, c), lambda c: update_block(c, "b2", {"name": "Three"}))
    assert [e.label for e in history.entries] == ['Changed block "One"', 'Changed block "Three"']
    assert history.position == 2
    with pytest.raises(NotFoundError, match="nothing to redo"):
        hist.redo(history, c)


def test_history_keeps_the_newest_entries() -> None:
    state = (History(), sample())
    for i in range(hist.MAX_ENTRIES + 5):
        state = change(state, lambda c, i=i: update_block(c, "b1", {"name": f"Name {i}"}))
    history = state[0]
    assert len(history.entries) == hist.MAX_ENTRIES
    assert history.position == hist.MAX_ENTRIES
    assert history.entries[0].label == 'Changed block "Name 5"'


def test_nothing_or_an_unknown_entry_to_undo() -> None:
    c = sample()
    with pytest.raises(NotFoundError, match="nothing to undo"):
        hist.undo(History(), c)
    with pytest.raises(NotFoundError, match="nothing to redo"):
        hist.redo(History(), c)
    history, c = change((History(), c), lambda c: update_block(c, "b1", {"name": "One"}))
    with pytest.raises(NotFoundError, match="no change 'h_nope' to undo"):
        hist.undo(history, c, "h_nope")
    history, c, _ = hist.undo(history, c)
    with pytest.raises(NotFoundError):
        # An undone entry can only be redone.
        hist.undo(history, c, history.entries[0].id)


def test_a_conflicting_undo_changes_nothing() -> None:
    history, c = change((History(), sample()), lambda c: delete_blocks(c, ["b2"]))
    # The tab was deleted without being recorded (say, the stored schedule was replaced).
    history, c = unrecorded((history, c), lambda c: delete_tab(c, "t2"))
    with pytest.raises(HistoryError, match="can't undo this: its tab has been deleted"):
        hist.undo(history, c)


def test_rename_entity_follows_into_the_history() -> None:
    history, _ = change((History(), sample()), lambda c: update_block(c, "b1", {"name": "Morning"}))
    assert "climate.house" in hist.entity_references(history)
    renamed = hist.rename_entity(history, "climate.house", "climate.home")
    assert "climate.house" not in hist.entity_references(renamed)
    assert "climate.home" in hist.entity_references(renamed)
    assert hist.rename_entity(renamed, "climate.house", "climate.x") is renamed


def test_storage_round_trip() -> None:
    state = change((History(), sample()), lambda c: delete_tab(c, "t2"))
    state = change(state, lambda c: update_settings(c, {"temperature_unit": "°F"}), user=None)
    state = change(state, lambda c: reorder_tabs(c, ["t1"]))
    history, _, _ = hist.undo(*state)
    stored = hist.dump_history(history)
    assert hist.parse_history(stored) == history


def test_parsing_rejects_a_broken_history() -> None:
    history, _ = change((History(), sample()), lambda c: delete_tab(c, "t2"))
    stored = hist.dump_history(history)
    with pytest.raises(ConfigError):
        hist.parse_history({**stored, "position": 5})
    with pytest.raises(ConfigError):
        hist.parse_history({**stored, "entries": [{"id": "h_1"}]})
    with pytest.raises(ConfigError):
        hist.parse_history([])


def test_labels() -> None:
    c = sample()
    created, _ = create_blocks(
        c, [{"tab_id": "t2", "day": d, "start": 0, "duration": 60, "name": "Night"} for d in (0, 1)]
    )
    cases: list[tuple[Config, Config, str]] = [
        (c, update_tab(c, "t1", {"name": "Work week"})[0], 'Renamed tab "Week" to "Work week"'),
        (c, update_tab(c, "t1", {"conditions": RAY_HOME})[0], 'Changed tab "Week"'),
        (c, update_tab(c, "t2", {"enabled": False})[0], 'Turned tab "Away" off'),
        (c, reorder_tabs(c, ["t2", "t1"]), "Reordered tabs"),
        (
            c,
            update_settings(c, {"week_start": 0, "time_format": "12"}),
            "Changed settings: first day of the week, clock",
        ),
        (c, update_settings(c, {"enabled": False}), "Turned scheduling off"),
        (c, created, 'Added 2 "Night" blocks'),
        (
            created,
            delete_blocks(created, [b.id for b in created.blocks[-2:]]),
            'Deleted 2 "Night" blocks',
        ),
        (c, delete_blocks(c, ["b1", "b2"]), "Deleted 2 blocks"),
        (
            c,
            update_block(c, "b1", {"day": 2, "start": 1380, "duration": 120})[0],
            f'Changed the time of "b1" to Wed 23:00{RANGE}01:00',
        ),
        (
            c,
            update_blocks(c, [("b2", {"name": "Late"}), ("b3", {"name": "Late"})])[0],
            'Changed 2 "Late" blocks',
        ),
        (
            c,
            update_tab(update_block(c, "b1", {"name": "Early"})[0], "t1", {"name": "Work"})[0],
            'Renamed tab "Week" to "Work"; changed block "Early"',
        ),
    ]
    for before, after, label in cases:
        assert hist.describe_change(before, after) == label


def test_unnamed_blocks_are_labelled_by_what_they_act_on() -> None:
    c = sample()
    unnamed, _ = update_block(c, "b1", {"name": ""})
    names = {"climate.house": "House"}
    after, _ = update_block(unnamed, "b1", {"start": 300})
    label = hist.describe_change(unnamed, after, lambda e: names.get(e, e))
    assert label == f'Changed the time of "House" to Mon 05:00{RANGE}06:00'


def test_twelve_hour_clock_in_labels() -> None:
    c = update_settings(sample(), {"time_format": "12"})
    after, _ = update_block(c, "b1", {"start": 810})
    assert (
        hist.describe_change(c, after) == f'Changed the time of "b1" to Mon 1:30 PM{RANGE}2:30 PM'
    )


def test_summary_lists_undo_newest_first_and_redo_next_first() -> None:
    state = change((History(), sample()), lambda c: update_block(c, "b1", {"name": "One"}))
    state = change(state, lambda c: update_block(c, "b2", {"name": "Two"}))
    state = change(state, lambda c: update_settings(c, {"week_start": 0}))
    history, _, _ = hist.undo(*state)
    summary = hist.summary(history)
    assert [e["label"] for e in summary["undo"]] == ['Changed block "Two"', 'Changed block "One"']
    assert [e["label"] for e in summary["redo"]] == ["Changed settings: first day of the week"]
    assert summary["undo"][0]["tab_id"] == "t2"
    assert summary["redo"][0]["tab_id"] is None
    assert summary["undo"][0]["user"] == "Ray"
    assert summary["undo"][0]["time"] == TIME


def test_given_label() -> None:
    before = sample()
    after = delete_tab(before, "t2")
    entry = hist.new_entry(before, after, time=TIME, label="Cleared the Away tab")
    assert entry is not None
    assert entry.label == "Cleared the Away tab"
    assert hist.new_entry(before, before, time=TIME, label="Nothing") is None

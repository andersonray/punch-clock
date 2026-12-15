"""The schedule as AI assistants read and change it (logic/assistant.py)."""

from dataclasses import replace
from typing import Any

import pytest

from logic import assistant
from logic.history import diff
from logic.model import Block, Config, ConfigError
from logic.mutations import LimitError, NotFoundError
from logic.resolver import resolve

from builders import act, all_of, any_of, block, cond, config, lookup, svc, tab, wm

RED, BLUE = "#d50000", "#039be5"
STATES = lookup(
    {
        "climate.house": (
            "heat",
            {"hvac_modes": ["off", "heat"], "min_temp": 7, "max_temp": 35},
        ),
        "input_boolean.guest": "off",
        "person.ray": "home",
        "light.porch": "off",
    }
)


def named(b: Block, name: str, color: str = BLUE) -> Block:
    return replace(b, name=name, color=color)


def sample() -> Config:
    """A Week tab with a "Warm" group on weekdays and an unnamed block, and an Away tab."""
    warm = (act("climate.house", hvac_mode="heat", temperature=21),)
    return config(
        tabs=(
            tab("t1", name="Week", defaults=(act("climate.house", temperature=17),)),
            tab(
                "t2",
                name="Away",
                enabled=False,
                conditions=all_of(cond("person.ray", "is_not", "home")),
            ),
        ),
        blocks=(
            *(
                named(
                    block(f"w{d}", "t1", day=d, start=390, duration=90, actions=warm, seq=d + 1),
                    "Warm",
                )
                for d in range(5)
            ),
            replace(
                block(
                    "u1",
                    "t1",
                    day=5,
                    start=600,
                    duration=60,
                    seq=10,
                    actions=(act("light.porch", state="on"),),
                ),
                name="",
                color=RED,
            ),
            named(
                block(
                    "a1",
                    "t2",
                    day=0,
                    start=0,
                    duration=1440,
                    seq=11,
                    actions=(act("climate.house", temperature=12),),
                ),
                "Away",
            ),
        ),
    )


def edit(config: Config, *changes: dict[str, Any], **kwargs: Any) -> assistant.Edit:
    return assistant.apply_changes(config, list(changes), lookup=STATES, **kwargs)


def week(config: Config) -> list[dict[str, Any]]:
    return assistant.schedule_view(config, "Week")["tabs"][0]["groups"]


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def test_schedule_view() -> None:
    view = assistant.schedule_view(sample())
    assert view["revision"] == 1
    assert view["settings"]["week_start"] == "Sun"
    assert view["settings"]["temperature_unit"] == "°C"
    week_tab, away = view["tabs"]
    assert week_tab == {
        "id": "t1",
        "name": "Week",
        "position": 1,
        "enabled": True,
        "defaults": [{"entity_id": "climate.house", "settings": {"temperature": 17}}],
        "groups": [
            {
                "name": "Warm",
                "color": BLUE,
                "times": ["Mon-Fri 06:30-08:00"],
                "actions": [
                    {
                        "entity_id": "climate.house",
                        "settings": {"hvac_mode": "heat", "temperature": 21},
                    }
                ],
            },
            {
                "name": "",
                "block_id": "u1",
                "color": RED,
                "times": ["Sat 10:00-11:00"],
                "actions": [{"entity_id": "light.porch", "settings": {"state": "on"}}],
            },
        ],
    }
    assert away["position"] == 2
    assert away["enabled"] is False
    assert away["conditions"] == {
        "mode": "all",
        "items": [{"entity_id": "person.ray", "operator": "is_not", "value": "home"}],
    }
    assert away["groups"][0]["times"] == ["Mon 00:00-24:00"]


def test_schedule_view_of_one_tab() -> None:
    assert [t["name"] for t in assistant.schedule_view(sample(), "away")["tabs"]] == ["Away"]
    assert [t["name"] for t in assistant.schedule_view(sample(), "t1")["tabs"]] == ["Week"]
    with pytest.raises(NotFoundError, match='there\'s no tab "Home"; the tabs are "Week", "Away"'):
        assistant.schedule_view(sample(), "Home")


def test_group_with_blocks_that_differ() -> None:
    config = sample()
    friday = config.block("w4")
    assert friday is not None
    hot = (act("climate.house", hvac_mode="heat", temperature=23),)
    config = replace(
        config, blocks=tuple(replace(b, actions=hot) if b.id == "w4" else b for b in config.blocks)
    )
    [warm, _] = week(config)
    assert warm["times"] == ["Mon-Fri 06:30-08:00"]
    assert warm["actions"][0]["settings"]["temperature"] == 21
    assert warm["variants"] == [
        {
            "times": ["Fri 06:30-08:00"],
            "actions": [
                {"entity_id": "climate.house", "settings": {"hvac_mode": "heat", "temperature": 23}}
            ],
        }
    ]


def test_service_actions_and_nested_conditions_without_ids() -> None:
    action = svc("script.turn_on", "script.wake", variables={"level": 2})
    conditions = all_of(
        cond("person.ray", "is", "home"),
        any_of(cond("sun.sun", attribute="elevation", operator="gt", value="5")),
    )
    assert assistant.action_view(action) == {
        "service": "script.turn_on",
        "target": {"entity_id": ["script.wake"]},
        "data": {"variables": {"level": 2}},
    }
    assert assistant.condition_view(conditions) == {
        "mode": "all",
        "items": [
            {"entity_id": "person.ray", "operator": "is", "value": "home"},
            {
                "mode": "any",
                "items": [
                    {
                        "entity_id": "sun.sun",
                        "attribute": "elevation",
                        "operator": "gt",
                        "value": "5",
                    }
                ],
            },
        ],
    }
    assert assistant.condition_view(all_of()) is None


# ---------------------------------------------------------------------------
# Groups
# ---------------------------------------------------------------------------


def test_add_group() -> None:
    result = edit(
        sample(),
        {
            "op": "add_group",
            "tab": "week",
            "name": "Evening",
            "times": ["Mon-Fri 18:00-22:00", "Sat-Sun 17:00-23:00"],
            "actions": [{"entity_id": "climate.house", "settings": {"temperature": 20}}],
            "conditions": {"items": [{"entity_id": "person.ray", "value": "home"}]},
        },
    )
    assert result.changed
    assert result.config.revision == 2
    assert result.config.seq == 107
    assert result.results == [
        {
            "op": "add_group",
            "tab": "Week",
            "group": "Evening",
            "times": ["Mon-Fri 18:00-22:00", "Sat-Sun 17:00-23:00"],
            "color": "#f4511e",
        }
    ]
    evening = next(g for g in week(result.config) if g["name"] == "Evening")
    assert evening["conditions"] == {
        "mode": "all",
        "items": [{"entity_id": "person.ray", "operator": "is", "value": "home"}],
    }
    assert result.warnings == []


def test_add_group_needs_a_new_name() -> None:
    with pytest.raises(ConfigError, match='already has a group named "warm"') as err:
        edit(
            sample(),
            {
                "op": "add_group",
                "tab": "Week",
                "name": "warm",
                "times": ["Sat 06:00-07:00"],
                "actions": [{"entity_id": "light.porch", "settings": {"state": "on"}}],
            },
        )
    assert err.value.path == "changes[0].name"


def test_add_group_validates_actions_where_they_were_given() -> None:
    with pytest.raises(ConfigError) as err:
        edit(
            sample(),
            {
                "op": "add_group",
                "tab": "Week",
                "name": "Hot",
                "times": ["Sat 06:00-07:00"],
                "actions": [{"entity_id": "climate.house", "settings": {"temprature": 30}}],
            },
        )
    assert err.value.path == "changes[0].actions[0].settings"
    assert "temprature" in err.value.message


def test_update_group_times_keeps_the_blocks_it_can() -> None:
    result = edit(
        sample(),
        {
            "op": "update_group",
            "tab": "Week",
            "group": "Warm",
            "times": [
                "Mon-Wed 06:30-08:00",
                "Thu 06:00-08:00",
                "Sat 08:00-09:00",
                "Sun 08:00-09:00",
            ],
        },
    )
    blocks = {b.id: b for b in result.config.blocks if b.name == "Warm"}
    # Mon-Wed kept, Thu moved on its day, Fri moved to Sat, and Sun added.
    assert {"w0", "w1", "w2", "w3", "w4"} <= set(blocks)
    assert (blocks["w3"].day, blocks["w3"].start) == (3, 360)
    assert (blocks["w4"].day, blocks["w4"].start) == (5, 480)
    [added] = [b for b in blocks.values() if b.id not in {"w0", "w1", "w2", "w3", "w4"}]
    assert (added.day, added.start, added.duration) == (6, 480, 60)
    assert added.actions[0].settings == {"hvac_mode": "heat", "temperature": 21}
    assert result.results[0]["times"] == [
        "Mon-Wed 06:30-08:00",
        "Thu 06:00-08:00",
        "Sat-Sun 08:00-09:00",
    ]


def test_update_group_with_fewer_times_deletes_blocks() -> None:
    result = edit(
        sample(),
        {"op": "update_group", "tab": "Week", "group": "Warm", "times": ["Tue 06:30-08:00"]},
    )
    assert [b.id for b in result.config.blocks if b.name == "Warm"] == ["w1"]


def test_update_group_actions_change_every_block() -> None:
    actions = [{"entity_id": "climate.house", "settings": {"hvac_mode": "heat", "temperature": 22}}]
    result = edit(
        sample(),
        {
            "op": "update_group",
            "tab": "Week",
            "group": "Warm",
            "actions": actions,
            "color": "#33B679",
        },
    )
    warm = [b for b in result.config.blocks if b.name == "Warm"]
    assert len(warm) == 5
    assert all(b.actions[0].settings["temperature"] == 22 and b.color == "#33b679" for b in warm)
    assert [g["name"] for g in week(result.config)] == ["Warm", ""]


def test_update_group_that_changes_nothing() -> None:
    actions = [{"entity_id": "climate.house", "settings": {"hvac_mode": "heat", "temperature": 21}}]
    config = sample()
    result = edit(
        config,
        {
            "op": "update_group",
            "tab": "Week",
            "group": "Warm",
            "actions": actions,
            "times": ["Mon-Fri 06:30-08:00"],
        },
    )
    assert not result.changed
    assert diff(config, result.config) is None


def test_update_group_rename() -> None:
    result = edit(
        sample(), {"op": "update_group", "tab": "Week", "group": "warm", "name": "Warm-up"}
    )
    assert {b.name for b in result.config.blocks if b.tab_id == "t1"} == {"Warm-up", ""}
    with pytest.raises(ConfigError, match='already has a group named "away"'):
        edit(
            edit(
                sample(),
                {
                    "op": "add_group",
                    "tab": "Week",
                    "name": "Away",
                    "times": ["Sun 01:00-02:00"],
                    "actions": [{"entity_id": "light.porch", "settings": {"state": "off"}}],
                },
            ).config,
            {"op": "update_group", "tab": "Week", "group": "Warm", "name": "away"},
        )


def test_update_unnamed_block() -> None:
    result = edit(sample(), {"op": "update_group", "block_id": "u1", "times": ["Sun 10:00-12:00"]})
    block = result.config.block("u1")
    assert block is not None
    assert (block.day, block.duration) == (6, 120)
    assert result.results[0]["block_id"] == "u1"
    with pytest.raises(ConfigError, match="needs a name"):
        edit(sample(), {"op": "update_group", "block_id": "u1", "times": ["Sat-Sun 10:00-11:00"]})
    named_result = edit(
        sample(),
        {"op": "update_group", "block_id": "u1", "name": "Porch", "times": ["Sat-Sun 10:00-11:00"]},
    )
    assert [g["times"] for g in week(named_result.config) if g["name"] == "Porch"] == [
        ["Sat-Sun 10:00-11:00"]
    ]


def test_update_group_by_block_id_finds_its_group() -> None:
    result = edit(sample(), {"op": "update_group", "block_id": "w2", "times": ["Mon 06:30-08:00"]})
    assert [b.id for b in result.config.blocks if b.name == "Warm"] == ["w0"]
    with pytest.raises(ConfigError, match='block w2 is in tab "Week"'):
        edit(sample(), {"op": "delete_group", "block_id": "w2", "tab": "Away"})


def test_groups_that_share_a_name() -> None:
    config = sample()
    config = replace(
        config, blocks=tuple(replace(b, color=RED) if b.id == "w4" else b for b in config.blocks)
    )
    with pytest.raises(
        ConfigError, match=r'several groups match: "Warm" \(#039be5\), "Warm" \(#d50000\)'
    ):
        edit(config, {"op": "delete_group", "tab": "Week", "group": "Warm"})
    result = edit(
        config, {"op": "delete_group", "tab": "Week", "group": "Warm", "group_color": "#D50000"}
    )
    assert [b.id for b in result.config.blocks if b.name == "Warm"] == ["w0", "w1", "w2", "w3"]
    assert result.results == [
        {"op": "delete_group", "tab": "Week", "group": "Warm", "times": ["Fri 06:30-08:00"]}
    ]


def test_unknown_group() -> None:
    with pytest.raises(
        NotFoundError, match='tab "Week" has no group "Cool"; its groups are "Warm"'
    ):
        edit(sample(), {"op": "delete_group", "tab": "Week", "group": "Cool"})


# ---------------------------------------------------------------------------
# Tabs and settings
# ---------------------------------------------------------------------------


def test_add_tab_at_a_position() -> None:
    result = edit(
        sample(),
        {
            "op": "add_tab",
            "name": "Guests",
            "position": 1,
            "conditions": {"items": [{"entity_id": "input_boolean.guest", "value": "on"}]},
            "defaults": [{"entity_id": "climate.house", "settings": {"temperature": 22}}],
        },
        {
            "op": "add_group",
            "tab": "Guests",
            "name": "Late",
            "times": ["daily 22:00-01:00"],
            "actions": [{"entity_id": "light.porch", "settings": {"state": "on"}}],
        },
    )
    assert [t.name for t in result.config.tabs] == ["Guests", "Week", "Away"]
    assert result.results[0] == {
        "op": "add_tab",
        "tab": "Guests",
        "id": result.config.tabs[0].id,
        "position": 1,
    }
    assert result.config.revision == 2
    with pytest.raises(ConfigError, match='already a tab named "guests"'):
        edit(result.config, {"op": "add_tab", "name": "guests"})


def test_update_delete_duplicate_and_move_tabs() -> None:
    result = edit(
        sample(),
        {"op": "duplicate_tab", "tab": "Week", "name": "Holiday", "enabled": True},
        {"op": "update_tab", "tab": "Away", "name": "Vacation", "enabled": True, "conditions": {}},
        {"op": "move_tab", "tab": "Vacation", "position": 1},
        {"op": "delete_tab", "tab": "Week"},
    )
    assert [(t.name, t.enabled) for t in result.config.tabs] == [
        ("Vacation", True),
        ("Holiday", True),
    ]
    assert not result.config.tabs[0].conditions.items
    assert [r["op"] for r in result.results] == [
        "duplicate_tab",
        "update_tab",
        "move_tab",
        "delete_tab",
    ]
    assert result.results[0]["blocks"] == 6
    assert result.results[3]["deleted_blocks"] == 6
    holiday = assistant.schedule_view(result.config, "Holiday")["tabs"][0]
    assert [g["times"] for g in holiday["groups"]] == [["Mon-Fri 06:30-08:00"], ["Sat 10:00-11:00"]]


def test_move_tab_position_must_exist() -> None:
    with pytest.raises(ConfigError, match="must be a number from 1 to 2") as err:
        edit(sample(), {"op": "move_tab", "tab": "Away", "position": 3})
    assert err.value.path == "changes[0].position"


def test_update_settings() -> None:
    result = edit(
        sample(),
        {
            "op": "update_settings",
            "settings": {"week_start": "monday", "temperature_unit": "°F", "enabled": False},
        },
    )
    settings = result.results[0]["settings"]
    assert (settings["week_start"], settings["temperature_unit"], settings["enabled"]) == (
        "Mon",
        "°F",
        False,
    )
    assert week(result.config)[0]["actions"][0]["settings"]["temperature"] == pytest.approx(69.8)
    with pytest.raises(ConfigError) as err:
        edit(sample(), {"op": "update_settings", "settings": {"time_format": "36"}})
    assert err.value.path == "changes[0].settings.time_format"


# ---------------------------------------------------------------------------
# A list of changes
# ---------------------------------------------------------------------------


def test_errors_name_the_change() -> None:
    cases: list[tuple[dict[str, Any], str, str]] = [
        ({"op": "rename"}, "changes[0].op", "must be one of add_group"),
        ({"op": "delete_tab"}, "changes[0]", "delete_tab needs tab"),
        (
            {"op": "delete_tab", "tab": "Away", "times": []},
            "changes[0]",
            "delete_tab doesn't take times (it takes tab)",
        ),
        (
            {"op": "add_group", "tab": "Week", "name": "X", "times": [], "actions": [{}]},
            "changes[0].times",
            "must not be empty",
        ),
        ({"op": "update_group", "group": "Warm"}, "changes[0].tab", "is required"),
        ({"op": "update_group", "tab": "Week"}, "changes[0].group", "is required"),
    ]
    for change, path, message in cases:
        with pytest.raises(ConfigError) as err:
            edit(sample(), change)
        assert (err.value.path, message in err.value.message) == (path, True), err.value


def test_all_or_nothing() -> None:
    with pytest.raises(NotFoundError) as err:
        edit(
            sample(),
            {"op": "delete_tab", "tab": "Away"},
            {"op": "delete_tab", "tab": "Away"},
        )
    assert err.value.path == "changes[1].tab"


def test_last_tab_cant_be_deleted() -> None:
    with pytest.raises(ConfigError) as err:
        edit(sample(), {"op": "delete_tab", "tab": "Away"}, {"op": "delete_tab", "tab": "Week"})
    assert (err.value.path, err.value.message) == (
        "changes[1].tab_id",
        "the last tab can't be deleted",
    )


def test_limits() -> None:
    config = replace(sample(), tabs=tuple(tab(f"t{i}", name=f"Tab {i}") for i in range(1, 21)))
    with pytest.raises(LimitError):
        edit(config, {"op": "add_tab", "name": "One more"})


def test_expected_revision() -> None:
    assert edit(sample(), {"op": "delete_tab", "tab": "Away"}, expected_revision=1).changed
    with pytest.raises(ConfigError, match="changed since revision 0") as err:
        edit(sample(), {"op": "delete_tab", "tab": "Away"}, expected_revision=0)
    assert err.value.path == "expected_revision"


def test_entities_must_exist() -> None:
    change = {
        "op": "update_tab",
        "tab": "Week",
        "defaults": [{"entity_id": "climate.hose", "settings": {"temperature": 20}}],
    }
    with pytest.raises(ConfigError, match=r'"climate\.hose" isn\'t in Home Assistant') as err:
        assistant.apply_changes(sample(), [change], exists=lambda e: e != "climate.hose")
    assert err.value.path == "changes[0]"
    # Entities that the schedule already uses don't have to exist.
    gone = {"op": "update_tab", "tab": "Week", "name": "Weekdays"}
    assert assistant.apply_changes(sample(), [gone], exists=lambda _: False).changed


# ---------------------------------------------------------------------------
# Warnings
# ---------------------------------------------------------------------------


def test_warns_about_values_the_entity_doesnt_offer() -> None:
    result = edit(
        sample(),
        {
            "op": "update_group",
            "tab": "Week",
            "group": "Warm",
            "actions": [
                {"entity_id": "climate.house", "settings": {"hvac_mode": "cool", "temperature": 70}}
            ],
        },
        ha_unit="°C",
    )
    assert result.warnings == [
        'climate.house doesn\'t offer hvac_mode "cool" (it offers off, heat), so Punch Clock '
        "would skip it",
        "climate.house accepts 7 to 35 °C, so 70 °C would be clamped (the schedule's "
        "temperatures are in °C)",
    ]


def test_temperatures_are_checked_in_home_assistants_unit() -> None:
    fahrenheit = replace(sample(), settings=replace(sample().settings, temperature_unit="°F"))
    change = {
        "op": "update_group",
        "tab": "Week",
        "group": "Warm",
        "actions": [{"entity_id": "climate.house", "settings": {"temperature": 70}}],
    }
    assert edit(fahrenheit, change, ha_unit="°C").warnings == []
    assert edit(sample(), change, ha_unit="°C").warnings != []


def test_warns_about_new_overlaps() -> None:
    result = edit(
        sample(),
        {
            "op": "add_group",
            "tab": "Week",
            "name": "Boost",
            "times": ["Mon 07:00-07:30"],
            "actions": [{"entity_id": "climate.house", "settings": {"temperature": 23}}],
        },
    )
    assert result.warnings == [
        '"Warm" (Mon 06:30-08:00) and "Boost" (Mon 07:00-07:30) in tab "Week" overlap and both '
        "set climate.house temperature; while both run, the one that started most recently wins"
    ]
    # Moving the boost again doesn't repeat the warning about the overlap that was there.
    again = edit(
        result.config, {"op": "update_group", "tab": "Week", "group": "Boost", "name": "Boost!"}
    )
    assert again.warnings == []


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


def test_status_view() -> None:
    config = sample()
    now = wm(0, 7)
    states = lookup({"person.ray": "home", "climate.house": "heat"})
    view = assistant.status_view(config, resolve(config, now, states), now, states)
    assert view["now"] == "Mon 07:00"
    assert view["scheduling"] is True
    assert view["tabs"] == [
        {"name": "Week", "id": "t1", "enabled": True, "conditions_met": True, "active": True},
        {
            "name": "Away",
            "id": "t2",
            "enabled": False,
            "conditions_met": False,
            "active": False,
            "failing_conditions": [
                {"entity_id": "person.ray", "operator": "is_not", "value": "home", "actual": "home"}
            ],
        },
    ]
    assert view["active_blocks"] == ['"Warm" (Week, Mon 06:30-08:00)']
    assert view["values"] == [
        {
            "entity_id": "climate.house",
            "setting": "hvac_mode",
            "value": "heat",
            "from": '"Warm" (Week, Mon 06:30-08:00)',
        },
        {
            "entity_id": "climate.house",
            "setting": "temperature",
            "value": 21,
            "from": '"Warm" (Week, Mon 06:30-08:00)',
        },
    ]


def test_status_lists_blocks_waiting_for_conditions() -> None:
    config = sample()
    blocks = tuple(
        replace(
            b,
            conditions=all_of(
                cond("input_boolean.guest", value="on"), cond("sensor.gone", "gt", "3")
            ),
        )
        if b.id == "u1"
        else b
        for b in config.blocks
    )
    config = replace(config, blocks=blocks)
    now = wm(5, 10, 30)
    view = assistant.status_view(config, resolve(config, now, STATES), now, STATES)
    assert view["active_blocks"] == []
    assert view["blocks_waiting_for_conditions"] == [
        {
            "block": "unnamed block u1 (Week, Sat 10:00-11:00)",
            "failing_conditions": [
                {
                    "entity_id": "input_boolean.guest",
                    "operator": "is",
                    "value": "on",
                    "actual": "off",
                },
                {
                    "entity_id": "sensor.gone",
                    "operator": "gt",
                    "value": "3",
                    "actual": "(no such entity)",
                },
            ],
        }
    ]
    assert view["values"] == [
        {
            "entity_id": "climate.house",
            "setting": "temperature",
            "value": 17,
            "from": 'default of tab "Week"',
        }
    ]


def test_overlaps_are_reported_once_per_pair_of_groups() -> None:
    result = edit(
        sample(),
        {
            "op": "add_group",
            "tab": "Week",
            "name": "Boost",
            "times": ["Tue-Wed 07:00-07:30"],
            "actions": [
                {"entity_id": "climate.house", "settings": {"hvac_mode": "heat", "temperature": 23}}
            ],
        },
    )
    assert result.warnings == [
        '"Warm" (Tue-Wed 06:30-08:00) and "Boost" (Tue-Wed 07:00-07:30) in tab "Week" overlap '
        "and both set climate.house hvac_mode and temperature; while both run, the one that "
        "started most recently wins"
    ]


def test_added_blocks_do_what_most_of_the_group_does() -> None:
    config = sample()
    hot = (act("climate.house", hvac_mode="heat", temperature=23),)
    config = replace(
        config, blocks=tuple(replace(b, actions=hot) if b.id == "w0" else b for b in config.blocks)
    )
    result = edit(
        config,
        {"op": "update_group", "tab": "Week", "group": "Warm", "times": ["Mon-Sat 06:30-08:00"]},
    )
    [saturday] = [b for b in result.config.blocks if b.name == "Warm" and b.day == 5]
    assert saturday.actions[0].settings["temperature"] == 21


def test_names_are_checked_where_they_were_given() -> None:
    with pytest.raises(ConfigError, match="at most 64 characters") as err:
        edit(sample(), {"op": "add_tab", "name": "x" * 65})
    assert err.value.path == "changes[0].name"
    with pytest.raises(ConfigError, match="must not be empty") as err:
        edit(sample(), {"op": "update_tab", "tab": "Week", "name": " "})
    assert err.value.path == "changes[0].name"

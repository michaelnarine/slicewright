# SPDX-License-Identifier: GPL-3.0-or-later
"""The Preview option "Model": when the source objects are hidden and which filters are switched (core, no Blender)."""
from slicewright.core import preview_model as pm

K = pm.space_key
MESH, CURVE = "show_object_viewport_mesh", "show_object_viewport_curve"


def test_hidden_and_ghost_hide_only_in_preview_with_a_result():
    for model in (pm.HIDDEN, pm.GHOST):
        assert pm.wants_hide(model, "PREVIEW", True)
        assert not pm.wants_hide(model, "PREPARE", True)
        assert not pm.wants_hide(model, "PREVIEW", False)
    assert not pm.wants_hide(pm.SHOWN, "PREVIEW", True)


def test_filter_props_cover_the_plate_types_and_skip_unknown_ones():
    assert pm.filter_props(["MESH", "MESH", "FONT"]) == ("show_object_viewport_font", MESH)
    assert pm.filter_props(["LIGHT", "ARMATURE"]) == ()
    assert pm.filter_props([]) == ()


def test_every_preview_hides_the_scenery_and_the_option_decides_about_the_model():
    scenery = set(pm.SCENERY_FILTERS.values())
    assert {"show_object_viewport_camera", "show_object_viewport_light"} <= scenery
    for model in (pm.HIDDEN, pm.GHOST):
        assert set(pm.preview_props(model, ["MESH"])) == scenery | {MESH}
    assert set(pm.preview_props(pm.SHOWN, ["MESH"])) == scenery
    assert pm.in_preview("PREVIEW", True) and not pm.in_preview("PREPARE", True)
    assert not pm.in_preview("PREVIEW", False)
    assert set(pm.ALL_FILTERS) == scenery | set(pm.TYPE_FILTERS.values())
    assert not scenery & set(pm.TYPE_FILTERS.values())


def test_record_round_trip_and_damaged_records():
    keys = {K("Layout", 3, 0, MESH), K("Modeling", 1, 0, CURVE)}
    assert pm.decode_record(pm.encode_record(keys)) == keys
    for bad in ("", "nonsense", "{}", "[1, 2]", '["no-separators"]', "null"):
        assert pm.decode_record(bad) == set()


def test_hiding_switches_off_wanted_filters_of_eligible_screens_and_records_them():
    state = {K("A", 0, 0, MESH): True, K("A", 0, 0, CURVE): True, K("B", 0, 0, MESH): True}
    off, on, keep, _ = pm.plan(state, {"A"}, {MESH}, True, set())
    assert off == [K("A", 0, 0, MESH)] and on == []
    assert keep == {K("A", 0, 0, MESH)}


def test_a_filter_the_user_turned_off_is_not_ours_and_never_switched_on():
    mine, theirs = K("A", 0, 0, MESH), K("A", 1, 0, MESH)
    state = {mine: True, theirs: False}
    off, _on, keep, users = pm.plan(state, {"A"}, {MESH}, True, set())
    assert off == [mine] and keep == {mine}
    off, on, keep, _ = pm.plan({mine: False, theirs: False}, {"A"}, set(), False, keep, users)
    assert off == [] and on == [mine] and keep == set()          # only ours comes back


def test_leaving_hide_restores_every_recorded_filter_and_a_type_no_longer_wanted():
    a, b = K("A", 0, 0, MESH), K("A", 0, 0, CURVE)
    state = {a: False, b: False}
    _off, on, keep, _ = pm.plan(state, {"A"}, {MESH}, True, {a, b})
    assert on == [b] and keep == {a}                              # the curve type left the plate
    _off, on, keep, _ = pm.plan(state, {"A"}, {MESH}, False, {a, b})
    assert sorted(on) == sorted([a, b]) and keep == set()


def test_a_screen_that_stopped_being_eligible_is_restored():
    a = K("A", 0, 0, MESH)
    _off, on, keep, _ = pm.plan({a: False}, {"B"}, {MESH}, True, {a})
    assert on == [a] and keep == set()


def test_a_view_that_is_gone_or_already_shown_is_just_forgotten():
    gone, shown = K("A", 5, 0, MESH), K("A", 0, 0, MESH)
    off, on, keep, _ = pm.plan({shown: True}, {"B"}, set(), False, {gone, shown})
    assert off == [] and on == [] and keep == set()


def test_planning_twice_is_a_no_op():
    state = {K("A", 0, 0, MESH): True}
    off, _on, keep, _ = pm.plan(state, {"A"}, {MESH}, True, set())
    state = {k: False for k in off} | {k: v for k, v in state.items() if k not in off}
    off2, on2, keep2, _ = pm.plan(state, {"A"}, {MESH}, True, keep)
    assert off2 == [] and on2 == [] and keep2 == keep


def test_a_view_copied_while_hiding_is_put_back_with_ours():
    mine, copy = pm.space_key("Layout", 0, 0, MESH), pm.space_key("Layout-nonnormal", 0, 0, MESH)
    off, _, keep, users = pm.plan({mine: True}, {"Layout"}, {MESH}, True, set())
    assert off == [mine] and users == set()
    # maximised: a new screen with our switched-off filter, and the original no longer shown
    _, on, keep, users = pm.plan({mine: False, copy: False}, {"Layout-nonnormal"}, {MESH}, True, keep, users)
    assert on == [mine] and keep == {copy}
    _, on, keep, users = pm.plan({mine: True, copy: False}, (), (), False, keep, users)
    assert on == [copy] and keep == set() and users == set()


def test_the_users_own_off_filter_survives_while_copies_are_restored():
    mine, theirs, split = (pm.space_key("A", i, 0, MESH) for i in range(3))
    off, _, keep, users = pm.plan({mine: True, theirs: False}, {"A"}, {MESH}, True, set())
    assert off == [mine] and users == {theirs}
    off, on, keep, users = pm.plan({mine: False, theirs: False, split: False}, {"A"}, {MESH}, True, keep, users)
    assert off == [] and on == [] and keep == {mine, split} and users == {theirs}
    _, on, _, _ = pm.plan({mine: False, theirs: False, split: False}, (), (), False, keep, users)
    assert on == sorted([mine, split])


def test_a_type_we_never_switched_is_left_as_it_is():
    mesh, curve = pm.space_key("A", 0, 0, MESH), pm.space_key("A", 0, 0, "show_object_viewport_curve")
    _, _, keep, users = pm.plan({mesh: True, curve: False}, {"A"}, {MESH}, True, set())
    _, on, _, _ = pm.plan({mesh: False, curve: False}, (), (), False, keep, users)
    assert on == [mesh]


def test_the_stored_record_keeps_the_users_filters_apart():
    ours, theirs = {pm.space_key("A", 0, 0, MESH)}, {pm.space_key("B", 1, 0, MESH)}
    text = pm.encode_record(ours, theirs)
    assert pm.decode_record(text) == ours and pm.decode_user_off(text) == theirs
    assert pm.decode_user_off("not json") == set() and pm.decode_user_off("") == set()


# SPDX-License-Identifier: GPL-3.0-or-later
"""Planning the non-planar top skin (``core/skin.py``): where it may go, how the core is lowered and what it extrudes."""
from __future__ import annotations

import math

import numpy as np
import pytest
from relief_parts import hemisphere, wavy_block
from slicewright.core import skin
from slicewright.core.plate_data import ExtractedObject

P2S = {"nozzle_height": "4.2", "nozzle_diameter": ["0.4"], "extruder_clearance_radius": "72"}
PROCESS = {"layer_height": "0.2", "initial_layer_print_height": "0.2", "top_surface_line_width": "0.42"}
H, R = 0.2, 25.0


def plan(mesh, layers=3, printer=P2S, **kw):
    limit, nozzle = skin.slope_limit(printer)
    return skin.plan_surface(*mesh, limit=limit, nozzle=nozzle, reach=72.0, first_layer=H, layer=H, layers=layers, **kw)


@pytest.fixture(scope="module")
def dome():
    mesh = hemisphere(R, (100.0, 100.0))
    return mesh, plan(mesh)


def test_the_limit_is_the_head_geometry_less_a_fifth():
    assert skin.slope_limit(P2S)[0] == pytest.approx(0.8 * math.degrees(math.atan(4.2 / 12)))
    assert skin.slope_limit({"nozzle_height": ["4.76"]})[0] > skin.slope_limit(P2S)[0]
    assert skin.slope_limit({}) == skin.slope_limit({"nozzle_height": "0"})
    assert skin.slope_limit({})[1] == skin.FALLBACK_NOZZLE < 4.2


def test_a_domes_skin_is_the_disc_below_the_limit(dome):
    _, surface = dome
    radius = R * math.sin(math.radians(skin.slope_limit(P2S)[0]))
    assert surface.area == pytest.approx(math.pi * radius ** 2, rel=0.15)
    rows, columns = np.nonzero(surface.region)
    d = np.hypot(surface.x0 + columns * skin.GRID - 100, surface.y0 + rows * skin.GRID - 100)
    assert d.max() < radius + 0.5


def test_the_core_is_lowered_gradually_and_only_on_top(dome):
    (v, t), surface = dome
    lowered, faces, parent = skin.lower_core(v, t, surface)
    assert len(faces) == len(parent) and lowered[:, 2].min() == 0.0
    d = np.hypot(lowered[:, 0] - 100, lowered[:, 1] - 100)
    drop = np.sqrt(np.maximum(R * R - d ** 2, 0)) - lowered[:, 2]
    top = lowered[:, 2] > 20
    assert drop[top].max() == pytest.approx(3 * H, abs=0.02) and drop[top & (d < 1)].min() > 3 * H - 0.02
    assert np.abs(drop[top & (d > 8)]).max() < 0.02
    slope = math.tan(math.radians(skin.slope_limit(P2S)[0]))
    assert surface.depth.max() == pytest.approx(3 * H)
    assert np.abs(np.diff(surface.depth, axis=1)).max() <= skin.GRID * slope * math.sqrt(2) + 1e-9


def test_the_passes_follow_the_surface_and_fill_from_the_core_to_it(dome):
    _, surface = dome
    spacing = 0.42 - H * (1 - math.pi / 4)
    lines = skin.passes(surface, first_layer=H, layer=H, layers=3, spacing=spacing)
    assert [p.layer for p in lines] == sorted((p.layer for p in lines), reverse=True)       # lowest first
    points = np.concatenate([p.points for p in lines])
    j = np.concatenate([np.full(len(p.points), p.layer) for p in lines])
    s = np.sqrt(R * R - (points[:, 0] - 100) ** 2 - (points[:, 1] - 100) ** 2)
    assert np.abs(points[:, 2] - (s - j * H)).max() < 0.03
    assert points[:, 3].min() >= 0.5 * H - 1e-9 and points[:, 3].max() <= 1.5 * H + 1e-9
    volume = sum(float((np.hypot(*np.diff(p.points[:, :2], axis=0).T) * p.points[1:, 3]).sum()) * spacing for p in lines)
    x, y = np.meshgrid(surface.x0 + skin.GRID * np.arange(surface.top.shape[1]),
                       surface.y0 + skin.GRID * np.arange(surface.top.shape[0]))
    gap = np.nan_to_num(surface.top - skin.core_top(surface.top - surface.depth, H, H))
    room = float(np.where(surface.region & (gap >= 0.5 * H), gap, 0).sum()) * skin.GRID ** 2
    assert volume == pytest.approx(room, rel=0.2)


def test_a_taller_neighbour_keeps_the_skin_away():
    flat = wavy_block(base=6.0, amplitude=0.0, size=30.0, centre=(50.0, 50.0))
    post = wavy_block(base=20.0, amplitude=0.0, size=4.0, centre=(67.0, 50.0))
    both = (np.concatenate([flat[0], post[0]]), np.concatenate([flat[1], post[1] + len(flat[0])]))
    assert plan(flat).area > 700
    surface = plan(both)                    # the post is within the head's reach of the whole plate: only its own top
    assert surface.region.any() and np.unique(np.round(surface.top[surface.region], 2)).tolist() == [20.0]


def test_a_steep_part_has_nowhere_for_a_skin():
    v = np.array([(0, 0, 0), (20, 0, 0), (20, 20, 0), (0, 20, 0), (10, 10, 20)], np.float32)
    t = np.array([(0, 2, 1), (0, 3, 2), (0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4)], np.int32)
    with pytest.raises(skin.SkinError, match="gentle enough"):
        plan((v, t))


def test_apply_gives_the_lowered_core_and_the_paths(dome):
    (v, t), _ = dome
    done = skin.apply(P2S, PROCESS, [ExtractedObject("d", "d", v, t)], 3)
    words = done.process[skin.KEY].split()
    assert words.count("L") == 3 and float(words[0]) == pytest.approx(0.42)
    assert len(done.objects) == 1 and done.objects[0].vertices[:, 2].max() == pytest.approx(R - 3 * H, abs=0.02)
    assert "measure it before printing" in done.note
    with pytest.raises(skin.SkinError, match="exactly one object"):
        skin.apply(P2S, PROCESS, [done.objects[0]] * 2, 3)


def test_a_line_width_in_percent_is_of_the_nozzle():
    assert skin.line_width({"top_surface_line_width": "105%"}, 0.4) == pytest.approx(0.42)
    assert skin.line_width({"top_surface_line_width": "0", "line_width": "0.5"}, 0.4) == 0.5
    assert skin.line_width({}, 0.6) == pytest.approx(0.63)


def ironing(surface, flow=10.0, spacing=0.15):
    return skin.ironing_passes(surface, first_layer=H, layer=H, limit=skin.slope_limit(P2S)[0],
                               settings=skin.Ironing(flow, spacing))


def test_ironing_covers_the_skin_in_lines_across_its_outermost_ones(dome):
    _, surface = dome
    lines = ironing(surface)
    covered = sum(float(np.linalg.norm(np.diff(p[:, :2], axis=0), axis=1).sum()) for p in lines) * 0.15
    assert covered == pytest.approx(surface.area, rel=0.1)
    for p in lines:
        step = p[-1, :2] - p[0, :2]
        assert abs(step[0] + step[1]) < 1e-6                     # -45 degrees; the outermost skin lines are at +45
        assert np.allclose(p[:, 3], H * 0.10)
    ends = [np.linalg.norm(b[0, :2] - a[-1, :2]) for a, b in zip(lines, lines[1:])]
    assert np.median(ends) < 0.5                                  # back and forth, so most hops are short


def test_the_nozzles_flat_stays_on_top_of_a_slope(dome):
    """The tip is held where the flat's highest point touches: never below the dome under the flat, and within the
    tolerance of the straight pieces between the kept points."""
    _, surface = dome
    for line in ironing(surface):
        t = np.linspace(0, 1, 5)[:, None, None]
        samples = (line[:-1][None] + t * (line[1:] - line[:-1])[None]).reshape(-1, 4)
        d = np.hypot(samples[:, 0] - 100, samples[:, 1] - 100)
        here = np.sqrt(R * R - d ** 2)
        uphill = np.sqrt(R * R - np.maximum(d - skin.NOZZLE_FLAT, 0) ** 2)     # the highest dome point under the flat
        assert (samples[:, 2] - uphill).min() > -0.5 * H - 0.02             # a flat step may show in the skin
        highest = skin.NOZZLE_FLAT * math.tan(math.radians(skin.slope_limit(P2S)[0])) + 0.5 * H + 0.07
        assert (samples[:, 2] - here).max() < highest


def test_simplified_lines_stay_within_the_tolerance():
    along = np.linspace(0, 10, 41)
    z = np.sin(along / 3)
    keep = skin._simplified(along, z, 0.01)
    assert keep[0] == 0 and keep[-1] == 40 and len(keep) < 20
    assert np.abs(np.interp(along, along[keep], z[keep]) - z).max() <= 0.01
    assert skin._simplified(along, 2 * along, 0.001) == [0, 40]


def test_ironing_settings_come_from_the_preset_and_the_filament_wins():
    assert skin.ironing_settings({}, {}) == skin.Ironing(skin.IRON_FLOW, skin.IRON_SPACING)
    process = {"ironing_flow": "15%", "ironing_spacing": "0.15"}
    assert skin.ironing_settings(process, {}) == skin.Ironing(15.0, 0.15)
    nil = {"filament_ironing_flow": ["nil"], "filament_ironing_spacing": ["nil"]}
    assert skin.ironing_settings(process, nil) == skin.Ironing(15.0, 0.15)
    own = {"filament_ironing_flow": ["8%"], "filament_ironing_spacing": ["0.2"]}
    assert skin.ironing_settings(process, own) == skin.Ironing(8.0, 0.2)
    with pytest.raises(skin.SkinError, match="flow above 0"):
        skin.ironing_settings({"ironing_flow": "0%"}, {})
    with pytest.raises(skin.SkinError, match="spacing of 0.05"):
        skin.ironing_settings({"ironing_spacing": "0.01"}, {})


def test_apply_with_ironing_adds_the_block_after_the_skin_layers(dome):
    (v, t), _ = dome
    objects = [ExtractedObject("d", "d", v, t)]
    plain = skin.apply(P2S, PROCESS, objects, 3)
    done = skin.apply(P2S, PROCESS, objects, 3, iron=True, filament={})
    words, before = done.process[skin.KEY].split(), plain.process[skin.KEY].split()
    k = words.index("I")
    assert float(words[k + 1]) == skin.IRON_SPACING and "L" not in words[k:]
    flush = skin.apply(P2S, PROCESS, objects, 3, iron=True, filament={}, transition=0.0).process[skin.KEY].split()
    assert flush[:flush.index("I")] == before                    # without a transition the skin is unchanged
    assert words[k:].count("P") > 50
    assert "then ironed along the surface" in done.note and "(10 % flow" in done.note and "ironed" not in plain.note


def test_too_fine_an_ironing_of_a_large_skin_says_to_widen_it(dome, monkeypatch):
    monkeypatch.setattr(skin, "MAX_IRON_POINTS", 100)
    with pytest.raises(skin.SkinError, match="wider ironing spacing"):
        ironing(dome[1])


def radii(surface, mask):
    rows, columns = np.nonzero(mask)
    return np.hypot(surface.x0 + columns * skin.GRID - 100, surface.y0 + rows * skin.GRID - 100)


def test_a_transition_pulls_the_skin_back_and_leaves_the_nozzle_where_it_was_clear(dome):
    mesh, plain = dome
    surface = plan(mesh, transition=1.0)
    assert np.array_equal(plain.iron, plain.region)
    assert not (surface.iron & ~plain.region).any()                  # never beyond the area that is clear for the head
    assert radii(surface, surface.region).max() == pytest.approx(radii(plain, plain.region).max() - 1.0, abs=0.4)
    assert radii(surface, surface.iron).max() == pytest.approx(radii(plain, plain.region).max(), abs=0.4)
    assert surface.depth[~surface.region].max() == 0.0               # the band is ordinary flat layers


def test_the_ironing_crosses_from_the_skin_onto_the_flat_layers(dome):
    mesh, _ = dome
    surface = plan(mesh, transition=1.0)
    ends = np.concatenate(ironing(surface))
    reach = np.hypot(ends[:, 0] - 100, ends[:, 1] - 100).max()
    skinned = radii(surface, surface.region).max()
    assert reach > skinned + 0.6, (reach, skinned)
    covered = sum(float(np.linalg.norm(np.diff(p[:, :2], axis=0), axis=1).sum()) for p in ironing(surface)) * 0.15
    assert covered == pytest.approx(surface.iron.sum() * skin.GRID ** 2, rel=0.1)


def test_a_transition_wider_than_the_gentle_area_says_so(dome):
    with pytest.raises(skin.SkinError, match="narrower"):
        plan(dome[0], transition=20.0)


def test_apply_leaves_a_transition_only_when_ironing(dome):
    (v, t), _ = dome
    objects = [ExtractedObject("d", "d", v, t)]
    plain, ironed = (skin.apply(P2S, PROCESS, objects, 3, iron=flag, filament={}) for flag in (False, True))
    assert plain.transition == 0.0 and ironed.transition == skin.TRANSITION and ironed.area < plain.area
    assert "1 mm past it onto the flat layers" in ironed.note
    none = skin.apply(P2S, PROCESS, objects, 3, iron=True, filament={}, transition=0.0)
    assert none.area == plain.area and "past it" not in none.note

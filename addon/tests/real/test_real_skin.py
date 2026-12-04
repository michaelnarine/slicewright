# SPDX-License-Identifier: GPL-3.0-or-later
"""The non-planar top skin end to end against the REAL engine on the P2S profile (core/skin.py and engine patch 0019):
flat layers first, then curved layers that follow the modelled dome, with the print head clear of everything printed."""
from __future__ import annotations

import math
import re

import numpy as np
import pytest
from real_helpers import drive
from relief_parts import hemisphere
from test_real_export import library, presets  # noqa: F401 - library is a fixture
from slicewright.core import skin
from slicewright.core.plate_data import ExtractedObject
from slicewright.engine import jobs

pytestmark = pytest.mark.real_engine
PRINTER = "Bambu Lab P2S 0.4 nozzle"
H, R, LAYERS = 0.2, 25.0, 3


def run(real_sc, library, process_extra=None, iron=False):
    machine, process, filaments, (cx, cy) = presets(library, PRINTER)
    v, t = hemisphere(R, (cx, cy))
    process = {**process, **(process_extra or {})}
    applied = skin.apply(machine, process, [ExtractedObject("dome", "dome", v, t)], LAYERS, iron=iron,
                         filament=filaments[0])
    runner = jobs.JobRunner(real_sc)
    runner.start(jobs.SliceRequest(machine, applied.process, filaments, applied.objects,
                                   project={"curr_bed_type": "Textured PEI Plate"}))
    return drive(runner, timeout=180)[-1], np.array([cx, cy]), applied


class Print:
    """The moves of the sliced dome: positions, which are extrusions, which belong to the skin."""

    def __init__(self, real_sc, result, centre):
        m, types = result.moves, real_sc.enums()["move_type"]
        self.pos = m["position"].astype(float)
        self.extrude = (m["type"] == types["Extrude"]) & (np.linalg.norm(self.pos[:, :2] - centre, axis=1) < R + 1)
        self.travel = m["type"] == types["Travel"]
        self.layer = m["layer_id"].astype(int)
        self.core_layers = len(result.layers["z"]) - LAYERS
        self.skin = self.extrude & (self.layer >= self.core_layers)
        self.core = self.extrude & ~self.skin
        self.radius = np.linalg.norm(self.pos[:, :2] - centre, axis=1)
        self.surface = np.sqrt(np.maximum(R * R - self.radius ** 2, 0.0))

    def line_points(self, mask, step=0.3):
        """Points along the extruded segments of ``mask`` (a move's segment starts at the previous move's end)."""
        out, order = [], []
        for i in np.flatnonzero(mask):
            a, b = self.pos[i - 1], self.pos[i]
            n = max(1, int(np.linalg.norm(b - a) / step))
            out.append(a + (b - a) * (np.arange(1, n + 1) / n)[:, None])
            order.append(np.full(n, i))
        return np.concatenate(out), np.concatenate(order)


@pytest.fixture(scope="module")
def sliced(real_sc, library):
    final, centre, applied = run(real_sc, library)
    assert final.state == jobs.DONE, final
    return final.result, Print(real_sc, final.result, centre), applied, centre


def test_the_limit_comes_from_the_nozzle_height_with_a_margin(sliced):
    _, _, applied, _ = sliced
    assert applied.nozzle == 4.2                                                    # the P2S preset
    assert applied.limit == pytest.approx(0.8 * math.degrees(math.atan(4.2 / 12.0)))
    assert 15.0 < applied.limit < 16.0


def test_the_flat_layers_come_first_then_the_skin_follows_the_dome(sliced):
    _, p, applied, _ = sliced
    assert p.skin.sum() > 1000
    assert np.flatnonzero(p.core).max() < np.flatnonzero(p.skin).min()
    for j in range(LAYERS):                                                         # printed lowest first
        part = p.skin & (p.layer == p.core_layers + LAYERS - 1 - j)
        assert np.abs(p.pos[part, 2] - (p.surface[part] - j * H)).max() < 0.03, j
    assert p.pos[p.skin, 2].max() == pytest.approx(R, abs=0.03)
    assert np.ptp(p.pos[p.skin & (p.layer == p.core_layers + LAYERS - 1), 2]) > 0.5      # one layer, visibly curved


def test_the_skin_stays_on_slopes_below_the_limit(sliced):
    _, p, applied, _ = sliced
    reach = R * math.sin(math.radians(applied.limit))
    assert p.radius[p.skin].max() < reach + 0.3
    assert p.radius[p.skin].max() > reach - 1.5


def test_the_core_ends_under_the_skin_and_the_top_has_no_holes(sliced):
    _, p, applied, centre = sliced
    middle = p.core & (p.radius < 2.0)
    assert p.pos[middle, 2].max() == pytest.approx(R - LAYERS * H, abs=0.11)
    points, order = p.line_points(p.extrude)
    top = points[p.layer[order] == len(np.unique(p.layer[p.extrude])) - 1 + p.layer[p.extrude].min()]
    inner = R * math.sin(math.radians(applied.limit)) - 1.0
    angle, radius = np.meshgrid(np.linspace(0, 2 * math.pi, 90), np.linspace(0, inner, 25))
    probes = centre + np.stack([radius * np.cos(angle), radius * np.sin(angle)], axis=-1).reshape(-1, 2)
    gaps = np.sqrt(((probes[:, None, :] - top[None, :, :2]) ** 2).sum(axis=2)).min(axis=1)
    assert gaps.max() < 0.45                                                        # within a line spacing


def test_the_print_head_never_meets_what_is_already_printed(sliced):
    """For every skin extrusion: nothing printed before it rises above the head's underside as assumed in
    ``core/skin.py`` (the nozzle's height at 12 mm out, straight down to the tip), nor above the reduced limit by more
    than a layer."""
    _, p, applied, _ = sliced
    points, order = p.line_points(p.extrude)
    slope, reduced = applied.nozzle / skin.HEAD_HALF_WIDTH, math.tan(math.radians(applied.limit))
    worst_head, worst_limit = -np.inf, -np.inf
    for i in np.flatnonzero(p.skin):
        tip = p.pos[i]
        earlier = points[(order < i) & (points[:, 2] > tip[2])]
        if not len(earlier):
            continue
        d = np.linalg.norm(earlier[:, :2] - tip[:2], axis=1)
        rise = earlier[:, 2] - tip[2]
        near = d > 0.2                                                              # the nozzle's own flat tip
        worst_head = max(worst_head, float((rise - np.minimum(d * slope, applied.nozzle))[near].max(initial=-np.inf)))
        worst_limit = max(worst_limit, float((rise - d * reduced)[near].max(initial=-np.inf)))
    assert worst_head < 0.06, worst_head
    assert worst_limit < H, worst_limit


def test_skin_travels_are_short_hops_or_go_over_the_top_and_the_end_gcode_clears_it(sliced, tmp_path):
    result, p, _, _ = sliced
    first = np.flatnonzero(p.skin).min()
    last = np.flatnonzero(p.skin).max()
    for i in np.flatnonzero(p.travel):
        if first < i <= last:
            a, b = p.pos[i - 1], p.pos[i]
            across = np.linalg.norm(b[:2] - a[:2])
            assert across <= 1.01 or min(a[2], b[2]) >= R + 0.55, (i, a, b)
    path = tmp_path / "dome.gcode"
    result.write_gcode(str(path))
    lines = path.read_text().splitlines()
    end = next(i for i, line in enumerate(lines) if "clear the top skin" in line or "machine end" in line.lower()
               or line.startswith("M981 S0"))
    heights = [float(z) for line in lines[end:] for z in re.findall(r"^G[0123] .*?Z([\d.]+)", line.strip())]
    assert heights and min(heights) >= R + 0.35, heights[:6]
    text = "\n".join(lines)
    assert f"; max_z_height: {R:.2f}" in text                    # the skin's top, not the flat layers'
    assert f"; total layer number: {len(result.layers['z'])}" in text
    assert "z_skin_paths" not in text


@pytest.fixture(scope="module")
def ironed(real_sc, library):
    final, centre, applied = run(real_sc, library, {"ironing_speed": "17", "ironing_flow": "15%"}, iron=True)
    assert final.state == jobs.DONE, final
    p = Print(real_sc, final.result, centre)
    roles = real_sc.enums()["role"]
    p.iron = p.extrude & (final.result.moves["role"] == roles["Ironing"])
    return final.result, p, applied, centre


def test_ironing_follows_the_skin_after_it_with_the_presets_speed_and_flow(sliced, ironed):
    result, p, applied, _ = ironed
    assert p.iron.sum() > 1000
    skin_only = p.skin & ~p.iron
    assert np.flatnonzero(skin_only).max() < np.flatnonzero(p.iron).min()
    assert len(result.layers["z"]) == len(sliced[0].layers["z"])                    # part of the last layer
    reach_skin = p.radius[skin_only].max()
    assert reach_skin < sliced[1].radius[sliced[1].skin].max() - 0.5                # pulled back for the transition
    assert np.ptp(p.pos[p.iron, 2]) > 0.5                                           # curved, over the whole skin
    reach = R * math.sin(math.radians(applied.limit))
    assert reach - 1.0 < p.radius[p.iron].max() < reach + 0.3                       # no farther than the head allows
    assert p.radius[p.iron].max() > reach_skin + 0.6                                # past the skin, onto flat layers
    speed = result.moves["feedrate"][p.iron]
    assert np.allclose(speed, 17.0, atol=0.01), np.unique(speed)
    # the volume: area * layer height * flow (lines one spacing apart cover the area once)
    i = np.flatnonzero(p.iron)
    length = np.linalg.norm(p.pos[i, :2] - p.pos[i - 1, :2], axis=1)
    per_mm = result.moves["mm3_per_mm"][i]
    spacing = applied.ironing.spacing                                               # the preset's own, 0.15 mm
    assert np.average(per_mm, weights=length) == pytest.approx(spacing * H * 0.15, rel=0.05)     # with the flow ratio
    assert length.sum() * spacing == pytest.approx(math.pi * p.radius[p.iron].max() ** 2, rel=0.2)


def test_the_nozzles_flat_never_digs_into_what_is_printed(ironed):
    """Along every ironing move, nothing printed before it under the nozzle's flat stands above the tip; and the tip
    stays close enough to the surface to iron it."""
    _, p, applied, _ = ironed
    material, order = p.line_points(p.extrude & ~p.iron, step=0.15)
    path, moves = p.line_points(p.iron, step=0.25)
    worst = -np.inf
    for q in path:
        under = np.hypot(material[:, 0] - q[0], material[:, 1] - q[1]) <= skin.NOZZLE_FLAT - 0.03
        if under.any():
            worst = max(worst, float(material[under, 2].max() - q[2]))
    assert worst < 0.03, worst
    surface = np.sqrt(R * R - np.sum((path[:, :2] - ironed[3]) ** 2, axis=1))
    gap = path[:, 2] - surface
    highest = skin.NOZZLE_FLAT * math.tan(math.radians(applied.limit)) + 0.5 * H + 0.08
    assert gap.min() > -0.5 * H - 0.01 and gap.max() < highest, (gap.min(), gap.max())     # a flat step may show
    first, last = np.flatnonzero(p.iron).min(), np.flatnonzero(p.iron).max()
    travels = [i for i in np.flatnonzero(p.travel) if first < i <= last]
    for i in travels:
        a, b = p.pos[i - 1], p.pos[i]
        assert np.linalg.norm(b[:2] - a[:2]) <= 1.01 or min(a[2], b[2]) >= R + 0.55, (i, a, b)


def test_the_print_head_stays_clear_while_ironing(ironed):
    _, p, applied, _ = ironed
    points, order = p.line_points(p.extrude)
    slope = applied.nozzle / skin.HEAD_HALF_WIDTH
    worst = -np.inf
    for i in np.flatnonzero(p.iron)[::3]:
        tip = p.pos[i]
        earlier = points[(order < i) & (points[:, 2] > tip[2])]
        if not len(earlier):
            continue
        d = np.linalg.norm(earlier[:, :2] - tip[:2], axis=1)
        near = d > skin.NOZZLE_FLAT
        rise = earlier[near, 2] - tip[2]
        worst = max(worst, float((rise - np.minimum(d[near] * slope, applied.nozzle)).max(initial=-np.inf)))
    assert worst < 0.06, worst


def test_combinations_it_cannot_do_are_refused_with_the_reason(real_sc, library):
    final, _, _ = run(real_sc, library, process_extra={"zaa_enabled": "1"})
    assert final.state == jobs.FAILED and "Z contouring" in final.message + str(final.issues)

# SPDX-License-Identifier: AGPL-3.0-only
"""Arc overhangs (patch 0024): a flat overhang over air is printed as rings of arcs grown from the supported edge,
each laid against what is already printed, instead of walls and bridge infill. A tee (10 mm stem, 40 mm slab on top)
on a real Bambu A1 mini profile; checked on the moves the engine parses back from its own G-code."""
from __future__ import annotations

import numpy as np
import pytest

sc = pytest.importorskip("slicewright_engine")
from test_brick_layers import CENTRE, EPS, config  # noqa: E402
from test_validating_errors import box  # noqa: E402

STEM = 10.0
H = 0.2
ARC_Z = STEM + H          # the first layer of the slab


def tee(slab=40.0, stem=STEM):
    v1, t1 = box(CENTRE, CENTRE, size=10.0, height=stem)
    v2, t2 = box(CENTRE, CENTRE, size=slab, height=3.0, z0=stem)
    return np.ascontiguousarray(np.vstack([v1, v2])), np.ascontiguousarray(np.vstack([t1, t2 + len(v1)]).astype(np.int32))


def run(slab=40.0, **process):
    job = sc.SliceJob()
    job.set_config(config(**process))
    v, t = tee(slab)
    job.add_object("tee", v, t)
    return job.run()


class Layer:
    """The extrusions of one layer, in print order."""
    def __init__(self, result, z):
        m, self.enums = result.moves, sc.enums()
        pick = (m["type"] == self.enums["move_type"]["Extrude"]) & (m["mm3_per_mm"] > 0)
        pick &= np.abs(m["position"][:, 2] - z) < 0.01
        self.xy = m["position"][pick][:, :2].astype(float) - CENTRE
        self.role = m["role"][pick]
        self.feedrate = m["feedrate"][pick].astype(float)
        self.index = np.nonzero(pick)[0]

    def is_role(self, name):
        return self.role == self.enums["role"][name]

    def outside(self, half):
        return np.abs(self.xy).max(axis=1) > half


@pytest.fixture(scope="module")
def arcs():
    return run(arc_overhangs="1")


@pytest.fixture(scope="module")
def plain():
    return run()


def test_the_settings_exist_per_object_with_their_defaults():
    schema = sc.config_schema()
    for key, kind in (("arc_overhangs", "bool"), ("arc_overhang_speed", "float"), ("arc_overhang_min_area", "float")):
        entry = schema[key]
        assert (entry["type"], entry["scope"], entry["preset"]) == (kind, "region", "process"), key
    c = config()
    assert (c["arc_overhangs"], c["arc_overhang_speed"], c["arc_overhang_min_area"]) == ("0", "5", "10")


def test_the_overhang_layer_is_only_arcs_away_from_the_stem(arcs):
    layer = Layer(arcs, ARC_Z)
    away = layer.outside(5.0 + 1.0)
    assert away.sum() > 500
    assert layer.is_role("BridgeInfill")[away].all()
    assert np.abs(layer.feedrate[away] - 5.0).max() < 0.5


def test_without_the_option_the_overhang_layer_has_walls_and_bridges(plain):
    layer = Layer(plain, ARC_Z)
    away = layer.outside(5.0 + 1.0)
    assert not layer.is_role("BridgeInfill")[away].all()
    assert (layer.feedrate[away] > 10.0).all()


def test_the_arcs_cover_the_overhang(arcs):
    pts = Layer(arcs, ARC_Z).xy
    g = np.arange(-19.0, 19.01, 1.0)
    grid = np.array([(x, y) for x in g for y in g if max(abs(x), abs(y)) > 6.0])
    nearest = np.array([np.hypot(*(pts - p).T).min() for p in grid])
    assert (nearest < 1.0).mean() > 0.97, np.round(grid[nearest >= 1.0], 1)


def test_every_arc_is_laid_against_something_already_printed(arcs):
    """Each point of an arc is close to the stem's top, or to an arc printed before the one it is on."""
    layer = Layer(arcs, ARC_Z)
    arc = layer.is_role("BridgeInfill") & layer.outside(5.0 + 1.0)
    # Arcs are runs of consecutive extrusion moves.
    starts = np.nonzero(arc & np.r_[True, np.diff(layer.index) > 1])[0]
    bad = 0
    for k, s in enumerate(starts):
        end = starts[k + 1] if k + 1 < len(starts) else len(layer.xy)
        before = layer.xy[:s][arc[:s]]
        for p in layer.xy[s:end][arc[s:end]]:
            if np.abs(p).max() <= 5.0 + 1.6:
                continue
            if len(before) == 0 or np.hypot(*(before - p).T).min() > 1.6:
                bad += 1
    assert bad <= 0.01 * arc.sum(), bad


def test_layers_above_the_arcs_are_solid(arcs):
    for z in (ARC_Z + H, ARC_Z + 2 * H):
        layer = Layer(arcs, z)
        away = layer.outside(5.0 + 1.0)
        assert away.any()
        assert not layer.is_role("InternalInfill")[away].any(), z


def test_a_narrow_ledge_gets_no_arcs():
    layer = Layer(run(slab=10.8, arc_overhangs="1"), ARC_Z)
    assert not (layer.is_role("BridgeInfill") & (np.abs(layer.feedrate - 5.0) < 0.5)).any()


def test_the_same_input_gives_the_same_arcs(arcs):
    again = Layer(run(arc_overhangs="1"), ARC_Z)
    assert np.array_equal(again.xy, Layer(arcs, ARC_Z).xy)


@pytest.mark.parametrize("extra, text", [
    ({"zaa_enabled": "1"}, "Z contouring"),
    ({"spiral_mode": "1", "wall_loops": "1", "top_shell_layers": "0", "sparse_infill_density": "0%"}, "spiral vase"),
])
def test_unsupported_combinations_are_refused_with_the_reason(extra, text):
    with pytest.raises(sc.ValidationError) as caught:
        run(arc_overhangs="1", **extra)
    assert text in str(caught.value) + str(getattr(caught.value, "issues", ""))

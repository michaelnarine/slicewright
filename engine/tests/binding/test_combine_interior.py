# SPDX-License-Identifier: AGPL-3.0-only
"""Combine interior layers (patch 0022): inner walls and sparse infill printed in thick layers, the outer wall on every layer.
A real Bambu A1 mini profile (0.4 mm nozzle, 0.2 mm layers); checked on the moves the engine parses back."""
from __future__ import annotations

import numpy as np
import pytest

sc = pytest.importorskip("slicewright_engine")
from test_brick_layers import CENTRE, EPS, block, config  # noqa: E402

H = 0.2


def run(**process):
    job = sc.SliceJob()
    job.set_config(config(**process))
    v, t = block(20.0, 6.0)
    job.add_object("part", np.ascontiguousarray(v, np.float32), np.ascontiguousarray(t, np.int32))
    return job.run()


class Moves:
    def __init__(self, result):
        m, enums = result.moves, sc.enums()
        self.layer = m["layer_id"].astype(int)
        self.n = len(result.layers["z"])
        extrude = (m["type"] == enums["move_type"]["Extrude"]) & (m["mm3_per_mm"] > 0)
        inside = (10.0 - np.abs(m["position"][:, :2] - CENTRE).max(axis=1)) > 0
        role = m["role"]
        self.inner = extrude & inside & (role == enums["role"]["Perimeter"])
        self.outer = extrude & inside & (role == enums["role"]["ExternalPerimeter"])
        self.sparse = extrude & inside & (role == enums["role"]["InternalInfill"])
        self.solid = extrude & inside & np.isin(role, [enums["role"]["SolidInfill"], enums["role"]["TopSolidInfill"],
                                                       enums["role"]["BottomSurface"]])
        self.mm3 = m["mm3_per_mm"]

    def flow(self, kind, layer):
        pick = kind & (self.layer == layer)
        return float(np.median(self.mm3[pick])) if pick.any() else 0.0

    def has(self, kind, layer):
        return bool((kind & (self.layer == layer)).any())


@pytest.fixture(scope="module")
def plain():
    return Moves(run())


@pytest.fixture(scope="module")
def thick():
    return Moves(run(combine_interior="1", combine_interior_height="0.4"))


@pytest.fixture(scope="module")
def infill_only():
    return Moves(run(combine_interior="1", combine_interior_height="0.4", combine_inner_walls="0"))


def test_the_settings_exist_and_are_off_by_default():
    schema = sc.config_schema()
    for key, kind in (("combine_interior", "bool"), ("combine_interior_height", "float"), ("combine_inner_walls", "bool")):
        entry = schema[key]
        assert (entry["type"], entry["scope"], entry["preset"]) == (kind, "region", "process"), key
    c = config()
    assert (c["combine_interior"], c["combine_inner_walls"]) == ("0", "1")


def test_the_outer_wall_is_on_every_layer_with_its_usual_flow(plain, thick):
    for layer in range(thick.n):
        assert thick.has(thick.outer, layer), layer
        assert thick.flow(thick.outer, layer) == pytest.approx(plain.flow(plain.outer, layer), rel=0.01), layer


def test_the_interior_comes_every_other_layer_twice_as_thick(plain, thick):
    grouped = [layer for layer in range(thick.n) if plain.has(plain.inner, layer) and not thick.has(thick.inner, layer)]
    assert len(grouped) >= 8, grouped
    for layer in grouped:
        above = layer + 1
        assert not thick.has(thick.sparse, layer), layer
        assert thick.flow(thick.inner, above) == pytest.approx(2 * plain.flow(plain.inner, above), rel=0.02), above
        assert thick.flow(thick.sparse, above) == pytest.approx(2 * plain.flow(plain.sparse, above), rel=0.02), above
        assert above not in grouped


def test_the_layers_with_solid_infill_and_the_first_layer_print_as_usual(plain, thick):
    for layer in range(thick.n):
        if layer == 0 or plain.has(plain.solid, layer):
            assert thick.flow(thick.inner, layer) == pytest.approx(plain.flow(plain.inner, layer), rel=0.01), layer


def test_the_same_material_and_layers_and_a_shorter_print(plain, thick):
    volume = lambda m: float(np.sum(m.mm3[m.inner | m.outer | m.sparse | m.solid]))
    assert thick.n == plain.n
    assert int((thick.inner | thick.sparse).sum()) < int((plain.inner | plain.sparse).sum())
    # The moves are split differently, so compare the material by the filament the engine reports.
    mm = lambda r: r.stats["filament_per_extruder"][0]["mm"]
    plain_r, thick_r = run(), run(combine_interior="1", combine_interior_height="0.4")
    assert mm(thick_r) == pytest.approx(mm(plain_r), rel=0.02)
    assert volume(thick) > 0


def test_inner_walls_can_stay_thin(plain, infill_only):
    for layer in range(infill_only.n):
        if plain.has(plain.inner, layer):
            assert infill_only.flow(infill_only.inner, layer) == pytest.approx(plain.flow(plain.inner, layer), rel=0.01)
    assert any(plain.has(plain.sparse, layer) and not infill_only.has(infill_only.sparse, layer)
               for layer in range(plain.n))


def test_off_or_a_height_below_two_layers_changes_nothing(plain):
    short = Moves(run(combine_interior="1", combine_interior_height="0.3"))
    assert np.array_equal(short.inner, plain.inner) and np.allclose(short.mm3, plain.mm3)


@pytest.mark.parametrize("process, text", [
    ({"combine_interior_height": "0.6"}, "taller than the nozzle"),
    ({"combine_interior_height": "0.4", "brick_layers": "1"}, "brick layers"),
])
def test_refused(process, text):
    job = sc.SliceJob()
    with pytest.raises(Exception, match=text):
        job.set_config(config(combine_interior="1", **process))
        v, t = block()
        job.add_object("part", np.ascontiguousarray(v, np.float32), np.ascontiguousarray(t, np.int32))
        job.run()

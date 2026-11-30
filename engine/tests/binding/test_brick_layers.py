# SPDX-License-Identifier: AGPL-3.0-only
"""Brick layers (patch 0017): every other inner wall half a layer higher, printed after the rest of the layer, on a real
Bambu A1 mini profile. Checked on the moves the engine parses back from its own G-code."""
from __future__ import annotations

import numpy as np
import pytest

sc = pytest.importorskip("slicewright_engine")
import bbl_profiles  # noqa: E402
from test_validating_errors import box  # noqa: E402

CENTRE = 90.0
H = 0.2
EPS = 1e-3


def config(**process):
    machine = bbl_profiles.resolve("machine", "Bambu Lab A1 mini 0.4 nozzle")
    preset = bbl_profiles.resolve("process", "0.20mm Standard @BBL A1M")
    filament = bbl_profiles.resolve("filament", "Bambu PLA Basic @BBL A1M")
    preset.update({"wall_loops": "4", **process})
    report = sc.normalize_config(sc.compose_config(machine, preset, [filament]))
    assert report["errors"] == {}
    return report["config"]


def block(size=20.0, height=4.0, z0=0.0):
    return box(CENTRE, CENTRE, size, height, z0)


def stepped():
    """A 20 mm square 2 mm tall with a 10 mm square boss up to 4 mm (two overlapping shells in one object)."""
    (v1, t1), (v2, t2) = block(20.0, 2.0), block(10.0, 2.2, 1.8)
    return np.concatenate([v1, v2]), np.concatenate([t1, t2 + len(v1)])


def run(mesh, **process):
    job = sc.SliceJob()
    job.set_config(config(**process))
    job.add_object("part", np.ascontiguousarray(mesh[0], np.float32), np.ascontiguousarray(mesh[1], np.int32))
    return job.run()


class Walls:
    """The wall extrusions of a result: layer, height above the layer, depth inside the 20 mm outline, flow."""

    def __init__(self, result):
        m, enums = result.moves, sc.enums()
        self.layer = m["layer_id"].astype(int)
        self.z = m["position"][:, 2]
        self.layer_z = result.layers["z"]
        self.offset = np.round(self.z - self.layer_z[self.layer], 3)
        self.extrude = m["type"] == enums["move_type"]["Extrude"]
        self.travel = m["type"] == enums["move_type"]["Travel"]
        self.inner = self.extrude & (m["role"] == enums["role"]["Perimeter"])
        self.outer = self.extrude & (m["role"] == enums["role"]["ExternalPerimeter"])
        xy = m["position"][:, :2] - CENTRE
        self.depth = 10.0 - np.abs(xy).max(axis=1)
        self.inner &= self.depth > 0            # not the printer's purge lines, drawn outside the part
        self.outer &= self.depth > 0
        self.mm3 = m["mm3_per_mm"]
        self.n = len(self.layer_z)

    def flow(self, layer, low, high):
        """Median mm3/mm of the inner walls of ``layer`` lying between ``low`` and ``high`` mm inside the outline."""
        pick = self.inner & (self.layer == layer) & (self.depth > low) & (self.depth < high)
        assert pick.any(), (layer, low, high)
        return float(np.median(self.mm3[pick]))


# Where the three inner walls of a 0.4 mm nozzle sit (mm inside the outline).
FIRST, SECOND, THIRD = (0.35, 0.85), (0.85, 1.35), (1.35, 1.95)


@pytest.fixture(scope="module")
def plain():
    return run(block())


@pytest.fixture(scope="module")
def bricked():
    return run(block(), brick_layers="1", only_one_wall_top="0")        # four walls up to the very top


def test_the_setting_exists_is_off_by_default_and_per_object():
    entry = sc.config_schema()["brick_layers"]
    assert (entry["type"], entry["scope"], entry["preset"], entry["mode"]) == ("bool", "region", "process", "advanced")
    assert config()["brick_layers"] == "0"


def test_off_leaves_every_wall_on_its_layer(plain):
    w = Walls(plain)
    assert np.abs(w.offset[w.inner | w.outer]).max() < EPS


def test_every_other_inner_wall_is_raised_by_half_a_layer_except_on_the_top_layer(bricked):
    w = Walls(bricked)
    assert np.abs(w.offset[w.outer]).max() < EPS
    for layer in range(w.n):
        here = w.inner & (w.layer == layer)
        raised = here & (np.abs(w.offset - H / 2) < EPS)
        flat = here & (np.abs(w.offset) < EPS)
        assert int(raised.sum() + flat.sum()) == int(here.sum()), f"layer {layer}: an inner wall at another height"
        if layer == w.n - 1:
            assert not raised.any()
            continue
        assert raised.any() and flat.any(), layer
        depths = w.depth[raised]
        assert all(FIRST[0] < d < FIRST[1] or THIRD[0] < d < THIRD[1] for d in depths), (layer, depths.min(), depths.max())
        assert all(SECOND[0] < d < SECOND[1] for d in w.depth[flat]), layer


def test_the_flow_starts_at_one_and_a_half_and_ends_at_a_half(bricked):
    w = Walls(bricked)
    middle = w.n // 2
    assert w.flow(middle, *FIRST) == pytest.approx(w.flow(middle, *SECOND), rel=0.01)
    assert w.flow(0, *FIRST) == pytest.approx(1.5 * w.flow(0, *SECOND), rel=0.01)
    assert w.flow(w.n - 1, *FIRST) == pytest.approx(0.5 * w.flow(w.n - 1, *SECOND), rel=0.01)
    assert w.flow(w.n - 1, *THIRD) == pytest.approx(0.5 * w.flow(w.n - 1, *SECOND), rel=0.01)


def test_the_raised_walls_come_last_and_travels_between_them_stay_up(bricked):
    w = Walls(bricked)
    printed = w.extrude & (w.mm3 > 0)
    for layer in range(w.n - 1):
        index = np.flatnonzero(w.layer == layer)
        raised = index[printed[index] & (np.abs(w.offset[index] - H / 2) < EPS)]
        flat = index[printed[index] & (np.abs(w.offset[index]) < EPS)]
        assert raised.min() > flat.max(), f"layer {layer}: something at layer height after a raised wall"
        between = np.arange(raised.min(), raised.max() + 1)
        assert w.offset[between][w.travel[between]].min(initial=1.0) >= H / 2 - EPS, f"layer {layer}: a low travel"


def test_the_part_uses_the_same_material_and_has_the_same_layers(plain, bricked):
    mm = lambda r: r.stats["filament_per_extruder"][0]["mm"]
    assert mm(bricked) == pytest.approx(mm(plain), rel=0.02)
    assert np.allclose(bricked.layers["z"], plain.layers["z"], atol=EPS)


def test_the_gcode_prints_nothing_below_its_layer(bricked):
    w = Walls(bricked)
    assert w.offset[w.extrude].min() >= -EPS and w.offset[w.extrude].max() <= H / 2 + EPS


def test_a_wall_under_a_one_wall_top_surface_ends_flat():
    """Orca's default prints one wall on top surfaces: the inner walls end a layer earlier and must end level there."""
    w = Walls(run(block(), brick_layers="1"))
    last = w.n - 2
    here = w.inner & (w.layer == last)
    assert here.any() and np.abs(w.offset[here]).max() < EPS
    assert w.flow(last, *FIRST) == pytest.approx(0.5 * w.flow(last, *SECOND), rel=0.01)


def test_a_wall_that_ends_part_way_up_finishes_flat_with_half_the_flow():
    w = Walls(run(stepped(), brick_layers="1", only_one_wall_top="0"))
    step = int(np.argmin(np.abs(w.layer_z - 2.0)))                   # the last layer of the wide base
    outer_ring = w.inner & (w.layer == step) & (w.depth < FIRST[1])
    assert outer_ring.any() and np.abs(w.offset[outer_ring]).max() < EPS
    assert w.flow(step, *FIRST) == pytest.approx(0.5 * w.flow(step, *SECOND), rel=0.01)
    below = w.inner & (w.layer == step - 1) & (w.depth < FIRST[1])
    assert np.abs(w.offset[below] - H / 2).max() < EPS


def test_with_two_walls_the_one_inner_wall_is_raised():
    w = Walls(run(block(), brick_layers="1", wall_loops="2"))
    middle = w.inner & (w.layer == w.n // 2)
    assert middle.any() and np.abs(w.offset[middle] - H / 2).max() < EPS


@pytest.mark.parametrize("extra, text", [
    ({"zaa_enabled": "1"}, "Z contouring"),
    ({"wall_generator": "arachne"}, "classic wall generator"),
    ({"spiral_mode": "1", "wall_loops": "1", "top_shell_layers": "0", "sparse_infill_density": "0%"}, "spiral vase"),
])
def test_unsupported_combinations_are_refused_with_the_reason(extra, text):
    with pytest.raises(sc.ValidationError) as caught:
        run(block(), brick_layers="1", **extra)
    assert text in str(caught.value) + str(getattr(caught.value, "issues", ""))

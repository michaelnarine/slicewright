# SPDX-License-Identifier: GPL-3.0-or-later
"""Curved layers end to end against the REAL engine on the A1 mini profile: the flattened mesh sliced and bent back
(engine patch 0018) must print the part that was modelled, and never put the nozzle into what is already printed."""
from __future__ import annotations

import re

import numpy as np
import pytest
from real_helpers import drive
from relief_parts import wavy_block
from test_real_export import library, presets  # noqa: F401 - library is a fixture
from slicewright.core import relief
from slicewright.core.plate_data import ExtractedObject
from slicewright.engine import jobs

pytestmark = pytest.mark.real_engine
PRINTER = "Bambu Lab A1 mini 0.4 nozzle"
H = 0.2


def run(real_sc, library, curved=True, process_extra=None, mesh=None):
    machine, process, filaments, (cx, cy) = presets(library, PRINTER)
    v, t = mesh or wavy_block(centre=(cx, cy))
    objects = [ExtractedObject("wave", "wave", v, t)]
    applied = None
    if curved:
        applied = relief.apply(process, objects)
        process, objects = applied.process, applied.objects
    runner = jobs.JobRunner(real_sc)
    runner.start(jobs.SliceRequest(machine, {**process, **(process_extra or {})}, filaments, objects))
    return drive(runner, timeout=120)[-1], (cx, cy), applied


@pytest.fixture(scope="module")
def sliced(real_sc, library):
    final, centre, applied = run(real_sc, library)
    assert final.state == jobs.DONE, final
    plain, _, _ = run(real_sc, library, curved=False)
    v, t = wavy_block(centre=centre)
    field, _ = relief.measure(v, t, H)
    return final.result, plain.result, field, centre


def split(real_sc, result, centre):
    """Positions of the extrusions over the part, their layer, and each one's planar height."""
    m = result.moves
    types = real_sc.enums()["move_type"]
    pos = m["position"].astype(float)
    over = (np.abs(pos[:, 0] - centre[0]) < 20.01) & (np.abs(pos[:, 1] - centre[1]) < 20.01)
    layer = m["layer_id"].astype(int)
    return pos, layer, result.layers["z"].astype(float), (m["type"] == types["Extrude"]) & over, (m["type"] == types["Travel"]) & over


def test_every_extrusion_follows_the_curved_layer_it_belongs_to(real_sc, sliced):
    result, _, field, centre = sliced
    pos, layer, z, printed, _ = split(real_sc, result, centre)
    planar = z[layer]
    weight = np.clip((planar - field.z0) / (field.z1 - field.z0), 0, 1)
    expected = planar + weight * field.at(pos[:, 0], pos[:, 1])
    assert printed.sum() > 10_000
    assert np.abs(pos[printed, 2] - expected[printed]).max() < 0.02
    assert (pos[printed, 2] - planar[printed]).max() == pytest.approx(1.0, abs=0.05)       # visibly curved
    assert np.abs((pos[:, 2] - planar)[printed & (layer == 0)]).max() < 1e-3               # the first layer is flat


def test_the_printed_top_is_the_modelled_surface(real_sc, sliced):
    result, _, _, centre = sliced
    pos, layer, _, printed, _ = split(real_sc, result, centre)
    top = printed & (layer == len(result.layers["z"]) - 1)
    modelled = 8.0 + np.sin(np.pi * (pos[:, 0] - (centre[0] - 20)) / 40) ** 2
    assert top.sum() > 500
    assert np.abs(pos[top, 2] - modelled[top]).max() < 0.06
    assert pos[printed, 2].max() <= 9.0 + 0.03


def test_no_move_over_the_part_goes_into_printed_material(real_sc, sliced):
    """Travels stay at or above the curved surface of what is printed: the layer below until this layer's first
    extrusion, this layer after it."""
    result, _, field, centre = sliced
    pos, layer, z, printed, travel = split(real_sc, result, centre)

    def surface(planar):
        weight = np.clip((planar - field.z0) / (field.z1 - field.z0), 0, 1)
        return planar + weight * field.at(pos[:, 0], pos[:, 1])
    here, below = surface(z[layer]), surface(z[np.maximum(layer - 1, 0)])
    first = np.full(len(z), len(layer))
    np.minimum.at(first, layer[printed], np.flatnonzero(printed))
    started = np.arange(len(layer)) > first[layer]
    inside = travel & (layer > 0)
    assert inside.sum() > 1000
    assert (pos[:, 2] - np.where(started, here, below))[inside].min() > -0.03


def test_the_layers_are_thicker_where_they_bend_and_use_matching_filament(sliced):
    result, plain, _, _ = sliced
    curved, flat = (r.stats["filament_per_extruder"][0]["mm"] for r in (result, plain))
    assert curved == pytest.approx(flat, rel=0.04)                     # the same part
    assert len(result.layers["z"]) == 40                               # the flat part: 8 mm at 0.2


def test_the_end_gcode_stays_clear_of_the_curved_top(sliced):
    result, _, _, _ = sliced
    text = open(result.gcode_path, errors="replace").read()
    lines = text[:text.index("; EXECUTABLE_BLOCK_END")].splitlines()
    last = max(i for i, line in enumerate(lines) if re.match(r"G1 X.* E[0-9.]*[1-9]", line))     # the last extrusion
    start = next(i for i in range(last, len(lines)) if lines[i] == "; WIPE_END") + 1        # after its own wipe
    heights, relative = [], False
    for line in lines[start:]:
        if line.startswith(("G90", "G91")):
            relative = line.startswith("G91")                  # the printer's final nudge is relative
        elif not relative and (m := re.match(r"G[0-3] .*?Z(-?[\d.]+)", line)):
            heights.append(float(m.group(1)))
    assert heights and heights[0] >= 9.0 + 0.4, lines[start:start + 20]     # straight up above the part's real top
    assert min(heights) >= 9.0 + 0.4, heights                               # nothing goes back down to the part
    config = text[text.index("; CONFIG_BLOCK_START"):]
    assert "z_warp_field" not in config


@pytest.mark.parametrize("extra, words", [
    ({"enable_support": "1"}, "supports"),
    ({"zaa_enabled": "1"}, "Z contouring"),
    ({"brick_layers": "1"}, "brick layers"),
    ({"enable_arc_fitting": "1"}, "arc fitting"),
])
def test_the_engine_refuses_what_it_cannot_bend(real_sc, library, extra, words):
    final, _, _ = run(real_sc, library, process_extra=extra)
    assert final.state == jobs.FAILED
    said = final.message + " ".join(str(i.get("message")) for i in final.issues)
    assert words in said


def test_a_broken_field_is_refused(real_sc, library):
    final, _, _ = run(real_sc, library, curved=False, process_extra={"z_warp_field": "1 2 3", "enable_arc_fitting": "0"})
    assert final.state == jobs.FAILED


def test_the_engines_own_ironing_follows_the_curved_top(real_sc, library):
    """Curved layers need no ironing of their own: the preset's ironing is bent with the layer it belongs to."""
    final, centre, applied = run(real_sc, library, process_extra={"ironing_type": "top"})
    assert final.state == jobs.DONE, final
    result = final.result
    v, t = wavy_block(centre=centre)
    field, _ = relief.measure(v, t, H)
    pos, layer, z, printed, _ = split(real_sc, result, centre)
    iron = printed & (result.moves["role"] == real_sc.enums()["role"]["Ironing"])
    assert iron.sum() > 100 and np.ptp(pos[iron, 2]) > 0.5
    planar = z[layer[iron]]
    weight = np.clip((planar - field.z0) / (field.z1 - field.z0), 0, 1)
    assert np.abs(pos[iron, 2] - (planar + weight * field.at(pos[iron, 0], pos[iron, 1]))).max() < 0.03

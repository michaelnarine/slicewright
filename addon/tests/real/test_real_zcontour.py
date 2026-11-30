# SPDX-License-Identifier: GPL-3.0-or-later
"""Z contouring through the add-on's job runner against the REAL engine: the Preview's "Z offset" view shows where it
acts, and the pre-slice check refuses exactly what the engine would."""
import numpy as np
import pytest
from real_helpers import drive, request
from test_real_export import library, presets  # noqa: F401 - library is a fixture
from test_real_overrides import _ramp
from slicewright.core import preview_data as pd
from slicewright.core import zcontour
from slicewright.engine import jobs

pytestmark = pytest.mark.real_engine


def _run(runner, **overrides):
    ramp = _ramp("ramp", 128.0)                           # a top rising 4 mm over 40 mm: about 6 degrees
    ramp.config_overrides = dict(overrides)
    runner.start(request(objects=[ramp]))
    return drive(runner)[-1]


@pytest.mark.parametrize("printer", ["Bambu Lab A1 mini 0.4 nozzle", "Bambu Lab P2S 0.4 nozzle"])
def test_the_z_offset_view_is_zero_on_flat_layers_and_stays_inside_a_layer_with_contouring(real_sc, library, printer):
    """On the owner's printers (Bambu G-code dialect), whose layer Z stays nominal."""
    machine, process, filaments, (cx, cy) = presets(library, printer)
    extrude = real_sc.enums()["move_type"]["Extrude"]
    results = {}
    for switch in ("0", "1"):
        runner = jobs.JobRunner(real_sc)
        ramp = _ramp("ramp", cx)
        ramp.vertices[:, 1] += cy - 128.0                    # the helper centres y at 128
        runner.start(jobs.SliceRequest(machine, {**process, "zaa_enabled": switch}, filaments, [ramp]))
        final = drive(runner, timeout=120)[-1]
        assert final.state == jobs.DONE, final
        results[switch] = final.result
    flat, contoured = (pd.view_scalar(r.moves, r.layers, "z_offset")[r.moves["type"] == extrude]
                       for r in (results["0"], results["1"]))
    assert np.abs(flat).max() == 0
    assert -0.2 <= contoured.min() < -0.05                   # lowered by well over the minimum Z height
    assert 0.02 < contoured.max() <= 0.05 + 1e-6             # raised by at most the minimum Z height
    assert len(results["1"].layers["z"]) == len(results["0"].layers["z"])


def test_a_minimum_z_above_the_layer_height_is_refused_with_the_setting_named(runner):
    final = _run(runner, zaa_enabled="1", zaa_min_z="0.25")
    assert final.state == jobs.FAILED and final.error.kind == "ConfigError"
    assert final.error.opt_key == "zaa_min_z" and final.error.object_name == "ramp"
    assert "layer height" in final.message
    assert [i["code"] for i in final.issues if i["level"] == "error"] == [zcontour.REFUSED]


def test_the_engine_still_accepts_what_the_check_lets_through(runner):
    final = _run(runner, zaa_enabled="1", zaa_min_z="0.2")        # the layer height itself
    assert final.state == jobs.DONE
    assert zcontour.WEAK in [i["code"] for i in final.issues]

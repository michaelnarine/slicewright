# SPDX-License-Identifier: AGPL-3.0-only
"""Lattice supports (patch 0023): support_style "lattice" builds posts on a grid, diagonal braces and thin tips on the
organic tree pipeline. A tee (10 mm stem, 40 mm slab on top) on a real Bambu A1 mini profile; checked on the moves the
engine parses back from its own G-code. The post grid is centred on the object."""
from __future__ import annotations

import numpy as np
import pytest

sc = pytest.importorskip("slicewright_engine")
from test_brick_layers import CENTRE, EPS, config  # noqa: E402
from test_validating_errors import box  # noqa: E402

SPACING = 6.0
LATTICE = {"enable_support": "1", "support_type": "tree(auto)", "support_style": "lattice"}


def tee(stem=10.0):
    v1, t1 = box(CENTRE, CENTRE, size=10.0, height=stem)
    v2, t2 = box(CENTRE, CENTRE, size=40.0, height=5.0, z0=stem)
    return np.ascontiguousarray(np.vstack([v1, v2])), np.ascontiguousarray(np.vstack([t1, t2 + len(v1)]).astype(np.int32))


def run(stem=10.0, **process):
    job = sc.SliceJob()
    job.set_config(config(**{**LATTICE, **process}))
    v, t = tee(stem)
    job.add_object("tee", v, t)
    return job.run()


class Support:
    def __init__(self, result):
        m, enums = result.moves, sc.enums()
        extrude = (m["type"] == enums["move_type"]["Extrude"]) & (m["mm3_per_mm"] > 0)
        roles = [enums["role"][k] for k in ("SupportMaterial", "SupportMaterialInterface") if k in enums["role"]]
        self.pick = extrude & np.isin(m["role"], roles)
        self.xyz = m["position"][self.pick].astype(float)
        self.result = result

    def at(self, z, tol=0.11):
        return self.xyz[np.abs(self.xyz[:, 2] - z) < tol]


@pytest.fixture(scope="module")
def crossed():
    return Support(run())


@pytest.fixture(scope="module")
def tall():
    return Support(run(stem=25.0))


@pytest.fixture(scope="module")
def tall_unbraced():
    return Support(run(stem=25.0, lattice_bracing="none"))


def test_the_settings_exist_per_object_with_their_defaults():
    schema = sc.config_schema()
    for key, kind in (("lattice_spacing", "float"), ("lattice_tip_spacing", "float"), ("lattice_max_angle", "float"), ("lattice_post_diameter", "float"),
                      ("lattice_strut_diameter", "float"), ("lattice_tip_diameter", "float"),
                      ("lattice_bracing", "enum"), ("lattice_base_diameter", "float"), ("lattice_base_height", "float")):
        entry = schema[key]
        assert (entry["type"], entry["scope"], entry["preset"]) == (kind, "object", "process"), key
    assert "lattice" in [e["value"] for e in schema["support_style"]["enum"]]
    c = config()
    assert (c["lattice_spacing"], c["lattice_max_angle"], c["lattice_bracing"]) == ("6", "40", "x")


def test_the_slab_gets_supports(crossed):
    assert len(crossed.xyz) > 100
    under = crossed.xyz[crossed.xyz[:, 2] < 10.0]
    assert (np.abs(under[:, :2] - CENTRE).max(axis=1) > 5.0).all()


def test_no_support_inside_or_against_the_stem(crossed):
    stem = crossed.xyz[crossed.xyz[:, 2] < 10.0]
    assert (np.abs(stem[:, :2] - CENTRE).max(axis=1) > 5.0 + 0.2).all()


def test_the_top_gap_holds(crossed):
    gap = float(config()["support_top_z_distance"])
    under = crossed.xyz[crossed.xyz[:, 2] < 10.0 + EPS]
    assert under[:, 2].max() <= 10.0 - gap + EPS


def test_every_grid_node_under_the_slab_away_from_the_stem_has_a_post_with_a_foot(crossed):
    pts = crossed.at(0.4)[:, :2] - CENTRE
    foot = 0.5 * float(config()["lattice_base_diameter"])
    for i in range(-3, 4):
        for j in range(-3, 4):
            node = np.array([i, j]) * SPACING
            if max(abs(node)) <= 5.0 + foot + 1.0:
                continue
            near = np.hypot(*(pts - node).T)
            assert (near <= foot + 0.5).any(), node
            ring = near[near <= foot + 0.5]
            assert ring.max() >= foot - 0.6, node   # the foot is wider than the post


def test_tips_are_spaced_out(crossed):
    """Just under the slab the tips are separate islands, not a mat."""
    top = crossed.xyz[crossed.xyz[:, 2] < 10.0]
    z = top[:, 2].max()
    layer = crossed.at(z, 0.01)
    cells = {tuple(c) for c in np.floor((layer[:, :2] - CENTRE) / 1.0).astype(int)}
    assert len(cells) < 0.6 * 40 * 40


def test_tall_supports_get_braces(tall, tall_unbraced):
    assert len(tall_unbraced.xyz) > 0
    assert len(tall_unbraced.xyz) < len(tall.xyz)
    # Between two posts in a row, halfway up a bay, a brace crosses the gap.
    mid = tall.at(12.0)[:, :2] - CENTRE
    between = (np.abs(mid[:, 1] - 2 * SPACING) < 1.0) & (np.abs(np.abs(mid[:, 0]) - 1.5 * SPACING) < 2.0)
    assert between.any()


def test_the_same_input_gives_the_same_supports(crossed):
    again = Support(run())
    assert np.array_equal(again.xyz, crossed.xyz)


def test_a_tip_thinner_than_a_line_is_refused():
    job = sc.SliceJob()
    job.set_config(config(**LATTICE, lattice_tip_diameter="0.2"))
    v, t = tee()
    job.add_object("tee", v, t)
    errors = [i for i in job.validate() if i["level"] == "error"]
    assert [i["opt_key"] for i in errors] == ["lattice_tip_diameter"]

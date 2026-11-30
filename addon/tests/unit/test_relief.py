# SPDX-License-Identifier: GPL-3.0-or-later
"""Curved layers (``core/relief.py``): measuring a curved top, flattening the mesh, and bending it back."""
from __future__ import annotations

from collections import Counter

import numpy as np
import pytest

from relief_parts import wavy_block
from slicewright.core import relief
from slicewright.core.plate_data import ExtractedObject


def edge_uses(triangles):
    return Counter(tuple(sorted((int(t[i]), int(t[(i + 1) % 3])))) for t in triangles for i in range(3))


def top_surface(x, y):
    return 8.0 + 1.0 * np.sin(np.pi * (x - 60) / 40) ** 2


def test_the_field_measures_the_top_above_its_lowest_point():
    v, t = wavy_block()
    field, slope = relief.measure(v, t, 0.2)
    assert field.z0 == 0.2 and field.z1 == pytest.approx(8.0, abs=0.01)
    assert field.rise == pytest.approx(1.0, abs=0.02)
    assert 3.0 < slope < 6.0                                          # a 1 mm wave over 40 mm: 4.5 degrees
    x, y = np.array([80.0, 70.0, 60.0]), np.array([90.0, 90.0, 90.0])
    assert np.allclose(field.at(x, y), top_surface(x, y) - 8.0, atol=0.02)
    assert field.at(np.array([0.0]), np.array([0.0]))[0] == 0.0       # far off the part: nothing
    assert field.at(np.array([58.0]), np.array([90.0]))[0] == pytest.approx(field.at(np.array([60.0]), np.array([90.0]))[0], abs=0.01)


def test_subdividing_keeps_the_mesh_closed_with_short_edges_and_remembers_parents():
    v, t = wavy_block()
    verts, tris, parent = relief.subdivide(v, t)
    assert set(edge_uses(tris).values()) == {2}
    for tri in tris:
        for i in range(3):
            a, b = verts[tri[i]], verts[tri[(i + 1) % 3]]
            assert np.hypot(*(a - b)[:2]) <= relief.MAX_EDGE + 1e-4
    assert len(parent) == len(tris) and parent.min() == 0 and parent.max() == len(t) - 1

    def volume(vs, ts):
        a, b, c = (vs[ts[:, k]].astype(float) for k in range(3))
        return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6)
    assert volume(verts, tris) == pytest.approx(volume(v, t), rel=1e-5)


def test_flattening_gives_a_flat_top_and_bending_undoes_it():
    v, t = wavy_block()
    field, _ = relief.measure(v, t, 0.2)
    verts, tris, _ = relief.subdivide(v, t)
    flat = relief.flatten(verts, field)
    assert np.array_equal(flat[:, :2], verts[:, :2])
    top = verts[:, 2] > 7.9
    assert np.abs(flat[top, 2] - field.z1).max() < 0.03
    assert np.abs(flat[verts[:, 2] < 1e-3, 2]).max() == 0
    assert np.allclose(relief.bend(flat, field), verts, atol=1e-4)


def test_apply_replaces_the_object_and_sets_the_engine_keys():
    v, t = wavy_block()
    paint = np.arange(len(t), dtype=np.uint8)
    ob = ExtractedObject("wave", "wave", v, t, face_seam=paint)
    done = relief.apply({"initial_layer_print_height": "0.2", "enable_arc_fitting": "1"}, [ob])
    (flat,) = done.objects
    assert flat.name == "wave" and len(flat.triangles) > len(t) and len(flat.face_seam) == len(flat.triangles)
    assert done.process["enable_arc_fitting"] == "0" and done.process[relief.KEY].split()[5] == "0.2000"
    assert done.rise == pytest.approx(1.0, abs=0.02) and "not print tested" in done.note.lower()
    nx, ny = (int(s) for s in done.process[relief.KEY].split()[3:5])
    assert len(done.process[relief.KEY].split()) == 7 + nx * ny
    assert np.array_equal(ob.vertices, v)                             # the plate's object is left alone


@pytest.mark.parametrize("kwargs, words", [
    (dict(amplitude=0.0), "flat"),
    (dict(amplitude=4.0), "too steep"),
    (dict(base=1.5), "base is too thin"),
    (dict(z=1.0), "stand on the bed"),
])
def test_parts_it_cannot_do_are_refused_in_words(kwargs, words):
    v, t = wavy_block(**kwargs)
    with pytest.raises(relief.ReliefError, match=words):
        relief.measure(v, t, 0.2)


def test_only_one_object():
    v, t = wavy_block()
    two = [ExtractedObject("a", "a", v, t), ExtractedObject("b", "b", v, t)]
    with pytest.raises(relief.ReliefError, match="exactly one object"):
        relief.apply({}, two)

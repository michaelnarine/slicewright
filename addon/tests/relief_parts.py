# SPDX-License-Identifier: GPL-3.0-or-later
"""Test parts for curved layers (a module of its own, shared by the unit and real-engine tests)."""
from __future__ import annotations

import numpy as np


def wavy_block(base: float = 8.0, amplitude: float = 1.0, size: float = 40.0, centre=(80.0, 90.0), n: int = 40,
               z: float = 0.0):
    """A closed square block whose top rises ``amplitude`` mm in one smooth wave across x, from ``base`` at both
    edges. Returns (vertices float32, triangles int32)."""
    x0, y0 = centre[0] - size / 2, centre[1] - size / 2
    xs = np.linspace(x0, x0 + size, n + 1)
    heights = base + amplitude * np.sin(np.pi * (xs - x0) / size) ** 2
    verts = []
    for y in (y0, y0 + size):
        verts += [(x, y, z) for x in xs] + [(x, y, z + h) for x, h in zip(xs, heights)]
    row = n + 1

    def at(side, top, i):
        return side * 2 * row + top * row + i
    tris = []
    for i in range(n):
        for a, b, c, d in (
                (at(0, 0, i), at(0, 0, i + 1), at(0, 1, i + 1), at(0, 1, i)),      # front (y0), facing -y
                (at(1, 0, i + 1), at(1, 0, i), at(1, 1, i), at(1, 1, i + 1)),      # back, facing +y
                (at(0, 1, i), at(0, 1, i + 1), at(1, 1, i + 1), at(1, 1, i)),      # top
                (at(0, 0, i + 1), at(0, 0, i), at(1, 0, i), at(1, 0, i + 1))):     # bottom
            tris += [(a, b, c), (a, c, d)]
    for a, b, c, d in ((at(1, 0, 0), at(0, 0, 0), at(0, 1, 0), at(1, 1, 0)),
                       (at(0, 0, n), at(1, 0, n), at(1, 1, n), at(0, 1, n))):
        tris += [(a, b, c), (a, c, d)]
    return np.array(verts, np.float32), np.array(tris, np.int32)


def hemisphere(radius: float = 25.0, centre=(128.0, 128.0), rings: int = 90, sides: int = 180):
    """A closed hemisphere standing on the bed. Returns (vertices float32, triangles int32)."""
    cx, cy = centre
    verts = [(cx, cy, radius)]
    for i in range(1, rings + 1):
        a = 0.5 * np.pi * i / rings
        r, z = radius * np.sin(a), radius * np.cos(a) if i < rings else 0.0
        verts += [(cx + r * np.cos(2 * np.pi * k / sides), cy + r * np.sin(2 * np.pi * k / sides), z)
                  for k in range(sides)]

    def ring(i, k):
        return 1 + (i - 1) * sides + k % sides
    tris = [(0, ring(1, k), ring(1, k + 1)) for k in range(sides)]
    for i in range(1, rings):
        for k in range(sides):
            tris += [(ring(i, k), ring(i + 1, k), ring(i + 1, k + 1)), (ring(i, k), ring(i + 1, k + 1), ring(i, k + 1))]
    low = [ring(rings, k) for k in reversed(range(sides))]
    tris += [(low[0], low[k], low[k + 1]) for k in range(1, sides - 1)]
    return np.array(verts, np.float32), np.array(tris, np.int32)

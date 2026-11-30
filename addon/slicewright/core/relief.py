# SPDX-License-Identifier: GPL-3.0-or-later
"""Curved layers (experimental relief): press a part's curved top flat before slicing. No ``bpy``.

The part is sliced flat and the engine bends the toolpaths back (engine patch 0018, config key ``z_warp_field``). Here
we measure the top: ``f(x, y)`` = how far the top surface stands above its lowest point, on a grid over the bed. A
planar point ``z'`` ends up at ``z = z' + w(z') * f(x, y)``, with ``w`` rising from 0 at the first layer to 1 at the
flat part's top, so the first layer stays flat and the top layer follows the model's surface. :func:`flatten` applies
the inverse to the mesh. Both sides read the same grid the same way (bilinear), so they cancel.

Limits of this prototype: one object standing on the bed, a gently curved top (:data:`MAX_SLOPE_DEG`: the toolhead has
not been measured), and a base at least twice as tall as the relief, so no layer is stretched beyond 1.5 times.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np

MAX_SLOPE_DEG = 10.0
SLOPE_TOLERANCE_DEG = 0.5        # a surface modelled at the limit measures a little over it on the grid
GRID_STEP = 1.0                  # mm between height field nodes
PADDING = 12                     # grid nodes beyond the part on each side
FALLOFF = 10.0                   # mm over which the field fades to nothing outside the part
MAX_EDGE = 1.5                   # mm: longest horizontal edge left in the flattened mesh
MIN_RISE = 0.2                   # mm: less than this and there is nothing to bend
ON_BED = 0.05                    # mm
MAX_NODES = 250_000
MAX_TRIANGLES = 400_000
KEY = "z_warp_field"


class ReliefError(ValueError):
    """Why a part cannot be sliced with curved layers, in words for the user."""


@dataclass(frozen=True)
class Field:
    x0: float
    y0: float
    step: float
    values: np.ndarray           # (ny, nx) rises in mm
    z0: float                    # planar height where the bend starts
    z1: float                    # planar height of full strength: the flattened part's top

    @property
    def rise(self) -> float:
        return float(self.values.max())

    def at(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        """The rise at points, bilinear between nodes and 0 off the grid (as the engine reads it)."""
        ny, nx = self.values.shape
        u, v = (np.asarray(x) - self.x0) / self.step, (np.asarray(y) - self.y0) / self.step
        inside = (u >= 0) & (v >= 0) & (u <= nx - 1) & (v <= ny - 1)
        i = np.clip(u.astype(int), 0, nx - 2)
        j = np.clip(v.astype(int), 0, ny - 2)
        a, b = u - i, v - j
        f = self.values
        out = ((1 - b) * ((1 - a) * f[j, i] + a * f[j, i + 1]) + b * ((1 - a) * f[j + 1, i] + a * f[j + 1, i + 1]))
        return np.where(inside, out, 0.0)

    def text(self) -> str:
        """The engine's ``z_warp_field``."""
        ny, nx = self.values.shape
        head = f"{self.x0:.4f} {self.y0:.4f} {self.step:.4f} {nx} {ny} {self.z0:.4f} {self.z1:.4f}"
        return head + " " + " ".join(f"{v:.4f}" for v in self.values.ravel())


def _top_heights(vertices: np.ndarray, triangles: np.ndarray, x0: float, y0: float, nx: int, ny: int,
                 step: float = GRID_STEP) -> np.ndarray:
    """The highest upward-facing surface over each node; NaN where there is none."""
    top = np.full((ny, nx), -np.inf)
    corners = vertices[triangles].astype(np.float64)
    a, b, c = corners[:, 0], corners[:, 1], corners[:, 2]
    area = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (c[:, 0] - a[:, 0]) * (b[:, 1] - a[:, 1])
    for t in np.flatnonzero(area > 1e-9):                 # counter-clockwise from above: faces up
        tri = corners[t]
        lo, hi = tri[:, :2].min(axis=0), tri[:, :2].max(axis=0)
        i0, i1 = max(int(math.ceil((lo[0] - x0) / step - 1e-6)), 0), min(int((hi[0] - x0) / step + 1e-6), nx - 1)
        j0, j1 = max(int(math.ceil((lo[1] - y0) / step - 1e-6)), 0), min(int((hi[1] - y0) / step + 1e-6), ny - 1)
        if i1 < i0 or j1 < j0:
            continue
        gx, gy = np.meshgrid(x0 + step * np.arange(i0, i1 + 1), y0 + step * np.arange(j0, j1 + 1))
        (ax, ay, az), (bx, by, bz), (cx, cy, cz) = tri
        wb = ((gx - ax) * (cy - ay) - (cx - ax) * (gy - ay)) / area[t]
        wc = ((bx - ax) * (gy - ay) - (gx - ax) * (by - ay)) / area[t]
        wa = 1.0 - wb - wc
        hit = (wa >= -1e-5) & (wb >= -1e-5) & (wc >= -1e-5)
        window = top[j0:j1 + 1, i0:i1 + 1]
        window[hit] = np.maximum(window[hit], (wa * az + wb * bz + wc * cz)[hit])
    return np.where(np.isfinite(top), top, np.nan)


def _spread(values: np.ndarray, covered: np.ndarray) -> np.ndarray:
    """Give every node off the part the nearest rim value, fading to 0 over :data:`FALLOFF`."""
    inner = np.zeros_like(covered)
    inner[1:-1, 1:-1] = (covered[1:-1, 1:-1] & covered[:-2, 1:-1] & covered[2:, 1:-1]
                         & covered[1:-1, :-2] & covered[1:-1, 2:])
    rim = np.argwhere(covered & ~inner)
    out = np.argwhere(~covered)
    result = np.where(covered, values, 0.0)
    for start in range(0, len(out), 4096):
        part = out[start:start + 4096]
        d2 = ((part[:, None, :] - rim[None, :, :]) ** 2).sum(axis=2)
        nearest = d2.argmin(axis=1)
        distance = np.sqrt(d2[np.arange(len(part)), nearest]) * GRID_STEP
        fade = np.clip(1.0 - np.maximum(distance - 1.5 * GRID_STEP, 0.0) / FALLOFF, 0.0, 1.0)
        result[part[:, 0], part[:, 1]] = values[rim[nearest, 0], rim[nearest, 1]] * fade
    return result


def measure(vertices: np.ndarray, triangles: np.ndarray, first_layer: float) -> tuple[Field, float]:
    """``(field, steepest slope in degrees)`` of the part's top. Raises :class:`ReliefError`."""
    if abs(float(vertices[:, 2].min())) > ON_BED:
        raise ReliefError("the part must stand on the bed (use Drop to bed)")
    low, high = vertices[:, :2].min(axis=0), vertices[:, :2].max(axis=0)
    x0, y0 = float(low[0]) - PADDING * GRID_STEP, float(low[1]) - PADDING * GRID_STEP
    nx, ny = (int(math.ceil((float(high[k] - low[k])) / GRID_STEP)) + 2 * PADDING + 1 for k in (0, 1))
    if nx * ny > MAX_NODES:
        raise ReliefError("the part is too wide for curved layers")
    top = _top_heights(vertices, triangles, x0, y0, nx, ny)
    covered = np.isfinite(top)
    if covered.sum() < 4:
        raise ReliefError("the part has no top surface to follow")
    base = float(top[covered].min())
    rise = np.where(covered, top - base, 0.0)
    gy = np.where(covered[1:, :] & covered[:-1, :], rise[1:, :] - rise[:-1, :], 0.0) / GRID_STEP
    gx = np.where(covered[:, 1:] & covered[:, :-1], rise[:, 1:] - rise[:, :-1], 0.0) / GRID_STEP
    steepest = np.hypot(gx[:-1, :], gy[:, :-1])              # both differences of each cell's corner
    slope = math.degrees(math.atan(max(float(steepest.max()), float(np.abs(gx).max()), float(np.abs(gy).max()))))
    highest = float(rise.max())
    if highest < MIN_RISE:
        raise ReliefError("the part's top is flat: there is nothing to bend the layers around")
    if slope > MAX_SLOPE_DEG + SLOPE_TOLERANCE_DEG:
        raise ReliefError(f"the top surface is too steep: {slope:.1f} degrees, the limit is {MAX_SLOPE_DEG:g} "
                          "(steps and ledges count as steep)")
    if base - first_layer < 2.0 * highest:
        raise ReliefError(f"the base is too thin for this relief: the lowest point of the top is {base:.2f} mm up and "
                          f"the relief is {highest:.2f} mm; make it at least {first_layer + 2 * highest:.2f} mm")
    return Field(x0, y0, GRID_STEP, _spread(rise, covered), float(first_layer), base), slope


def subdivide(vertices: np.ndarray, triangles: np.ndarray, limit: float = MAX_EDGE):
    """``(vertices, triangles, parent)`` with no edge longer than ``limit`` in XY, watertight where the input was:
    every long edge is halved in both triangles that share it. ``parent[k]`` is the input triangle of triangle k."""
    points = [tuple(p) for p in vertices.astype(np.float64)]
    faces = [tuple(int(i) for i in t) for t in triangles]
    parents = list(range(len(faces)))
    middles: dict[tuple[int, int], int] = {}

    def long(i: int, j: int) -> bool:
        return math.hypot(points[i][0] - points[j][0], points[i][1] - points[j][1]) > limit

    def middle(i: int, j: int) -> int:
        key = (i, j) if i < j else (j, i)
        if key not in middles:
            middles[key] = len(points)
            points.append(tuple((points[i][k] + points[j][k]) / 2 for k in range(3)))
        return middles[key]

    changed = True
    while changed:
        changed = False
        new_faces, new_parents = [], []
        for (a, b, c), parent in zip(faces, parents):
            marks = (long(a, b), long(b, c), long(c, a))
            if not any(marks):
                new_faces.append((a, b, c))
                new_parents.append(parent)
                continue
            changed = True
            if all(marks):
                ab, bc, ca = middle(a, b), middle(b, c), middle(c, a)
                children = [(a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca)]
            else:
                # Turn the triangle so that a-b is marked and, with two marks, b-c is the other.
                if marks[1] and not marks[0]:
                    a, b, c, marks = b, c, a, (marks[1], marks[2], marks[0])
                elif marks[2] and not marks[1]:
                    a, b, c, marks = c, a, b, (marks[2], marks[0], marks[1])
                ab = middle(a, b)
                if marks[1]:
                    bc = middle(b, c)
                    children = [(ab, b, bc), (a, ab, bc), (a, bc, c)]
                else:
                    children = [(a, ab, c), (ab, b, c)]
            new_faces += children
            new_parents += [parent] * len(children)
        faces, parents = new_faces, new_parents
        if len(faces) > MAX_TRIANGLES:
            raise ReliefError("the part is too detailed or too large for curved layers")
    return (np.array(points, np.float32), np.array(faces, np.int32), np.array(parents, np.int64))


def flatten(vertices: np.ndarray, field: Field) -> np.ndarray:
    """The planar mesh: each height ``z`` goes to the ``z'`` with ``z' + w(z') * f = z``."""
    x, y, z = (vertices[:, k].astype(np.float64) for k in range(3))
    f = field.at(x, y)
    height = field.z1 - field.z0
    ramp = (z + field.z0 * f / height) / (1.0 + f / height)
    flat = np.where(z <= field.z0, z, np.where(z >= field.z1 + f, z - f, ramp))
    out = vertices.astype(np.float32).copy()
    out[:, 2] = flat
    return out


def bend(points: np.ndarray, field: Field) -> np.ndarray:
    """The inverse of :func:`flatten` (what the engine does to the toolpaths)."""
    out = points.astype(np.float64).copy()
    w = np.clip((out[:, 2] - field.z0) / (field.z1 - field.z0), 0.0, 1.0)
    out[:, 2] += w * field.at(out[:, 0], out[:, 1])
    return out


@dataclass(frozen=True)
class Applied:
    process: dict
    objects: list
    rise: float
    slope: float

    @property
    def note(self) -> str:
        return (f"Curved layers (experimental): {self.rise:.2f} mm of relief, steepest {self.slope:.1f} degrees. "
                "Not print tested: do a dry run and watch the first print")


def apply(process: dict, objects: list) -> Applied:
    """The slice request's process and objects for curved layers: the one object flattened, the height field and the
    settings the engine needs (no arc fitting). Raises :class:`ReliefError`."""
    if len(objects) != 1:
        raise ReliefError(f"curved layers need exactly one object on the plate ({len(objects)} are on it)")
    ob = objects[0]
    try:
        first = float(str(process.get("initial_layer_print_height", "0.2")).split(",")[0])
    except ValueError:
        first = 0.2
    field, slope = measure(ob.vertices, ob.triangles, first)
    vertices, triangles, parent = subdivide(ob.vertices, ob.triangles)

    def faces(values):
        return None if values is None else values[parent]
    flat = replace(ob, vertices=flatten(vertices, field), triangles=triangles, key="",
                   face_extruder=faces(ob.face_extruder), face_support=faces(ob.face_support),
                   face_seam=faces(ob.face_seam))
    return Applied({**process, KEY: field.text(), "enable_arc_fitting": "0"}, [flat], field.rise, slope)

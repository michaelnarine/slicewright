# SPDX-License-Identifier: GPL-3.0-or-later
"""Non-planar top skin (experimental): flat layers for the body, then a few curved layers on its gentle top. No ``bpy``.

The body (the core) is sliced as usual from a mesh whose top was lowered under the skin; the engine prints the skin's
paths after the last flat layer (engine patch 0019, config key ``z_skin_paths``). Skin layer ``j`` (0 = outermost) is
the model's surface moved down ``j`` layer heights, so every pass follows the surface. The flat core ends in steps; the
lowest skin layer present at a point is thinner or thicker (0.5 to 1.5 layer heights) to fill exactly from the step to
its place.

Where the skin goes comes from the print head (see :func:`slope_limit`): the surface may rise no faster than the limit
away from any skin point, and nothing within the head's reach may stand higher than the nozzle's own length allows.
The core is lowered gradually from the skin's edge inwards, so the nozzle never drops beside a taller flat layer.

Ironing (optional, :func:`ironing_passes`, engine patch 0021): after the skin, thin passes along the outermost surface
with the preset's ironing flow and spacing. They also cross the transition to the flat layers: the skin is pulled back
from the steeper ground by the transition width, and the ironing runs on over the flat layers' steps there, so the
nozzle stays inside the area that is clear for the print head. An iron works with the flat around the nozzle's hole, which cannot lie on a
slope: the tip is held at the highest printed point under the flat, so the flat touches there and never digs in.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from . import relief

KEY = "z_skin_paths"
HEAD_HALF_WIDTH = 12.0     # mm from the nozzle to the edge of the head's underside: ASSUMED (the widest in the research)
MARGIN = 0.8               # share of the geometric slope limit that is used
FALLBACK_NOZZLE = 2.0      # mm of nozzle below the head when the printer preset does not say
HEAD_REACH = 72.0          # mm around the nozzle that the rest of the head can occupy, when the preset does not say
GRID = 0.5                 # mm between height field nodes
SAMPLE = 0.25              # mm between samples along a pass
POINT_STEP = 2             # every n-th sample becomes a path point
MIN_AREA = 10.0            # mm2: smaller patches are not worth a skin
MIN_PASS = 0.5             # mm
MAX_NODES = 400_000
MAX_POINTS = 150_000
ON_TOP = 0.1               # mm: a vertex this close below the top surface belongs to it
CORE_EDGE = 0.75           # mm: longest horizontal edge of the lowered mesh
NOZZLE_FLAT = 0.5          # mm from the hole to the edge of the nozzle's flat tip: ASSUMED (a common 0.4 mm nozzle)
IRON_FLOW = 10.0           # %, the engine's defaults for a preset that does not say
IRON_SPACING = 0.1         # mm
MIN_IRON_SPACING = 0.05    # mm: finer would make millions of points
IRON_Z_TOLERANCE = 0.004   # mm a simplified ironing line may leave the sampled one
MAX_IRON_POINTS = 300_000
TRANSITION = 1.0           # mm the ironing reaches past the skin onto the flat layers, unless set otherwise


class SkinError(ValueError):
    """Why a part cannot get a non-planar skin, in words for the user."""


def _number(config: dict, key: str, fallback: float) -> float:
    value: Any = config.get(key)
    if isinstance(value, list):
        value = value[0] if value else None
    try:
        return float(str(value).split(",")[0])
    except (TypeError, ValueError):
        return fallback


def slope_limit(printer: dict) -> tuple[float, float]:
    """``(limit in degrees, nozzle height in mm)``: the angle at which the head's underside, :data:`HEAD_HALF_WIDTH`
    from the nozzle and ``nozzle_height`` above its tip, would touch a rising surface, reduced by :data:`MARGIN`."""
    nozzle = _number(printer, "nozzle_height", FALLBACK_NOZZLE)
    nozzle = nozzle if nozzle > 0 else FALLBACK_NOZZLE
    return math.degrees(math.atan(nozzle / HEAD_HALF_WIDTH)) * MARGIN, nozzle


def line_width(process: dict, nozzle_diameter: float) -> float:
    """The top surface's line width in mm (a percentage is of the nozzle diameter; unset or 0 is 1.05 times it)."""
    for key in ("top_surface_line_width", "line_width"):
        text = str(process.get(key, "")).strip()
        try:
            value = float(text[:-1]) / 100 * nozzle_diameter if text.endswith("%") else float(text)
        except ValueError:
            continue
        if value > 0:
            return value
    return 1.05 * nozzle_diameter


@dataclass(frozen=True)
class Surface:
    """The part's top on a grid over the bed: ``top`` heights (NaN off the part), ``region`` = where the skin goes,
    ``depth`` = how far the core is lowered there and ``iron`` = where ironing may go (the skin and the transition
    around it)."""
    x0: float
    y0: float
    top: np.ndarray
    region: np.ndarray
    depth: np.ndarray
    iron: np.ndarray

    def _cells(self, x, y):
        ny, nx = self.top.shape
        u, v = (np.asarray(x) - self.x0) / GRID, (np.asarray(y) - self.y0) / GRID
        i, j = np.clip(u.astype(int), 0, nx - 2), np.clip(v.astype(int), 0, ny - 2)
        return i, j, np.clip(u - i, 0, 1), np.clip(v - j, 0, 1)

    def sample(self, values: np.ndarray, x, y) -> np.ndarray:
        """Bilinear; NaN nodes make the result NaN."""
        i, j, a, b = self._cells(x, y)
        return ((1 - b) * ((1 - a) * values[j, i] + a * values[j, i + 1])
                + b * ((1 - a) * values[j + 1, i] + a * values[j + 1, i + 1]))

    def inside(self, x, y, mask: np.ndarray | None = None) -> np.ndarray:
        i, j, a, b = self._cells(x, y)
        return (self.region if mask is None else mask)[j + (b > 0.5), i + (a > 0.5)]

    @property
    def area(self) -> float:
        return float(self.region.sum()) * GRID * GRID


def _shifted(values: np.ndarray, di: int, dj: int, fill) -> np.ndarray:
    """``values[j + dj, i + di]`` at ``(j, i)``, ``fill`` outside."""
    out = np.full_like(values, fill)
    ny, nx = values.shape
    if abs(di) >= nx or abs(dj) >= ny:
        return out
    out[max(-dj, 0):ny - max(dj, 0), max(-di, 0):nx - max(di, 0)] = \
        values[max(dj, 0):ny + min(dj, 0), max(di, 0):nx + min(di, 0)]
    return out


def _clear(top: np.ndarray, limit: float, nozzle: float, reach: float) -> np.ndarray:
    """Where nothing around rises faster than the limit, or higher than the nozzle allows within the head's reach."""
    heights = np.where(np.isfinite(top), top, -np.inf)
    allowed = nozzle * MARGIN
    near = allowed / math.tan(math.radians(limit))
    ok = np.isfinite(top)
    radius = int(math.ceil(near / GRID))
    with np.errstate(invalid="ignore"):                    # off the part: -inf minus -inf
        for dj in range(-radius, radius + 1):
            for di in range(-radius, radius + 1):
                distance = math.hypot(di, dj) * GRID
                if 0 < distance <= near:
                    ok &= ~(_shifted(heights, di, dj, -np.inf) - heights
                            > distance * math.tan(math.radians(limit)) + 0.05)
    # farther out only the height counts; a square window (a superset of the reach) keeps this quick
    highest = heights
    window = int(math.ceil(reach / GRID))
    for axis in (0, 1):
        span = min(window, highest.shape[axis] - 1)
        result = highest.copy()
        for step in range(1, span + 1):
            shift = (0, step) if axis == 0 else (step, 0)
            result = np.maximum(result, _shifted(highest, shift[0], shift[1], -np.inf))
            result = np.maximum(result, _shifted(highest, -shift[0], -shift[1], -np.inf))
        highest = result
    with np.errstate(invalid="ignore"):
        return ok & ~(highest - heights > allowed)


def _drop_small(region: np.ndarray) -> np.ndarray:
    """Without the connected patches smaller than :data:`MIN_AREA`."""
    left = region.copy()
    out = np.zeros_like(region)
    ny, nx = region.shape
    while left.any():
        start = tuple(np.argwhere(left)[0])
        left[start] = False
        patch, stack = [start], [start]
        while stack:
            j, i = stack.pop()
            for b, a in ((j + 1, i), (j - 1, i), (j, i + 1), (j, i - 1)):
                if 0 <= b < ny and 0 <= a < nx and left[b, a]:
                    left[b, a] = False
                    patch.append((b, a))
                    stack.append((b, a))
        if len(patch) * GRID * GRID >= MIN_AREA:
            for cell in patch:
                out[cell] = True
    return out


def _edge_distance(region: np.ndarray) -> np.ndarray:
    """Distance (mm) of each region node from the nearest node outside it (two-pass chamfer)."""
    ny, nx = region.shape
    distance = np.where(region, np.inf, 0.0).tolist()
    diagonal = math.sqrt(2)
    cells = np.argwhere(region).tolist()
    for forward, order in ((True, cells), (False, cells[::-1])):
        s = -1 if forward else 1
        for j, i in order:
            best = distance[j][i]
            for dj, di, cost in ((s, 0, 1.0), (0, s, 1.0), (s, s, diagonal), (s, -s, diagonal)):
                b, a = j + dj, i + di
                value = distance[b][a] + cost if 0 <= b < ny and 0 <= a < nx else cost
                best = min(best, value)
            distance[j][i] = best
    return np.array(distance) * GRID


def _near(region: np.ndarray, distance: float) -> np.ndarray:
    """The nodes within ``distance`` mm of a node of ``region`` (the region itself included)."""
    pad = int(math.ceil(distance / GRID)) + 2
    away = np.pad(~region, pad, constant_values=True)
    return (_edge_distance(away) <= distance + 1e-9)[pad:-pad, pad:-pad]


def plan_surface(vertices: np.ndarray, triangles: np.ndarray, *, limit: float, nozzle: float, reach: float,
                 first_layer: float, layer: float, layers: int, transition: float = 0.0) -> Surface:
    """Where the skin goes and how deep the core is lowered. With ``transition`` (mm), the skin stops that far short of
    ground that cannot have it, and that band stays free for ironing. Raises :class:`SkinError`."""
    if abs(float(vertices[:, 2].min())) > relief.ON_BED:
        raise SkinError("the part must stand on the bed (use Drop to bed)")
    low, high = vertices[:, :2].min(axis=0), vertices[:, :2].max(axis=0)
    x0, y0 = float(low[0]) - 2 * GRID, float(low[1]) - 2 * GRID
    nx, ny = (int(math.ceil(float(high[k] - low[k]) / GRID)) + 5 for k in (0, 1))
    if nx * ny > MAX_NODES:
        raise SkinError("the part is too wide for a non-planar skin")
    top = relief._top_heights(vertices, triangles, x0, y0, nx, ny, GRID)
    gx = (_shifted(top, 1, 0, np.nan) - _shifted(top, -1, 0, np.nan)) / (2 * GRID)
    gy = (_shifted(top, 0, 1, np.nan) - _shifted(top, 0, -1, np.nan)) / (2 * GRID)
    with np.errstate(invalid="ignore"):
        gentle = np.hypot(gx, gy) <= math.tan(math.radians(limit))
        tall = top >= first_layer + (layers + 1) * layer
    clear = gentle & tall & _clear(top, limit, nozzle, reach)
    region = _drop_small(clear)
    if not region.any():
        raise SkinError(f"no part of the top is both gentle enough (up to {limit:.1f} degrees) and clear for the "
                        "print head")
    iron = region
    if transition > 0:
        steeper = np.isfinite(top) & ~clear                 # on the part, but no place for the skin or the nozzle
        if steeper.any():
            region = _drop_small(region & ~_near(steeper, transition))
            if not region.any():
                raise SkinError(f"the gentle area is too small to leave a {transition:g} mm transition around the "
                                "skin: use a narrower one")
            iron = iron & _near(region, transition + GRID)
    depth = np.minimum(_edge_distance(region) * math.tan(math.radians(limit)), layers * layer)
    return Surface(x0, y0, top, region, depth, iron)


def lower_core(vertices: np.ndarray, triangles: np.ndarray, surface: Surface):
    """``(vertices, triangles, parent)`` of the core: the top surface moved down by ``depth``."""
    points, faces, parent = relief.subdivide(vertices, triangles, CORE_EDGE)
    x, y, z = (points[:, k].astype(np.float64) for k in range(3))
    top = surface.sample(np.nan_to_num(surface.top, nan=-1e9), x, y)
    depth = surface.sample(surface.depth, x, y)
    move = np.where((z >= top - ON_TOP) & (depth > 0), depth, 0.0)
    out = points.copy()
    out[:, 2] = (z - move).astype(np.float32)
    return out, faces, parent


def core_top(lowered: np.ndarray, first_layer: float, layer: float) -> np.ndarray:
    """The height the flat layers reach under a lowered surface: a layer is printed where its middle is inside."""
    return first_layer + np.floor((lowered - first_layer) / layer + 0.5) * layer


@dataclass(frozen=True)
class Pass:
    layer: int                  # 0 = outermost
    points: np.ndarray          # (n, 4): x, y, z (top of the line), thickness


def passes(surface: Surface, *, first_layer: float, layer: float, layers: int, spacing: float) -> list[Pass]:
    """The skin's lines, in print order: lowest skin layer first, 45 degree lines turning by 90 each layer."""
    rows, columns = np.nonzero(surface.region)
    xs, ys = surface.x0 + columns * GRID, surface.y0 + rows * GRID
    top = np.nan_to_num(surface.top, nan=0.0)
    out: list[Pass] = []
    total = 0
    for j in range(layers - 1, -1, -1):
        angle = math.radians(45.0 if j % 2 == 0 else -45.0)
        ux, uy = math.cos(angle), math.sin(angle)
        along, across = xs * ux + ys * uy, -xs * uy + ys * ux
        count = int(math.floor((across.max() - across.min()) / spacing)) + 1
        first = (across.max() + across.min()) / 2 - (count - 1) * spacing / 2
        forward = True
        for k in range(count):
            offset = first + k * spacing
            near = np.abs(across - offset) <= GRID
            if not near.any():
                continue
            t = np.arange(along[near].min() - GRID, along[near].max() + GRID, SAMPLE)
            x, y = t * ux - offset * uy, t * uy + offset * ux
            s = surface.sample(top, x, y)
            filled = core_top(s - surface.sample(surface.depth, x, y), first_layer, layer)
            z = s - j * layer
            present = surface.inside(x, y) & (z - filled >= 0.5 * layer)
            below = (j + 1 < layers) & (z - layer - filled >= 0.5 * layer)
            thickness = np.where(below, layer, np.clip(z - filled, 0.5 * layer, 1.5 * layer))
            edges = np.flatnonzero(np.diff(np.concatenate([[0], present.astype(int), [0]])))
            runs = [(a, b) for a, b in zip(edges[::2], edges[1::2]) if (b - 1 - a) * SAMPLE >= MIN_PASS]
            for a, b in runs if forward else runs[::-1]:
                index = np.unique(np.append(np.arange(a, b, POINT_STEP), b - 1))
                if not forward:
                    index = index[::-1]
                points = np.stack([x[index], y[index], z[index], thickness[index]], axis=1)
                out.append(Pass(j, points))
                total += len(points)
            forward = not forward
            if total > MAX_POINTS:
                raise SkinError("the skin is too large: its paths would be too long to pass to the engine")
    if not out:
        raise SkinError("the gentle area is too small to hold a skin line")
    return out


@dataclass(frozen=True)
class Ironing:
    flow: float                 # % of a full layer
    spacing: float              # mm between lines


def ironing_settings(process: dict, filament: dict) -> Ironing:
    """The preset's ironing flow and spacing, a filament's own values first. Raises :class:`SkinError`."""
    def percent(config: dict, key: str, fallback: float) -> float:
        value: Any = config.get(key)
        if isinstance(value, list):
            value = value[0] if value else None
        return _number({key: str(value).split(",")[0].rstrip("%")}, key, fallback)
    flow = percent(filament, "filament_ironing_flow", percent(process, "ironing_flow", IRON_FLOW))
    spacing = _number(filament, "filament_ironing_spacing", _number(process, "ironing_spacing", IRON_SPACING))
    if not flow > 0:
        raise SkinError("ironing needs an ironing flow above 0 (Process settings, Quality)")
    if not spacing >= MIN_IRON_SPACING:
        raise SkinError(f"ironing needs an ironing spacing of {MIN_IRON_SPACING:g} mm or more (Process settings, Quality)")
    return Ironing(flow, spacing)


def _simplified(along: np.ndarray, z: np.ndarray, tolerance: float) -> list[int]:
    """Indices of the points to keep so that straight pieces between them stay within ``tolerance`` of ``z``."""
    keep, stack = {0, len(z) - 1}, [(0, len(z) - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        line = z[a] + (z[b] - z[a]) * (along[a + 1:b] - along[a]) / (along[b] - along[a])
        error = np.abs(z[a + 1:b] - line)
        worst = int(error.argmax())
        if error[worst] > tolerance:
            middle = a + 1 + worst
            keep.add(middle)
            stack += [(a, middle), (middle, b)]
    return sorted(keep)


def ironing_passes(surface: Surface, *, first_layer: float, layer: float, limit: float,
                   settings: Ironing) -> list[np.ndarray]:
    """The ironing lines over the finished skin and the transition around it, in print order: ``(n, 4)`` arrays of x, y,
    z (the tip) and thickness. They cross the outermost skin lines. Raises :class:`SkinError`."""
    rows, columns = np.nonzero(surface.iron)
    xs, ys = surface.x0 + columns * GRID, surface.y0 + rows * GRID
    top = np.nan_to_num(surface.top, nan=0.0)
    under = np.array([(0.0, 0.0)] + [(r * math.cos(a), r * math.sin(a))                 # points of the nozzle's flat
                                     for r, count in ((NOZZLE_FLAT, 24), (0.75 * NOZZLE_FLAT, 16), (0.4 * NOZZLE_FLAT, 8))
                                     for a in np.linspace(0, 2 * math.pi, count, endpoint=False)])

    skin_edge = _near(surface.region, GRID)    # a node wider than the skin: its lines reach the jagged edge of cells

    def printed(x, y):
        """What the nozzle can meet: the skin's top where its outermost layer is, else the flat layers' top."""
        s = surface.sample(top, x, y)
        filled = core_top(s - surface.sample(surface.depth, x, y), first_layer, layer)
        skinned = surface.inside(x, y, skin_edge) & (s - filled >= 0.5 * layer)
        on_part = np.isfinite(surface.sample(surface.top, x, y))
        return np.where(skinned, s, np.where(on_part, filled, -np.inf))

    # how far above the surface under the hole the flat may be held: by the slope under it and by a flat layer's step
    highest_gap = NOZZLE_FLAT * math.tan(math.radians(limit)) + 0.5 * layer + 0.05
    angle = math.radians(-45.0)
    ux, uy = math.cos(angle), math.sin(angle)
    along, across = xs * ux + ys * uy, -xs * uy + ys * ux
    spacing = settings.spacing
    count = int(math.floor((across.max() - across.min() + GRID) / spacing)) + 1
    if count * (along.max() - along.min()) / SAMPLE > 20 * MAX_IRON_POINTS:
        raise SkinError("the skin is too large to iron with this spacing: use a wider ironing spacing")
    first = (across.max() + across.min()) / 2 - (count - 1) * spacing / 2
    order = np.argsort(across)
    ordered_across, ordered_along = across[order], along[order]
    out: list[np.ndarray] = []
    total, forward = 0, True
    for k in range(count):
        offset = first + k * spacing
        a, b = np.searchsorted(ordered_across, (offset - GRID, offset + GRID))
        if a == b:
            continue
        t = np.arange(ordered_along[a:b].min() - GRID, ordered_along[a:b].max() + GRID, SAMPLE)
        x, y = t * ux - offset * uy, t * uy + offset * ux
        s = surface.sample(top, x, y)
        tip = printed(x[:, None] + under[:, 0], y[:, None] + under[:, 1]).max(axis=1)
        # the skin and the transition's steps, but not where something beside the nozzle holds the flat too high
        present = surface.inside(x, y, surface.iron) & (tip - s <= highest_gap)
        edges = np.flatnonzero(np.diff(np.concatenate([[0], present.astype(int), [0]])))
        runs = [(a, b) for a, b in zip(edges[::2], edges[1::2]) if (b - 1 - a) * SAMPLE >= MIN_PASS]
        for a, b in runs if forward else runs[::-1]:
            index = np.array(_simplified(t[a:b], tip[a:b], IRON_Z_TOLERANCE)) + a
            if not forward:
                index = index[::-1]
            out.append(np.stack([x[index], y[index], tip[index],
                                 np.full(len(index), layer * settings.flow / 100)], axis=1))
            total += len(index)
        if runs:
            forward = not forward
        if total > MAX_IRON_POINTS:
            raise SkinError("the skin is too large to iron with this spacing: use a wider ironing spacing")
    if not out:
        raise SkinError("the skin has no place wide enough to iron")
    return out


def text(lines: list[Pass], width: float, spacing: float, ironing: list[np.ndarray] = (),
         iron_spacing: float = 0.0) -> str:
    """The engine's ``z_skin_paths``: ``width spacing``, then per layer ``L z`` and per line ``P n x y z t ...``; with
    ironing, ``I spacing`` and its lines."""
    parts = [f"{width:.4f} {spacing:.4f}"]
    current = None
    for line in lines:
        if line.layer != current:
            current = line.layer
            highest = max(float(p.points[:, 2].max()) for p in lines if p.layer == current)
            parts.append(f"L {highest:.4f}")
        parts.append(f"P {len(line.points)} " + " ".join(f"{v:.3f}" for v in line.points.ravel()))
    if len(ironing):
        parts.append(f"I {iron_spacing:.4f}")
        for points in ironing:                                  # a fine thickness: it is a few thousandths of a mm
            parts.append(f"P {len(points)} " + " ".join(f"{x:.3f} {y:.3f} {z:.3f} {t:.5f}" for x, y, z, t in points))
    return " ".join(parts)


@dataclass(frozen=True)
class Applied:
    process: dict
    objects: list
    limit: float
    nozzle: float
    area: float
    layers: int
    ironing: Ironing | None = None
    transition: float = 0.0

    @property
    def note(self) -> str:
        ironed = ""
        if self.ironing:
            past = f" and {self.transition:g} mm past it onto the flat layers" if self.transition > 0 else ""
            ironed = (f", then ironed along the surface{past} ({self.ironing.flow:g} % flow, lines "
                      f"{self.ironing.spacing:g} mm apart)")
        return (f"Non-planar top skin (experimental): {self.layers} curved layers over {self.area:.0f} mm2{ironed}, slopes "
                f"up to {self.limit:.1f} degrees. The limit assumes the print head is {HEAD_HALF_WIDTH:g} mm wide on each "
                f"side and {self.nozzle:g} mm above the nozzle tip: measure it before printing. Not print tested")


def apply(printer: dict, process: dict, objects: list, layers: int, *, iron: bool = False,
          filament: dict | None = None, transition: float = TRANSITION) -> Applied:
    """The slice request's process and objects for a non-planar skin, with ``iron`` ironed afterwards with the preset's
    ironing settings (``filament``: the one filament's preset), reaching ``transition`` mm past the skin. Raises
    :class:`SkinError`."""
    if len(objects) != 1:
        raise SkinError(f"a non-planar skin needs exactly one object on the plate ({len(objects)} are on it)")
    ob = objects[0]
    layer = _number(process, "layer_height", 0.2)
    first = _number(process, "initial_layer_print_height", layer)
    width = line_width(process, _number(printer, "nozzle_diameter", 0.4))
    spacing = width - layer * (1 - math.pi / 4)
    limit, nozzle = slope_limit(printer)
    ironing = ironing_settings(process, filament or {}) if iron else None
    transition = transition if ironing else 0.0
    try:
        surface = plan_surface(ob.vertices, ob.triangles, limit=limit, nozzle=nozzle,
                               reach=_number(printer, "extruder_clearance_radius", HEAD_REACH),
                               first_layer=first, layer=layer, layers=layers, transition=transition)
        vertices, triangles, parent = lower_core(ob.vertices, ob.triangles, surface)
    except relief.ReliefError as exc:                       # the subdivision's size limit
        raise SkinError("the part is too detailed or too large for a non-planar skin") from exc
    lines = passes(surface, first_layer=first, layer=layer, layers=layers, spacing=spacing)
    ironed = ironing_passes(surface, first_layer=first, layer=layer, limit=limit, settings=ironing) if ironing else []

    def faces(values):
        return None if values is None else values[parent]
    core = replace(ob, vertices=vertices, triangles=triangles, key="", face_extruder=faces(ob.face_extruder),
                   face_support=faces(ob.face_support), face_seam=faces(ob.face_seam))
    printed = len({line.layer for line in lines})          # a small area has no room for every layer asked for
    paths = text(lines, width, spacing, ironed, ironing.spacing if ironing else 0.0)
    return Applied({**process, KEY: paths}, [core], limit, nozzle, surface.area, printed, ironing, transition)

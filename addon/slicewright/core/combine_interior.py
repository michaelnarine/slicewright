# SPDX-License-Identifier: GPL-3.0-or-later
"""Combine interior layers (engine option ``combine_interior``): which interior layer heights suit a nozzle and a layer height.

The engine prints the inner walls and the sparse infill once every few layers, as thick as those layers together, while
the outer wall keeps every layer. It fits as many whole layers as the chosen height holds (two at least), never taller
than the nozzle; a height of 0 means two layers. Pure functions, no ``bpy``.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

MAX_LAYERS = 8          # the engine groups at most this many layers
COMFORT = 0.75          # above this share of the nozzle the bead is squashed flat: weaker bonds, lower top speed
_EPS = 1e-4


@dataclass(frozen=True)
class Height:
    layers: int             # normal layers per thick layer
    mm: float               # the thick layer's height
    share: float            # of the nozzle diameter

    @property
    def comfortable(self) -> bool:
        return self.share <= COMFORT + 1e-9

    @property
    def label(self) -> str:
        return f"{self.mm:.2f}"

    @property
    def description(self) -> str:
        note = "" if self.comfortable else ", at the nozzle's limit"
        return f"{self.mm:.2f} mm: {self.layers} layers each, {self.share * 100:.0f} % of the nozzle{note}"


def heights(nozzle: float, layer: float) -> list[Height]:
    """The heights to offer: every whole number of layers from two up, while it is no taller than the nozzle."""
    if nozzle <= 0 or layer <= 0:
        return []
    out = []
    for n in range(2, MAX_LAYERS + 1):
        mm = round(n * layer, 4)
        if mm > nozzle + _EPS:
            break
        out.append(Height(n, mm, mm / nozzle))
    return out


def chosen(value: float, nozzle: float, layer: float) -> Height | None:
    """What the engine makes of the setting ``value``: the height it prints, or ``None`` when it changes nothing."""
    if nozzle <= 0 or layer <= 0 or value > nozzle + _EPS:
        return None
    wanted = value if value > 0 else 2 * layer
    n = min(MAX_LAYERS, math.floor(min(wanted, nozzle) / layer + _EPS))
    if n < 2:
        return None
    mm = round(n * layer, 4)
    return Height(n, mm, mm / nozzle)


def status(value: float, nozzle: float, layer: float) -> tuple[str, bool]:
    """A line about the setting and whether it is a problem: ``(text, problem)``."""
    if nozzle <= 0 or layer <= 0:
        return "The nozzle or the layer height is unknown.", True
    if value > nozzle + _EPS:
        return f"Taller than the {nozzle:g} mm nozzle: the slice will be refused.", True
    if 2 * layer > nozzle + _EPS:
        return f"Two {layer:g} mm layers are taller than the {nozzle:g} mm nozzle: nothing is combined.", True
    found = chosen(value, nozzle, layer)
    if found is None:
        return f"Less than two {layer:g} mm layers: nothing is combined.", True
    lead = "Two layers (automatic)" if value <= 0 else "Interior"
    return f"{lead}: {found.description}.", not found.comfortable

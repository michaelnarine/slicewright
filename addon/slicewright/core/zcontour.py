# SPDX-License-Identifier: GPL-3.0-or-later
"""Checks on the Z contouring settings before a slice (03 section 2.4). No ``bpy``.

The engine refuses a minimum Z height larger than the layer height with only "Bad min Z value" (it moves the slicing
plane to ``layer bottom + zaa_min_z``, which must lie inside the layer), and a height that is large for the layer
leaves Z contouring little to do: in tests 0.05 mm was near-optimal at 0.2 mm layers and gained nothing at 0.08 mm.
These checks say so with the setting and the object named, per object because both settings can be overridden there.
"""
from __future__ import annotations

from typing import Iterable, Mapping

REFUSED, WEAK = "zaa_min_z", "zaa_min_z_large"      # Issue codes
KEY = "zaa_min_z"
DEFAULT_MIN_Z = 0.05
WEAK_FRACTION = 0.4                                   # of the layer height; above this the gain is small
SUGGESTED_FRACTION = 0.25                             # 0.05 mm at 0.2 mm layers
_TOLERANCE = 1e-6


def _number(value, default: float | None = None) -> float | None:
    try:
        return float(str(value).split(",")[0].strip())
    except ValueError:
        return default


def _enabled(value) -> bool:
    return str(value).split(",")[0].strip().lower() in ("1", "true")


def check(config: Mapping, objects: Iterable) -> list[dict]:
    """Issues for the plate's composed ``config`` and each object's ``config_overrides``: an error where the engine
    would refuse the slice, a warning where Z contouring would do little. One row for the plate's own settings,
    however many objects share them; an object that overrides one of the settings involved gets its own."""
    out: list[dict] = []
    seen: set = set()
    for obj in objects:
        own = dict(getattr(obj, "config_overrides", None) or {})
        value = {**config, **own}
        if not _enabled(value.get("zaa_enabled", "0")):
            continue
        height = _number(value.get("layer_height"))
        min_z = _number(value.get(KEY, DEFAULT_MIN_Z), DEFAULT_MIN_Z)
        if height is None or height <= 0:
            continue
        if min_z < 0 or min_z > height + _TOLERANCE:
            level, code = "error", REFUSED
            text = (f"Z contouring: Minimum Z height {min_z:g} mm must be between 0 and the layer height "
                    f"({height:g} mm). {height * SUGGESTED_FRACTION:g} mm suits this layer height")
        elif min_z > height * WEAK_FRACTION + _TOLERANCE:
            level, code = "warning", WEAK
            text = (f"Z contouring will do little: a Minimum Z height of {min_z:g} mm is large for {height:g} mm "
                    f"layers. Try {height * SUGGESTED_FRACTION:g} mm")
        else:
            continue
        name = obj.name if own.keys() & {KEY, "layer_height", "zaa_enabled"} else None
        if (code, name, min_z, height) in seen:
            continue
        seen.add((code, name, min_z, height))
        out.append({"level": level, "code": code, "message": f"{name}: {text}" if name else text,
                    "opt_key": KEY, "object_name": name})
    return out

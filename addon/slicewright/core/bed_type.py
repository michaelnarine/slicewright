# SPDX-License-Identifier: GPL-3.0-or-later
"""Which build plate a slice assumes. No ``bpy``.

The engine's own default for ``curr_bed_type`` is the smooth Cool Plate, whatever the printer. The bed temperature and
the printer's start G-code depend on it, so every slice says which plate is fitted: the Textured PEI Plate unless the
user picks another.
"""
from __future__ import annotations

KEY = "curr_bed_type"
DEFAULT = "TEXTURED_PEI"

# (identifier, engine value, label)
PLATES = (
    ("TEXTURED_PEI", "Textured PEI Plate", "Textured PEI Plate"),
    ("COOL", "Cool Plate", "Smooth Cool Plate"),
    ("SUPERTACK", "Supertack Plate", "Cool Plate (SuperTack)"),
    ("TEXTURED_COOL", "Textured Cool Plate", "Textured Cool Plate"),
    ("ENGINEERING", "Engineering Plate", "Engineering Plate"),
    ("HIGH_TEMP", "High Temp Plate", "Smooth High Temp Plate"),
)


def engine_value(identifier: str) -> str:
    """The ``curr_bed_type`` of a chosen plate (the default plate for an unknown identifier)."""
    values = {plate_id: value for plate_id, value, _ in PLATES}
    return values.get(identifier, values[DEFAULT])

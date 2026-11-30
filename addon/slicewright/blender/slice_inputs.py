# SPDX-License-Identifier: GPL-3.0-or-later
"""Gathers a :class:`~slicewright.engine.jobs.SliceRequest` from the scene (03 sections 3.2, 4.1 and 6.1).

The printer and process come from the preset *edit buffers* (the selected preset plus unsaved edits,
03 section 2.3), narrowed to the keys of their role; each filament slot is its resolved preset with the slot's
overrides and colour applied (04 section 6.1: the caller applies them before ``compose_config``). The plate is
extracted with the full pre-slice check (03 section 4.3), whose issues travel with the request.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from ..core import bed_type, relief
from ..core.profiles import edits
from ..engine.jobs import SliceRequest
from . import config_pg, extract, library, user_presets

DEFAULT_FILAMENT = "Default filament"


class InputError(Exception):
    """The scene cannot be turned into a slice request (a preset is missing, ...)."""


def preset_dict(schema: dict[str, dict], kind: str, name: str, flat: dict[str, Any]) -> dict:
    """A PresetDict for ``compose_config``: ``flat`` (FlatConfig text, or resolved ``str`` / ``list[str]`` values)
    narrowed to the keys of ``kind``, vectors in preset-file form (04 section 2.5)."""
    out: dict[str, Any] = {"name": name}
    for key, value in edits.role_flat(schema, kind, flat).items():
        value = value if isinstance(value, list) else edits.file_value(schema, key, value)
        if not value and isinstance(value, list) and schema.get(key, {}).get("per_extruder"):
            continue            # "" is the schema default of a per-filament vector: an empty one makes Orca's
                                # concatenation of two filaments fail ("append an empty vector"); absent = Orca's own default
        out[key] = value
    return out


def slot_colour(slot) -> str:
    """``#RRGGBB`` of the slot's display colour (it is a gamma colour, so the channels are used as they are)."""
    return "#" + "".join(f"{round(min(1.0, max(0.0, c)) * 255):02X}" for c in slot.color[:3])


def filament_dicts(pg, schema: dict[str, dict]) -> list[dict]:
    """One PresetDict per filament slot, in slot order. No slots: one default filament."""
    lib = library.get()
    out = []
    for index, slot in enumerate(pg.filaments):
        config = None
        if slot.preset_id:
            resolved = lib.resolve("filament", slot.preset_id) if lib is not None else None
            config = resolved.config if resolved is not None else user_presets.embedded_config(
                pg, "filament", slot.preset_id)
            if config is None:
                raise InputError(f"Filament {index + 1}: preset {slot.preset_id!r} was not found")
        preset = preset_dict(schema, "filament", slot.preset_id or f"Filament {index + 1}", config or {})
        for key, value in config_pg.overridden(slot.overrides).items():
            preset[key] = edits.file_value(schema, key, value)
        preset["filament_colour"] = [slot_colour(slot)]
        out.append(preset)
    return out or [{"name": DEFAULT_FILAMENT}]


def gather_presets(pg) -> tuple[dict, dict, list[dict]]:
    """``(printer, process, filaments)`` PresetDicts of the scene group ``pg``: what a slice composes its config from.
    Raises :class:`InputError` for a missing preset."""
    schema = config_pg.schema()
    printer = preset_dict(schema, "machine", pg.printer_id or "Printer", config_pg.to_flat(pg.printer_edits))
    process = preset_dict(schema, "process", pg.process_id or "Process", config_pg.to_flat(pg.process_edits))
    return printer, process, filament_dicts(pg, schema)


def _parent_config(pg, kind: str, preset_id: str) -> dict | None:
    """The resolved config of the selected preset (system or user), or the copy embedded in the .blend."""
    if not preset_id:
        return None
    lib = library.get()
    resolved = lib.resolve(kind, preset_id) if lib is not None else None
    return resolved.config if resolved is not None else user_presets.embedded_config(pg, kind, preset_id)


def preset_keys(pg, printer: dict, process: dict, filaments: list[dict]) -> frozenset:
    """Engine-unknown keys the request carries that come unchanged from the selected presets (a Bambu Studio preset
    holds dozens Orca does not know). Their ``unknown_key`` warnings are noise the user did not cause, so the
    runner collapses them (``core.issues.collapse_preset_unknown_keys``). A key whose value the edit buffer changed
    from the preset's, or that a filament slot overrides, is the user's and stays a warning. User presets count as
    presets: their keys cannot be typed in a buffer either."""
    schema = config_pg.schema()
    found: set[str] = set()
    for kind, preset_id, sent in (("machine", pg.printer_id, printer), ("process", pg.process_id, process)):
        found |= edits.inherited_unknown_keys(schema, _parent_config(pg, kind, preset_id), sent)
    for slot, sent in zip(pg.filaments, filaments):
        found |= edits.inherited_unknown_keys(schema, _parent_config(pg, "filament", slot.preset_id), sent,
                                              skip=config_pg.overridden(slot.overrides))
    return frozenset(found)


FLUSH_PER_FILAMENT_MM3 = 140.0      # Orca's default per-filament flush volume (a pair costs the sum: 280)


def project_overrides(pg, printer: dict, filaments: list[dict]) -> dict:
    """The project config on top of the presets (04 section 6.1: ``project`` is applied last, verbatim): the fitted
    build plate, and what a multi-filament slice needs. Orca sizes ``flush_volumes_matrix`` to ``nozzles * n * n`` for ``n`` filaments in the GUI
    (``PresetBundle::update_multi_material_filament_presets``) and the slice fails ("Flush volumes matrix do not match
    to the correct size!") without it, so it is built here with Orca's defaults."""
    out = {bed_type.KEY: bed_type.engine_value(pg.bed_type)}
    n = len(filaments)
    if n < 2:
        return out
    nozzles = max(1, len(printer.get("nozzle_diameter") or []))
    row = lambda i: ["0" if i == j else f"{2 * FLUSH_PER_FILAMENT_MM3:g}" for j in range(n)]
    matrix = [v for _ in range(nozzles) for i in range(n) for v in row(i)]
    return {
        **out,
        "flush_volumes_matrix": ",".join(matrix),
        "flush_volumes_vector": ",".join([f"{FLUSH_PER_FILAMENT_MM3:g}"] * (2 * n)),
        "flush_multiplier": ",".join(["1"] * nozzles),
    }


_curved: dict = {}          # the last curved-layer preparation: staleness asks again after every edit


def curved(sw, process: dict, objects: list):
    """What curved layers make of the request (``relief.Applied``), or ``None`` when they are off. Raises
    :class:`InputError` when the plate cannot be sliced that way."""
    if not sw.curved_layers:
        return None
    for ob in objects:
        if not ob.key:
            ob.compute_key()
    key = (tuple(o.key for o in objects), str(process.get("initial_layer_print_height")))
    if _curved.get("key") != key:
        try:
            done = relief.apply(process, objects)
        except relief.ReliefError as exc:
            raise InputError(f"Curved layers: {exc}") from exc
        for ob in done.objects:
            ob.compute_key()
        _curved.update(key=key, done=done)
    done = _curved["done"]
    extra = {k: done.process[k] for k in (relief.KEY, "enable_arc_fitting")}
    return replace(done, process={**process, **extra})


def build_request(context, threads: int = 0) -> SliceRequest:
    """The request for the plate of ``context.scene``. Raises :class:`InputError` for missing presets."""
    scene = context.scene
    printer, process, filaments = gather_presets(scene.slicewright)
    extraction = extract.check_plate(context)
    objects, issues = extraction.objects, list(extraction.issues)
    keys = preset_keys(scene.slicewright, printer, process, filaments)
    bent = curved(scene.slicewright, process, objects) if objects else None
    if bent is not None:
        process, objects = bent.process, bent.objects
        issues.append(extract.issue("info", "curved_layers", bent.note, objects[0].name))
    return SliceRequest(printer, process, filaments, objects, project=project_overrides(scene.slicewright, printer, filaments),
                        threads=threads, preset_keys=keys, issues=issues, tag=scene.name)

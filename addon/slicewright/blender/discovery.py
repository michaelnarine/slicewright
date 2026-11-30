# SPDX-License-Identifier: GPL-3.0-or-later
""""Find printers on this network" (03 section 8.8): the runtime and operators around ``core.network.discovery``.

A search runs only when the user presses the button, only while ``online.network_allowed()`` says yes, as a generator on
the tick runner, and it only listens. What it found is runtime state shown under the button. "Add" makes a saved Bambu
printer from a found one (address, serial, name and, for a known model code, the printer preset); the user still types the
access code and trusts the certificate. A saved printer heard at a new address is not changed by itself: the panel offers
"Update address" (the trusted certificate still has to match there).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import bpy
from bpy.props import StringProperty

from ..core import logs, printers as core
from ..core.network import discovery as core_discovery
from ..core.network.errors import NetError
from ..core.profiles import models
from ..names import PACKAGE_ID
from . import connections, online, printers, registry, timers

REQUIRES_ENGINE = False
TASK = "printer-discovery"
VENDOR = "BBL"
REDRAW_S = 0.2
NOTHING_HEARD = ("No printer was heard. Check that it is on, in LAN Only mode and on the same network, and that macOS "
                 "lets Blender use the local network (System Settings > Privacy & Security > Local Network)")
log = logs.get_logger("discovery")


@dataclass
class _State:
    running: bool = False
    started: float = 0.0
    duration: float = core_discovery.LISTEN_S
    found: dict = field(default_factory=dict)       # serial -> core_discovery.Found, in the order first heard
    level: str = ""                                 # INFO, WARNING or ERROR
    text: str = ""


_state = _State()


def is_running() -> bool:
    return _state.running


def progress() -> float:
    if not _state.running or _state.duration <= 0:
        return 0.0
    return min(1.0, (time.monotonic() - _state.started) / _state.duration)


def found() -> list[core_discovery.Found]:
    return list(_state.found.values())


def message() -> tuple[str, str] | None:
    return (_state.level, _state.text) if _state.text else None


def clear() -> None:
    """Cancel a search and forget what was found."""
    global _state
    timers.runner.cancel(TASK)
    _state = _State()


def _finish(level: str, text: str) -> None:
    _state.running, _state.level, _state.text = False, level, text
    connections._redraw()


def _done(result) -> None:
    if isinstance(result, BaseException):
        _failed(result)
        return
    _state.found.update({p.serial: p for p in result.found})
    count = len(_state.found)
    if count:
        _finish("INFO", f"Found {count} printer{'' if count == 1 else 's'}")
    else:
        _finish("WARNING", NOTHING_HEARD)


def _failed(exc: BaseException) -> None:
    if not isinstance(exc, NetError):
        log.exception("the printer search failed", exc_info=exc)
    _finish("ERROR", str(exc) if isinstance(exc, NetError) else f"The search failed: {exc.__class__.__name__}")


def _drive(gen):
    """Pass the search's steps through, redrawing for the progress bar; a refused port is a result, not a crashed task."""
    last = 0.0
    try:
        while True:
            value = next(gen)
            now = time.monotonic()
            if now - last >= REDRAW_S:
                last = now
                connections._redraw()
            yield value
    except StopIteration as stop:
        return stop.value
    except NetError as exc:
        return exc
    finally:
        gen.close()


def start(duration_s: float = core_discovery.LISTEN_S, **listen_options) -> str | None:
    """Start a search. Returns ``None`` when it started, else why not. ``listen_options`` go to the listener (tests)."""
    global _state
    access = online.network_allowed()
    if not access.allowed:
        return access.reason
    if _state.running:
        return "A search is already running"
    _state = _State(running=True, started=time.monotonic(), duration=duration_s)
    state = _state

    def heard(printer) -> None:
        state.found[printer.serial] = printer
        connections._redraw()

    _load_library()
    gen = core_discovery.listen(duration_s, on_found=heard, **listen_options)
    timers.runner.submit(TASK, _drive(gen), on_done=_done, on_error=_failed,
                         on_cancel=lambda: _finish("INFO", "Search cancelled"), replace=True)
    connections._redraw()
    return None


def cancel() -> bool:
    return timers.runner.cancel(TASK)


# -- presets -------------------------------------------------------------------------------------------------------

def _load_library() -> None:
    """Have the printer presets ready, so "Add" can pair one (nothing to do without the engine)."""
    status = registry.state.status
    if status is not None and status.ok:
        from . import library
        library.request()


def _library():
    status = registry.state.status
    if status is None or not status.ok:
        return None
    from . import library
    return library.get()


def preset_for(model_code: str, current: str = "") -> str:
    """The id of the printer preset for an announced model code, or ``""`` if it is unknown."""
    lib = _library()
    if lib is None:
        return ""
    entry = models.printer_for_announced(lib.index, VENDOR, model_code, current)
    return entry.id if entry is not None else ""


def model_name(model_code: str) -> str:
    """``Bambu Lab P2S`` for ``N7``; the code itself for a model the profiles do not know."""
    lib = _library()
    entry = models.model_by_id(lib.index, VENDOR, model_code) if lib is not None else None
    return entry.name if entry is not None else model_code


# -- saving what was found ------------------------------------------------------------------------------------------

def add_found(prefs, serial: str, current_preset: str = ""):
    """Save the found printer ``serial``; returns its property group. ``ValueError`` (a sentence) if it cannot."""
    printer = _state.found.get(serial)
    if printer is None:
        raise ValueError("That printer is no longer listed: search again")
    records = printers.records(prefs)
    existing = core.with_serial(records, serial)
    if existing is not None:
        raise ValueError(f"This printer is already saved as {existing.name}")
    base = (printer.name or model_name(printer.model) or "Bambu printer")[:core.MAX_NAME - 4]
    record = core.new_record(records, kind=core.BAMBU_LAN, name=base, host=printer.host, options={"serial": serial},
                             preset=preset_for(printer.model, current_preset))
    return printers.add_record(prefs, record)


class SLICEWRIGHT_OT_printers_find(bpy.types.Operator):
    bl_idname = "slicewright.printers_find"
    bl_label = "Find printers on this network"
    bl_description = ("Listen for a few seconds for the announcements Bambu printers broadcast on the local network. "
                      "Nothing is sent to any device")
    bl_options = {"INTERNAL"}

    @classmethod
    def poll(cls, context):
        return online.poll_network(cls)

    def execute(self, context):
        why = start()
        if why:
            self.report({"WARNING"}, why)
            return {"CANCELLED"}
        return {"FINISHED"}


class SLICEWRIGHT_OT_printers_find_cancel(bpy.types.Operator):
    bl_idname = "slicewright.printers_find_cancel"
    bl_label = "Stop searching"
    bl_options = {"INTERNAL"}

    def execute(self, context):
        return {"FINISHED"} if cancel() else {"CANCELLED"}


class SLICEWRIGHT_OT_printer_add_found(bpy.types.Operator):
    bl_idname = "slicewright.printer_add_found"
    bl_label = "Save this printer"
    bl_description = "Save this printer in the library. Then set its access code and test the connection"
    bl_options = {"INTERNAL"}

    serial: StringProperty(options={"SKIP_SAVE", "HIDDEN"})

    def execute(self, context):
        prefs = printers._live_prefs(self)
        if prefs is None:
            return {"CANCELLED"}
        scene = getattr(context.scene, PACKAGE_ID, None)
        try:
            pg = add_found(prefs, self.serial, getattr(scene, "printer_id", ""))
        except ValueError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        self.report({"INFO"}, f"Saved {pg.name}. Next: set its access code")
        printers._report_store(self)
        return {"FINISHED"}


class SLICEWRIGHT_OT_printer_update_address(bpy.types.Operator):
    bl_idname = "slicewright.printer_update_address"
    bl_label = "Update address"
    bl_description = ("Use the address this printer was just heard at. Its trusted certificate must still match when "
                      "you connect")
    bl_options = {"INTERNAL"}

    serial: StringProperty(options={"SKIP_SAVE", "HIDDEN"})

    def execute(self, context):
        prefs = printers._live_prefs(self)
        if prefs is None:
            return {"CANCELLED"}
        printer = _state.found.get(self.serial)
        record = core.with_serial(printers.records(prefs), self.serial)
        pg = printers.find(record.id, prefs) if record is not None else None
        if printer is None or pg is None:
            self.report({"ERROR"}, "That printer is no longer listed: search again")
            return {"CANCELLED"}
        pg.host = printer.host
        connections.forget(pg.id)
        printers.clear_tls_problem(pg.id)
        self.report({"INFO"}, f"Updated the address of {pg.name}")
        printers._report_store(self)
        return {"FINISHED"}


classes = (SLICEWRIGHT_OT_printers_find, SLICEWRIGHT_OT_printers_find_cancel, SLICEWRIGHT_OT_printer_add_found,
           SLICEWRIGHT_OT_printer_update_address)


def register() -> None:
    registry.register_classes(classes)


def unregister() -> None:
    clear()
    registry.unregister_classes(classes)

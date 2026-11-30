# SPDX-License-Identifier: GPL-3.0-or-later
"""Keeps the printers of the preferences and the library file the same (03 section 8.5).

The file (``<user folder>/printers/printers.json``, ``core.printer_library``) is the saved library: every change is
written at once, so it does not depend on Blender saving its preferences, and it is still there after the add-on was
disabled and enabled again. The preferences' collection is what the UI edits. :func:`sync` copies the file into the
collection when the file is new to this session or changed on disk (another Blender wrote it); printers that were only in
the preferences (saved before the library existed) are written to a new file. Nothing here may run while Blender is
drawing: the operators, the register timer and the property update callbacks call it.
"""
from __future__ import annotations

import os
from contextlib import contextmanager

from ..core import logs, printer_library as library
from . import paths, printers_pg, registry

FILE_NAME = "printers.json"
RETRY_S = 1.0
RETRIES = 30
log = logs.get_logger("printer_store")


class _State:
    seen: tuple | None = None          # (path, stamp) the collection agrees with
    error: str = ""
    suspended: int = 0
    tries: int = 0


_state = _State()


def file_path() -> str | None:
    directory = paths.user_dir("printers", create=False)
    return os.path.join(directory, FILE_NAME) if directory else None


def error() -> str:
    """The last problem with the library file, for the panel (empty: none)."""
    return _state.error


@contextmanager
def suspended():
    """Properties set inside do not write the file (filling a property group, loading the library)."""
    _state.suspended += 1
    try:
        yield
    finally:
        _state.suspended -= 1


def _collection(prefs):
    found = getattr(prefs, "printers", None)
    return None if found is None or isinstance(found, tuple) else found


def _prefs():
    from .. import prefs
    return prefs.get()


def _note(message: str) -> None:
    if message != _state.error:
        _state.error = message
        if message:
            log.warning("%s", message)


def sync(prefs=None) -> bool:
    """Bring the collection up to date with the file. False while there is no collection to fill (the add-on is not
    enabled in the preferences). Property group references taken before a call may be stale after it."""
    prefs = prefs if prefs is not None else _prefs()
    items = _collection(prefs)
    path = file_path()
    if items is None or path is None:
        return False
    now = (path, library.stamp(path))
    if now == _state.seen:
        return True
    if now[1] is None:                                   # no library yet: save what the preferences hold
        if len(items) and not _write(lambda: library.save(path, [printers_pg.to_record(pg) for pg in items])):
            return True
        _state.seen = (path, library.stamp(path))
        return True
    try:
        records = library.load(path) or []
    except library.LibraryError as exc:
        _note(str(exc))
        _state.seen = now                                # keep what is shown; the next change sets the file aside
        return True
    expanded = {pg.id: pg.expanded for pg in items}
    with suspended():
        items.clear()
        for record in records:
            pg = items.add()
            printers_pg.fill(pg, record)
            pg.expanded = expanded.get(record.id, not printers_pg.is_ready(record))
    _note("")
    _state.seen = now
    return True


def _write(action) -> bool:
    try:
        action()
    except library.LibraryError as exc:
        _note(str(exc))
        return False
    _note("")
    return True


def _apply(change) -> None:
    """Run one change to the file. A damaged file is set aside first and rebuilt from the collection."""
    path = file_path()
    if path is None:
        _note("Blender has no user folder to keep the printer library in")
        return
    in_step = _state.seen == (path, library.stamp(path))
    try:
        library.load(path)
    except library.LibraryError:
        items = _collection(_prefs())
        kept = library.set_aside(path)
        if kept is None or items is None:
            _note("The printer library file is damaged and could not be set aside; the change was not saved")
            return
        log.warning("the damaged printer library was kept as %s", kept)
        if not _write(lambda: library.save(path, [printers_pg.to_record(pg) for pg in items])):
            return
        in_step = True
    if _write(lambda: change(path)):
        _state.seen = (path, library.stamp(path)) if in_step else None


def changed(pg) -> None:
    """A property of a printer changed: save that printer."""
    if _state.suspended or not pg.id:
        return
    record = printers_pg.to_record(pg)

    def change(path: str) -> None:
        items = _collection(_prefs())
        if library.stamp(path) is None and items:       # no library yet: its first write holds every printer shown
            library.save(path, [printers_pg.to_record(other) for other in items])
        library.upsert(path, record)

    _apply(change)


def removed(printer_id: str) -> None:
    _apply(lambda path: library.remove(path, printer_id))


def _first_sync() -> float | None:
    _state.tries += 1
    try:
        if sync():
            return None
    except Exception:  # noqa: BLE001 - never let a timer die loudly
        log.exception("loading the printer library failed")
        return None
    return RETRY_S if _state.tries < RETRIES else None


def register() -> None:
    _state.seen, _state.error, _state.suspended, _state.tries = None, "", 0, 0
    registry.register_timer(_first_sync, first_interval=0.1)


def unregister() -> None:
    _state.seen, _state.error = None, ""

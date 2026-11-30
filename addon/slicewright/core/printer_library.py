# SPDX-License-Identifier: GPL-3.0-or-later
"""The saved printer library: one JSON file of printer records in the add-on's user folder (03 section 8.5). No ``bpy``.

The file is the library; the preferences' collection is the editable view of it (``blender/printer_store.py``). It holds
what a :class:`~slicewright.core.printers.PrinterRecord` holds, so never a secret: the access code or API key stays in the
secret store under the record's ``secret_ref``. Writes are atomic and the file is readable by its owner only (it names
hosts and serial numbers). Reading is defensive: only known fields and known option names of the right type come back, and
a file that cannot be understood raises :class:`LibraryError` instead of being read as "no printers" and overwritten.
"""
from __future__ import annotations

import json
import os
import tempfile
from typing import Iterable

from . import printers as core
from .network.secrets import REF_RE

VERSION = 1
MAX_BYTES = 256 * 1024
MAX_PRINTERS = 100


class LibraryError(Exception):
    """The library file cannot be read or written; the message is for the user."""


def _text(value, limit: int) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _options(kind: str, value) -> dict:
    """The known options of ``kind`` with the right type. A half-typed value (a short serial) is kept: the panel flags it."""
    if not isinstance(value, dict):
        return {}
    allowed = core._KIND_OPTIONS.get(kind, set())
    out: dict = {}
    for key, item in value.items():
        if key not in allowed:
            continue
        if key in core._BOOL_OPTIONS:
            if isinstance(item, bool):
                out[key] = item
        elif isinstance(item, str) and len(item) <= core.MAX_OPTION_VALUE:
            out[key] = item
    return out


def _record(item) -> core.PrinterRecord | None:
    if not isinstance(item, dict):
        return None
    ident, kind = item.get("id"), item.get("kind")
    if not isinstance(ident, str) or not REF_RE.match(ident) or kind not in core.KINDS:
        return None
    port = item.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port <= 65535:
        port = 0
    ref = item.get("secret_ref")
    ref = ref if isinstance(ref, str) and REF_RE.match(ref) else ""
    return core.PrinterRecord(
        id=ident, kind=kind, name=_text(item.get("name"), core.MAX_NAME) or "Printer",
        host=_text(item.get("host"), core.MAX_HOST), port=port, options=_options(kind, item.get("options")),
        preset=_text(item.get("preset"), 200), secret_ref=ref, secret_saved=bool(ref) and item.get("secret_saved") is True)


def encode(records: Iterable[core.PrinterRecord]) -> str:
    items = [{"id": r.id, "name": r.name, "kind": r.kind, "host": r.host, "port": r.port,
              "options": _options(r.kind, r.options), "preset": r.preset, "secret_ref": r.secret_ref,
              "secret_saved": bool(r.secret_saved)} for r in records]
    return json.dumps({"version": VERSION, "printers": items}, indent=2, sort_keys=True) + "\n"


def decode(text: str) -> list[core.PrinterRecord]:
    """The records of the file's text, in order; entries that cannot be understood and repeated ids are left out."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        raise LibraryError("The printer library file is damaged") from None
    if not isinstance(data, dict) or not isinstance(data.get("printers"), list):
        raise LibraryError("The printer library file is damaged")
    version = data.get("version")
    if version != VERSION:
        raise LibraryError("The printer library file was written by a different version of the add-on")
    out: list[core.PrinterRecord] = []
    seen: set[str] = set()
    for item in data["printers"][:MAX_PRINTERS]:
        record = _record(item)
        if record is not None and record.id not in seen:
            seen.add(record.id)
            out.append(record)
    return out


def stamp(path: str) -> tuple[int, int] | None:
    """What changes when the file changes (modification time and size), or ``None`` if there is no file."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return info.st_mtime_ns, info.st_size


def load(path: str) -> list[core.PrinterRecord] | None:
    """The saved records, or ``None`` if no library was saved yet. Raises :class:`LibraryError`."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise LibraryError(f"The printer library could not be read: {exc.strerror or exc}") from None
    if len(raw) > MAX_BYTES:
        raise LibraryError("The printer library file is damaged (too large)")
    try:
        return decode(raw.decode("utf-8"))
    except UnicodeDecodeError:
        raise LibraryError("The printer library file is damaged") from None


def save(path: str, records: Iterable[core.PrinterRecord]) -> None:
    """Replace the file with ``records`` (a temporary file in the same folder, then a rename). Raises
    :class:`LibraryError`; the old file is untouched then."""
    records = list(records)
    if len(records) > MAX_PRINTERS:
        raise LibraryError(f"The library holds at most {MAX_PRINTERS} printers")
    data = encode(records).encode("utf-8")
    if len(data) > MAX_BYTES:
        raise LibraryError("The printer library is too large to save")
    temp = ""
    try:
        folder = os.path.dirname(path) or "."
        os.makedirs(folder, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix=".printers-", suffix=".part", dir=folder)      # created 0600
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, path)
        temp = ""
    except OSError as exc:
        raise LibraryError(f"The printer library could not be saved: {exc.strerror or exc}") from None
    finally:
        if temp:
            try:
                os.remove(temp)
            except OSError:
                pass


def upsert(path: str, record: core.PrinterRecord) -> None:
    """Save one record: replace the one with its id, else add it at the end. The others stay as the file has them."""
    records = load(path) or []
    for index, item in enumerate(records):
        if item.id == record.id:
            records[index] = record
            break
    else:
        records.append(record)
    save(path, records)


def remove(path: str, printer_id: str) -> None:
    records = load(path)
    if records is None:
        return
    save(path, [r for r in records if r.id != printer_id])


def set_aside(path: str) -> str | None:
    """Rename a damaged library out of the way (kept, never deleted); returns the new path."""
    target = path + ".damaged"
    try:
        os.replace(path, target)
    except OSError:
        return None
    return target

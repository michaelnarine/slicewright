# SPDX-License-Identifier: GPL-3.0-or-later
"""The printer library's UI (03 section 8.5): find, save, edit and remove physical printers. Drawn in the add-on
preferences and in the "My printers" panel of the sidebar."""
from __future__ import annotations

from ...core import printers as core
from .. import connections, discovery, online, printer_store, printers, printers_pg
from ..labels import draw_wrapped
from . import choice
from ... import names

_OP = names.PACKAGE_ID
BOXED = 7                       # characters a box inside the panel takes from a line
SHORT_KINDS = {core.OCTOPRINT: "OctoPrint", core.MOONRAKER: "Klipper", core.BAMBU_LAN: "Bambu"}   # fit one row


def draw(box, prefs, *, heading: bool = True) -> None:
    if heading:
        box.label(text="Printers")
    allowed = online.draw_gate(box)
    if not hasattr(prefs, "printers") or isinstance(prefs.printers, tuple):
        box.label(text="Enable the add-on to manage printers")
        return
    _draw_find(box, prefs, allowed)
    box.label(text="Add by hand:")
    row = box.row(align=True)
    for kind in core.KINDS:
        op = row.operator(f"{_OP}.printer_add", text=SHORT_KINDS[kind], icon="ADD")
        op.kind = kind
    if printer_store.error():
        line = box.column(align=True)
        line.alert = True
        draw_wrapped(line, printer_store.error(), "ERROR")
    if not prefs.printers:
        draw_wrapped(box, "No saved printers. Printers are only contacted when you start a send or a test.")
    for pg in prefs.printers:
        _draw_printer(box.box(), pg)


def _draw_find(box, prefs, allowed: bool) -> None:
    """The search button (a progress bar and Stop while it runs), what was heard, and what to do with each."""
    if discovery.is_running():
        row = box.row(align=True)
        row.progress(factor=discovery.progress(), type="BAR", text="Listening for printers…")
        row.operator(f"{_OP}.printers_find_cancel", text="", icon="X")
    else:
        row = box.row()
        row.enabled = allowed
        row.operator(f"{_OP}.printers_find", text="Find printers on this network", icon="VIEWZOOM")
    found = discovery.found()
    records = [printers_pg.to_record(pg) for pg in prefs.printers] if found else []
    for printer in found:
        _draw_found(box.box(), printer, core.with_serial(records, printer.serial))
    note = discovery.message()
    if note is not None:
        level, text = note
        line = box.column(align=True)
        line.alert = level == "ERROR"
        draw_wrapped(line, text, "CHECKMARK" if level == "INFO" else "ERROR")


def _draw_found(box, printer, saved) -> None:
    col = box.column(align=True)
    col.label(text=printer.name or "Unnamed printer", icon="PLUGIN")
    model = discovery.model_name(printer.model)
    col.label(text=f"{model}  {printer.host}" if model else printer.host)
    col.label(text=f"Serial ends in {printer.serial[-4:]}")
    if printer.connect == "cloud":
        draw_wrapped(col, "In cloud mode: turn on LAN Only and Developer Mode on the printer to send to it.", "ERROR")
    if saved is None:
        box.operator(f"{_OP}.printer_add_found", text="Save this printer", icon="ADD").serial = printer.serial
        return
    box.label(text=f"Saved as {saved.name}", icon="CHECKMARK")
    if saved.host != printer.host:
        draw_wrapped(box, f"Its saved address is {saved.host}.", "ERROR")
        box.operator(f"{_OP}.printer_update_address", icon="FILE_REFRESH").serial = printer.serial


def _draw_printer(box, pg) -> None:
    problem = printers.tls_problem(pg.id)
    opened = pg.expanded or problem is not None          # a certificate decision is never hidden
    head = box.row(align=True)
    head.prop(pg, "expanded", text="", icon="TRIA_DOWN" if opened else "TRIA_RIGHT", emboss=False)
    head.prop(pg, "name", text="")
    remove = head.operator(f"{_OP}.printer_remove", text="", icon="X")
    remove.printer_id = pg.id
    step, text = core.next_step(printers_pg.to_record(pg))
    draw_wrapped(box, text if step == core.READY else f"Next: {text}",
                 "CHECKMARK" if step == core.READY else "FORWARD")
    _draw_next_button(box, pg, step)
    if not opened:
        _draw_test(box, pg, button=False)
        return
    draw_wrapped(box, core.KIND_LABELS.get(pg.kind, pg.kind), indent=BOXED)
    col = box.column(align=True)
    col.prop(pg, "host")
    col.prop(pg, "port")
    if pg.kind in (core.OCTOPRINT, core.MOONRAKER):
        col.prop(pg, "use_https")
        if pg.use_https:
            choice.draw_prop(col, pg, "tls_mode")
        col.prop(pg, "base_path")
        if pg.use_https and pg.tls_mode == "pin":
            _draw_pin(box, pg)
    else:
        col.prop(pg, "serial")
        draw_wrapped(col, "Needs LAN Only mode with Developer Mode enabled on the printer.", "INFO", indent=BOXED)
        draw_wrapped(col, "Not supported by Bambu. The certificate is always checked by its fingerprint.", indent=BOXED)
        _draw_pin(box, pg)
    box.prop(pg, "preset", text="Preset")
    label = core.SECRET_LABELS.get(pg.kind, "Secret")
    box.label(text=f"{label}: " + ("saved" if pg.secret_saved else "not set"), icon="CHECKMARK" if pg.secret_saved else "DOT")
    row = box.row(align=True)                       # the buttons on their own row: the label is never cut ("API key...")
    op = row.operator(f"{_OP}.printer_secret", text="Replace" if pg.secret_saved else "Set", icon="LOCKED")
    op.printer_id = pg.id
    if pg.secret_saved:
        row.operator(f"{_OP}.printer_secret_clear", text="Forget").printer_id = pg.id
    for problem in printers.problems(pg):
        line = box.column(align=True)
        line.alert = True
        draw_wrapped(line, problem.message, "ERROR")
    _draw_test(box, pg, button=step != core.NEEDS_TRUST)        # there the next-step button is the test


def _draw_next_button(box, pg, step: str) -> None:
    """The button for what is left to do, right under the line that says it."""
    if step == core.NEEDS_SECRET:
        text = f"Set {core.secret_noun(pg.kind)}"
        box.operator(f"{_OP}.printer_secret", text=text, icon="LOCKED").printer_id = pg.id
    elif step == core.NEEDS_TRUST and printers.tls_problem(pg.id) is None:
        _test_button(box, pg)


def _test_button(box, pg) -> None:
    row = box.row(align=True)
    row.enabled = online.network_allowed().allowed and not connections.is_running(pg.id)
    row.operator(f"{_OP}.printer_test", text="Test connection", icon="DRIVER").printer_id = pg.id


def _draw_test(box, pg, *, button: bool = True) -> None:
    """The "Test connection" button and what the last test found. A test contacts the printer once, only when pressed."""
    if button:
        _test_button(box, pg)
    result = connections.state(pg.id)
    if result is not None:
        line = box.column(align=True)
        line.alert = result.level == "ERROR"
        draw_wrapped(line, result.text, "CHECKMARK" if result.level == "INFO" else ("TIME" if result.running else "ERROR"))


def _draw_pin(box, pg) -> None:
    """The trusted certificate of a printer that pins: what is trusted, the pending decision, and the way to forget it."""
    pin = box.column(align=True)
    row = pin.row(align=True)
    if pg.pin:
        row.label(text="Trusted certificate: " + short_fingerprint(pg.pin), icon="CHECKMARK")
        row.operator(f"{_OP}.printer_forget_pin", text="Forget").printer_id = pg.id
    else:
        row.label(text="No certificate trusted yet", icon="DOT")
    problem = printers.tls_problem(pg.id)
    if problem is None:
        return
    if problem.kind == "unknown":
        pin.alert = True
        pin.label(text="This device's certificate is not trusted yet.", icon="ERROR")
        pin.alert = False
        pin.operator(f"{_OP}.printer_trust_cert", text="Review and trust certificate...", icon="LOCKED").printer_id = pg.id
    else:
        pin.alert = True
        pin.label(text="The device presented a different certificate than the one you trusted.", icon="ERROR")
        pin.label(text="Connection refused. If the device was replaced or reset, forget the trusted certificate.")


def short_fingerprint(fingerprint: str) -> str:
    from ...core.network.tls import format_fingerprint
    text = format_fingerprint(fingerprint)
    return f"{text[:11]}...{text[-11:]}"

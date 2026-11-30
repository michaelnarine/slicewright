# SPDX-License-Identifier: GPL-3.0-or-later
"""core/printer_library.py (the saved printers) and the record helpers the library UI uses."""
from __future__ import annotations

import json
import os
import stat

import pytest
from slicewright.core import printer_library as lib, printers as p
from slicewright.core.profiles import models

from profile_helpers import build, make_archive, preset
from slicewright.core.profiles.source import ProfileSource

PIN = "ab12" * 16


def bambu(name="P2S", serial="22E00A000000001", **kw):
    kw.setdefault("host", "192.168.1.50")
    options = kw.pop("options", {"serial": serial})
    return p.new_record(kind=p.BAMBU_LAN, name=name, options=options, **kw)


# -- the file ----------------------------------------------------------------------------------------------------

def test_no_file_is_not_an_empty_library(tmp_path):
    assert lib.load(str(tmp_path / "printers.json")) is None
    assert lib.stamp(str(tmp_path / "printers.json")) is None


def test_save_and_load_round_trip_private_and_without_leftovers(tmp_path):
    path = str(tmp_path / "sub" / "printers.json")
    records = [bambu(secret_saved=True, preset="sys:BBL/X", options={"serial": "ABCD1234", "pin": PIN}),
               p.new_record(kind=p.MOONRAKER, name="Voron", host="voron.local", port=7126,
                            options={"https": True, "base_path": "/k"})]
    lib.save(path, records)
    assert lib.load(path) == records
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert os.listdir(tmp_path / "sub") == ["printers.json"]


def test_upsert_replaces_by_id_keeps_the_others_and_remove(tmp_path):
    path = str(tmp_path / "printers.json")
    a, b = bambu("A"), bambu("B", serial="SERIALB1")
    lib.upsert(path, a)
    lib.upsert(path, b)
    a.host = "192.168.1.99"
    lib.upsert(path, a)
    assert [(r.name, r.host) for r in lib.load(path)] == [("A", "192.168.1.99"), ("B", "192.168.1.50")]
    lib.remove(path, a.id)
    assert [r.name for r in lib.load(path)] == ["B"]
    lib.remove(str(tmp_path / "none.json"), a.id)
    assert not (tmp_path / "none.json").exists()


def test_a_half_typed_record_is_kept_but_unknown_and_credential_options_are_not(tmp_path):
    path = str(tmp_path / "printers.json")
    rec = bambu(host="", options={"serial": "ab", "access_code": "12345678", "https": True})
    lib.save(path, [rec])
    assert "12345678" not in open(path).read()
    assert lib.load(path)[0].options == {"serial": "ab"}


def test_reading_drops_what_it_cannot_trust():
    good = {"id": "abc", "kind": "bambu_lan", "name": "n", "host": "h", "port": 70000, "secret_ref": "../x",
            "secret_saved": True, "extra": 1, "options": {"serial": 5, "pin": "x" * 500}}
    items = [good, dict(good), {"id": "../etc", "kind": "bambu_lan"}, {"id": "k", "kind": "ftp"}, "text", None]
    [only] = lib.decode(json.dumps({"version": 1, "printers": items}))
    assert (only.id, only.port, only.secret_ref, only.secret_saved, only.options) == ("abc", 0, "", False, {})


@pytest.mark.parametrize("text", ["", "{", "[]", '{"printers": {}}', '{"version": 2, "printers": []}', "[" * 100000])
def test_a_damaged_or_newer_file_raises(tmp_path, text):
    path = tmp_path / "printers.json"
    path.write_text(text)
    with pytest.raises(lib.LibraryError):
        lib.load(str(path))
    with pytest.raises(lib.LibraryError):
        lib.upsert(str(path), bambu())
    assert path.read_text() == text                                     # never overwritten
    assert lib.set_aside(str(path)).endswith(".damaged") and not path.exists()


def test_too_large_or_unwritable(tmp_path):
    path = tmp_path / "printers.json"
    path.write_bytes(b" " * (lib.MAX_BYTES + 1))
    with pytest.raises(lib.LibraryError, match="too large"):
        lib.load(str(path))
    with pytest.raises(lib.LibraryError, match="at most"):
        lib.save(str(path), [bambu(name=str(i)) for i in range(lib.MAX_PRINTERS + 1)])
    blocker = tmp_path / "file"
    blocker.write_text("")
    with pytest.raises(lib.LibraryError, match="could not be saved"):
        lib.save(str(blocker / "printers.json"), [bambu()])


# -- the next step and finding a saved printer -------------------------------------------------------------------

def test_next_step_walks_a_bambu_printer_to_ready():
    rec = p.new_record(kind=p.BAMBU_LAN)
    steps = [p.next_step(rec)[0]]
    rec.host = "192.168.1.50"
    steps.append(p.next_step(rec)[0])
    rec.options = {"serial": "ABCD1234"}
    steps.append(p.next_step(rec)[0])
    rec.secret_saved = True
    steps.append(p.next_step(rec)[0])
    rec.options["pin"] = PIN
    steps.append(p.next_step(rec)[0])
    assert steps == [p.NEEDS_HOST, p.NEEDS_SERIAL, p.NEEDS_SECRET, p.NEEDS_TRUST, p.READY]
    rec.host = "bad host"
    assert p.next_step(rec)[0] == p.NEEDS_FIX


def test_next_step_of_http_printers():
    moon = p.new_record(kind=p.MOONRAKER, host="voron.local")
    assert p.next_step(moon)[0] == p.READY
    assert p.next_step(p.new_record(kind=p.OCTOPRINT, host="octopi.local"))[0] == p.NEEDS_SECRET


def test_with_serial_matches_bambu_printers_without_case():
    rec = bambu(serial="ABCD1234")
    other = p.new_record(kind=p.OCTOPRINT)
    assert p.with_serial([other, rec], " abcd1234 ") is rec
    assert p.with_serial([rec], "OTHER") is None and p.with_serial([rec], "") is None


# -- pairing a preset with an announced model code ----------------------------------------------------------------

def _index(tmp_path):
    def model(name, code, nozzles):
        return {"type": "machine_model", "name": name, "model_id": code, "nozzle_diameter": nozzles}

    def machine(name, printer_model, nozzle):
        return preset("machine", name, printer_model=printer_model, printer_variant=nozzle)

    path = make_archive(tmp_path, {
        "BBL/machine/m.json": model("Lab P", "N7", "0.2;0.4;0.6"), "BBL/machine/n.json": model("Lab Q", "Q1", "0.6"),
        "BBL/machine/p2.json": machine("Lab P 0.2", "Lab P", "0.2"),
        "BBL/machine/p4.json": machine("Lab P 0.4", "Lab P", "0.4"),
        "BBL/machine/p6.json": machine("Lab P 0.6", "Lab P", "0.6"),
        "BBL/machine/q6.json": machine("Lab Q 0.6", "Lab Q", "0.6")})
    with ProfileSource(path) as src:
        return build(src)


def test_preset_for_an_announced_model(tmp_path):
    index = _index(tmp_path)

    def name(*args):
        found = models.printer_for_announced(index, "BBL", *args)
        return found.name if found else None

    assert name("N7") == "Lab P 0.4"
    assert name("N7", "sys:BBL/Lab P 0.6") == "Lab P 0.6"                # the scene's nozzle of the same model
    assert name("N7", "sys:BBL/Lab Q 0.6") == "Lab P 0.4"                # another model's preset is not taken
    assert name("Q1") == "Lab Q 0.6"
    assert name("zz") is None and name("") is None
    assert models.model_by_id(index, "Other", "N7") is None

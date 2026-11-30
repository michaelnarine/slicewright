# SPDX-License-Identifier: GPL-3.0-or-later
"""Run inside Blender: the saved printer library behind the preferences, and "Find printers on this network"
(03 sections 8.5 and 8.8). Everything is in a temporary user folder; the search listens on a loopback port."""
import json
import os
import socket
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bl_common  # noqa: E402

import bpy  # noqa: E402

REAL = os.environ.get("SLICEWRIGHT_CHECK_BACKEND") == "real"
BUILD = os.path.join(bl_common.TESTS_DIR, os.pardir, os.pardir, "engine", "build", "engine", "python")
if REAL:
    if not os.environ.get("SLICEWRIGHT_ENGINE_PATH") and os.path.isdir(os.path.join(BUILD, "slicewright_engine")):
        os.environ["SLICEWRIGHT_ENGINE_PATH"] = os.path.abspath(BUILD)
    os.environ["SLICEWRIGHT_ENGINE_MODULE"] = "slicewright_engine"
else:
    os.environ["SLICEWRIGHT_ENGINE_MODULE"] = "fake_engine"
SECRET = "SLICEWRIGHT-TEST-SECRET-5c1e"
SERIAL = "22E00A000000001"
PIN = "ab12" * 16


class Base(unittest.TestCase):
    def setUp(self):
        import slicewright
        from slicewright import prefs
        from slicewright.blender import discovery, library, paths, printer_store, printers, printers_pg, secrets_rt, timers
        from slicewright.core import printer_library
        from slicewright.core.network import access, secrets as core_secrets
        self.addon, self.prefs_mod, self.discovery, self.store, self.printers = (
            slicewright, prefs, discovery, printer_store, printers)
        self.pg_mod, self.file, self.library, self.timers = printers_pg, printer_library, library, timers
        self.access = access
        if REAL:
            from slicewright.engine import adapter
            adapter.add_engine_paths()
            try:
                import slicewright_engine  # noqa: F401
            except ImportError:
                self.skipTest("slicewright_engine is not built")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        paths.set_override(self.tmp.name)
        self.addCleanup(paths.set_override, None)
        bl_common.fresh_scene()
        self.addCleanup(self.addon.unregister)
        self.addon.register()
        self.items = {}
        memory = type("Store", (core_secrets.SecretStore,), {
            "name": "test keychain", "available": lambda s: True, "get": lambda s, r: self.items.get(r),
            "set": lambda s, r, v: self.items.__setitem__(r, v),
            "delete": lambda s, r: self.items.pop(r, None) is not None})()
        secrets_rt.set_manager(core_secrets.SecretManager(
            memory, core_secrets.FileSecretStore(os.path.join(self.tmp.name, "f.json"))))
        self.entry = None
        self.new_preferences()
        self.addCleanup(self.drop_preferences)
        self.path = os.path.join(self.tmp.name, "printers", "printers.json")

    def new_preferences(self):
        self.entry = bpy.context.preferences.addons.new()
        self.entry.module = self.prefs_mod._package()
        self.prefs = bpy.context.preferences.addons[self.prefs_mod._package()].preferences
        self.prefs.printers.clear()

    def drop_preferences(self):
        if self.entry is not None:
            kept = bpy.context.preferences.addons[self.prefs_mod._package()].preferences      # None once unregistered
            if kept is not None:
                kept.printers.clear()
            bpy.context.preferences.addons.remove(self.entry)
            self.entry = None

    def add(self, kind="bambu_lan"):
        self.assertEqual(bpy.ops.slicewright.printer_add(kind=kind), {"FINISHED"})
        return self.prefs.printers[-1]

    def saved(self):
        return self.file.load(self.path)


class LibraryTests(Base):
    def test_every_change_is_written_at_once(self):
        self.assertIsNone(self.saved())
        pg = self.add()
        self.assertEqual([r.id for r in self.saved()], [pg.id])
        pg.name, pg.host, pg.serial, pg.port, pg.preset = "Desk P2S", "192.168.1.50", SERIAL, 991, "sys:BBL/x"
        [rec] = self.saved()
        self.assertEqual((rec.name, rec.host, rec.options, rec.port, rec.preset),
                         ("Desk P2S", "192.168.1.50", {"serial": SERIAL}, 991, "sys:BBL/x"))
        bpy.ops.slicewright.printer_secret("EXEC_DEFAULT", printer_id=pg.id, secret=SECRET)
        self.assertTrue(self.saved()[0].secret_saved)
        self.printers.pin_store(self.prefs).set(pg.id, PIN)
        self.assertEqual(self.saved()[0].options["pin"], PIN)
        self.assertNotIn(SECRET, open(self.path).read())
        bpy.ops.slicewright.printer_secret_clear("EXEC_DEFAULT", printer_id=pg.id)
        self.assertFalse(self.saved()[0].secret_saved)
        http = self.add("moonraker")
        http.use_https, http.tls_mode, http.base_path = True, "pin", "/k"
        self.assertEqual(self.saved()[1].options, {"https": True, "tls": "pin", "base_path": "/k"})
        bpy.ops.slicewright.printer_remove("EXEC_DEFAULT", printer_id=self.prefs.printers[0].id)
        self.assertEqual([r.kind for r in self.saved()], ["moonraker"])

    def test_the_library_comes_back_after_the_preferences_were_lost(self):
        pg = self.add()
        pg.name, pg.host, pg.serial = "Desk P2S", "192.168.1.50", SERIAL
        pid = pg.id
        bpy.ops.slicewright.printer_secret("EXEC_DEFAULT", printer_id=pid, secret=SECRET)
        self.addon.unregister()                       # disabled, and its preferences with it
        self.drop_preferences()
        self.addon.register()
        self.new_preferences()
        self.assertTrue(self.store.sync(self.prefs))
        [back] = self.prefs.printers
        self.assertEqual((back.id, back.name, back.host, back.serial, back.secret_saved),
                         (pid, "Desk P2S", "192.168.1.50", SERIAL, True))
        self.assertTrue(back.expanded)                # not ready yet (no trusted certificate): shown open

    def test_a_ready_printer_is_loaded_collapsed(self):
        pg = self.add("moonraker")
        pg.host = "voron.local"
        self.prefs.printers.clear()
        self.store._state.seen = None
        self.store.sync(self.prefs)
        self.assertFalse(self.prefs.printers[0].expanded)

    def test_printers_saved_before_the_library_are_written_to_it(self):
        from slicewright.core import printers as core
        old = self.prefs.printers.add()
        self.pg_mod.fill(old, core.new_record(kind="moonraker", name="Old", host="old.local"))
        self.assertIsNone(self.saved())
        self.store.sync(self.prefs)
        self.assertEqual([r.name for r in self.saved()], ["Old"])

    def test_an_edit_before_the_first_load_keeps_the_printers_saved_before_the_library(self):
        from slicewright.core import printers as core
        for name in ("Old", "Older"):
            self.pg_mod.fill(self.prefs.printers.add(), core.new_record(kind="moonraker", name=name))
        self.assertIsNone(self.saved())
        self.prefs.printers[1].host = "older.local"           # edited before anything synced
        self.assertEqual([(r.name, r.host) for r in self.saved()], [("Old", ""), ("Older", "older.local")])
        self.store.sync(self.prefs)
        self.assertEqual([p.name for p in self.prefs.printers], ["Old", "Older"])

    def test_the_file_wins_over_stale_preferences_and_picks_up_another_writer(self):
        from slicewright.core import printers as core
        pg = self.add("moonraker")
        pg.host = "a.local"
        other = core.new_record(kind="moonraker", name="From elsewhere", host="b.local")
        self.file.upsert(self.path, other)                   # another Blender saved a printer
        added = self.add("octoprint")                         # ... and this one must not lose it
        self.assertEqual([p.name for p in self.prefs.printers], ["Printer", "From elsewhere", added.name])
        self.assertEqual(len(self.saved()), 3)

    def test_a_property_edit_does_not_lose_another_writers_printer(self):
        from slicewright.core import printers as core
        pg = self.add("moonraker")
        self.file.upsert(self.path, core.new_record(kind="moonraker", name="From elsewhere"))
        pg.host = "edited.local"
        self.assertEqual([(r.name, r.host) for r in self.saved()], [("Printer", "edited.local"), ("From elsewhere", "")])
        self.store.sync(self.prefs)
        self.assertEqual([p.name for p in self.prefs.printers], ["Printer", "From elsewhere"])

    def test_a_damaged_file_is_reported_set_aside_and_rebuilt_never_silently_dropped(self):
        pg = self.add("moonraker")
        with open(self.path, "w") as f:
            f.write("{broken")
        self.assertTrue(self.store.sync(self.prefs))
        self.assertIn("damaged", self.store.error())
        self.assertEqual(len(self.prefs.printers), 1)         # what was shown stays
        pg = self.prefs.printers[0]
        pg.host = "a.local"
        self.assertEqual([r.host for r in self.saved()], ["a.local"])
        self.assertEqual(open(self.path + ".damaged").read(), "{broken")
        self.assertEqual(self.store.error(), "")

    def test_the_register_timer_loads_the_library(self):
        self.add()
        self.prefs.printers.clear()
        self.store._state.seen = None
        self.assertIn(self.store._first_sync, self.addon.blender.registry.state.timers)
        self.assertIsNone(self.store._first_sync())
        self.assertEqual(len(self.prefs.printers), 1)


class FindTests(Base):
    def setUp(self):
        super().setUp()
        self.access.set_provider(lambda: self.access.ALLOW)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]

    def search(self, *datagrams, duration=0.8):
        self.assertIsNone(self.discovery.start(duration, ports=(self.port,), bind_host="127.0.0.1"))
        self.assertTrue(self.discovery.is_running())
        runner = self.timers.runner
        sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(sender.close)
        deadline = time.monotonic() + 30
        while self.discovery.is_running() and time.monotonic() < deadline:
            runner.tick()
            for data in datagrams:                    # a printer repeats itself (and the socket may not be open yet)
                sender.sendto(data, ("127.0.0.1", self.port))
            time.sleep(0.02)
        self.assertFalse(self.discovery.is_running())

    def draw(self):
        from slicewright.blender.ui import printers_box
        box = mock.MagicMock()
        printers_box.draw(box, self.prefs)
        return " ".join(str(c) for c in box.mock_calls)

    def test_find_save_and_update_the_address(self):
        import fake_net
        self.search(fake_net.bambu_announcement(SERIAL, name="Desk P2S"))
        self.assertEqual(self.discovery.message(), ("INFO", "Found 1 printer"))
        text = self.draw()
        for expected in ("Desk P2S", "127.0.0.1", "ends in 0001", "printer_add_found"):
            self.assertIn(expected, text)
        self.assertNotIn(SERIAL[:8], text)
        self.assertEqual(bpy.ops.slicewright.printer_add_found(serial=SERIAL), {"FINISHED"})
        [rec] = self.saved()
        self.assertEqual((rec.kind, rec.name, rec.host, rec.options, rec.secret_saved),
                         ("bambu_lan", "Desk P2S", "127.0.0.1", {"serial": SERIAL}, False))
        self.assertIn("Next: Set the access code", self.draw())
        with self.assertRaisesRegex(RuntimeError, "already saved as Desk P2S"):
            bpy.ops.slicewright.printer_add_found(serial=SERIAL)
        text = self.draw()
        self.assertIn("Saved as Desk P2S", text)
        self.assertNotIn("printer_update_address", text)
        self.prefs.printers[0].host = "192.168.1.9"           # the printer moved
        text = self.draw()
        self.assertIn("Its saved address is 192.168.1.9", text)
        self.assertIn("printer_update_address", text)
        self.printers.pin_store(self.prefs).set(rec.id, PIN)
        self.assertEqual(bpy.ops.slicewright.printer_update_address(serial=SERIAL), {"FINISHED"})
        self.assertEqual((self.saved()[0].host, self.saved()[0].options["pin"]), ("127.0.0.1", PIN))

    def test_a_cloud_mode_printer_is_flagged_and_nothing_heard_says_what_to_check(self):
        import fake_net
        self.search(fake_net.bambu_announcement(SERIAL, connect="cloud"))
        self.assertIn("cloud mode", self.draw())
        self.search()
        level, text = self.discovery.message()
        self.assertEqual(level, "WARNING")
        self.assertIn("No printer was heard", text)
        self.assertEqual(self.discovery.found(), [])
        with self.assertRaisesRegex(RuntimeError, "search again"):
            bpy.ops.slicewright.printer_add_found(serial=SERIAL)

    def test_a_busy_port_is_explained(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other:
            other.bind(("127.0.0.1", self.port))
            self.search()
        level, text = self.discovery.message()
        self.assertEqual(level, "ERROR")
        self.assertIn("Quit Bambu Studio", text)

    def test_offline_refuses_and_greys_the_button(self):
        from slicewright.blender import online
        self.access.set_provider(online.blender_access)       # background Blender starts offline
        self.assertIn("Allow Online Access", self.discovery.start())
        self.assertFalse(self.discovery.is_running())
        self.assertFalse(bpy.ops.slicewright.printers_find.poll())

    def test_stop_and_unregister(self):
        self.assertIsNone(self.discovery.start(30, ports=(self.port,), bind_host="127.0.0.1"))
        self.timers.runner.tick()
        self.assertIn("printers_find_cancel", self.draw())
        self.assertEqual(self.discovery.start(), "A search is already running")
        self.assertEqual(bpy.ops.slicewright.printers_find_cancel(), {"FINISHED"})
        self.assertEqual(self.discovery.message(), ("INFO", "Search cancelled"))
        self.assertIsNone(self.discovery.start(30, ports=(self.port,), bind_host="127.0.0.1"))
        self.timers.runner.tick()
        self.addon.unregister()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("127.0.0.1", self.port))                  # the socket was closed

    @unittest.skipUnless(REAL, "the fake engine's profiles have no Bambu model codes")
    def test_a_found_printer_gets_the_preset_of_its_model(self):
        import fake_net
        self.discovery.clear()
        self.library.request()
        deadline = time.monotonic() + 60
        while self.library.get() is None and time.monotonic() < deadline:
            self.timers.runner.tick()
        self.assertIsNotNone(self.library.get())
        sw = bpy.context.scene.slicewright
        sw.printer_id = "sys:BBL/Bambu Lab P2S 0.6 nozzle"
        self.search(fake_net.bambu_announcement(SERIAL, model="N7"),
                    fake_net.bambu_announcement("030A0000000001", model="N1"),
                    fake_net.bambu_announcement("ZZZ000000001", model="NOPE"))
        self.assertIn("Bambu Lab A1 mini", self.draw())
        for serial in (SERIAL, "030A0000000001", "ZZZ000000001"):
            bpy.ops.slicewright.printer_add_found(serial=serial)
        self.assertEqual([r.preset for r in self.saved()],
                         ["sys:BBL/Bambu Lab P2S 0.6 nozzle", "sys:BBL/Bambu Lab A1 mini 0.4 nozzle", ""])


if __name__ == "__main__":
    bl_common.run(__name__)

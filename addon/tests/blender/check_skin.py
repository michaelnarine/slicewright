# SPDX-License-Identifier: GPL-3.0-or-later
"""Run inside Blender: the "Non-planar top skin" option reaches the slice request, keeps the preview in step and says
why a plate cannot be sliced that way. Against the fake engine; the printing is the real engine's
(tests/real/test_real_skin.py)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bl_common  # noqa: E402

import bpy  # noqa: E402

from check_mode import ModeBase  # noqa: E402
from relief_parts import hemisphere  # noqa: E402


class SkinTests(ModeBase):
    def setUp(self):
        super().setUp()
        from slicewright.blender import frame, slice_inputs, staleness
        self.inputs, self.staleness = slice_inputs, staleness
        bpy.data.objects.remove(self.cube)
        v, t = hemisphere(15.0, centre=(0.0, 0.0), rings=30, sides=60)
        me = bpy.data.meshes.new("Dome")
        me.from_pydata([tuple(float(c) for c in p) for p in v], [], t.tolist())
        me.update()
        self.dome = bpy.data.objects.new("Dome", me)
        self.scene.collection.objects.link(self.dome)
        self.add(self.dome)
        self.assertIsNotNone(frame.offset_mm(self.scene))
        self.sw.printer_edits.nozzle_height = 4.2                      # as the P2S preset says

    def add(self, ob):
        for other in self.scene.objects:
            other.select_set(other is ob)
        bpy.context.view_layer.objects.active = ob
        bpy.ops.slicewright.plate_add()

    def test_off_by_default_and_three_layers(self):
        self.assertFalse(self.sw.top_skin)
        self.assertEqual(self.sw.skin_layers, 3)
        self.assertFalse(self.inputs.build_request(bpy.context).process.get("z_skin_paths"))

    def test_on_sends_the_lowered_core_and_the_paths(self):
        self.sw.top_skin = True
        request = self.inputs.build_request(bpy.context)
        self.assertEqual(request.process["z_skin_paths"].split().count("L"), 3)
        self.assertAlmostEqual(float(request.objects[0].vertices[:, 2].max()), 15.0 - 0.6, delta=0.05)
        self.assertIn("top_skin", [i["code"] for i in request.issues])
        self.assertAlmostEqual(max(v.co.z for v in self.dome.data.vertices), 15.0, delta=1e-4)    # model untouched
        self.sw.skin_layers = 2
        self.assertEqual(self.inputs.build_request(bpy.context).process["z_skin_paths"].split().count("L"), 2)

    def test_a_skin_slice_is_not_out_of_date_and_changing_it_is(self):
        self.sw.top_skin = True
        self.assertEqual(bpy.ops.slicewright.slice(), {"FINISHED"})
        self.pump()
        self.assertEqual(self.sw.job_state, "done", self.sw.job_message)
        self.assertIs(self.staleness.check_now(self.scene, objects=True), False)
        self.sw.skin_layers = 4
        self.assertIs(self.staleness.check_now(self.scene), True)

    def test_ironing_is_off_by_default_and_adds_its_lines_from_the_preset(self):
        self.sw.top_skin = True
        self.assertFalse(self.sw.skin_ironing)
        self.assertNotIn("I", self.inputs.build_request(bpy.context).process["z_skin_paths"].split())
        self.sw.skin_ironing = True
        request = self.inputs.build_request(bpy.context)
        words = request.process["z_skin_paths"].split()
        self.assertIn("I", words)
        self.assertGreater(float(words[words.index("I") + 1]), 0)
        self.assertIn("ironed", " ".join(i["message"] for i in request.issues if i["code"] == "top_skin"))

    def test_switching_ironing_on_puts_the_slice_out_of_date(self):
        self.sw.top_skin = True
        self.assertEqual(bpy.ops.slicewright.slice(), {"FINISHED"})
        self.pump()
        self.assertIs(self.staleness.check_now(self.scene, objects=True), False)
        self.sw.skin_ironing = True
        self.assertIs(self.staleness.check_now(self.scene), True)

    def test_the_transition_is_1_mm_by_default_and_changing_it_replans(self):
        self.sw.top_skin = self.sw.skin_ironing = True
        self.assertAlmostEqual(self.sw.skin_iron_transition, 1.0)
        wide = self.inputs.build_request(bpy.context).process["z_skin_paths"]
        self.sw.skin_iron_transition = 0.0
        self.assertNotEqual(self.inputs.build_request(bpy.context).process["z_skin_paths"], wide)

    def test_what_it_cannot_do_says_why(self):
        self.sw.top_skin = True
        self.sw.curved_layers = True
        with self.assertRaisesRegex(self.inputs.InputError, "not both"):
            self.inputs.build_request(bpy.context)
        self.sw.curved_layers = False
        self.add(bl_common.add_cube("Second", 10.0, (-60.0, 0.0, 5.0)))
        with self.assertRaisesRegex(self.inputs.InputError, "exactly one object"):
            self.inputs.build_request(bpy.context)


if __name__ == "__main__":
    bl_common.run(__name__)

# SPDX-License-Identifier: GPL-3.0-or-later
"""Run inside Blender: the "Curved layers" option reaches the slice request, keeps the preview in step (no false
"out of date"), and says why a plate cannot be sliced that way. Against the fake engine; the bending itself is the
real engine's (tests/real/test_real_relief.py)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bl_common  # noqa: E402

import bpy  # noqa: E402

from check_mode import ModeBase  # noqa: E402
from relief_parts import wavy_block  # noqa: E402


class ReliefTests(ModeBase):
    def setUp(self):
        super().setUp()
        from slicewright.blender import slice_inputs, staleness
        self.inputs, self.staleness = slice_inputs, staleness
        bpy.data.objects.remove(self.cube)
        v, t = wavy_block(centre=(120.0, 120.0))
        offset = self.frame_offset()
        me = bpy.data.meshes.new("Wave")
        me.from_pydata([(float(x - offset[0]), float(y - offset[1]), float(z)) for x, y, z in v], [], t.tolist())
        me.update()
        self.wave = bpy.data.objects.new("Wave", me)
        self.scene.collection.objects.link(self.wave)
        self.add(self.wave)
        self.vertices = len(me.vertices)

    def frame_offset(self):
        from slicewright.blender import frame
        return frame.offset_mm(self.scene)

    def add(self, ob):
        for other in self.scene.objects:
            other.select_set(other is ob)
        bpy.context.view_layer.objects.active = ob
        bpy.ops.slicewright.plate_add()

    def test_off_by_default_and_the_request_is_the_plate_as_it_is(self):
        self.assertFalse(self.sw.curved_layers)
        request = self.inputs.build_request(bpy.context)
        self.assertFalse(request.process.get("z_warp_field"))
        self.assertEqual(len(request.objects[0].vertices), self.vertices)

    def test_on_flattens_the_object_and_sends_the_field(self):
        self.sw.curved_layers = True
        request = self.inputs.build_request(bpy.context)
        (ob,) = request.objects
        self.assertGreater(len(ob.vertices), self.vertices)
        self.assertLess(float(ob.vertices[:, 2].max()), 8.05)                      # the 9 mm wave pressed flat
        self.assertTrue(request.process["z_warp_field"])
        self.assertEqual(request.process["enable_arc_fitting"], "0")
        self.assertIn("curved_layers", [i["code"] for i in request.issues])
        self.assertEqual(len(self.wave.data.vertices), self.vertices)              # the model is untouched

    def test_a_curved_slice_is_not_out_of_date_and_turning_it_off_is(self):
        self.sw.curved_layers = True
        self.assertEqual(bpy.ops.slicewright.slice(), {"FINISHED"})
        self.pump()
        self.assertEqual(self.sw.job_state, "done", self.sw.job_message)
        self.assertIs(self.staleness.check_now(self.scene, objects=True), False)
        self.sw.curved_layers = False
        self.assertIs(self.staleness.check_now(self.scene, objects=True), True)
        self.sw.curved_layers = True
        self.assertIs(self.staleness.check_now(self.scene), False)

    def test_a_plate_it_cannot_do_says_why(self):
        self.sw.curved_layers = True
        self.add(bl_common.add_cube("Second", 10.0, (-60.0, 0.0, 5.0)))
        with self.assertRaisesRegex(self.inputs.InputError, "exactly one object"):
            self.inputs.build_request(bpy.context)


if __name__ == "__main__":
    bl_common.run(__name__)

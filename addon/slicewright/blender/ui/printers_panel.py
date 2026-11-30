# SPDX-License-Identifier: GPL-3.0-or-later
"""The "My printers" panel under Send (03 section 8.5): the printer library in the sidebar, so printers can be found,
saved and set up without opening the preferences. It draws the same content as the preferences' Printers box."""
from __future__ import annotations

import bpy

from ...names import PACKAGE_ID, TAB_NAME, panel_order
from . import printers_box


class SLICEWRIGHT_PT_printers(bpy.types.Panel):
    bl_idname = f"{PACKAGE_ID.upper()}_PT_printers"
    bl_label = "My printers"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = TAB_NAME
    bl_order = panel_order("printers")
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        from ... import prefs
        printers_box.draw(self.layout, prefs.get(), heading=False)


classes = (SLICEWRIGHT_PT_printers,)

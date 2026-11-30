# SPDX-License-Identifier: GPL-3.0-or-later
"""Preview panel in the N-panel "Slicer" tab: view, scrubbing, visibility (03 sections 1.1 and 7.5)."""
from __future__ import annotations

import bpy

from ...names import OP_PREFIX, PACKAGE_ID, TAB_NAME, panel_order
from ...core import preview_data as pd
from ...core import preview_legend as legend
from ..ui import choice
from . import chips
from ..labels import draw_wrapped
from . import props as preview_props
from . import runtime


def _step(layout, text, target, delta, icon=None):
    op = layout.operator(f"{PACKAGE_ID}.preview_step", text=text, icon=icon or 'NONE')
    op.target, op.delta = target, delta


def draw_status(layout, ctl) -> None:
    """Upload progress, budget notices and errors."""
    if ctl.error is not None:
        layout.alert = True
        draw_wrapped(layout, f"Preview failed: {ctl.error}", 'ERROR')
        layout.alert = False
        return
    if not ctl.done:
        layout.progress(factor=ctl.progress, type='BAR', text="Uploading preview")
    for msg in ctl.messages:
        col = layout.column(align=True)
        draw_wrapped(col, msg, 'INFO')


def draw_legend(layout, rt, p) -> None:
    """Per-role visibility, colour, time, share and filament; a ramp chip for range views."""
    mode = pd.shader_mode_for(p.view_type)
    stats = rt.result.stats
    if mode == pd.RANGE_MODE:
        lo, hi = rt.controller.value_range
        row = layout.row(align=True)
        row.label(text=f"{lo:.3g}")
        row.label(text="", icon_value=chips.gradient())
        row.label(text=f"{hi:.3g}")
        return
    role_ids = rt.renderer.role_ids
    col = layout.column(align=True)
    narrow = choice.available_chars() < 48          # the sidebar: the filament length would be cut off
    for r in legend.legend_rows(stats, role_ids):
        row = col.row(align=True)
        name = row.row(align=True)          # no fixed split: each side takes what its own text needs
        name.alignment = "LEFT"
        # The chip sits on the panel, beside a checkbox: as a button's icon it vanished into the blue "on" state
        # for blue features (bridges).
        name.label(text="", icon_value=chips.chip(r.color))
        name.prop(p, "role_mask", index=r.role_id, text=r.label)
        right = row.row(align=True)
        right.alignment = "RIGHT"
        gap = " " if narrow else "  "
        right.label(text=f"{legend.format_duration(r.time_s)}{gap}{r.percent:.0f}%"
                    + ("" if narrow else f"{gap}{r.filament_m:.2f} m"))


def draw_summary(layout, rt) -> None:
    col = layout.column(align=True)
    for line in legend.summary_lines(rt.result.stats):
        col.label(text=line)


class SLICEWRIGHT_PT_preview(bpy.types.Panel):
    bl_idname = f"{OP_PREFIX}_PT_preview"
    bl_label = "Preview"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = TAB_NAME
    bl_order = panel_order("preview")

    @classmethod
    def poll(cls, context):
        return runtime.get(context.scene) is not None and context.scene.slicewright.mode == "PREVIEW"

    def draw(self, context):
        layout = self.layout
        rt = runtime.get(context.scene)
        p = preview_props.of(context.scene)
        draw_status(layout, rt.controller)
        layout.prop(p, "view_type", text="")
        if p.view_type not in ("feature", "filament", "nozzle", "color"):
            row = layout.row(align=True)
            row.prop(p, "range_fixed", text="Fixed range")
            sub = row.row(align=True)
            sub.active = p.range_fixed
            sub.prop(p, "range_min", text="")
            sub.prop(p, "range_max", text="")
        box = layout.box()
        n = len(rt.layers["z"])
        row = box.row(align=True)
        row.prop(p, "layer_hi_number", text=f"Top layer (of {n})")
        _step(row, "", "TOP", -1, 'TRIA_DOWN')
        _step(row, "", "TOP", 1, 'TRIA_UP')
        row = box.row(align=True)
        row.prop(p, "layer_lo_number", text="Bottom layer")
        _step(row, "", "BOTTOM", -1, 'TRIA_DOWN')
        _step(row, "", "BOTTOM", 1, 'TRIA_UP')
        row = box.row(align=True)
        row.prop(p, "scrub_moves", text="Scrub moves")
        sub = row.row(align=True)
        sub.active = p.scrub_moves
        sub.prop(p, "move_number", text="")
        _step(sub, "", "MOVE", -1, 'TRIA_LEFT')
        _step(sub, "", "MOVE", 1, 'TRIA_RIGHT')
        col = layout.column(align=True)
        col.prop(p, "show_travel")
        col.prop(p, "show_retracts")
        col.prop(p, "show_seams")
        col.prop(p, "show_toolchanges")
        col.prop(p, "grey_below")
        layout.prop(p, "quality", expand=True)
        row = layout.row(align=True)
        row.prop(p, "show_sliders", text="Sliders")
        sub = row.row(align=True)
        sub.active = p.show_sliders
        sub.prop(p, "slider_follow", text="Push")
        row = layout.row(align=True)
        row.label(text="Model")
        row.prop(p, "model_display", expand=True)
        draw_legend(layout.box(), rt, p)
        draw_summary(layout, rt)


classes = (SLICEWRIGHT_PT_preview,)

# SPDX-License-Identifier: GPL-3.0-or-later
"""Preview settings (03 section 2.1 ``preview``): view, layer range, scrub position, visibility.

The group lives at ``Scene.slicewright.preview`` (03 section 2.1): ``blender/props.py`` registers
``classes`` before ``Scene.slicewright`` and points ``preview`` at it. Read it through ``of(scene)``.
"""
from __future__ import annotations

import bpy
from bpy.props import BoolProperty, BoolVectorProperty, EnumProperty, FloatProperty, IntProperty, StringProperty

from ...core import preview_data as pd
from ...core import preview_model as pmodel
from ...core import preview_nav as nav
from . import runtime

VIEW_LABELS = {
    "feature": "Feature type", "speed": "Speed", "actual_speed": "Actual speed", "height": "Layer height",
    "width": "Line width", "flow": "Volumetric flow", "fan": "Fan speed", "temperature": "Temperature",
    "layer_time": "Layer time", "layer_time_log": "Layer time (log)", "filament": "Filament",
    "nozzle": "Nozzle", "color": "Colour print", "pressure_advance": "Pressure advance",
    "acceleration": "Acceleration", "jerk": "Jerk", "z_offset": "Z offset from layer (mm)"}
VIEW_ITEMS = [(v, VIEW_LABELS[v], "") for v in pd.VIEW_MODES]


def _redraw(self, context) -> None:
    runtime.tag_redraw()


def _view_changed(self, context) -> None:
    runtime.view_changed(context.scene)
    runtime.tag_redraw()


def _model_changed(self, context) -> None:
    from .. import model_visibility
    from . import ghost
    ghost.invalidate()
    model_visibility.safe_sync()
    runtime.tag_redraw()


def _count(group, moves: bool) -> int | None:
    """Layers of the scene's result, or moves in its top visible layer; ``None`` without a result."""
    rt = runtime.get(group.id_data)
    if rt is None or nav.layer_count(rt.layers) == 0:
        return None
    if not moves:
        return nav.layer_count(rt.layers)
    return nav.layer_len(rt.layers, nav.clamp(group.scrub(), rt.layers).hi)


def _numbered(attr: str, name: str, description: str, moves: bool = False):
    """A 1-based view of the 0-based property ``attr``, for the panel's number field (nothing of its own is stored)."""
    def get(self):
        return nav.shown_number(getattr(self, attr), _count(self, moves))

    def set_(self, value):
        setattr(self, attr, nav.index_from_number(value, _count(self, moves)))

    return IntProperty(name=name, min=1, get=get, set=set_, options={'SKIP_SAVE'}, description=description)


class SLICEWRIGHT_PG_preview(bpy.types.PropertyGroup):
    view_type: EnumProperty(name="View", items=VIEW_ITEMS, default="feature", update=_view_changed)
    layer_lo: IntProperty(name="Bottom layer", min=0, default=0, update=_redraw,
                          description="First visible layer (0-based)")
    layer_hi: IntProperty(name="Top layer", min=0, default=0, update=_redraw,
                          description="Last visible layer (0-based)")
    scrub_moves: BoolProperty(name="Scrub moves", default=False, update=_redraw,
                              description="Show only the first moves of the top layer")
    move_pos: IntProperty(name="Move", min=0, default=0, update=_redraw,
                          description="Last visible move inside the top layer")
    layer_lo_number: _numbered("layer_lo", "Bottom layer", "First visible layer (the first layer is 1)")
    layer_hi_number: _numbered("layer_hi", "Top layer", "Last visible layer (the first layer is 1)")
    move_number: _numbered("move_pos", "Move", "Last visible move inside the top layer (the first move is 1)",
                           moves=True)
    show_sliders: BoolProperty(
        name="Layer sliders", default=True, update=_redraw,
        description="Draw the layer range slider (right edge) and the move slider (bottom edge) over the 3D view. "
                    "Drag a thumb, drag the bar between them, click the track, or use the mouse wheel over a slider "
                    "(Shift: 10 layers or 100 moves at a time)")
    slider_follow: BoolProperty(
        name="Thumbs push each other", default=False, update=_redraw,
        description="Dragging one layer thumb past the other pushes the other along; off: it stops at the other thumb")
    grey_below: BoolProperty(name="Grey lower layers", default=False, update=_redraw)
    show_travel: BoolProperty(name="Travel", default=False, update=_redraw)
    show_retracts: BoolProperty(name="Retractions", default=False, update=_redraw)
    show_seams: BoolProperty(name="Seams", default=False, update=_redraw)
    show_toolchanges: BoolProperty(name="Tool and colour changes", default=False, update=_redraw)
    quality: EnumProperty(name="Quality", default="TUBES", update=_redraw,
                          items=[("TUBES", "Tubes", "Shaded tubes"),
                                 ("LINES", "Lines", "Flat lines: fastest on big prints")])
    model_display: EnumProperty(
        name="Model", items=pmodel.MODEL_ITEMS, default=pmodel.HIDDEN, update=_model_changed,
        description="What the plate's source objects do in the Preview: Hidden (the toolpaths are not blocked), "
                    "Ghost (drawn faintly) or Shown. Nothing about the objects themselves is changed")
    model_record: StringProperty(
        name="Model filters switched off", default="", options={'HIDDEN'},
        description="Internal: the viewport filters the Preview switched off, so they can be put back after a crash")
    range_fixed: BoolProperty(name="Fixed range", default=False, update=_view_changed,
                              description="Use a fixed min/max instead of the 0.5-99.5 percentile")
    range_min: FloatProperty(name="Min", default=0.0, update=_view_changed)
    range_max: FloatProperty(name="Max", default=100.0, update=_view_changed)
    role_mask: BoolVectorProperty(name="Visible roles", size=32, default=(True,) * 32, update=_redraw)

    def scrub(self) -> nav.Scrub:
        return nav.Scrub(self.layer_lo, self.layer_hi, self.move_pos if self.scrub_moves else None)

    def set_scrub(self, s: nav.Scrub) -> None:
        self.layer_lo, self.layer_hi = s.lo, s.hi
        self.scrub_moves = s.pos is not None
        if s.pos is not None:
            self.move_pos = s.pos


MARKER_PROPS = (("show_retracts", ("Retract", "Unretract")), ("show_seams", ("Seam",)),
                ("show_toolchanges", ("Tool_change", "Color_change", "Pause_print", "Custom_gcode")))


def marker_kinds(props) -> tuple:
    return tuple(kind for attr, kinds in MARKER_PROPS if getattr(props, attr) for kind in kinds)


classes = (SLICEWRIGHT_PG_preview,)


def of(scene) -> SLICEWRIGHT_PG_preview:
    """The preview settings of ``scene``."""
    return scene.slicewright.preview

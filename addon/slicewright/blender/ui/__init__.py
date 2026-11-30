# SPDX-License-Identifier: GPL-3.0-or-later
"""UI panels. The diagnostics panel is always registered; the rest need a usable engine."""
from __future__ import annotations

from .. import registry
from . import (bake_panel, diagnostics, export_panel, issues, object_panel, picker, printers_panel, send_panel, settings,
               slice_panel)

REQUIRES_ENGINE = False
classes = (diagnostics.SLICEWRIGHT_PT_diagnostics,)
top_classes = slice_panel.classes + issues.classes + export_panel.classes + bake_panel.classes + send_panel.classes + printers_panel.classes   # the tab's order is not this order: every panel sets bl_order (names.PANEL_ORDER)
engine_classes = (picker.SLICEWRIGHT_PT_printer, settings.SLICEWRIGHT_PT_settings) + object_panel.classes     # registered only when the engine is usable


def _wanted() -> tuple:
    status = registry.state.status
    ok = status is not None and status.ok
    return (top_classes if ok else ()) + classes + (engine_classes if ok else ())


def register() -> None:
    registry.register_classes(_wanted())


def unregister() -> None:
    registry.unregister_classes(top_classes + classes + engine_classes)
    settings.clear()

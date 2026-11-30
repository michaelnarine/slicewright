# SPDX-License-Identifier: GPL-3.0-or-later
"""Slicewright: an FDM slicer for Blender.

``register`` loads and version-checks the engine first (04 section 10). If it cannot be
used, only the preferences, the copy-diagnostics operator and the diagnostics panel are
registered: the add-on never half-works. Otherwise every stage registers, in order
(03 section 9.1; config_pg comes before props because the Scene group points at the generated class), and ``unregister`` undoes
exactly the stages that registered, in reverse.

Importing this package must not import ``bpy``, so pure-Python tests can import the
``core`` and ``engine`` subpackages.
"""
from __future__ import annotations

import importlib

# (module relative to this package, name used in log messages). Each module has
# ``register()``, ``unregister()`` and ``REQUIRES_ENGINE``.
STAGES = (
    "prefs",
    "blender.library",        # the profile index runtime (search callbacks read it)
    "blender.config_pg",      # generated from sc.config_schema(); props point at it
    "blender.props",          # Scene.slicewright (with .preview and the job state), Object.slicewright
    "blender.issues",         # the merged Issues list and its window-manager mirror (03 section 6.5)
    "blender.operators",
    "blender.ui",
    "blender.preview",        # draw handler, navigation keys (03 section 7); its settings group registers in props
    "blender.mode",           # the Prepare / Preview switch: two operators and the viewport header entry (03 section 1.1)
    "blender.plate",          # bed drawing, plate operators and panel
    "blender.paint",          # paint attributes, operators and panel
    "blender.slicing",        # the slice runner, its poll timer, the load_pre cancel and Ctrl+Shift+R (03 section 6.1)
    "blender.exporting",      # export of the last slice: sources, names, atomic writes (03 section 8.1)
    "blender.baking",         # bake the slice into Curves or a mesh: plan, tick-runner job, tags (03 section 7.11)
    "blender.online",         # Blender's "Allow Online Access" as the one network gate (03 section 8.6)
    "blender.secrets_rt",     # the secret store of this session and what the UI says about it (03 section 8.5)
    "blender.printers",       # the printer library: add, remove, the secret dialog, the saved file (03 section 8.5)
    "blender.connections",    # the "Test connection" operator and the client endpoint: OctoPrint, Moonraker, Bambu LAN (03 section 8)
    "blender.discovery",      # "Find printers on this network": listening for Bambu announcements (03 section 8.8)
    "blender.sending",        # the Send panel's choices (window manager) and the send runtime, incl. a Bambu print start (03 section 8)
    "blender.staleness",      # stale-preview detection (03 section 6.3); its events come from handlers and callbacks
    "blender.workspace",      # the Slicer workspace tab: add / remove operators, menu entries, the wide settings panel (03 section 1.5)
    "blender.timers",         # the single tick timer (core/ticking.py)
    "blender.handlers",
)

_registered: list = []


def _log_dir() -> str | None:
    """``extension_path_user(..., 'logs')``; None when not installed as an extension."""
    try:
        import bpy
        return bpy.utils.extension_path_user(__package__, path="logs", create=True)
    except Exception:  # noqa: BLE001 - e.g. loaded from a source checkout in tests
        return None


def register() -> None:
    from .blender import registry
    from .core import logs
    from .engine import adapter

    if _registered:          # tolerate a double register (e.g. reloading scripts)
        unregister()
    status = adapter.load()
    registry.state.status = status
    registry.state.log_dir = _log_dir()
    logs.setup("WARNING", registry.state.log_dir)
    log = logs.get_logger()
    log.info("%s", status.summary)
    if not status.ok:
        log.error("engine unavailable, registering diagnostics only: %s", status.error)
    try:
        for name in STAGES:
            module = importlib.import_module(f".{name}", __package__)
            if module.REQUIRES_ENGINE and not status.ok:
                continue
            module.register()
            _registered.append(module)
    except Exception:
        log.exception("registration failed; rolling back")
        unregister()
        raise
    from . import prefs
    registry.apply_log_level(prefs.current_log_level())


def unregister() -> None:
    from .blender import registry
    from .core import logs

    registry.unregister_timers()
    for module in reversed(_registered):
        try:
            module.unregister()
        except Exception:  # noqa: BLE001 - keep unwinding the remaining stages
            logs.get_logger().exception("unregistering %s failed", module.__name__)
    _registered.clear()
    registry.state.reset()
    logs.teardown()

# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender-side driver of the UI screenshot tool (see ``README.md`` next to it; start it with ``ui_shots.py``'s launcher
``run_ui_shots.py``, not by hand).

Runs inside a REAL (non-background) Blender window, drives the add-on through its main UI states from one timer and
writes a PNG of the actual window per step plus a cropped ``*_sidebar.png`` of the Slicer sidebar, and ``manifest.json``.

    Blender <scratch.blend> --python ui_shots.py -- --out DIR [--only a,b] [--engine real|fake] [--scale 1.0]

Safety: everything it writes goes to ``--out`` or to the scratch profile the launcher set (``BLENDER_USER_RESOURCES``).
Preferences edits are in memory only (``use_preferences_save`` is switched off). The one printer it creates is fake
(host 192.0.2.1, secret "EXAMPLE") held by an in-memory secret store, never the keychain. A step that cannot be reached
is recorded as skipped with the reason; the run always ends by quitting Blender.

Not a test: pytest does not collect this directory (``conftest.py`` ignores it) and it needs a GUI Blender.
"""
from __future__ import annotations

import datetime
import json
import math
import os
import subprocess
import sys
import time
import traceback

import bpy

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS_DIR = os.path.dirname(HERE)
ADDON_DIR = os.path.dirname(TESTS_DIR)
REPO = os.path.dirname(ADDON_DIR)
for _p in (ADDON_DIR, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []


def arg(name, default=None):
    return argv[argv.index(name) + 1] if name in argv else default


OUT = os.path.abspath(arg("--out", "ui-shots-out"))
ONLY = [s for s in (arg("--only", "") or "").split(",") if s]
ENGINE = arg("--engine", "real")
SCALE = float(arg("--scale", "1.0"))
SIZE = arg("--size", "")
WATCHDOG_S = float(arg("--watchdog", "420"))
os.makedirs(OUT, exist_ok=True)

MANIFEST = {"tool": "ui_shots", "blender": bpy.app.version_string, "engine": ENGINE, "git_sha": "", "timestamp": "",
            "window_size": SIZE, "ui_scale": SCALE, "steps": []}


def log(*a):
    print("[ui_shots]", *a, flush=True)


class Skip(Exception):
    """Raised by a step that cannot be reached; the message is the reason."""


def wait_for(predicate, what, timeout=90.0):
    end = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > end:
            raise Skip(f"timed out waiting for {what}")
        yield 0.1


# --------------------------------------------------------------------------- window / viewport helpers

def window():
    return bpy.context.window_manager.windows[0]


def view3d():
    win = window()
    area = next(a for a in win.screen.areas if a.type == "VIEW_3D")
    return win, area, area.spaces.active


def redraw_all():
    for win in bpy.context.window_manager.windows:
        for a in win.screen.areas:
            a.tag_redraw()


def maximise_viewport():
    """The 3D viewport fills the window (no timeline, outliner or properties editor)."""
    win, area, _ = view3d()
    if len(win.screen.areas) > 1:
        with bpy.context.temp_override(window=win, screen=win.screen, area=area):
            bpy.ops.screen.screen_full_area()


def tidy_viewport():
    _, area, space = view3d()
    space.show_region_ui = True
    space.show_region_toolbar = False
    space.show_region_tool_header = False
    space.show_gizmo = False
    ov = space.overlay
    ov.show_cursor = False
    ov.show_text = False
    ov.show_stats = False
    ov.show_extras = False
    ov.show_relationship_lines = False


def set_view(location, rot_deg, distance):
    from mathutils import Euler
    _, _, space = view3d()
    r3d = space.region_3d
    r3d.view_perspective = "PERSP"
    r3d.view_location = location
    r3d.view_rotation = Euler([math.radians(a) for a in rot_deg], "XYZ").to_quaternion()
    r3d.view_distance = distance


def region_rect(kind):
    _, area, _ = view3d()
    for r in area.regions:
        if r.type == kind:
            return r.x, r.y, r.width, r.height
    return None


# --------------------------------------------------------------------------- sidebar panel open / closed

PANELS: list = []
ORIG_OPTS: dict = {}
CURRENT_OPEN = [None]


ORIG_ID: dict = {}
GENERATION = [0]


def _key(cls):
    return ORIG_ID.get(cls, cls.bl_idname).lower().split("_pt_")[-1]


def record_panels(register):
    """Run ``register()`` while noting, in order, the Slicer-tab panel classes it registers (their drawing order)."""
    from slicewright.names import TAB_NAME
    real = bpy.utils.register_class

    def spy(cls):
        real(cls)
        if getattr(cls, "bl_category", None) == TAB_NAME and issubclass(cls, bpy.types.Panel) and cls not in PANELS:
            PANELS.append(cls)
            ORIG_OPTS[cls] = set(getattr(cls, "bl_options", set()))
            ORIG_ID[cls] = cls.bl_idname
    bpy.utils.register_class = spy
    try:
        register()
    finally:
        bpy.utils.register_class = real
    PANELS.sort(key=lambda c: getattr(c, "bl_order", 0))     # Blender draws by ``bl_order`` (names.PANEL_ORDER), then registration order
    log("panels:", [_key(c) for c in PANELS])


def set_open(keys):
    """Open exactly the panels named in ``keys`` (None: each panel's own default) by re-registering them in order; the
    open state of a Blender panel is not scriptable, but a new panel starts from ``DEFAULT_CLOSED``. A generator: the
    region must draw once without the panels so it forgets their old state."""
    if keys is None and CURRENT_OPEN[0] is None:
        return
    if keys is not None and CURRENT_OPEN[0] == set(keys):
        return
    for c in reversed(PANELS):
        try:
            bpy.utils.unregister_class(c)
        except Exception as exc:  # noqa: BLE001
            log("unregister failed", c.__name__, exc)
    redraw_all()
    yield 0.5
    GENERATION[0] += 1
    for c in PANELS:
        c.bl_idname = f"{ORIG_ID[c]}_g{GENERATION[0]}"      # a new id: the region keeps the old open/closed state by id
        opts = set(ORIG_OPTS[c])
        if keys is not None and "HIDE_HEADER" not in opts:
            opts.discard("DEFAULT_CLOSED")
            if _key(c) not in keys:
                opts.add("DEFAULT_CLOSED")
        c.bl_options = opts
        bpy.utils.register_class(c)
    log("set_open", sorted(keys) if keys is not None else None)
    CURRENT_OPEN[0] = None if keys is None else set(keys)


# --------------------------------------------------------------------------- screenshots

def crop_png(src, dst, rect):
    import numpy as np
    x, y, w, h = [int(v) for v in rect]
    img = bpy.data.images.load(src)
    try:
        img.colorspace_settings.name = "Non-Color"
        iw, ih = img.size
        px = np.empty(iw * ih * 4, dtype=np.float32)
        img.pixels.foreach_get(px)
        px = px.reshape(ih, iw, 4)
        x0, y0 = max(0, x), max(0, y)
        sub = px[y0:min(ih, y + h), x0:min(iw, x + w)]
        out = bpy.data.images.new("ui_shots_crop", sub.shape[1], sub.shape[0], alpha=True)
        out.colorspace_settings.name = "Non-Color"
        out.pixels.foreach_set(np.ascontiguousarray(sub).ravel())
        out.filepath_raw = dst
        out.file_format = "PNG"
        out.save()
        bpy.data.images.remove(out)
    finally:
        bpy.data.images.remove(img)


def shot(name, description, panels=None, settle=0.8, header=False):
    """Write ``<name>.png`` (the whole window) and ``<name>_sidebar.png`` (the Slicer sidebar only)."""
    STATE["desc"] = description
    yield from set_open(panels)
    redraw_all()
    yield settle
    redraw_all()
    yield 0.4
    win = window()
    rect = region_rect("UI")
    sysp = bpy.context.preferences.system
    log("sidebar", rect, "dpi", sysp.dpi, "ui_scale", bpy.context.preferences.view.ui_scale, "pixel_size", sysp.pixel_size)
    path = os.path.join(OUT, f"{name}.png")
    with bpy.context.temp_override(window=win, screen=win.screen):
        bpy.ops.screen.screenshot(filepath=path)
    files = [os.path.basename(path)]
    try:
        img = bpy.data.images.load(path)
        iw = img.size[0]
        bpy.data.images.remove(img)
        rect = region_rect("UI")
        if rect and rect[2] > 20:
            dst = os.path.join(OUT, f"{name}_sidebar.png")
            crop_png(path, dst, rect)
            files.append(os.path.basename(dst))
        if header:
            hr = region_rect("HEADER")
            if hr:
                dst = os.path.join(OUT, f"{name}_header.png")
                crop_png(path, dst, (hr[0], hr[1], hr[2], hr[3]))
                files.append(os.path.basename(dst))
    except Exception:  # noqa: BLE001
        log("crop failed", traceback.format_exc())
    return files


# --------------------------------------------------------------------------- scene helpers

def torus(name, R=25.0, r=9.0, nu=48, nv=20, loc=(0, 0, 9.0)):
    me = bpy.data.meshes.new(name)
    verts, faces = [], []
    for i in range(nu):
        a = 2 * math.pi * i / nu
        for j in range(nv):
            b = 2 * math.pi * j / nv
            verts.append(((R + r * math.cos(b)) * math.cos(a), (R + r * math.cos(b)) * math.sin(a), r * math.sin(b)))
    for i in range(nu):
        for j in range(nv):
            faces.append((i * nv + j, ((i + 1) % nu) * nv + j, ((i + 1) % nu) * nv + (j + 1) % nv, i * nv + (j + 1) % nv))
    me.from_pydata(verts, [], faces)
    me.update()
    return link(name, me, loc)


def cube(name, size, loc):
    import bmesh
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=size)
    bm.to_mesh(me)
    bm.free()
    return link(name, me, loc)


def cylinder(name, r, h, loc):
    import bmesh
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, segments=40, radius1=r, radius2=r, depth=h)
    bm.to_mesh(me)
    bm.free()
    return link(name, me, loc)


def link(name, me, loc):
    ob = bpy.data.objects.new(name, me)
    ob.location = loc
    bpy.context.scene.collection.objects.link(ob)
    return ob


def clear_objects():
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o, do_unlink=True)


def put_on_plate(*objs):
    from slicewright.blender import mode
    mode.set_mode(bpy.context.scene, "PREPARE")        # an earlier step may have left Preview, where plate edits are off
    win, area, _ = view3d()
    bpy.ops.object.select_all(action="DESELECT") if bpy.context.object else None
    for o in objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = objs[-1]
    with bpy.context.temp_override(window=win, screen=win.screen, area=area):
        bpy.ops.slicewright.plate_add()


def select_only(*objs):
    for o in bpy.context.scene.objects:
        o.select_set(o in objs)
    bpy.context.view_layer.objects.active = objs[-1]


BED = (0.0, 0.0)                     # world (0, 0) is the centre of the bed (core.frame)
STATE: dict = {}


def slice_now(sw):
    from slicewright.blender.preview import runtime
    win, area, _ = view3d()
    with bpy.context.temp_override(window=win, screen=win.screen, area=area):
        bpy.ops.slicewright.slice("INVOKE_DEFAULT")
    yield from wait_for(lambda: sw.job_state in ("done", "failed"), "the slice")
    if sw.job_state != "done":
        raise Skip(f"slice failed: {sw.job_message}")
    yield from wait_for(lambda: runtime.get(bpy.context.scene) is not None
                        and runtime.get(bpy.context.scene).controller.done, "the preview upload")


# --------------------------------------------------------------------------- steps

def step_setup():
    import slicewright
    from slicewright import prefs
    from slicewright.blender import library, picker, registry, secrets_rt
    from slicewright.core.network import secrets as core_secrets
    from slicewright.core.network.access import Access
    record_panels(slicewright.register)
    bpy.context.preferences.use_preferences_save = False
    bpy.context.preferences.view.ui_scale = SCALE
    entry = bpy.context.preferences.addons.new()                 # in-memory only: the printers live in the add-on prefs
    entry.module = prefs._package()
    STATE["prefs"] = bpy.context.preferences.addons[prefs._package()].preferences
    items = {}
    store = type("Store", (core_secrets.SecretStore,), {
        "name": "ui_shots in-memory store", "available": lambda s: True, "get": lambda s, r: items.get(r),
        "set": lambda s, r, v: items.__setitem__(r, v), "delete": lambda s, r: items.pop(r, None) is not None})()
    secrets_rt.set_manager(core_secrets.SecretManager(store, core_secrets.FileSecretStore(os.path.join(OUT, ".nosecrets.json"))))
    if not registry.state.status.ok:
        raise Skip(f"engine not available: {registry.state.status.summary}")
    clear_objects()
    bpy.ops.slicewright.use_mm_scene()
    maximise_viewport()
    tidy_viewport()
    library.request()
    yield from wait_for(lambda: library.status()[0] == "ready", "the printer library", 180.0)
    sw = bpy.context.scene.slicewright
    printers = library.get().printers()
    pick = next((e for e in printers if e.name == "Bambu Lab A1 0.4 nozzle"), None) or printers[0]
    picker.select_printer(sw, pick)
    STATE["printer"] = pick.name
    log("printer:", pick.name, "process:", sw.process_id)
    set_view((BED[0], BED[1], 0), (60, 0, 25), 430)
    yield 0.5


def s_prepare_empty():
    yield from ()
    set_view((BED[0], BED[1], 0), (60, 0, 25), 430)
    return (yield from shot("prepare_empty", "Add-on loaded, empty plate, printer chosen", panels=None))


def s_prepare_cube():
    c = cube("Cube", 30.0, (BED[0], BED[1], 15.0))
    put_on_plate(c)
    set_view((BED[0], BED[1], 10), (60, 0, 25), 330)
    return (yield from shot("prepare_cube", "One 30 mm cube on the plate, selected, Slicer tab", panels=None))


def _plate_view():
    set_view((BED[0], BED[1] - 40, 0), (78, 0, 8), 330)


def s_plate_mesh():
    from slicewright import prefs
    bpy.context.scene.slicewright.mode = "PREPARE"
    clear_objects()
    c = cube("Cube", 30.0, (BED[0] + 20, BED[1], 15.0))
    put_on_plate(c)
    prefs.get().show_plate_mesh = True
    _plate_view()
    return (yield from shot("plate_mesh", "Prepare: the dark build plate slab under the grid, low angle (edge thickness)",
                            panels={"plate"}))


def s_plate_mesh_off():
    from slicewright import prefs
    prefs.get().show_plate_mesh = False
    _plate_view()
    r = yield from shot("plate_mesh_off", "Prepare: Show build plate switched off (grid only)", panels={"plate"})
    prefs.get().show_plate_mesh = True
    return r


def s_plate_mesh_preview():
    from slicewright.blender import mode
    why = mode.set_mode(bpy.context.scene, "PREVIEW")
    if why:
        raise Skip(why)
    set_view((BED[0] + 30, BED[1] - 60, 0), (72, 0, 12), 150)
    return (yield from shot("plate_mesh_preview", "Preview over the plate: the toolpaths are not hidden by the slab",
                            panels={"preview"}))


def s_prepare_multi():
    from slicewright.blender import object_settings
    clear_objects()
    a = torus("Torus", loc=(-48, -48, 9.0))
    b = cube("Cube", 28.0, (22, -38, 14.0))
    c = cylinder("Cylinder", 12.0, 34.0, (-18, 32, 17.0))
    put_on_plate(a, b, c)
    for o in (a, b, c):
        o.select_set(True)
    win, area, _ = view3d()
    try:
        with bpy.context.temp_override(window=win, screen=win.screen, area=area):
            bpy.ops.slicewright.arrange()
    except Exception as exc:  # noqa: BLE001
        log("arrange failed", exc)
    sw = bpy.context.scene.slicewright
    keys = object_settings.offer(b, "advanced", False)
    key = "sparse_infill_density" if "sparse_infill_density" in keys else (keys[0] if keys else None)
    if key:
        object_settings.add_override(b, sw, key)
        log("override", key, "on", b.name)
    if "wall_generator" in keys:                 # an enum override: drawn as segmented buttons
        object_settings.add_override(b, sw, "wall_generator")
    select_only(b)
    set_view((BED[0], BED[1], 10), (60, 0, 25), 360)
    return (yield from shot("prepare_multi", "Three objects after Arrange; the cube has a per-object override and is active",
                            panels={"plate", "object", "issues", "printer"}))


def set_sections(*ids):
    """Open exactly these Settings sections/groups (the add-on keeps them in a WindowManager string)."""
    from slicewright.blender.ui import settings
    from slicewright.core import settings_view as sv
    setattr(bpy.context.window_manager, settings.WM_OPEN, sv.join_set(ids))


def page_ids(role, page_name, groups=True):
    """The ids that open ``page_name`` and (when ``groups``) every group of it."""
    from slicewright.blender.ui import settings
    from slicewright.core import settings_view as sv
    page = next(p for p in settings.pages_for(role) if p.name == page_name)
    ids = [sv.section_id(role, page.name)]
    if groups:
        ids += [sv.group_id(role, page.name, i) for i, _g in enumerate(page.groups)]
    return ids


def _settings_shot(name, mode, desc, page="Strength", groups=True, text=""):
    prefs = STATE["prefs"]
    prefs.settings_mode = mode
    sw = bpy.context.scene.slicewright
    sw.settings_role = "process"
    sw.settings_filter = text
    from slicewright.core import settings_view as sv
    set_sections(sv.FAVOURITES_ID, *page_ids("process", page, groups))
    r = yield from shot(name, desc, panels={"settings"})        # alone, so the rows are on screen at any UI scale
    sw.settings_filter = ""
    return r


def s_settings():
    return (yield from _settings_shot("settings", "advanced", "Settings panel, Advanced detail (the default): the Strength page open"))


def s_settings_simple():
    return (yield from _settings_shot("settings_simple", "simple", "Settings panel, Simple detail: the Strength page open"))


def _modify_some():
    sw = bpy.context.scene.slicewright
    sw.process_edits.wall_loops = 4
    sw.process_edits.sparse_infill_density = 35.0
    sw.process_edits.layer_height = 0.16


def s_settings_collapsed():
    sw = bpy.context.scene.slicewright
    sw.favourites = ""
    _modify_some()
    set_sections()
    r = yield from _settings_shot("settings_collapsed", "advanced",
                                  "Settings: every section collapsed, summary lines (count, or modified count) in the headers",
                                  page="Quality", groups=False)
    set_sections()
    return r


def s_settings_expanded():
    sw = bpy.context.scene.slicewright
    sw.favourites = ""
    _modify_some()
    return (yield from _settings_shot("settings_expanded", "advanced",
                                      "Settings: the Strength section open with its groups open, modified rows with a reset button"))


def s_settings_groups():
    return (yield from _settings_shot("settings_groups", "advanced",
                                      "Settings: the Quality section open, its groups collapsed (headers with counts)",
                                      page="Quality", groups=False))


def s_settings_favourites():
    from slicewright.core import settings_view as sv
    sw = bpy.context.scene.slicewright
    _modify_some()
    sw.favourites = sv.join_set(["layer_height", "wall_loops", "sparse_infill_pattern", "nozzle_temperature",
                                 "printable_height", "slow_down_for_layer_cooling"])
    r = yield from _settings_shot("settings_favourites", "advanced",
                                  "Settings: the Favourites section with pinned settings of the three roles, sections below it collapsed",
                                  page="Quality", groups=False)
    return r


def s_settings_search():
    sw = bpy.context.scene.slicewright
    sw.favourites = ""
    return (yield from _settings_shot("settings_search", "advanced",
                                      "Settings: the search 'infill' opens the matching sections and groups and hides the rest",
                                      page="Quality", groups=False, text="infill"))


def s_settings_wide():
    """A wide area: the same panel drawn in a full-width Properties editor (mirror panel), three columns of rows."""
    from slicewright.blender.ui import settings
    from slicewright.core import settings_view as sv
    sw = bpy.context.scene.slicewright
    sw.favourites = sv.join_set(["layer_height", "wall_loops", "sparse_infill_pattern"])
    sw.settings_role = "process"
    set_sections(sv.FAVOURITES_ID, *page_ids("process", "Strength"))
    yield from set_open(None)
    win, area, _ = view3d()

    class SLICEWRIGHT_PT_shots_wide(bpy.types.Panel):
        bl_label = "Settings (wide)"
        bl_space_type = "PROPERTIES"
        bl_region_type = "WINDOW"
        bl_context = "scene"

        def draw(self, context):
            settings.draw_settings(self.layout, context.scene.slicewright, STATE["prefs"])

    bpy.utils.register_class(SLICEWRIGHT_PT_shots_wide)
    try:
        area.type = "PROPERTIES"
        redraw_all()
        yield 0.8
        space = area.spaces.active
        space.context = "SCENE"
        redraw_all()
        yield 1.0
        redraw_all()
        yield 0.6
        path = os.path.join(OUT, "settings_wide.png")
        with bpy.context.temp_override(window=win, screen=win.screen):
            bpy.ops.screen.screenshot(filepath=path)
        STATE["desc"] = "Settings drawn in a full-width Properties editor: sections adapt to the width (columns of rows)"
        for r in area.regions:
            if r.type == "WINDOW":
                log("wide region", r.width, "px")
        files = [os.path.basename(path)]
    finally:
        area.type = "VIEW_3D"
        bpy.utils.unregister_class(SLICEWRIGHT_PT_shots_wide)
        tidy_viewport()
        redraw_all()
        yield 0.3
    return files


def s_slicer_workspace():
    """The Slicer workspace: add it (the operator), wait for the layout, screenshot the whole window, remove it."""
    win = window()
    sw = bpy.context.scene.slicewright
    sw.settings_role = "process"
    set_sections(*page_ids("process", "Quality"), *page_ids("process", "Strength"))
    yield from set_open(None)
    with bpy.context.temp_override(window=win, screen=win.screen):
        if win.screen.show_fullscreen:
            bpy.ops.screen.back_to_previous()
    yield 0.5
    win = window()
    with bpy.context.temp_override(window=win, workspace=win.workspace, screen=win.screen):
        bpy.ops.slicewright.workspace_add()
    ws = bpy.data.workspaces["Slicer"]
    yield from wait_for(lambda: ws.get("slicewright_built") == 1, "the Slicer workspace layout", 30.0)
    yield 1.0
    win = window()
    log("workspace", win.workspace.name, [(a.type, a.x, a.y, a.width, a.height) for a in win.screen.areas])
    for a in win.screen.areas:
        if a.type == "VIEW_3D":
            a.spaces.active.show_gizmo = False
    redraw_all()
    yield 1.0
    redraw_all()
    yield 0.6
    path = os.path.join(OUT, "slicer_workspace.png")
    with bpy.context.temp_override(window=win, screen=win.screen):
        bpy.ops.screen.screenshot(filepath=path)
    world = bpy.context.scene.world
    bpy.context.scene.world = None
    redraw_all()
    yield 1.0
    redraw_all()
    yield 0.5
    nw = os.path.join(OUT, "slicer_workspace_noworld.png")
    with bpy.context.temp_override(window=win, screen=win.screen):
        bpy.ops.screen.screenshot(filepath=nw)
    bpy.context.scene.world = world
    redraw_all()
    for a in win.screen.areas:
        if a.type == "PROPERTIES":
            log("settings region width", [r.width for r in a.regions if r.type == "WINDOW"])
    STATE["desc"] = "The Slicer workspace added by the operator: viewport with the Slicer sidebar, Info strip, outliner, wide settings in the Tool tab"
    with bpy.context.temp_override(window=win, workspace=win.workspace, screen=win.screen):
        bpy.ops.slicewright.workspace_remove()
    yield 1.0
    log("after remove", window().workspace.name, [w.name for w in bpy.data.workspaces])
    assert "Slicer" not in [w.name for w in bpy.data.workspaces], "the Slicer workspace was not removed"
    assert "Layout" in [w.name for w in bpy.data.workspaces] and window().workspace.name == "Layout"
    maximise_viewport()
    tidy_viewport()
    redraw_all()
    yield 0.3
    return [os.path.basename(path), os.path.basename(nw)]


def _segmented_shot(name, page_name, desc, text=""):
    from slicewright.blender.ui import choice, settings
    prefs, sw = STATE["prefs"], bpy.context.scene.slicewright
    prefs.settings_mode = "expert"
    sw.settings_role = "process"
    cfg = sw.process_edits
    log("available chars in the sidebar (default if no region):", choice.available_chars())
    for page in settings.pages_for("process"):
        log("page", page.name, "segmented:",
            [(k, len(choice.option_labels(cfg, k))) for k in page.keys() if choice.style_of(cfg, k) == "segmented"])
    sw.settings_filter = text
    set_sections(*page_ids("process", page_name))
    r = yield from shot(name, desc, panels={"settings"})        # alone, so the rows are on screen at any UI scale
    sw.settings_filter = ""
    prefs.settings_mode = "advanced"
    return r


def s_settings_segmented():
    return (yield from _segmented_shot("settings_segmented", "Others",
                                       "Process page Others: two-option choices as segmented buttons, default sidebar width"))


def s_settings_segmented_three():
    return (yield from _segmented_shot("settings_segmented_three", "Multimaterial",
                                       "Process page Multimaterial filtered to 'wall type': a three-option choice as segmented buttons",
                                       text="wall type"))


def s_settings_expert():
    r = yield from _settings_shot("settings_expert", "expert", "Settings panel, Expert detail")
    STATE["prefs"].settings_mode = "advanced"
    return r


def s_sliced_preview():
    sw = bpy.context.scene.slicewright
    clear_objects()
    t = torus("Torus", R=24.0, r=9.0, loc=(BED[0], BED[1], 9.0))
    put_on_plate(t)
    yield from slice_now(sw)
    from slicewright.blender.preview import props as pprops, runtime
    p = pprops.of(bpy.context.scene)
    n = len(runtime.get(bpy.context.scene).layers["z"])
    STATE["layers"] = n
    p.layer_hi = n // 2
    _, _, space = view3d()
    space.shading.type = "SOLID"
    vt = os.environ.get("SLW_VIEW_TRANSFORM")          # scratch scene only: "Standard" / "AgX" / "Filmic" to compare
    if vt:
        bpy.context.scene.view_settings.view_transform = vt
    set_view((BED[0] + 30, BED[1], 8), (55, 0, 20), 110)
    return (yield from shot("sliced_preview", f"After a real slice of a torus: Preview mode, scrubbed to layer {n // 2} of {n}",
                            panels={"preview", "export"}))


def _model_shot(model, description):
    from slicewright.blender.preview import props as pprops
    p = pprops.of(bpy.context.scene)
    n = STATE.get("layers", p.layer_hi)
    p.layer_lo, p.layer_hi = 0, max(1, int(n * 0.6))
    p.model_display = model
    _, _, space = view3d()
    space.shading.type = "SOLID"
    set_view((BED[0] + 30, BED[1] - 10, 8), (55, 0, 20), 110)
    yield 0.5
    return (yield from shot(f"preview_model_{model.lower()}", description, panels={"preview"}))


def s_preview_model_hidden():
    return (yield from _model_shot("HIDDEN", "Preview, Model: Hidden (the default): the toolpaths are not blocked"))


def s_preview_model_ghost():
    return (yield from _model_shot("GHOST", "Preview, Model: Ghost: the model drawn faintly behind the toolpaths"))


def s_preview_model_shown():
    r = yield from _model_shot("SHOWN", "Preview, Model: Shown: the solid model hides the toolpaths inside it")
    from slicewright.blender.preview import props as pprops
    pprops.of(bpy.context.scene).model_display = "HIDDEN"
    return r


def _meshes_shown():
    """Per 3D view of every screen: (screen name, whether meshes are shown)."""
    return [(sc.name, bool(sp.show_object_viewport_mesh)) for sc in bpy.data.screens for a in sc.areas
            if a.type == "VIEW_3D" for sp in a.spaces if sp.type == "VIEW_3D"]


def s_preview_model_new_views():
    """Views made while the Preview hides the model (maximise, split, a new workspace) copy the hidden state; back in
    Prepare every one of them must show the model again."""
    from slicewright.blender import mode
    from slicewright.blender.preview import props as pprops
    results = {}

    def prepare():
        mode.set_mode(window().scene, "PREPARE")
        redraw_all()
        yield 0.8

    def preview():
        why = mode.set_mode(window().scene, "PREVIEW")
        if why:
            raise Skip(why)
        pprops.of(window().scene).model_display = "HIDDEN"
        redraw_all()
        yield 0.8

    def op(name, area=None, **kw):
        win = window()
        extra = {"area": area, "region": next(r for r in area.regions if r.type == "WINDOW")} if area else {}
        with bpy.context.temp_override(window=win, screen=win.screen, **extra):
            getattr(bpy.ops.screen, name)(**kw)

    def hidden_here():
        return [n for n, shown in _meshes_shown() if not shown]

    yield from prepare()
    if window().screen.show_fullscreen:
        op("back_to_previous")
        yield 0.6
    # 1. maximise the view while hidden, then Prepare there, then restore the layout
    yield from preview()
    op("screen_full_area", view3d()[1])
    yield 0.8
    yield from prepare()
    results["maximised_view_in_prepare"] = (view3d()[2].show_object_viewport_mesh, True)
    op("back_to_previous")
    yield 0.8
    results["after_unmaximise"] = (hidden_here(), [])
    # 2. split the view while hidden
    yield from preview()
    before = len(window().screen.areas)
    op("area_split", view3d()[1], direction="VERTICAL", factor=0.5)
    yield 0.8
    results["split_made_a_view"] = (len(window().screen.areas), before + 1)
    yield from prepare()
    results["after_split_in_prepare"] = (hidden_here(), [])
    new = [a for a in window().screen.areas if a.type == "VIEW_3D"][-1]
    op("area_close", new)
    yield 0.6
    # 3. add the Slicer workspace while hidden
    yield from preview()
    win = window()
    with bpy.context.temp_override(window=win, workspace=win.workspace, screen=win.screen):
        bpy.ops.slicewright.workspace_add()
    ws = bpy.data.workspaces["Slicer"]
    yield from wait_for(lambda: ws.get("slicewright_built") == 1, "the Slicer workspace layout", 30.0)
    yield 1.0
    yield from prepare()
    results["new_workspace_in_prepare"] = (view3d()[2].show_object_viewport_mesh, True)
    results["every_view_in_prepare"] = (hidden_here(), [])
    win = window()
    with bpy.context.temp_override(window=win, workspace=win.workspace, screen=win.screen):
        bpy.ops.slicewright.workspace_remove()
    yield 1.0
    maximise_viewport()
    tidy_viewport()
    redraw_all()
    yield 0.5
    MANIFEST.setdefault("notes", {})["model_new_views"] = {k: [str(v[0]), str(v[1])] for k, v in results.items()}
    bad = {k: v for k, v in results.items() if v[0] != v[1]}
    if bad:
        raise Skip("the model stayed hidden: " + str(bad))
    STATE["desc"] = "Views made while the model is hidden show it again in Prepare"
    return []


def s_preview_model_reopen():
    """Save a file while the Preview hides the model, then really open it again. The file on disk must not carry the
    hiding (read by a second Blender without the add-on), the session keeps hiding after the save, and the reopened
    file comes back with its cached slice and the model hidden again, then shows it in Prepare."""
    from slicewright.blender import mode
    from slicewright.blender.preview import props as pprops, runtime

    def state():
        space = view3d()[2]
        scene = window().scene
        return {"mesh_filter": bool(space.show_object_viewport_mesh), "mode": scene.slicewright.mode,
                "preview": runtime.get(scene) is not None}

    why = mode.set_mode(bpy.context.scene, "PREVIEW")
    if why:
        raise Skip(why)
    pprops.of(bpy.context.scene).model_display = "HIDDEN"
    redraw_all()
    yield 0.8
    results = {"hidden_before_save": (state()["mesh_filter"], False)}
    old_rt = runtime.get(bpy.context.scene)
    path = os.path.join(OUT, "model_hidden.blend")
    with bpy.context.temp_override(window=window()):
        bpy.ops.wm.save_as_mainfile(filepath=path, check_existing=False)
    redraw_all()
    yield 0.8
    results["session_still_hidden_after_save"] = (state()["mesh_filter"], False)
    probe = ("import bpy; print('PROBE', all(s.show_object_viewport_mesh for sc in bpy.data.screens for a in sc.areas "
             "for s in a.spaces if s.type == 'VIEW_3D'))")
    out = subprocess.run([bpy.app.binary_path, "-b", "--factory-startup", path, "--python-expr", probe],
                         capture_output=True, text=True, timeout=120).stdout
    results["file_on_disk_has_the_model_visible"] = ("PROBE True" in out, True)
    with bpy.context.temp_override(window=window()):
        bpy.ops.wm.open_mainfile(filepath=path, load_ui=True)
    yield 1.0
    yield from wait_for(lambda: runtime.get(window().scene) is not None
                        and runtime.get(window().scene).controller.done, "the cached slice of the reopened file", 60.0)
    redraw_all()
    yield 1.0
    after = state()
    log("reopened", after)
    results["reopened_the_saved_file"] = (os.path.basename(bpy.data.filepath), os.path.basename(path))
    results["reopened_result_is_new"] = (runtime.get(window().scene) is not old_rt, True)
    results["reopened_in_preview"] = (after["mode"], "PREVIEW")
    results["reopened_model_hidden_again"] = (after["mesh_filter"], False)
    files = yield from shot("preview_model_reopened", "The saved file opened again: the cached slice is back and the "
                            "model is hidden", panels={"preview"})
    mode.set_mode(window().scene, "PREPARE")
    redraw_all()
    yield 0.8
    results["prepare_shows_the_model"] = (state()["mesh_filter"], True)
    files += (yield from shot("preview_model_reopened_prepare", "Prepare after reopening: the model is visible",
                              panels={"preview"}))
    MANIFEST.setdefault("notes", {})["model_reopen"] = {k: [str(v[0]), str(v[1])] for k, v in results.items()}
    bad = {k: v for k, v in results.items() if v[0] != v[1]}
    if bad:
        raise Skip("save and reopen did not behave: " + str(bad))
    STATE["desc"] = "Save while the model is hidden, reopen, return to Prepare"
    return files


def s_preview_layers_features():
    from slicewright.blender.preview import props as pprops
    p = pprops.of(bpy.context.scene)
    n = STATE.get("layers", p.layer_hi)
    p.layer_lo = 0
    p.layer_hi = max(1, int(n * 0.85))
    p.show_travel = p.show_retracts = p.show_seams = True
    p.grey_below = True
    set_view((BED[0] + 25, BED[1], 12), (50, 0, 35), 120)
    return (yield from shot("preview_layers_features", "Travel, retractions and seams on, lower layers greyed, layer 85 %",
                            panels={"preview"}))


def _px(path, x, y):
    """The 8-bit RGB at window pixel (x, y) (origin bottom left) of a PNG, as written (no colour conversion)."""
    img = bpy.data.images.load(path)
    try:
        img.colorspace_settings.name = "Non-Color"
        w = img.size[0]
        i = (int(y) * w + int(x)) * 4
        return tuple(round(img.pixels[i + k] * 255) for k in range(3))
    finally:
        bpy.data.images.remove(img)


def _slider_ctx():
    win, area, space = view3d()
    region = next(r for r in area.regions if r.type == "WINDOW")
    return win, area, region


def _sim(win, region, kind, value, gx=0, gy=0, **mods):
    win.event_simulate(type=kind, value=value, x=int(region.x + gx), y=int(region.y + gy), **mods)


def s_preview_sliders():
    """Preview with the layer range slider and the move slider at a mid range; then real events through the window:
    drag the top thumb, drag the bar, click the track, wheel, drag the move thumb, press away from the sliders."""
    from slicewright.blender import mode
    from slicewright.blender.preview import props as pprops, runtime, slider_modal, sliders
    from slicewright.core import preview_slider as ps
    why = mode.set_mode(bpy.context.scene, "PREVIEW")
    if why:
        raise Skip(why)
    p = pprops.of(bpy.context.scene)
    n = STATE["layers"]
    p.show_sliders = True
    p.layer_lo, p.layer_hi = n // 4, n // 2
    p.scrub_moves = False
    set_view((BED[0] + 30, BED[1], 8), (55, 0, 20), 110)
    files = yield from shot("preview_sliders", f"Preview with the layer slider (layers {n // 4 + 1} to {n // 2 + 1} of {n}) "
                            "and the move slider along the bottom", panels={"preview"})
    win, area, region = _slider_ctx()
    with bpy.context.temp_override(window=win, area=area, region=region):
        g = sliders.geometry(bpy.context)
        scale = bpy.context.preferences.system.ui_scale
    log("slider geometry", g, "ui_scale", scale, "region", region.x, region.y, region.width, region.height)
    png = os.path.join(OUT, "preview_sliders.png")
    rx, ry = region.x, region.y
    pad = int(60 * g.scale)
    crop_png(png, os.path.join(OUT, "preview_sliders_layers.png"),
             (rx + g.track_x - 260 * g.scale, ry + g.track_y0 - pad, 300 * g.scale, g.track_y1 - g.track_y0 + 2 * pad + 80 * g.scale))
    crop_png(png, os.path.join(OUT, "preview_sliders_move.png"),
             (rx + g.move_x0 - pad, ry + g.move_y - 40 * g.scale, g.move_x1 - g.move_x0 + 2 * pad, 80 * g.scale))
    files += ["preview_sliders_layers.png", "preview_sliders_move.png"]
    # Colour check: the filled range between the thumbs, sampled in the screenshot.
    ymid = (ps.layer_to_y(g, n // 4, n) + ps.layer_to_y(g, n // 2, n)) / 2
    got = _px(png, rx + g.track_x, ry + ymid)
    MANIFEST.setdefault("notes", {})["slider_range_pixel_rgb"] = {"sampled": got, "written_srgb": (63, 160, 255),
                                                               "linear_colors": sliders.LINEAR_COLORS}
    log("range pixel", got)

    # Real window events. The modal is started by its own timer.
    yield from wait_for(lambda: slider_modal.running(), "the slider modal operator to start", 10.0)
    results = {}

    def pos(i):
        return ps.layer_to_y(g, i, n)

    def settle():
        yield 0.35

    # 1. drag the top thumb down to a quarter of the way
    _sim(win, region, "MOUSEMOVE", "NOTHING", g.track_x, pos(n // 2)); yield from settle()
    _sim(win, region, "LEFTMOUSE", "PRESS", g.track_x, pos(n // 2)); yield from settle()
    for i in (n // 2 - 2, n // 3, n // 3 - 3):
        _sim(win, region, "MOUSEMOVE", "NOTHING", g.track_x, pos(i)); yield from settle()
    _sim(win, region, "LEFTMOUSE", "RELEASE", g.track_x, pos(n // 3 - 3)); yield from settle()
    results["drag_hi"] = (p.layer_hi, n // 3 - 3)
    # 2. drag the bar between the thumbs up by 4 layers
    lo, hi = p.layer_lo, p.layer_hi
    mid = (lo + hi) // 2
    _sim(win, region, "MOUSEMOVE", "NOTHING", g.track_x, pos(mid)); yield from settle()
    _sim(win, region, "LEFTMOUSE", "PRESS", g.track_x, pos(mid)); yield from settle()
    _sim(win, region, "MOUSEMOVE", "NOTHING", g.track_x, pos(mid + 4)); yield from settle()
    _sim(win, region, "LEFTMOUSE", "RELEASE", g.track_x, pos(mid + 4)); yield from settle()
    results["drag_bar"] = ((p.layer_lo, p.layer_hi), (lo + 4, hi + 4))
    # 3. click the track above the top thumb: the top thumb jumps there
    target = min(n - 1, p.layer_hi + 9)
    _sim(win, region, "MOUSEMOVE", "NOTHING", g.track_x, pos(target)); yield from settle()
    _sim(win, region, "LEFTMOUSE", "PRESS", g.track_x, pos(target)); yield from settle()
    _sim(win, region, "LEFTMOUSE", "RELEASE", g.track_x, pos(target)); yield from settle()
    results["click_track"] = (p.layer_hi, target)
    # 4. wheel over the slider steps the nearest thumb; Shift steps ten
    before = p.layer_hi
    _sim(win, region, "WHEELDOWNMOUSE", "PRESS", g.track_x, pos(p.layer_hi)); yield from settle()
    results["wheel"] = (p.layer_hi, before - 1)
    before = p.layer_hi
    _sim(win, region, "WHEELUPMOUSE", "PRESS", g.track_x, pos(p.layer_hi), shift=True); yield from settle()
    results["wheel_shift"] = (p.layer_hi, min(n - 1, before + 10))
    # 5. the move slider
    mx = (g.move_x0 + g.move_x1) / 2
    _sim(win, region, "MOUSEMOVE", "NOTHING", mx, g.move_y); yield from settle()
    _sim(win, region, "LEFTMOUSE", "PRESS", mx, g.move_y); yield from settle()
    _sim(win, region, "MOUSEMOVE", "NOTHING", mx - 40, g.move_y); yield from settle()
    _sim(win, region, "LEFTMOUSE", "RELEASE", mx - 40, g.move_y); yield from settle()
    results["move"] = (bool(p.scrub_moves), True)
    log("move_pos", p.move_pos)
    set_view((BED[0] + 30, BED[1], 8), (55, 0, 20), 110)
    files += (yield from shot("preview_sliders_dragged", f"After the simulated drags: layers {p.layer_lo + 1} to {p.layer_hi + 1} "
                              "and the move slider scrubbing the top layer", panels={"preview"}))
    # 6. a press away from the sliders is left to the viewport (the range does not move, the modal stays)
    keep = (p.layer_lo, p.layer_hi, p.scrub_moves, p.move_pos)
    _sim(win, region, "MOUSEMOVE", "NOTHING", region.width * 0.3, region.height * 0.5); yield from settle()
    _sim(win, region, "LEFTMOUSE", "PRESS", region.width * 0.3, region.height * 0.5); yield from settle()
    _sim(win, region, "LEFTMOUSE", "RELEASE", region.width * 0.3, region.height * 0.5); yield from settle()
    results["pass_through"] = ((p.layer_lo, p.layer_hi, p.scrub_moves, p.move_pos), keep)
    results["modal_still_running"] = (bool(slider_modal.running()), True)
    # 7. out of Preview the modal ends at its next event; back in Preview the timer starts it again
    mode.set_mode(bpy.context.scene, "PREPARE")
    _sim(win, region, "MOUSEMOVE", "NOTHING", 50, 50); yield 0.4
    _sim(win, region, "MOUSEMOVE", "NOTHING", 60, 60); yield 0.4
    results["modal_ended_in_prepare"] = (slider_modal.running(), set())
    mode.set_mode(bpy.context.scene, "PREVIEW")
    yield from wait_for(lambda: slider_modal.running(), "the slider modal to restart", 10.0)
    results["modal_restarted"] = (True, True)
    bad = {k: v for k, v in results.items() if v[0] != v[1]}
    MANIFEST.setdefault("notes", {})["slider_events"] = {k: [str(v[0]), str(v[1])] for k, v in results.items()}
    log("slider event results", results)
    if bad:
        raise Skip("simulated slider events did not behave: " + str(bad))
    return files


def s_preview_sliders_navigate():
    """The sliders with Blender's navigation gizmo and its four buttons switched on: nothing may sit on top of them."""
    from slicewright.blender import mode
    from slicewright.blender.preview import props as pprops
    why = mode.set_mode(bpy.context.scene, "PREVIEW")
    if why:
        raise Skip(why)
    p = pprops.of(bpy.context.scene)
    n = STATE["layers"]
    p.show_sliders = True
    p.layer_lo, p.layer_hi = 0, n - 1
    p.scrub_moves = False
    view = bpy.context.preferences.view
    _, _, space = view3d()
    before = (view.show_navigate_ui, space.show_gizmo, space.show_gizmo_navigate)
    view.show_navigate_ui = space.show_gizmo = space.show_gizmo_navigate = True
    set_view((BED[0] + 30, BED[1], 8), (55, 0, 20), 110)
    files = []
    try:
        files += (yield from shot("preview_sliders_navigate", "Navigation gizmo and buttons on, sidebar open: the layer "
                                  "slider keeps clear of them", panels={"preview"}))
        space.show_region_ui = False
        files += (yield from shot("preview_sliders_navigate_nosidebar", "The same with the sidebar closed", panels={"preview"}))
        view.show_navigate_ui = False
        files += (yield from shot("preview_sliders_navigate_nobuttons", "Buttons off, gizmo on (the dev launcher), sidebar closed",
                                  panels={"preview"}))
    finally:
        space.show_region_ui = True
        view.show_navigate_ui, space.show_gizmo, space.show_gizmo_navigate = before
    STATE["desc"] = "The sliders beside Blender's navigation gizmo and buttons"
    return files


def s_preview_sliders_workspace():
    """The sliders in the Slicer workspace, gizmos and navigation buttons on as a user has them: real events drag the
    top thumb and the move thumb."""
    from slicewright.blender import mode
    from slicewright.blender.preview import props as pprops, slider_modal, sliders
    from slicewright.core import preview_slider as ps
    win = window()
    with bpy.context.temp_override(window=win, screen=win.screen):
        if win.screen.show_fullscreen:
            bpy.ops.screen.back_to_previous()
    yield 0.5
    win = window()
    with bpy.context.temp_override(window=win, workspace=win.workspace, screen=win.screen):
        bpy.ops.slicewright.workspace_add()
    ws = bpy.data.workspaces["Slicer"]
    yield from wait_for(lambda: ws.get("slicewright_built") == 1, "the Slicer workspace layout", 30.0)
    yield 1.0
    view = bpy.context.preferences.view
    nav_before = view.show_navigate_ui
    view.show_navigate_ui = True
    try:
        why = mode.set_mode(window().scene, "PREVIEW")
        if why:
            raise Skip(why)
        p = pprops.of(window().scene)
        n = STATE["layers"]
        p.show_sliders = True
        p.layer_lo, p.layer_hi, p.scrub_moves = 0, n - 1, False
        win, area, space = view3d()
        space.show_gizmo = space.show_gizmo_navigate = True
        set_view((BED[0] + 30, BED[1], 8), (55, 0, 20), 110)
        redraw_all()
        yield 1.0
        key = (win.as_pointer(), area.as_pointer())
        yield from wait_for(lambda: key in slider_modal.running(), "the slider modal in the workspace view", 10.0)
        region = next(r for r in area.regions if r.type == "WINDOW")
        with bpy.context.temp_override(window=win, area=area, region=region):
            g = sliders.geometry(bpy.context)

        def drag(a, b):
            for kind, value, at in (("MOUSEMOVE", "NOTHING", a), ("LEFTMOUSE", "PRESS", a),
                                    ("MOUSEMOVE", "NOTHING", b), ("LEFTMOUSE", "RELEASE", b)):
                _sim(win, region, kind, value, at[0], at[1])
                yield 0.35

        results = {}
        yield from drag((g.track_x, ps.layer_to_y(g, n - 1, n)), (g.track_x, ps.layer_to_y(g, n // 2, n)))
        results["drag_top"] = (p.layer_hi, n // 2)
        results["panel_number"] = (p.layer_hi_number, n // 2 + 1)
        yield from drag((g.move_x1, g.move_y), ((g.move_x0 + g.move_x1) / 2, g.move_y))
        results["drag_move"] = (bool(p.scrub_moves), True)
        redraw_all()
        yield 0.8
        path = os.path.join(OUT, "preview_sliders_workspace.png")
        with bpy.context.temp_override(window=win, screen=win.screen):
            bpy.ops.screen.screenshot(filepath=path)
        MANIFEST.setdefault("notes", {})["workspace_slider_events"] = {k: [str(v[0]), str(v[1])]
                                                                        for k, v in results.items()}
        bad = {k: v for k, v in results.items() if v[0] != v[1]}
        if bad:
            raise Skip("simulated slider events did not behave in the workspace: " + str(bad))
    finally:
        view.show_navigate_ui = nav_before
        win = window()
        with bpy.context.temp_override(window=win, workspace=win.workspace, screen=win.screen):
            bpy.ops.slicewright.workspace_remove()
        yield 1.0
        maximise_viewport()
        tidy_viewport()
        redraw_all()
    STATE["desc"] = "The sliders dragged in the Slicer workspace, navigation buttons on"
    return [os.path.basename(path)]


def s_preview_sliders_hidden():
    from slicewright.blender.preview import props as pprops
    p = pprops.of(bpy.context.scene)
    p.show_sliders = False
    r = yield from shot("preview_sliders_hidden", "Preview with the Sliders option off: no sliders drawn", panels={"preview"})
    p.show_sliders = True
    return r


def s_preview_sliders_unregister():
    """Unregister the add-on with the modal running: Blender must not crash and no modal bookkeeping may remain."""
    import slicewright
    from slicewright.blender.preview import slider_modal
    if not slider_modal.running():
        yield from wait_for(lambda: slider_modal.running(), "the slider modal", 10.0)
    win, area, region = _slider_ctx()
    slicewright.unregister()
    _sim(win, region, "MOUSEMOVE", "NOTHING", 80, 80)
    yield 0.6
    _sim(win, region, "MOUSEMOVE", "NOTHING", 90, 90)
    yield 0.6
    left = slider_modal.running()
    if left or bpy.app.timers.is_registered(slider_modal.ensure):
        raise Skip(f"modal state left after unregister: {left}")
    STATE["desc"] = "add-on unregistered while the slider modal was running: no crash, nothing left behind"
    return []


def dome(name, radius=60.0, cut=20.0, base=2.0, rings=40, sides=96):
    """A shallow spherical cap (about 19 degrees at the rim) on a plinth: a top surface Z contouring can work on."""
    drop = math.sqrt(radius * radius - cut * cut)
    verts, faces = [(0.0, 0.0, base + radius - drop)], []
    for i in range(1, rings + 1):
        r = cut * i / rings
        z = base + math.sqrt(radius * radius - r * r) - drop
        verts += [(r * math.cos(2 * math.pi * k / sides), r * math.sin(2 * math.pi * k / sides), z) for k in range(sides)]

    def ring(i, k):
        return 1 + (i - 1) * sides + k % sides
    faces += [(0, ring(1, k), ring(1, k + 1)) for k in range(sides)]
    for i in range(1, rings):
        faces += [(ring(i, k), ring(i + 1, k), ring(i + 1, k + 1), ring(i, k + 1)) for k in range(sides)]
    low = len(verts)
    verts += [(cut * math.cos(2 * math.pi * k / sides), cut * math.sin(2 * math.pi * k / sides), 0.0) for k in range(sides)]
    faces += [(ring(rings, k), low + k, low + (k + 1) % sides, ring(rings, k + 1)) for k in range(sides)]
    faces.append(tuple(low + k for k in reversed(range(sides))))
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    me.update()
    return link(name, me, (BED[0], BED[1], 0.0))


def s_zcontour():
    """Z contouring on a dome with the real engine: the Z offset and feature views with the sliders, a bake, and the
    refusal of a minimum Z height larger than the layer."""
    import numpy as np
    from slicewright.blender import baking, bake_pg, mode
    from slicewright.blender.preview import props as pprops, runtime
    from slicewright.core import preview_data as pd
    if ENGINE != "real":
        raise Skip("needs the real engine")
    sc = bpy.context.scene
    sw = sc.slicewright
    mode.set_mode(sc, "PREPARE")
    clear_objects()
    put_on_plate(dome("Dome"))
    edits = sw.process_edits
    results, files = {}, []
    try:
        edits.zaa_enabled = True
        yield from slice_now(sw)
        rt = runtime.get(sc)
        STATE["layers"] = n = len(rt.layers["z"])
        p = pprops.of(sc)
        p.layer_lo, p.layer_hi, p.scrub_moves = 0, n - 1, False
        p.view_type = "z_offset"
        win, area, space = view3d()
        space.shading.type = "SOLID"
        set_view((BED[0] + 8, BED[1], 3), (45, 0, 25), 85)
        offsets = pd.view_scalar(rt.moves, rt.layers, "z_offset")
        log("zaa z offset", float(offsets.min()), float(offsets.max()), "layers", n)
        printed = offsets[rt.moves["type"] == rt.controller._extrude]      # travels and parking moves leave the layer
        log("zaa extrusion offset", float(printed.min()), float(printed.max()))
        results["lowered"] = (bool(printed.min() < -0.05), True)
        results["raised"] = (bool(0.02 < printed.max() <= 0.051), True)
        yield from wait_for(lambda: rt.controller.done, "the view upload")
        files += (yield from shot("zcontour_offset", "Z contouring on a dome: the Z offset view", panels={"preview"}))
        p.view_type = "feature"
        yield 0.5
        yield from wait_for(lambda: rt.controller.done, "the view upload")
        files += (yield from shot("zcontour_feature", "The same slice in the feature view", panels={"preview"}))
        st = bake_pg.of(bpy.context)
        st.kind, st.use_preview = "CURVES", True
        with bpy.context.temp_override(window=win, screen=win.screen, area=area):
            bpy.ops.slicewright.bake("EXEC_DEFAULT")
        yield from wait_for(lambda: baking.progress(sc) is None and baking.message(sc) is not None, "the bake", 120.0)
        log("zaa bake:", baking.message(sc))
        zs = []
        for ob in sc.collection.all_objects:
            if ob.type == "CURVES":
                co = np.empty(len(ob.data.points) * 3, np.float32)
                ob.data.attributes["position"].data.foreach_get("vector", co)
                zs.append(co.reshape(-1, 3)[:, 2] * ob.matrix_world.to_scale().z)
        levels = len(np.unique(np.round(np.concatenate(zs), 6))) if zs else 0
        log("baked distinct z levels", levels)
        results["bake_keeps_the_z_variation"] = (levels > 2 * n, True)
        for ob in [o for o in sc.collection.all_objects if o.type == "CURVES"]:
            bpy.data.objects.remove(ob)
        mode.set_mode(sc, "PREPARE")
        edits.zaa_min_z = 0.25
        yield 0.5
        with bpy.context.temp_override(window=win, screen=win.screen, area=area):
            bpy.ops.slicewright.slice("INVOKE_DEFAULT")
        yield 0.5
        yield from wait_for(lambda: sw.job_state in ("done", "failed"), "the slice to fail")
        log("zaa refusal:", sw.job_state, sw.job_message)
        results["refused"] = (sw.job_state, "failed")
        results["message_names_the_layer_height"] = ("layer height" in sw.job_message, True)
        files += (yield from shot("zcontour_refused", "A minimum Z height above the layer height is refused",
                                  panels={"issues"}))
        sw.settings_role = "process"
        sw.settings_filter = "Z contouring"
        STATE["prefs"].settings_mode = "expert"
        edits.zaa_enabled, edits.zaa_min_z = False, 0.05
        files += (yield from shot("zcontour_settings_off", "The Z contouring settings while it is off",
                                  panels={"settings"}))
    finally:
        edits.zaa_enabled, edits.zaa_min_z = False, 0.05
        sw.settings_filter = ""
        STATE["prefs"].settings_mode = "advanced"
        pprops.of(sc).view_type = "feature"
        STATE.pop("layers", None)                            # the next step that needs the torus slices it again
    MANIFEST.setdefault("notes", {})["zcontour"] = {k: [str(v[0]), str(v[1])] for k, v in results.items()}
    bad = {k: v for k, v in results.items() if v[0] != v[1]}
    if bad:
        raise Skip("Z contouring did not behave: " + str(bad))
    STATE["desc"] = "Z contouring on a dome"
    return files


def s_brick_layers():
    """Brick layers on a small block with the real engine: the setting in the panel, and the Preview's Z offset view
    showing every other inner wall half a layer up."""
    import numpy as np
    from slicewright.blender import mode
    from slicewright.blender.preview import props as pprops, runtime
    from slicewright.core import preview_data as pd
    if ENGINE != "real":
        raise Skip("needs the real engine")
    sc = bpy.context.scene
    sw = sc.slicewright
    mode.set_mode(sc, "PREPARE")
    clear_objects()
    put_on_plate(cube("Bar", 16.0, (BED[0], BED[1], 8.0)))
    edits = sw.process_edits
    walls = edits.wall_loops
    files = []
    try:
        edits.brick_layers, edits.wall_loops = True, 4
        yield from slice_now(sw)
        rt = runtime.get(sc)
        n = len(rt.layers["z"])
        STATE["layers"] = n
        offsets = pd.view_scalar(rt.moves, rt.layers, "z_offset")[rt.moves["type"] == rt.controller._extrude]
        raised = int((np.abs(offsets - 0.1) < 0.002).sum())
        log("brick: raised extrusion moves", raised, "of", len(offsets), "layers", n)
        p = pprops.of(sc)
        p.layer_lo, p.layer_hi, p.scrub_moves = 0, n // 2, False
        p.view_type = "z_offset"
        view3d()[2].shading.type = "SOLID"
        set_view((BED[0] + 5, BED[1], 8), (35, 0, 20), 55)
        yield from wait_for(lambda: rt.controller.done, "the view upload")
        files += (yield from shot("brick_layers_preview", "Brick layers: the Z offset view at mid height", panels={"preview"}))
        mode.set_mode(sc, "PREPARE")
        sw.settings_role = "process"
        sw.settings_filter = "brick"
        files += (yield from shot("brick_layers_setting", "The Brick layers setting", panels={"settings"}))
        if raised == 0:
            raise Skip("no wall was raised")
    finally:
        edits.brick_layers, edits.wall_loops = False, walls
        sw.settings_filter = ""
        pprops.of(sc).view_type = "feature"
        STATE.pop("layers", None)
    STATE["desc"] = "Brick layers on a block"
    return files


def s_curved_layers():
    """Curved layers with the real engine: a block with a 3 mm wave on top, sliced flat and bent back; the Preview cut
    part way up shows the curved layers, from the front and at an angle."""
    import numpy as np
    from slicewright.blender import mode
    from slicewright.blender.preview import props as pprops, runtime
    from slicewright.core import preview_data as pd
    sys.path.insert(0, os.path.join(REPO, "addon", "tests"))
    from relief_parts import wavy_block
    if ENGINE != "real":
        raise Skip("needs the real engine")
    sc = bpy.context.scene
    sw = sc.slicewright
    mode.set_mode(sc, "PREPARE")
    clear_objects()
    v, t = wavy_block(base=8.0, amplitude=3.0, size=60.0, centre=(BED[0], BED[1]), n=60)
    me = bpy.data.meshes.new("Wave")
    me.from_pydata([tuple(float(c) for c in p) for p in v], [], t.tolist())
    me.update()
    ob = link("Wave", me, (0.0, 0.0, 0.0))
    put_on_plate(ob)
    files = []
    centre = (BED[0], BED[1], 6.0)
    try:
        sw.curved_layers = True
        set_view(centre, (72, 0, 25), 150)
        files += (yield from shot("curved_layers_model", "Curved layers: the model and the option", panels={"plate"}))
        yield from slice_now(sw)
        rt = runtime.get(sc)
        n = len(rt.layers["z"])
        STATE["layers"] = n
        offsets = pd.view_scalar(rt.moves, rt.layers, "z_offset")[rt.moves["type"] == rt.controller._extrude]
        log("curved: layers", n, "max offset", float(offsets.max()))
        p = pprops.of(sc)
        p.view_type, p.layer_lo, p.layer_hi, p.scrub_moves = "feature", 0, int(n * 0.75), False
        view3d()[2].shading.type = "SOLID"
        set_view(centre, (88, 0, 0), 120)
        yield from wait_for(lambda: rt.controller.done, "the view upload")
        files += (yield from shot("curved_layers_front", "Curved layers from the front, cut at three quarters",
                                  panels={"preview"}))
        p.view_type = "z_offset"
        set_view(centre, (62, 0, 30), 130)
        yield 0.5
        yield from wait_for(lambda: rt.controller.done, "the view upload")
        files += (yield from shot("curved_layers_offset", "The Z offset view at an angle", panels={"preview"}))
        if not 2.5 < float(offsets.max()) <= 3.1:
            raise Skip(f"the layers are not curved as expected: max offset {float(offsets.max())}")
    finally:
        sw.curved_layers = False
        pprops.of(sc).view_type = "feature"
        STATE.pop("layers", None)
    STATE["desc"] = "Curved layers on a wavy block"
    return files


def s_mode_switch_preview():
    yield from ()
    return (yield from shot("mode_switch_preview", "Prepare | Preview row in the viewport header, Preview active",
                            panels={"preview"}, header=True))


def s_mode_switch_prepare():
    from slicewright.blender import mode
    why = mode.set_mode(bpy.context.scene, "PREPARE")
    if why:
        raise Skip(why)
    r = yield from shot("mode_switch_prepare", "Prepare | Preview row in the viewport header, Prepare active",
                        panels={"plate", "issues"}, header=True)
    mode.set_mode(bpy.context.scene, "PREVIEW")
    return r


def s_export_panel():
    yield from ()
    return (yield from shot("export_panel", "Export panel after a slice (buttons live; nothing exported)",
                            panels={"export", "preview"}))


def _fake_printer():
    prefs = STATE["prefs"]
    if "printer_pg" in STATE:
        return STATE["printer_pg"]
    from slicewright.blender import secrets_rt
    bpy.ops.slicewright.printer_add(kind="octoprint")
    pg = prefs.printers[-1]
    pg.name = "Example OctoPrint"
    pg.host = "192.0.2.1"                         # TEST-NET-1: never routable
    secrets_rt.manager().set(pg.secret_ref, "EXAMPLE")
    pg.secret_saved = True
    STATE["printer_pg"] = pg
    return pg


def s_send_panel_gate_off():
    from slicewright.blender import sending
    pg = _fake_printer()
    send = sending.state(bpy.context)
    send.show_all = True
    send.printer = pg.name
    return (yield from shot("send_panel_gate_off", "Send panel with a fake printer, Blender online access off (the default)",
                            panels={"send", "export"}))


def s_send_panel_gate_on():
    from slicewright.core.network import access
    from slicewright.core.network.access import Access
    yield from ()
    pg = _fake_printer()
    access.set_provider(lambda: Access(True))        # only changes what the UI asks; no connection is made
    r = yield from shot("send_panel_gate_on", "Send panel with the online gate simulated ON (nothing is sent)",
                        panels={"send", "export"})
    return r


def s_bake_panel():
    yield from ()
    return (yield from shot("bake_panel", "Bake panel open after a slice (nothing baked)", panels={"bake", "preview"}))


def s_baked_result():
    from slicewright.blender import baking, bake_pg
    sc = bpy.context.scene
    st = bake_pg.of(bpy.context)
    st.kind = "CURVES"
    st.use_preview = False
    st.layer_lo, st.layer_hi = 0, 6
    win, area, _ = view3d()
    with bpy.context.temp_override(window=win, screen=win.screen, area=area):
        res = bpy.ops.slicewright.bake("EXEC_DEFAULT")
    log("bake:", res)
    yield from wait_for(lambda: baking.progress(sc) is None and baking.message(sc) is not None, "the bake", 120.0)
    log("bake message:", baking.message(sc))
    from slicewright.blender import mode
    mode.set_mode(sc, "PREPARE")
    return (yield from shot("baked_result", "After baking layers 0-6 to Curves (Prepare mode, Bake panel)",
                            panels={"bake"}))


def s_issues():
    sw = bpy.context.scene.slicewright
    from slicewright.blender import mode
    mode.set_mode(bpy.context.scene, "PREPARE")
    clear_objects()
    c = cube("Cube", 30.0, (BED[0], BED[1], 15.0))
    far = cube("Far cube", 30.0, (5000.0, 100.0, 15.0))
    put_on_plate(c, far)
    win, area, _ = view3d()
    with bpy.context.temp_override(window=win, screen=win.screen, area=area):
        bpy.ops.slicewright.slice("INVOKE_DEFAULT")
    yield from wait_for(lambda: sw.job_state in ("done", "failed"), "the slice to fail")
    yield 0.5
    set_view((BED[0], BED[1], 10), (60, 0, 25), 360)
    return (yield from shot("issues", f"A slice with an object outside the volume ({sw.job_state}: {sw.job_message[:80]})",
                            panels={"issues"}))


def s_issues_ignored_open():
    yield from s_issues()
    bpy.context.window_manager.slicewright_ignored_open = True
    try:
        return (yield from shot("issues_ignored_open", "The Issues panel with the 'profile settings ignored' list opened",
                                panels={"issues"}))
    finally:
        bpy.context.window_manager.slicewright_ignored_open = False


def s_preferences_printers():
    """The add-on is not installed as an extension, so Preferences > Add-ons cannot list it; this draws the add-on's own
    Printers box (``ui/printers_box.draw``, the code the preferences call) in a mirror panel in the Slicer tab."""
    from slicewright.blender.ui import printers_box
    from slicewright.names import TAB_NAME
    _fake_printer()

    class SLICEWRIGHT_PT_shots_prefs(bpy.types.Panel):
        bl_idname = "SLICEWRIGHT_PT_shots_prefs"
        bl_label = "Preferences: Printers (mirror)"
        bl_space_type = "VIEW_3D"
        bl_region_type = "UI"
        bl_category = TAB_NAME

        def draw(self, context):
            printers_box.draw(self.layout.box(), STATE["prefs"])

    bpy.utils.register_class(SLICEWRIGHT_PT_shots_prefs)
    PANELS.append(SLICEWRIGHT_PT_shots_prefs)
    ORIG_OPTS[SLICEWRIGHT_PT_shots_prefs] = set()
    ORIG_ID[SLICEWRIGHT_PT_shots_prefs] = "SLICEWRIGHT_PT_shots_prefs"
    return (yield from shot("preferences_printers", "Printers box of the add-on preferences (mirror panel; see manifest note)",
                            panels={"shots_prefs"}))


def s_printers_panel():
    """The "My printers" panel: a search result (put in by hand, nothing is listened to) and a saved Bambu printer."""
    from slicewright.blender import discovery
    from slicewright.core.network import access
    from slicewright.core.network.access import Access
    from slicewright.core.network.discovery import Found
    access.set_provider(lambda: Access(True))        # only changes what the UI asks; no connection is made
    prefs = STATE["prefs"]
    prefs.printers.clear()
    STATE.pop("printer_pg", None)
    first = Found("00EXAMPLE0000001", "192.0.2.10", "Example P2S", "N7", "lan")       # TEST-NET-1: never routable
    second = Found("00EXAMPLE0000002", "192.0.2.11", "Example A1 mini", "N1", "lan")
    discovery._state.found = {p.serial: p for p in (first, second)}
    discovery._state.level, discovery._state.text = "INFO", "Found 2 printers"
    bpy.ops.slicewright.printer_add_found(serial=first.serial)
    try:
        return (yield from shot("printers_panel", "My printers: two found (examples), one of them saved and not set up yet",
                                panels={"printers"}))
    finally:
        discovery.clear()
        prefs.printers.clear()


STEPS = [
    ("prepare_empty", s_prepare_empty), ("prepare_cube", s_prepare_cube), ("prepare_multi", s_prepare_multi),
    ("plate_mesh", s_plate_mesh), ("plate_mesh_off", s_plate_mesh_off), ("plate_mesh_preview", s_plate_mesh_preview),
    ("settings", s_settings), ("settings_simple", s_settings_simple), ("settings_expert", s_settings_expert),
    ("settings_collapsed", s_settings_collapsed), ("settings_groups", s_settings_groups), ("settings_expanded", s_settings_expanded),
    ("settings_favourites", s_settings_favourites), ("settings_search", s_settings_search), ("settings_wide", s_settings_wide), ("slicer_workspace", s_slicer_workspace), ("settings_segmented", s_settings_segmented), ("settings_segmented_three", s_settings_segmented_three),
    ("sliced_preview", s_sliced_preview), ("preview_model_hidden", s_preview_model_hidden), ("preview_model_ghost", s_preview_model_ghost),
    ("preview_model_shown", s_preview_model_shown), ("preview_sliders", s_preview_sliders), ("preview_sliders_navigate", s_preview_sliders_navigate), ("preview_sliders_workspace", s_preview_sliders_workspace), ("preview_sliders_hidden", s_preview_sliders_hidden), ("preview_layers_features", s_preview_layers_features),
    ("mode_switch_preview", s_mode_switch_preview), ("mode_switch_prepare", s_mode_switch_prepare),
    ("export_panel", s_export_panel), ("send_panel_gate_off", s_send_panel_gate_off),
    ("send_panel_gate_on", s_send_panel_gate_on), ("bake_panel", s_bake_panel), ("baked_result", s_baked_result),
    ("issues", s_issues), ("issues_ignored_open", s_issues_ignored_open), ("preferences_printers", s_preferences_printers), ("printers_panel", s_printers_panel), ("zcontour", s_zcontour), ("brick_layers", s_brick_layers), ("curved_layers", s_curved_layers),
    ("preview_model_new_views", s_preview_model_new_views), ("preview_model_reopen", s_preview_model_reopen), ("preview_sliders_unregister", s_preview_sliders_unregister),
]
NEEDS_SLICE = {"preview_model_new_views", "preview_model_reopen", "preview_sliders_workspace", "preview_sliders", "preview_sliders_navigate", "preview_sliders_hidden", "preview_sliders_unregister", "slicer_workspace", "plate_mesh_preview", "preview_model_hidden", "preview_model_ghost", "preview_model_shown", "preview_layers_features", "mode_switch_preview", "mode_switch_prepare", "export_panel",
               "send_panel_gate_off", "send_panel_gate_on", "bake_panel", "baked_result"}


def wanted(name):
    return not ONLY or any(name == o or name.startswith(o + "_") for o in ONLY)


def write_manifest():
    MANIFEST["timestamp"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    with open(os.path.join(OUT, "manifest.json"), "w") as f:
        json.dump(MANIFEST, f, indent=2)


def main():
    try:
        MANIFEST["git_sha"] = subprocess.run(["git", "-C", REPO, "rev-parse", "--short", "HEAD"], capture_output=True,
                                             text=True, timeout=10).stdout.strip()
    except Exception:  # noqa: BLE001
        pass
    ok_setup = True
    try:
        yield from step_setup()
    except Skip as exc:
        ok_setup, MANIFEST["setup_error"] = False, str(exc)
    except Exception:  # noqa: BLE001
        ok_setup, MANIFEST["setup_error"] = False, traceback.format_exc()
    slice_ok = [None]
    for name, fn in STEPS:
        if not wanted(name):
            continue
        entry = {"step": name, "status": "ok", "files": [], "description": ""}
        MANIFEST["steps"].append(entry)
        try:
            if not ok_setup:
                raise Skip("setup failed: " + MANIFEST.get("setup_error", "")[:200])
            if name in NEEDS_SLICE and "layers" not in STATE:
                yield from s_sliced_preview_quiet()
            files = yield from fn()
            entry["files"] = files or []
            entry["description"] = STATE.get("desc", "")
        except Skip as exc:
            entry.update(status="skipped", reason=str(exc))
            log("SKIP", name, exc)
        except Exception:  # noqa: BLE001
            entry.update(status="skipped", reason="error: " + traceback.format_exc().strip().splitlines()[-1])
            log("ERROR", name, traceback.format_exc())
        write_manifest()
    write_manifest()


def s_sliced_preview_quiet():
    """A step that needs a slice when the one that makes it was not selected (``--only``)."""
    sw = bpy.context.scene.slicewright
    clear_objects()
    t = torus("Torus", R=24.0, r=9.0, loc=(BED[0], BED[1], 9.0))
    put_on_plate(t)
    yield from slice_now(sw)
    from slicewright.blender.preview import runtime
    STATE["layers"] = len(runtime.get(bpy.context.scene).layers["z"])
    _, _, space = view3d()
    space.shading.type = "SOLID"
    set_view((BED[0] + 30, BED[1], 8), (55, 0, 20), 110)


def start():
    gen = main()
    state = {"done": False}

    def tick():
        try:
            return next(gen)
        except StopIteration:
            pass
        except Exception:  # noqa: BLE001
            log("FATAL", traceback.format_exc())
        finish()
        return None

    def watchdog():
        log("watchdog: quitting")
        MANIFEST["watchdog"] = True
        finish()

    def finish():
        if state["done"]:
            return
        state["done"] = True
        try:
            write_manifest()
        finally:
            bpy.ops.wm.quit_blender()

    bpy.app.timers.register(tick, first_interval=2.5, persistent=True)      # persistent: a step opens a file
    bpy.app.timers.register(watchdog, first_interval=WATCHDOG_S, persistent=True)


start()

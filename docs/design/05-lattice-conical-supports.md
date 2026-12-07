# Design 05: Lattice and conical supports

Status: lattice **implemented** (patch 0023, 2026-12-05, not print tested); conical **draft**. Owner's choices: build the lattice inside the engine (not as Blender geometry), tips stop a small gap below the part by default, design both now. Lattice first; conical waits for a lattice print test.

Research (broker reads, unverified, outside the repo): `BlenderSlicer-local/research/supports-lattice-conical/lattice-supports-fdm.md` and `conical-nonplanar-supports.md`.

---

## 1. What the owner means

- **Lattice support:** resin-printer style supports made of thin struts: vertical posts, diagonal cross-bracing between posts, and thin tips that meet the part (owner's reference photo: a truss of posts and X braces under a curved part). Closest existing tool: Autodesk Meshmixer's support generator (post diameter, tip diameter, max angle, density, strut density, base), which exports plain geometry. Paper: Vanek et al., *Clever Support* (2014), pillars and bridges, reported 29 % less time and 40 % less material than the tools it compared.
- **Conical support:** supports whose branches are printed on tilted (non-planar) layers, so a branch or brace can lean further from vertical than planar printing allows and route around the part more freely. Research found this only on 4-axis machines and robot arms (ZHAW RotBot conical slicing; Zhang et al. 2023, curved-layer tree supports); nothing shown on a stock 3-axis printer. On our printers the gain is modest and bounded by the toolhead, see section 3.

## 2. Lattice supports (engine patch 0023, implemented)

### 2.1 Where it lives

A new support style `lattice` (`smsLattice`) for `support_type` tree(auto) and tree(manual), built on Orca's organic tree support (`Support/TreeSupport3D.cpp`). Lattice keeps organic's front and back end and replaces only the routing in the middle:

| Step | Organic (Orca) | Lattice |
|---|---|---|
| Overhangs | `detect_overhangs()`, enforcers, blockers, vertical enforcer points | same |
| Collision and avoidance | `TreeModelVolumes` | same |
| Tips, roof, top Z gap | `generate_initial_areas()` (`support_top_z_distance`, interface layers) | same |
| Routing | influence areas grow, move and merge (`create_layer_pathing`, `create_nodes_from_area`) | posts, tip struts and braces (2.2) |
| Geometry | `extrude_branch()` tubes, one mesh, sliced per layer (`organic_draw_branches`) | same tube and slice code, fed with straight struts |
| Layers, paths, preview | support layers, support role and filament | same |

So painting, interface layers, the top and bottom Z gaps, the XY distance to the part, raft, support filament and the preview all behave as for organic supports. No add-on code beyond settings layout.

### 2.2 Routing

1. **Tips.** The tip points from `generate_initial_areas` (below the roof layers if any), each with a layer and an XY position. Organic places one about every millimetre, which made a solid mat of tip struts under the part, so lattice keeps at most one per cube of `lattice_tip_spacing` (the one nearest the cube's centre).
2. **Posts.** A square grid with spacing `lattice_spacing`, centred on the object (the support generator works in object coordinates). Each tip joins the nearest grid post it can reach with a straight **tip strut** no steeper than `lattice_max_angle` from vertical: the strut starts at the tip and ends on the post at `z_tip - d / tan(angle)` (d = XY distance). A tip with no reachable post (blocked by the part, or the post would start below the bed) gets its own post straight below.
3. **Post foot.** A post runs straight down to the bed. If the part is in the way (`TreeModelVolumes::getCollision` at the post radius), the post stops on the part with the bottom Z gap, or the tip is dropped when `support_on_build_plate_only` is on. Posts never move sideways.
4. **Braces.** Between grid neighbours that both stand over a Z range, X braces at `lattice_max_angle` from vertical: one bay is `lattice_spacing / tan(angle)` tall (7.2 mm for 6 mm spacing at 40 degrees). A brace that touches the collision volume at its radius on any layer it crosses is left out. `lattice_bracing`: `x` (default), `zigzag` (one diagonal per bay), `none`.
5. **Base.** Each post widens to `lattice_base_diameter` over its first `lattice_base_height` mm on the bed (a cone foot), like organic's widening trunk.
6. **Joints.** Struts meet at spheres of the larger radius (as organic joins branch segments), so sliced layers have no gaps at joints.

### 2.3 Settings (new keys, per object)

| Key | Default | Notes |
|---|---|---|
| `support_style` | gains `lattice` | only with tree support types |
| `lattice_spacing` | 6 mm | post grid |
| `lattice_tip_spacing` | 3 mm | one tip per cube of this size |
| `lattice_max_angle` | 40 degrees | tip struts and braces, from vertical (Cura's reliable branch angle; research) |
| `lattice_post_diameter` | 1.6 mm | at least 2x nozzle (research); 4 lines at 0.4 mm |
| `lattice_strut_diameter` | 1.0 mm | braces and tip struts |
| `lattice_tip_diameter` | 0.8 mm | tips taper to this over the last 2 mm |
| `lattice_bracing` | `x` | `x`, `zigzag`, `none` |
| `lattice_base_diameter` | 4 mm | 0 turns the cone foot off |
| `lattice_base_height` | 2 mm | |

Defaults are starting points from the research, **not measured**. Diameters are checked against the nozzle (`lattice_tip_diameter` at least 2x nozzle diameter, warning only). The tip gap is the existing `support_top_z_distance` (owner's choice: gap by default; 0 gives fused, resin-like tips).

Settings appear in the Support page, group "Lattice supports" (`engine/tools/tab_layout_overrides.json`), visible only for tree supports with the lattice style (`addon/slicewright/blender/settings_rules.py`).

### 2.4 Tests (engine, binding)

Implemented in `engine/tests/binding/test_lattice_support.py` (tee: 10 mm stem, 40 mm slab; A1 mini preset): settings and defaults, supports under the slab and none against the stem, the top gap, a post with a foot at every grid node away from the stem, tips spaced out, braces on a 25 mm stem, deterministic output, a too-thin tip refused. Planned below; what is not yet covered: the sloped wedge, the P2S preset, strut angle per layer.

Measured on the 25 mm tee (A1 mini, 0.2 mm, interface 2 layers), lattice vs organic: 11.8 g vs 12.8 g of filament, but 77 vs 55 min. The extra time is travel, retraction and wipe between the many separate post islands on every layer (+19 min), not extrusion. On a 10 mm stem there are no braces: one bay (6 mm / tan 40 = 7.2 mm) does not fit between the foot and the post tops. Ideas if the print test likes the result: travel inside the support without retraction, or fewer, thicker posts.

Planned (original list):

- A mushroom (overhanging cap on a stem) and a sloped wedge on the A1 mini and P2S presets: support extrusions exist, none inside the part or closer than `support_object_xy_distance`, the top gap holds.
- Posts: support islands in a low layer sit on the grid within half a line width.
- Angle: following one strut through layers, its centre moves at most `tan(lattice_max_angle)` times the layer height per layer.
- `none` bracing uses less filament than `x`; the style is deterministic (same G-code twice).
- G-code is unchanged for every other style.

### 2.5 Print test (owner, later)

Same mushroom on the P2S: lattice vs organic tree, time, filament, removal, underside finish; then struts at 0.8 / 1.0 / 1.2 mm to find the thinnest that stands.

## 3. Conical supports (a later engine patch, design only)

### 3.1 Idea on a 3-axis printer

A strut leaning `theta` from vertical, printed on flat layers, overhangs each layer by `theta`. If each layer of that strut is instead tilted by `alpha` toward the lean (the layer surface turns toward perpendicular to the strut), the overhang the filament sees is `theta - alpha`. So with conical on, tip struts and braces may lean up to `lattice_max_angle + alpha`: 40 + 15 = 55 degrees on the P2S, a 1.7 times wider reach per mm of height. That is the "slightly more freedom": fewer, longer struts that go round the part. The same applies to organic branches (later).

### 3.2 Tilt limit

`alpha` comes from the same toolhead model as the non-planar top skin (03, section 4.8): `0.8 * atan(nozzle_height / 12 mm)`, 15.4 degrees for the P2S preset. Both inputs are **unmeasured assumptions**: measure the P2S and A1 mini heads before any print (nozzle tip to the lowest part of heater block, sock and fan duct, and the head's half-width). A strut's tilted layer rises `d * tan(alpha)` across its diameter d: 0.43 mm for a 1.6 mm post at 15 degrees, about two layers.

### 3.3 Where the tilt is applied

The lattice generator already knows each strut's axis. For each support layer it records, per strut cross-section, the centre and the tilt (direction and angle, capped at `alpha`). At G-code export, like patch 0018's ZWarp, support-role moves inside that cross-section are bent: `z += -dot(p - c, lean) * tan(tilt)`, moves cut into 0.5 mm pieces, extrusion scaled where the layer gets thicker or thinner. The part's moves are never bent.

- **Ramps:** tilt is 0 on the bed and over the last `support_interface_top_layers + 2` layers below a tip, so the base and the contact with the part stay flat; it changes by at most 2 degrees per layer in between (the extrusion correction handles the thickness change).
- **Order and clearance:** within a layer the bent support is printed before the part, and a bent strut keeps `extruder_clearance` of `nozzle tip radius + 0.5 mm` from the part's outline at that layer (a larger collision radius in `TreeModelVolumes`), because the nozzle dips up to `r * tan(alpha)` below the layer. Travel between strut sections rises to the layer's highest bent point first (as patch 0020's real top height does for skins).
- **Preview and estimates** come from the bent G-code, as for curved layers.
- **Refused** (validate): spiral vase, arc fitting, absolute E, curved layers, Z contouring, brick layers; non-lattice styles until organic is supported.

### 3.4 Settings

`support_conical` (bool, default off, Advanced) and `support_conical_max_tilt` (degrees, 0 = from the toolhead model). Experimental label, as the other non-planar features.

### 3.5 Open questions before building

- Is `theta + alpha` printable in practice? A printed test bar (struts at 40, 45, 50, 55 degrees, flat vs tilted layers) on the P2S answers it before the generator uses the wider angle.
- Does Orca print support before the part in each layer for these presets? Check `GCode::process_layer` order; force it when conical is on.
- Toolhead measurements (3.2).

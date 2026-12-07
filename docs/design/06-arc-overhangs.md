# Design 06: Arc overhangs

Status: **implemented** (engine patch 0024, 2026-12-05, not print tested). Experimental, off by default, per object.

Research (broker read, unverified, outside the repo): `BlenderSlicer-local/research/arc-overhangs/arc-overhangs.md`. It covers Steven McCulloch's arc-overhang method and its post-processors, and CNC Kitchen's tests.

---

## 1. What it does

A flat overhang that hangs over air, such as a shelf or the underside of a tee, is normally printed as walls round its edge plus bridge infill. Both sag where they have nothing to rest on. Arc overhangs print the overhang as rings of arcs instead.

- The rings are circles round a seed point on the supported edge, clipped to the overhang.
- Each arc is laid against the ring inside it, which is already printed. The plastic is never stretched across air further than about one line.

The reported settings (CNC Kitchen and McCulloch, unverified) are PLA at 190 to 195 °C, full part fan and 2 to 5 mm/s. The reported limits are:

- The layers above can warp or curl.
- The arc layer comes out 0.1 to 0.5 mm thicker.
- An island with no supported edge still needs supports.
- The method is not in mainstream Orca, Prusa or Cura.

## 2. Settings

These are region options in the process preset, Quality > group "Arc overhangs":

| Key | Default | Meaning |
|---|---|---|
| `arc_overhangs` | off | Print overhangs over air as arcs |
| `arc_overhang_speed` | 5 mm/s | Speed of the arcs (min 1) |
| `arc_overhang_min_area` | 10 mm² | Smaller overhangs keep walls and bridges |

The add-on shows the speed and the minimum area only while `arc_overhangs` is on (`settings_rules.py`, rule "overhang"). `Print::validate` refuses arc overhangs combined with spiral vase mode, or with Z contouring.

## 3. Engine (patch 0024)

**Detection:** this runs at the start of `Layer::make_perimeters`, for each region, in `ArcOverhangs::detect`.

- The overhang area is the slices that are not over the layer below (`diff`, with safety offset).
- The area is opened by 1.5 line widths. A sloping wall overhangs by less than that per layer, so it stays ordinary.
- A piece is kept only if it covers at least `arc_overhang_min_area` and touches the layer below. A floating island has nothing to grow from.

**Walls and infill:** the overhang areas are left out of the slices given to the wall generator, so neither walls nor infill go there. The areas stay `stBottomBridge` in `LayerRegion::slices`, so the horizontal shells still make the layers above solid. The test checks this.

**Arcs:** these come from `ArcOverhangs::generate`, at the end of `make_perimeters`, with inner-wall flow and spacing `s`.

1. The supported part is the region's slices ∩ the layer below.
2. Seed: the largest uncovered piece of overhang is picked. Its seed is the point halfway along the longest stretch of its edge that lies on what is covered.
3. A small first circle (radius 1.5 s) bridges the seed. It sits half on the support.
4. Rings of radius s, 2s, 3s and so on are clipped to the overhang (reaching half a line into the support for anchoring, inside the outline). Each ring keeps only the parts within 0.75 s of what is already laid, so every arc rests on the ring inside it. Arcs shorter than 2 s are dropped. The rings stop when none are left.
5. Each circle starts on the far side from the overhang, so it is cut open over the support and a ring is one arc where possible.
6. A part one seed cannot reach, round a corner or behind a notch, gets a new seed on the edge of what is now covered. There are at most 500 seeds.
7. Print order: each arc's parents are the arcs of the previous ring it lies within 1.5 s of. The arcs are printed depth first, so a branch split off by the edge is finished before the next one starts. An arc is printed only after all its parents, starting at its end nearer the nozzle.

**G-code:** `GCode::extrude_arc_overhangs` prints the arcs last for the object on that layer, after walls, infill and brick-raised walls. They are printed as `BridgeInfill` paths at `arc_overhang_speed`, so the bridge fan and the bridge flow of the filament apply.

## 4. Tests

`engine/tests/binding/test_arc_overhangs.py` uses a tee: a 10 mm stem with a 40 mm slab on top, on a real A1 mini profile. It checks:

- The overhang layer is only arcs away from the stem, at the set speed.
- The arcs cover a 1 mm grid of the overhang to within 1 mm.
- Every arc point is within 1.6 mm of the stem or of an arc printed before it.
- The two layers above have no sparse infill over the overhang.
- A narrow ledge gets no arcs.
- The output is the same from run to run.
- Spiral vase and Z contouring are refused.

## 5. Open

- **Print test:** print the tee on the A1 mini and on the P2S. Settings to check: arc speed 2 to 5 mm/s, nozzle 190 to 200 °C, fan 100 %. Look at warping of the layers above, the arc layer thickness and adhesion to the stem.
- Possible later options: a separate arc flow ratio, a layer-height bump for the layer above, and choosing the seed on the longest straight edge rather than its midpoint.
- Arc layers are slow. A 40 × 40 mm overhang takes about 3.7 m of arcs, about 12 minutes at 5 mm/s.

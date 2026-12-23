# agent-tools

Tools for agents to use in conversations: the KiCad and BOM tooling shared by
[parkside-charger](https://github.com/Gultak/parkside-charger) and
[homelab-power-supply](https://github.com/Gultak/homelab-power-supply).

Both board repos include this repo as a **git submodule at `tools/agent-tools`**, pinned to a
commit, so an old board always rebuilds with the tool version it was made with. Their scripts put
`tools/agent-tools` on `sys.path` themselves; nothing is installed.

```bash
git clone --recurse-submodules https://github.com/Gultak/parkside-charger
# or, in an existing clone:
git submodule update --init
# after changing agent-tools: commit + push here, then in the board repo
git -C tools/agent-tools pull origin main && git add tools/agent-tools && git commit -m "Bump agent-tools"
```

Everything needs **KiCad 9** (tested with 9.0.9): `kicad-cli` and the `pcbnew` Python module,
which lives in the system Python (`/usr/bin/python3`). [`env/setup-kicad9.sh`](env/setup-kicad9.sh)
installs it on Ubuntu 24.04 from the KiCad PPA (Ubuntu's own apt only has KiCad 7).

## What is here

| Path | What it does | Used by |
|---|---|---|
| [`kicadgen/`](kicadgen) | Generates a whole board from Python: schematic, netlist check, placement, A* grid router, zone fill, DRC, Gerbers/drill/CPL, BOM CSVs, PCBWay assembly files, renders. Driven by a board's `design.py` (parts + nets) and `layout.py` (placement, pours, labels) plus a project library | parkside-charger |
| [`kicadgen/projlib.py`](kicadgen/projlib.py) | Format of the project library: the board family's own symbols, footprints, PCBWay part numbers and render colours (e.g. `parkside-charger/electronics/pcl_lib.py`) | parkside-charger |
| [`pcbtools/boardkit.py`](pcbtools/boardkit.py) | `BoardKit`: helpers for boards written directly against the pcbnew API (place, setnet, padpos, track, via, zone, keep-out circles, custom PTH footprints, courtyard replacement, silkscreen text, `set_model()` for 3D models) | homelab-power-supply |
| [`pcbtools/post.py`](pcbtools/post.py) | `post.py <board> <report>`: zone fill + DRC report (zone fill segfaults inside the process that built the board, so it runs separately) | homelab-power-supply |
| [`pcbtools/export.sh`](pcbtools/export.sh) | `export.sh <board> <docs dir> <gerbers.zip>`: top/bottom 2D & 3D PNGs (`3d_top.png`, `3d_bottom.png`), full-color 3D `.glb`, assembly PDF, 2-layer Gerber + drill zip | homelab-power-supply |
| [`pcbtools/render.py`](pcbtools/render.py) | `render.py <board> <outdir>`: top/bottom PNG on black, cropped to the outline, bottom mirrored with white silkscreen (needs `rsvg-convert`, Pillow) | homelab-power-supply |
| [`pcbtools/pcb2glb.py`](pcbtools/pcb2glb.py) | `pcb2glb.py [--optional] <board.kicad_pcb\|board.wrl> <out.glb>`: exports a full-color, PBR-shaded, Y-up, origin-centered binary glTF 2.0 (`.glb`) via KiCad 9 VRML export (preserving component colors, copper, translucent soldermask, silkscreen, and mesh instancing; needs `kicad-packages3d` + `numpy`) | both |
| [`pcbtools/boardsig.py`](pcbtools/boardsig.py) | `boardsig.py <a> <b>`: compares two boards by content (footprints, pads, nets, tracks, vias, zones, fill area, texts), ignoring UUIDs and item order. Use it to prove a refactor didn't change a board | both |
| [`pcbtools/dru.py`](pcbtools/dru.py) + [`drc/`](drc) | Fab DRC rules: `dru.write(path, fab="jlcpcb", outer_oz=1\|2, extra=...)` writes a board's `.kicad_dru` from the fab's custom rules (copied unchanged from [labtroll/KiCad-DesignRules](https://github.com/labtroll/KiCad-DesignRules) into `drc/`), copper-weight overrides (2 oz: 0.2 mm track/space) and the board's own rules. `SILK[fab]` is the silkscreen text minimum; `fab_silk(board)` raises a board's silk texts to it | both |
| [`pcbtools/viainpad.py`](pcbtools/viainpad.py) | `viainpad.py [--allow U1.29] <board> ...`: lists vias and footprint holes that touch an SMD pad (solder wicks into them); `--allow` accepts a footprint's own vias in a named pad (QFN exposed pad). Exit 1 on any other hit | both |
| [`models3d/`](models3d) | Parametric VRML 2.0 + STEP AP214 generator (`gen_models.py`) and `.wrl`/`.step` 3D models for parts missing from KiCad 9's stock library (JST VH, Molex 8981, Pololu D24V90F5, NANO2 fuse, AMASS XT30PW-M/F & XT30UPB-F, ESP32-C6 D1 socket, Amphenol RJHSE538X-02 dual RJ45) | both |
| [`bom/bomgen.py`](bom/bomgen.py) | Markdown tables and DigiKey upload CSVs (merged by part number) for a project's `gen_bom.py`, which keeps its parts list in Python and writes `BOM.md` + the CSVs | both |
| [`env/setup-kicad9.sh`](env/setup-kicad9.sh) | Cloud container setup: KiCad 9.0.9 + libraries, global lib tables, `rsvg-convert`, submodules | both |

## kicadgen in a board repo

```
electronics/
  pcl_lib.py                 project library (LIB, DESCR, COMPANY, SYMBOLS, FOOTPRINTS, MPN, ...)
  slot-board/tools/design.py PARTS, NET_WIDTH, ...
  slot-board/tools/layout.py PROJECT, BW, BH, PLACE, POURS, ...
  slot-board/tools/build.py  puts tools/agent-tools on sys.path and calls
                             kicadgen.build.main(tools_dir, steps, lib=".../pcl_lib.py")
```

`/usr/bin/python3 tools/build.py [sch|pcb|fab|img]` in the board folder runs the steps. See
the parkside-charger `AGENTS.md` for timings, the placement-preview mode and DRC details.

### Board-finish options in `layout.py` (all optional; defaults keep older boards unchanged)

| Option | Effect |
|---|---|
| `VIA_PAD_GAP` (0.1) | The router never puts a via on an SMD pad, nor closer than this to one (any net). Always on |
| `VIA_IN_PAD_OK` | `{"U1.29"}`: pads whose footprint's own vias are wanted; the build's via-in-pad check skips them |
| `ZONE_PAD_CONNECTION` | `"tht_thermal"`: pours connect through-hole pads with thermal spokes (`THERMAL_GAP`, `THERMAL_SPOKE`, per net `THERMAL_SPOKE_NET`), SMD pads solid. Default `"full"` |
| `CORNER_R` | Rounded board corners (mm) |
| `MASK_EDGE_SETBACK` | Solder mask opened along the edge by this much (stroke on F/B.Mask); tracks and pours keep this + 0.1 mm from the edge |
| `FAB_RULES`, `COPPER_OZ` | `"jlcpcb"`, 1: the fab's rules go into the `.kicad_dru` (via `pcbtools/dru.py`) and the generator follows them: tracks keep `dru.PAD_CLEAR` (0.2 mm) from other-net pads, references and labels are at least 1.0 mm / 0.15 mm, reference spots are found with measured text boxes. Default `None`: only the thermal-spoke rule |
| `RETURN_VIAS`, `RETURN_VIA_MAX` | A GND via within 2 mm of every via of another net (skipped where one is already close) |
| `TEARDROPS` | `True`: enables KiCad 9 curved teardrops on pads and vias |
| `FIDUCIALS` | `[(x, y), ...]`: places board-only global SMT fiducials (excluded from BOM/CPL and schematic parity) |
| `VIA_FENCE` | `(pitch, inset)`: perimeter GND stitching via fence around the board edge (skips keepouts) |
| `VIA_FIELDS` | `[(net, (x0, y0, x1, y1), pitch)]`: stitching / thermal vias on a grid wherever they fit, placed before routing |
| `PART_KEEPOUTS` | `[(x0, y0, x1, y1, "REFS: why")]`: no courtyard except REFS may reach in (e.g. room for a plug) |
| `ROUTE_KEEPOUTS` | `[(layer, [(x, y), ...])]` with layer `"F"` or `"B"`: polygons the autorouter must not route through on that layer (pours and fixed tracks may still go there), e.g. keep tracks off tented EP vias or NPTH mounting pegs |
| `MODEL_SUBST` | `{ref: model path}`: attaches or replaces a footprint's 3D model (works both when replacing a missing library path and when the footprint has no model entry) |
| `FIXED_TRACKS` on `"In1"` / `"In2"` | A fixed track may also sit on an inner layer, between two `FIXED_VIAS`: a short hop to cross a net the outer layers can't (the inner GND plane clears around it). The router only joins the two vias; add a B `ROUTE_KEEPOUTS` strip along the hop so router vias stay off it |
| `LABELS` | `(text, x, y, size[, "B"])`: `"B"` = bottom silkscreen, mirrored |

The `pcb` step prints `via-in-pad: N` after the DRC.

## Checking that a change to the tools changes no board

```bash
git show HEAD:board.kicad_pcb > /tmp/old.kicad_pcb
<rebuild the board>
/usr/bin/python3 tools/agent-tools/pcbtools/boardsig.py /tmp/old.kicad_pcb board.kicad_pcb
```

Known noise: where two zones of the same priority touch, KiCad's fill can trade a fraction of a
mm² between them from one run to the next, because the fill order follows the random UUIDs.
`--no-fill` leaves fill areas out. Gerber files are not byte-identical between runs either
(dates, item order); compare boards, not Gerbers.

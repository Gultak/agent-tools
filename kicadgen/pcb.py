"""Generic PCB generator (KiCad 9) driven by a board's design + layout modules.

  * places footprints, adds copper pours / fixed copper / keepouts from the layout
  * routes pad->pad priority connections (Kelvin etc.), then every other net with
    a grid maze router (A*, F.Cu/B.Cu, 0.1 mm grid), gives every SMD GND pad a via
  * GND planes on the inner layers + GND fill on the outer layers, zone fill, DRC

design module: PARTS, NET_WIDTH, DEFAULT_WIDTH
layout module: PROJECT, BW, BH, EDGE_KEEP, PLACE, POURS, FIXED_TRACKS, FIXED_VIAS,
               KELVIN, ROUTE_ORDER_FIRST, ROUTE_ORDER_LAST, LABELS, [KEEPOUTS], [CUTOUTS]
Run with the system python that has the pcbnew module.
"""
import heapq
import math
import os
import sys
from pathlib import Path

import numpy as np
import pcbnew


FPLIB = "/usr/share/kicad/footprints"
OX, OY = 100.0, 100.0          # board origin on the sheet (mm)
BW, BH, EDGE_KEEP = 0.0, 0.0, 2.0   # set by configure()
OVERHANG = set()   # refs whose body may stick out over the board edge (e.g. horizontal connectors)
CLEAR = 0.15                   # copper clearance (DRC rule)
RMARGIN = 0.03                 # extra margin the router keeps
VIA_D, VIA_DRILL = 0.6, 0.3
GRID = 0.1
DEBUG_DIR = __import__("os").environ.get("KICADGEN_DEBUG")  # dump router maps on failure
PAD_HALO = 0.3
VIA_PAD_GAP = 0.1              # vias keep this far from every SMD pad (no via-in-pad: solder wicks away;
                               # vias are tented, so the mask web between them stays)
ZONE_PAD_CONNECTION = "full"   # layout may set "tht_thermal": spokes to through-hole pads, SMD pads solid
THERMAL_GAP, THERMAL_SPOKE = 0.5, 0.5   # thermal relief (mm); layout may override
THERMAL_SPOKE_NET = {}
ROUTE_KEEPOUTS = []            # ("F"|"B", polygon): no tracks or vias of the router there, pours still fill
MODEL_SUBST = {}               # ref: 3D model path, for footprints whose library model does not exist
                               # (e.g. keep B.Cu under a QFN's thermal pad one piece of GND)
PART_KEEPOUTS = []             # (x0, y0, x1, y1, why): no courtyard may reach into these boxes (e.g. a plug's way)
CORNER_R = 0.0                 # board corner radius (mm); 0 = square corners
MASK_EDGE_SETBACK = 0.0        # solder mask pulled back this far from the board edge (no chipping);
                               # tracks and pours then keep MASK_EDGE_SETBACK + 0.1 from the edge
RETURN_VIAS = False            # a GND via next to every via of another net (return path when a signal changes layer)
RETURN_VIA_MAX = 2.0           # ... at most this far away (centre to centre, mm)
VIA_IN_PAD_OK = set()         # "REF.PAD" whose footprint's own vias in the pad are wanted (QFN exposed pad)
FANOUT = []                    # ["REF.PAD", ...]: give these SMD pads a short F.Cu stub to a via of their own
                               # before routing (pads boxed in by neighbours, now that vias can't sit on pads)
VIA_FIELDS = []                # (net, (x0, y0, x1, y1), pitch): stitching / thermal vias on a grid in the box,
                               # wherever one fits (never in an SMD pad), placed before routing         # per-net spoke width, e.g. wider spokes for high-current nets
FAB_RULES = None               # e.g. "jlcpcb": the fab's DRC rules (pcbtools/dru.py) go into the .kicad_dru, and
                               # the generator follows them: tracks keep dru.PAD_CLEAR from other-net pads,
                               # silkscreen text >= dru.SILK, reference boxes measured
COPPER_OZ = 1                  # outer copper weight (oz), selects the fab's copper rules
SILK_MIN = (0.0, 0.0)          # (text height, stroke) minimum, from FAB_RULES
PAD_EXTRA = 0.0                # router: other-net pads grown by this for tracks/vias, from FAB_RULES
HW = 1.6                       # weighted A*: heuristic weight (>1 = faster, slightly longer paths)

PARTS, NET_WIDTH, DEFAULT_WIDTH = {}, {}, 0.2
PLACE, POURS, FIXED_TRACKS, FIXED_VIAS, KELVIN = {}, [], [], [], []
ROUTE_ORDER_FIRST, ROUTE_ORDER_LAST, LABELS, KEEPOUTS = [], [], [], []
CUTOUTS = []                   # round holes in the board: (x, y, diameter); copper keeps 0.5 mm away
PROJECT, BOARD_DIR = "board", Path(".")
GND_VIA_SKIP = set()
REF_FAB_ONLY = ()      # refs (fnmatch patterns, e.g. "TP*") whose designator stays on F.Fab only
REF_FALLBACK_R = 0.0   # > 0: refs with no free spot right next to their part search up to this far
                       # (mm), also rotated 90 deg and over other parts' bodies, never over pads/silk
REF_POS = {}           # ref -> (x, y[, angle]): fixed designator position on F.Silkscreen
TEARDROPS = False      # enable KiCad 9 curved teardrops on pads and vias before zone fill
FIDUCIALS = []         # [(x, y), ...]: board-only 1 mm / 2 mm mask global fiducials on F.Cu
VIA_FENCE = None       # (pitch_mm, inset_mm): optional perimeter GND stitching via fence


def configure(design, layout, board_dir):
    """inject the board-specific design/layout into this module."""
    g = globals()
    g.update(PARTS=design.PARTS, NET_WIDTH=getattr(design, "NET_WIDTH", {}),
             DEFAULT_WIDTH=getattr(design, "DEFAULT_WIDTH", 0.2), BOARD_DIR=Path(board_dir))
    for k in ("PROJECT", "BW", "BH", "EDGE_KEEP", "PLACE", "POURS", "FIXED_TRACKS", "FIXED_VIAS", "KELVIN",
              "ROUTE_ORDER_FIRST", "ROUTE_ORDER_LAST", "LABELS", "KEEPOUTS", "GND_VIA_SKIP", "CUTOUTS",
              "OVERHANG", "ROOT_UUID", "VIA_PAD_GAP", "ZONE_PAD_CONNECTION",
              "THERMAL_GAP", "THERMAL_SPOKE", "THERMAL_SPOKE_NET", "PART_KEEPOUTS",
              "CORNER_R", "MASK_EDGE_SETBACK", "RETURN_VIAS", "RETURN_VIA_MAX", "VIA_FIELDS",
              "VIA_IN_PAD_OK", "FANOUT", "FAB_RULES", "COPPER_OZ", "ROUTE_KEEPOUTS", "MODEL_SUBST",
              "REF_FAB_ONLY", "REF_FALLBACK_R", "REF_POS", "TEARDROPS", "FIDUCIALS", "VIA_FENCE"):
        if hasattr(layout, k):
            g[k] = getattr(layout, k)
    if g["FAB_RULES"]:
        from pcbtools import dru
        g["SILK_MIN"] = dru.SILK[g["FAB_RULES"]]
        # the router already keeps CLEAR + RMARGIN; 5 um more than that covers nm rounding
        g["PAD_EXTRA"] = max(0.0, dru.PAD_CLEAR[g["FAB_RULES"]] - CLEAR - RMARGIN + 0.005)


def silk_size(size, ratio=0.15):
    """(height, stroke) of a silkscreen text of nominal height size, raised to the fab minimum"""
    h = max(size, SILK_MIN[0])
    return h, max(h * ratio, SILK_MIN[1])


def mm(v):
    return pcbnew.ToMM(v)


def P(x, y):
    return pcbnew.VECTOR2I(pcbnew.FromMM(float(OX + x)), pcbnew.FromMM(float(OY + y)))


LAYER = {"F": pcbnew.F_Cu, "B": pcbnew.B_Cu, "In1": pcbnew.In1_Cu, "In2": pcbnew.In2_Cu}


def edge_keep():
    """how far tracks and pours stay from the board edge."""
    return max(0.3, MASK_EDGE_SETBACK + 0.1 if MASK_EDGE_SETBACK else 0.0)


def rounded_rect(x0, y0, x1, y1, r, n=8):
    """polygon of a rectangle with corner radius r (n segments per corner)."""
    if r <= 0:
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    pts = []
    for cx, cy, a0 in ((x1 - r, y0 + r, -90), (x1 - r, y1 - r, 0), (x0 + r, y1 - r, 90), (x0 + r, y0 + r, 180)):
        for k in range(n + 1):
            a = math.radians(a0 + 90 * k / n)
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def inset_poly(poly):
    """clamp a pour polygon to the area pours may use (edge_keep() inside the board edge and the
    rounded corners); polygons that stay inside are returned unchanged."""
    k = edge_keep()
    if k <= 0.3 and CORNER_R <= 0:
        return poly
    out = []
    for x, y in poly:
        x, y = min(max(x, k), BW - k), min(max(y, k), BH - k)
        rc = max(CORNER_R - k, 0.0)
        for cx, cy in ((k + rc, k + rc), (BW - k - rc, k + rc), (BW - k - rc, BH - k - rc), (k + rc, BH - k - rc)):
            if (x - cx) * (cx - BW / 2) > 0 and (y - cy) * (cy - BH / 2) > 0:   # in this corner's square
                d = math.hypot(x - cx, y - cy)
                if d > rc:
                    x, y = cx + (x - cx) * rc / d, cy + (y - cy) * rc / d
        out.append((x, y))
    return out


def board_label(board, text, x, y, size=1.0, side="F"):
    """silkscreen text; side "B" puts it on B.SilkS, mirrored so it reads from the bottom."""
    t = pcbnew.PCB_TEXT(board)
    t.SetText(text)
    t.SetPosition(P(x, y))
    t.SetLayer(pcbnew.B_SilkS if side == "B" else pcbnew.F_SilkS)
    h, th = silk_size(size)
    t.SetTextSize(pcbnew.VECTOR2I(pcbnew.FromMM(h), pcbnew.FromMM(h)))
    t.SetTextThickness(pcbnew.FromMM(th))
    if side == "B":
        t.SetMirrored(True)
    board.Add(t)


class Router:
    """Grid maze router on F.Cu (0) and B.Cu (1)."""

    def __init__(self, board, nets):
        self.board, self.nets = board, nets
        self.nx, self.ny = int(BW / GRID) + 1, int(BH / GRID) + 1
        self.xs = np.arange(self.nx) * GRID
        self.ys = np.arange(self.ny) * GRID
        self.shapes = []   # (netname, layers(set of 0/1/'in'), kind, params)
        self.zones = []    # (netname, layer idx, polygon)
        self._zone_masks = []  # (netname, layer idx, uint8[ny, nx])
        self._edge_cache = {}  # round(r, 5) -> uint8[ny, nx]
        self.added = 0
        self.net_cells = {}   # net -> cells of tracks already routed for it
        self.comps = {}       # net -> list of connected cell sets made by pad->pad routes
        self.vias = []
        self._via_near = np.zeros((self.ny, self.nx), dtype=np.uint8)
        self.smd = []         # SMD pad outlines (kind, params): no vias on or near them
        self._smd_mask = None
        from . import _fast
        self._fast = _fast if _fast.get_lib() is not None else None

    # ---------------------------------------------------------- obstacles --
    def add_pad_shapes(self):
        for fp in self.board.GetFootprints():
            for pad in fp.Pads():
                net = pad.GetNetname().lstrip("/")
                pos = pad.GetPosition()
                cx, cy = mm(pos.x) - OX, mm(pos.y) - OY
                sx, sy = mm(pad.GetSize().x), mm(pad.GetSize().y)
                ang = round(pad.GetOrientationDegrees()) % 180
                if ang == 90:
                    sx, sy = sy, sx
                drill = max(mm(pad.GetDrillSize().x), mm(pad.GetDrillSize().y))
                layers = set()
                if pad.IsOnLayer(pcbnew.F_Cu):
                    layers.add(0)
                if pad.IsOnLayer(pcbnew.B_Cu):
                    layers.add(1)
                if not layers:
                    # NPTH mounting holes have no copper layers but still block tracks & vias
                    if drill > 0:
                        self.shapes.append(("", {0, 1}, "circle", (cx, cy, max(sx, sy, drill) / 2 + 0.1)))
                    continue
                # halo: keep other nets a bit further from "big" pads so each
                # pad keeps an escape route and room for a via (not for
                # fine-pitch IC pins, where that would close the pin channels)
                halo = PAD_HALO if min(sx, sy) >= 0.55 else 0.0
                if min(sx, sy) >= 0.3:        # fab's track-to-pad clearance above CLEAR; not on QFN-size
                    halo = max(halo, PAD_EXTRA)   # pins (0.25 mm), where it would shut the pin escapes
                if pad.GetAttribute() == pcbnew.PAD_ATTRIB_SMD:
                    if pad.GetShape() == pcbnew.PAD_SHAPE_CIRCLE:
                        self.smd.append(("circle", (cx, cy, sx / 2)))
                    else:   # bounding box: custom-shape pads (e.g. a FET's drain) reach past their size
                        bb = pad.GetBoundingBox()
                        bx0, by0 = mm(bb.GetLeft()) - OX, mm(bb.GetTop()) - OY
                        bx1, by1 = mm(bb.GetRight()) - OX, mm(bb.GetBottom()) - OY
                        bcx, bcy = (bx0 + bx1) / 2, (by0 + by1) / 2
                        bhx, bhy = (bx1 - bx0) / 2, (by1 - by0) / 2
                        self.smd.append(("rect", (bcx, bcy, bhx, bhy)))
                        if pad.GetShape() == pcbnew.PAD_SHAPE_CUSTOM:
                            self.shapes.append((net, layers, "rect", (bcx, bcy, bhx + halo, bhy + halo)))
                            continue
                if pad.GetShape() == pcbnew.PAD_SHAPE_CIRCLE:
                    self.shapes.append((net, layers, "circle", (cx, cy, sx / 2 + halo)))
                else:
                    self.shapes.append((net, layers, "rect", (cx, cy, sx / 2 + halo, sy / 2 + halo)))
                if pad.GetAttribute() == pcbnew.PAD_ATTRIB_PTH or drill > 0:
                    # holes: keep vias / tracks of other nets away on both layers
                    self.shapes.append((net, {0, 1}, "circle", (cx, cy, max(sx, sy, drill) / 2)))

    def add_track(self, net, layer, pts, w):
        for a, b in zip(pts, pts[1:]):
            self.shapes.append((net, {layer}, "seg", (a[0], a[1], b[0], b[1], w / 2)))

    def _mark_via_near(self, x, y, dmin=0.9):
        i0, i1, j0, j1 = self._window(x - dmin, y - dmin, x + dmin, y + dmin)
        if i0 >= i1 or j0 >= j1:
            return
        dx = self.xs[i0:i1] - x
        dy = self.ys[j0:j1] - y
        self._via_near[j0:j1, i0:i1] |= (dx[None, :] * dx[None, :] + dy[:, None] * dy[:, None]) < dmin * dmin

    def rebuild_via_near(self, dmin=0.9):
        self._via_near.fill(0)
        for vx, vy in self.vias:
            self._mark_via_near(vx, vy, dmin)

    def add_via(self, net, x, y):
        self.shapes.append((net, {0, 1}, "circle", (x, y, VIA_D / 2)))
        self.vias.append((x, y))
        self._mark_via_near(x, y)

    def via_far(self, i, j, dmin=0.9):
        if dmin == 0.9:
            return not bool(self._via_near[j, i])
        x, y = i * GRID, j * GRID
        return all((x - vx) ** 2 + (y - vy) ** 2 >= dmin * dmin for vx, vy in self.vias)

    def smd_via_mask(self):
        """[ny, nx] True where a via would touch an SMD pad (of any net) or come closer than VIA_PAD_GAP."""
        if self._smd_mask is not None:
            return self._smd_mask
        m = np.zeros((self.ny, self.nx), bool)
        r = VIA_D / 2 + VIA_PAD_GAP
        for kind, p in self.smd:
            if kind == "rect":
                cx, cy, hx, hy = p
            else:
                cx, cy, hx = p
                hy = hx
            i0, i1, j0, j1 = self._window(cx - hx - r, cy - hy - r, cx + hx + r, cy + hy + r)
            if i0 >= i1 or j0 >= j1:
                continue
            X, Y = np.meshgrid(self.xs[i0:i1], self.ys[j0:j1])
            if kind == "rect":
                d = np.hypot(np.maximum(np.abs(X - cx) - hx, 0), np.maximum(np.abs(Y - cy) - hy, 0))
            else:
                d = np.hypot(X - cx, Y - cy) - hx
            m[j0:j1, i0:i1] |= d < r
        self._smd_mask = m
        return m

    def add_zone(self, net, layer, poly):
        self.zones.append((net, layer, poly))
        from PIL import Image, ImageDraw
        img = Image.new("1", (self.nx, self.ny), 0)
        ImageDraw.Draw(img).polygon([(x / GRID, y / GRID) for x, y in poly], fill=1)
        self._zone_masks.append((net, layer, np.array(img, dtype=np.uint8)))

    # ------------------------------------------------------ distance masks --
    def _window(self, x0, y0, x1, y1):
        i0 = max(0, int((x0) / GRID) - 1)
        i1 = min(self.nx, int((x1) / GRID) + 2)
        j0 = max(0, int((y0) / GRID) - 1)
        j1 = min(self.ny, int((y1) / GRID) + 2)
        return i0, i1, j0, j1

    def _edge_mask(self, r):
        key = round(r, 5)
        m = self._edge_cache.get(key)
        if m is not None:
            return m
        m = np.zeros((self.ny, self.nx), dtype=np.uint8)
        k = edge_keep() + r - CLEAR
        e = int(math.ceil(k / GRID))
        m[:e, :] = m[-e:, :] = 1
        m[:, :e] = m[:, -e:] = 1
        if CORNER_R > 0:
            X, Y = np.meshgrid(self.xs, self.ys)
            cx = np.clip(X, CORNER_R, BW - CORNER_R)
            cy = np.clip(Y, CORNER_R, BH - CORNER_R)
            m |= (np.hypot(X - cx, Y - cy) > CORNER_R - k).astype(np.uint8)
        self._edge_cache[key] = m
        return m

    def blocked(self, net, r):
        """per layer boolean arrays [ny, nx]: True = a track centre of half
        width r-CLEAR would violate clearance to other-net copper."""
        em = self._edge_mask(r)
        if self._fast is not None:
            bl0 = em.copy()
            bl1 = em.copy()
            CShape = self._fast.CShape
            cshapes = []
            for snet, layers, kind, p in self.shapes:
                if snet == net and net != "":
                    continue
                lm = (1 if 0 in layers else 0) | (2 if 1 in layers else 0)
                if not lm:
                    continue
                if kind == "rect":
                    cshapes.append(CShape(0, lm, p[0], p[1], p[2], p[3], 0.0))
                elif kind == "circle":
                    cshapes.append(CShape(1, lm, p[0], p[1], p[2], 0.0, 0.0))
                else:
                    cshapes.append(CShape(2, lm, p[0], p[1], p[2], p[3], p[4]))
            if cshapes:
                buf = (CShape * len(cshapes))(*cshapes)
                self._fast.rasterize_shapes(self.nx, self.ny, GRID, r, buf, len(cshapes), bl0, bl1)
            for znet, L, zm in self._zone_masks:
                if znet == net:
                    continue
                if L == 0:
                    bl0 |= zm
                elif L == 1:
                    bl1 |= zm
            return [bl0.view(bool), bl1.view(bool)]

        bl = [em.astype(bool), em.astype(bool)]
        for snet, layers, kind, p in self.shapes:
            if snet == net and net != "":
                continue
            if kind == "rect":
                cx, cy, hx, hy = p
                x0, y0, x1, y1 = cx - hx - r, cy - hy - r, cx + hx + r, cy + hy + r
            elif kind == "circle":
                cx, cy, rr = p
                x0, y0, x1, y1 = cx - rr - r, cy - rr - r, cx + rr + r, cy + rr + r
            else:
                ax, ay, bx, by, hw = p
                x0, y0 = min(ax, bx) - hw - r, min(ay, by) - hw - r
                x1, y1 = max(ax, bx) + hw + r, max(ay, by) + hw + r
            i0, i1, j0, j1 = self._window(x0, y0, x1, y1)
            if i0 >= i1 or j0 >= j1:
                continue
            X, Y = np.meshgrid(self.xs[i0:i1], self.ys[j0:j1])
            if kind == "rect":
                dx = np.maximum(np.abs(X - cx) - hx, 0)
                dy = np.maximum(np.abs(Y - cy) - hy, 0)
                d = np.hypot(dx, dy)
            elif kind == "circle":
                d = np.hypot(X - cx, Y - cy) - rr
            else:
                vx, vy = bx - ax, by - ay
                L2 = vx * vx + vy * vy
                t = np.clip(((X - ax) * vx + (Y - ay) * vy) / L2, 0, 1) if L2 > 0 else 0
                d = np.hypot(X - (ax + t * vx), Y - (ay + t * vy)) - hw
            m = d < r
            for L in layers:
                if L in (0, 1):
                    bl[L][j0:j1, i0:i1] |= m
        for znet, L, zm in self._zone_masks:
            if znet == net:
                continue
            bl[L] |= zm.view(bool)
        return bl

    def cells_of_pad(self, pad):
        pos = pad.GetPosition()
        cx, cy = mm(pos.x) - OX, mm(pos.y) - OY
        sx, sy = mm(pad.GetSize().x), mm(pad.GetSize().y)
        if round(pad.GetOrientationDegrees()) % 180 == 90:
            sx, sy = sy, sx
        hx, hy = sx / 2 - 0.02, sy / 2 - 0.02
        if pad.GetShape() == pcbnew.PAD_SHAPE_CIRCLE:
            hx = hy = sx / 2 * 0.6
        elif pad.GetShape() == pcbnew.PAD_SHAPE_OVAL:
            r0 = min(sx, sy) / 2
            hx, hy = sx / 2 - r0 + r0 * 0.6, sy / 2 - r0 + r0 * 0.6
        i0, i1, j0, j1 = self._window(cx - hx, cy - hy, cx + hx, cy + hy)
        cells = []
        for j in range(j0, j1):
            for i in range(i0, i1):
                if abs(self.xs[i] - cx) <= hx and abs(self.ys[j] - cy) <= hy:
                    for L in (0, 1):
                        if (L == 0 and pad.IsOnLayer(pcbnew.F_Cu)) or (L == 1 and pad.IsOnLayer(pcbnew.B_Cu)):
                            cells.append((L, i, j))
        if not cells:  # tiny pad: nearest grid point
            i, j = int(round(cx / GRID)), int(round(cy / GRID))
            cells = [(0, i, j)] if pad.IsOnLayer(pcbnew.F_Cu) else [(1, i, j)]
        return cells

    # -------------------------------------------------------------- A* -----
    def astar(self, net, width, sources, targets, via_ok=True, window=None, target_fn=None, target_mask=None):
        r = CLEAR + width / 2 + RMARGIN
        bl = self.blocked(net, r)
        if via_ok:
            vb = self.blocked(net, CLEAR + VIA_D / 2 + RMARGIN)
            vblock = vb[0] | vb[1] | self.smd_via_mask()
        else:
            vblock = np.zeros((self.ny, self.nx), dtype=bool)
        tset = set(targets)
        for (L, i, j) in tset | set(sources):   # own pad cells are always allowed
            bl[L][j, i] = False

        if self._fast is not None and target_fn is None:
            tmask = np.zeros((2, self.ny, self.nx), dtype=np.uint8)
            if target_mask is not None:
                if target_mask.ndim == 2:
                    tmask[0] = target_mask.astype(np.uint8)
                else:
                    tmask[:] = target_mask.astype(np.uint8)
            for (L, i, j) in tset:
                tmask[L, j, i] = 1
            if targets:
                tpts_i32 = np.ascontiguousarray([(i, j) for (_L, i, j) in targets], dtype=np.int32)
                H = self._fast.compute_octile_h(self.nx, self.ny, tpts_i32, HW)
            else:
                H = None
            srcs_i32 = np.ascontiguousarray(sources, dtype=np.int32)
            bl0 = np.ascontiguousarray(bl[0], dtype=np.uint8)
            bl1 = np.ascontiguousarray(bl[1], dtype=np.uint8)
            vbu = np.ascontiguousarray(vblock, dtype=np.uint8)
            path, expanded = self._fast.astar_search(
                self.nx, self.ny, bl0, bl1, vbu, self._via_near,
                np.ascontiguousarray(tmask), H, srcs_i32, via_ok, window, 1500000,
            )
            self.last_stats = (expanded, 0)
            return path

        tpts = np.array([(i, j) for (_L, i, j) in targets]) if targets else None

        def h(i, j):
            if tpts is None:
                return 0.0
            d = np.abs(tpts - (i, j))
            return HW * float(np.min(np.maximum(d[:, 0], d[:, 1]) + 0.414 * np.minimum(d[:, 0], d[:, 1])))

        if tpts is not None and len(tpts) > 400:
            tpts = tpts[:: max(1, len(tpts) // 400)]
        dirs = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0),
                (1, 1, 1.414), (1, -1, 1.414), (-1, 1, 1.414), (-1, -1, 1.414)]
        layer_cost = (1.0, 1.15)
        via_cost = 25.0
        openq, g, parent = [], {}, {}
        for s in sources:
            g[s] = 0.0
            parent[s] = None
            heapq.heappush(openq, (h(s[1], s[2]), 0.0, s, -1))
        best = None
        expanded = 0
        while openq:
            f, gc, cur, pdir = heapq.heappop(openq)
            if gc > g.get(cur, 1e18):
                continue
            L, i, j = cur
            if cur in tset or (target_fn is not None and target_fn(L, i, j)) or (
                target_mask is not None and (target_mask[j, i] if target_mask.ndim == 2 else target_mask[L, j, i])
            ):
                best = cur
                break
            expanded += 1
            if expanded > 1500000:
                break
            for k, (di, dj, c) in enumerate(dirs):
                ni, nj = i + di, j + dj
                if not (0 <= ni < self.nx and 0 <= nj < self.ny):
                    continue
                if window and not (window[0] <= ni < window[1] and window[2] <= nj < window[3]):
                    continue
                if bl[L][nj, ni]:
                    continue
                if di and dj and (bl[L][j, ni] or bl[L][nj, i]):
                    continue  # no corner cutting
                ng = gc + c * layer_cost[L] + (0.6 if pdir not in (-1, k) else 0.0)
                nxt = (L, ni, nj)
                if ng < g.get(nxt, 1e18):
                    g[nxt] = ng
                    parent[nxt] = (cur, k)
                    heapq.heappush(openq, (ng + h(ni, nj), ng, nxt, k))
            if via_ok and not vblock[j, i] and not bl[1 - L][j, i] and self.via_far(i, j):
                nxt = (1 - L, i, j)
                ng = gc + via_cost
                if ng < g.get(nxt, 1e18):
                    g[nxt] = ng
                    parent[nxt] = (cur, -1)
                    heapq.heappush(openq, (ng + h(i, j), ng, nxt, -1))
        self.last_stats = (expanded, len(openq))
        if best is None:
            return None
        path = [best]
        while parent[path[-1]] is not None:
            path.append(parent[path[-1]][0])
        return path[::-1]

    # ------------------------------------------------------ commit to board -
    def commit(self, netobj, width, path):
        """turn a cell path into tracks + vias on the board."""
        net = netobj.GetNetname().lstrip("/")
        segs, vias = [], []
        cur_layer = path[0][0]
        run = [path[0]]
        for a in path[1:]:
            if a[0] != cur_layer:
                vias.append((self.xs[a[1]], self.ys[a[2]]))
                segs.append((cur_layer, run))
                run, cur_layer = [a], a[0]
            else:
                run.append(a)
        segs.append((cur_layer, run))
        for L, run in segs:
            pts = [(self.xs[i], self.ys[j]) for (_l, i, j) in run]
            # merge collinear points
            simp = [pts[0]]
            for k in range(1, len(pts) - 1):
                ax, ay = simp[-1]
                bx, by = pts[k]
                cx, cy = pts[k + 1]
                if abs((bx - ax) * (cy - by) - (by - ay) * (cx - bx)) > 1e-9:
                    simp.append(pts[k])
            if len(pts) > 1:
                simp.append(pts[-1])
            for a, b in zip(simp, simp[1:]):
                t = pcbnew.PCB_TRACK(self.board)
                t.SetStart(P(*a))
                t.SetEnd(P(*b))
                t.SetWidth(pcbnew.FromMM(width))
                t.SetLayer(pcbnew.F_Cu if L == 0 else pcbnew.B_Cu)
                t.SetNet(netobj)
                self.board.Add(t)
                self.added += 1
            if len(simp) > 1:
                self.add_track(net, L, simp, width)
        for x, y in vias:
            if any(abs(x - vx) < 1e-6 and abs(y - vy) < 1e-6 for vx, vy in self.vias):
                continue
            add_via(self.board, netobj, x, y)
            self.add_via(net, x, y)
        cells = [(L, i, j) for (L, i, j) in path]
        self.net_cells.setdefault(net, set()).update(cells)
        return cells


def add_via(board, netobj, x, y):
    v = pcbnew.PCB_VIA(board)
    v.SetPosition(P(x, y))
    v.SetWidth(pcbnew.FromMM(VIA_D))
    v.SetDrill(pcbnew.FromMM(VIA_DRILL))
    v.SetViaType(pcbnew.VIATYPE_THROUGH)
    v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
    v.SetNet(netobj)
    board.Add(v)


def add_zone(board, netobj, layer, poly, priority, clearance=0.2, min_w=0.2):
    z = pcbnew.ZONE(board)
    z.SetLayer(layer)
    z.SetNet(netobj)
    o = z.Outline()
    o.NewOutline()
    for x, y in poly:
        o.Append(pcbnew.FromMM(OX + x), pcbnew.FromMM(OY + y))
    z.SetAssignedPriority(priority)
    z.SetPadConnection(pcbnew.ZONE_CONNECTION_THT_THERMAL if ZONE_PAD_CONNECTION == "tht_thermal"
                       else pcbnew.ZONE_CONNECTION_FULL)
    if ZONE_PAD_CONNECTION == "tht_thermal":
        z.SetThermalReliefGap(pcbnew.FromMM(THERMAL_GAP))
        z.SetThermalReliefSpokeWidth(pcbnew.FromMM(
            THERMAL_SPOKE_NET.get(netobj.GetNetname().lstrip("/"), THERMAL_SPOKE)))
    z.SetLocalClearance(pcbnew.FromMM(clearance))
    z.SetMinThickness(pcbnew.FromMM(min_w))
    z.SetIsFilled(False)
    if priority == 0:   # background GND fills: drop isolated fragments
        z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_ALWAYS)
    board.Add(z)
    return z


_TEXT_BOARD = None
_TEXT_CACHE = {}


def text_wh(text, size, stroke):
    """(width, height) in mm of a horizontal silkscreen text as KiCad draws it"""
    key = (text, round(size, 4), round(stroke, 4))
    res = _TEXT_CACHE.get(key)
    if res is not None:
        return res
    global _TEXT_BOARD
    if _TEXT_BOARD is None:
        _TEXT_BOARD = pcbnew.BOARD()
    t = pcbnew.PCB_TEXT(_TEXT_BOARD)
    t.SetText(text)
    t.SetTextSize(pcbnew.VECTOR2I(pcbnew.FromMM(size), pcbnew.FromMM(size)))
    t.SetTextThickness(pcbnew.FromMM(stroke))
    bb = t.GetEffectiveTextShape().BBox()   # the strokes themselves (GetBoundingBox adds line spacing)
    res = (mm(bb.GetWidth()), mm(bb.GetHeight()))
    _TEXT_CACHE[key] = res
    return res


def place_references(fps, boxes, size=0.8):
    """put every reference designator next to its part where it overlaps nothing.
    With FAB_RULES the text boxes are measured (KiCad's own text extents) instead of estimated."""
    size, stroke = silk_size(size, 0.12 / 0.8)

    def label_box(t, x, y, sz):
        if FAB_RULES:
            h, th = silk_size(sz)
            w2, h2 = text_wh(t, h, th)
            return (x - w2 / 2 - 0.1, y - h2 / 2 - 0.1, x + w2 / 2 + 0.1, y + h2 / 2 + 0.1)
        return (x - 0.31 * sz * len(t) - 0.1, y - sz / 2 - 0.1, x + 0.31 * sz * len(t) + 0.1, y + sz / 2 + 0.1)
    placed = [label_box(t, x, y, sz) for t, x, y, sz, *side in LABELS if side in ([], ["F"])]
    keep_out = list(boxes.values())
    # each part's own silkscreen (pin-1 marks, outlines past the courtyard) is off limits too,
    # including for its own reference
    own_silk = []
    for fp in fps.values():
        for g in fp.GraphicalItems():
            if g.GetLayer() == pcbnew.F_SilkS and g.GetClass() != "FP_TEXT":
                b = g.GetBoundingBox()
                own_silk.append((mm(b.GetLeft()) - OX - 0.15, mm(b.GetTop()) - OY - 0.15,
                                 mm(b.GetRight()) - OX + 0.15, mm(b.GetBottom()) - OY + 0.15))

    def free(b, own):
        if b[0] < 0.4 or b[1] < 0.4 or b[2] > BW - 0.4 or b[3] > BH - 0.4:
            return False
        for o in keep_out:
            if o is own:
                continue
            if b[0] < o[2] and o[0] < b[2] and b[1] < o[3] and o[1] < b[3]:
                return False
        return all(not (b[0] < o[2] and o[0] < b[2] and b[1] < o[3] and o[1] < b[3]) for o in placed + own_silk)

    import fnmatch
    angle0 = (lambda fp: 0) if int(pcbnew.Version().split(".")[0]) >= 8 else (lambda fp: -fp.GetOrientationDegrees())

    def fab_only(ref):
        return any(fnmatch.fnmatchcase(ref, p) for p in REF_FAB_ONLY)

    def ref_wh(ref):
        if FAB_RULES:
            return tuple(v + 0.2 for v in text_wh(ref, size, stroke))
        return 0.62 * size * len(ref) + 0.2, size + 0.2

    for ref, fp in fps.items():
        t = fp.Reference()
        t.SetTextSize(pcbnew.VECTOR2I(pcbnew.FromMM(size), pcbnew.FromMM(size)))
        t.SetTextThickness(pcbnew.FromMM(stroke))
    # fixed positions first, so the automatic ones keep clear of them
    for ref, pos in REF_POS.items():
        if ref not in fps:
            continue
        x, y, ang = (tuple(pos) + (0,))[:3]
        w, h = ref_wh(ref)
        if ang % 180:
            w, h = h, w
        t = fps[ref].Reference()
        t.SetTextAngleDegrees(ang + angle0(fps[ref]))
        t.SetPosition(P(x, y))
        placed.append((x - w / 2, y - h / 2, x + w / 2, y + h / 2))
    unplaced = []
    for ref in sorted(fps, key=lambda r: (boxes[r][2] - boxes[r][0]) * (boxes[r][3] - boxes[r][1])):
        if ref in REF_POS:
            continue
        fp, bx = fps[ref], boxes[ref]
        if fab_only(ref):
            fp.Reference().SetLayer(pcbnew.F_Fab)
            continue
        w, h = ref_wh(ref)
        cx, cy = (bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2
        cands = [(cx, bx[1] - h / 2 - 0.05), (cx, bx[3] + h / 2 + 0.05),
                 (bx[0] - w / 2 - 0.05, cy), (bx[2] + w / 2 + 0.05, cy),
                 (bx[0] - w / 2, bx[1] - h / 2), (bx[2] + w / 2, bx[1] - h / 2),
                 (bx[0] - w / 2, bx[3] + h / 2), (bx[2] + w / 2, bx[3] + h / 2)]
        t = fp.Reference()
        for x, y in cands:
            b = (x - w / 2, y - h / 2, x + w / 2, y + h / 2)
            if free(b, bx):
                # horizontal on the board, as its box assumes (KiCad 8+: absolute angle; 7: relative)
                t.SetTextAngleDegrees(angle0(fp))
                t.SetPosition(P(x, y))
                placed.append(b)
                break
        else:
            unplaced.append(ref)

    if REF_FALLBACK_R > 0 and unplaced:
        # second pass: anywhere within REF_FALLBACK_R of the part, 0 or 90 deg, also over other parts'
        # bodies (but never over a pad, other silkscreen, a hole or the board edge); nearest wins,
        # spots that stay clear of every courtyard first
        pads = []
        for fp in fps.values():
            for pad in fp.Pads():
                if pad.IsOnLayer(pcbnew.F_Cu) or pad.IsOnLayer(pcbnew.F_Mask):
                    pb = pad.GetBoundingBox()
                    pads.append((mm(pb.GetLeft()) - OX - 0.2, mm(pb.GetTop()) - OY - 0.2,
                                 mm(pb.GetRight()) - OX + 0.2, mm(pb.GetBottom()) - OY + 0.2))
        holes = [(x - d / 2 - 0.3, y - d / 2 - 0.3, x + d / 2 + 0.3, y + d / 2 + 0.3) for x, y, d in CUTOUTS]

        def hit(b, lst):
            return any(b[0] < o[2] and o[0] < b[2] and b[1] < o[3] and o[1] < b[3] for o in lst)

        for ref in unplaced:
            fp, bx = fps[ref], boxes[ref]
            w0, h0 = ref_wh(ref)
            cx, cy = (bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2
            best = None
            steps = int(REF_FALLBACK_R / 0.25)
            for ang, (w, h) in ((0, (w0, h0)), (90, (h0, w0))):
                for ix in range(-steps, steps + 1):
                    for iy in range(-steps, steps + 1):
                        x, y = cx + ix * 0.25, cy + iy * 0.25
                        # distance from the part's box (0 inside it)
                        dx = max(bx[0] - (x + w / 2), (x - w / 2) - bx[2], 0)
                        dy = max(bx[1] - (y + h / 2), (y - h / 2) - bx[3], 0)
                        if max(dx, dy) > REF_FALLBACK_R:
                            continue
                        b = (x - w / 2, y - h / 2, x + w / 2, y + h / 2)
                        if b[0] < 0.4 or b[1] < 0.4 or b[2] > BW - 0.4 or b[3] > BH - 0.4:
                            continue
                        if hit(b, pads) or hit(b, placed) or hit(b, own_silk) or hit(b, holes):
                            continue
                        under = hit(b, [o for r, o in boxes.items() if r != ref])
                        score = (under, ang != 0, (x - cx) ** 2 + (y - cy) ** 2)
                        if best is None or score < best[0]:
                            best = (score, x, y, ang, b)
            t = fp.Reference()
            if best is None:
                t.SetLayer(pcbnew.F_Fab)   # no room: keep it on the fab layer only (assembly drawing)
                continue
            _, x, y, ang, b = best
            t.SetTextAngleDegrees(ang + angle0(fp))
            t.SetPosition(P(x, y))
            placed.append(b)
    else:
        for ref in unplaced:   # no room: keep it on the fab layer only (assembly drawing)
            fps[ref].Reference().SetLayer(pcbnew.F_Fab)


def assign_unconnected_nets(board, sch, fps):
    """KiCad gives every unused symbol pin its own net "unconnected-(REF-PIN-PadN)"; the schematic
    parity check wants the pad on that net too (otherwise: "Pad missing net given by schematic")."""
    import re
    import subprocess
    import tempfile
    if not Path(sch).exists():
        return
    with tempfile.NamedTemporaryFile(suffix=".net") as t:
        subprocess.run(["kicad-cli", "sch", "export", "netlist", "-o", t.name, str(sch)], check=True,
                       capture_output=True)
        txt = open(t.name).read()
    for m in re.finditer(r'\(net \(code "?\d+"?\) \(name "(unconnected-[^"]*)"\)(.*?)\)\s*(?=\(net |\)\s*\)\s*$)',
                         txt, re.S):
        nodes = re.findall(r'\(node \(ref "([^"]+)"\) \(pin "([^"]+)"\)', m.group(2))
        if len(nodes) != 1 or nodes[0][0] not in fps:
            continue
        ref, pin = nodes[0]
        for pad in fps[ref].Pads():
            if pad.GetNumber() == pin and not pad.GetNetname():
                ni = pcbnew.NETINFO_ITEM(board, m.group(1))
                board.Add(ni)
                pad.SetNet(ni)


def build(outdir: Path, promote=()):
    board = pcbnew.BOARD()
    board.SetCopperLayerCount(4)
    ds = board.GetDesignSettings()
    ds.m_TrackMinWidth = pcbnew.FromMM(0.15)
    ds.m_ViasMinSize = pcbnew.FromMM(0.5)
    ds.m_MinThroughDrill = pcbnew.FromMM(0.2)   # U1 thermal vias (JLC 4-layer: 0.15 min)
    ds.m_CopperEdgeClearance = pcbnew.FromMM(0.3)
    ds.m_MinClearance = pcbnew.FromMM(0.127)    # footprint-inherent pin gaps (JLC 4-layer: 0.09 min)
    ds.m_HoleClearance = pcbnew.FromMM(0.2)
    ns = ds.m_NetSettings
    nc = ns.GetDefaultNetclass() if hasattr(ns, "GetDefaultNetclass") else ns.m_DefaultNetClass   # KiCad 9 / 7
    nc.SetClearance(pcbnew.FromMM(0.13))      # router itself keeps CLEAR = 0.15
    nc.SetTrackWidth(pcbnew.FromMM(DEFAULT_WIDTH))
    nc.SetViaDiameter(pcbnew.FromMM(VIA_D))
    nc.SetViaDrill(pcbnew.FromMM(VIA_DRILL))

    # ---- nets
    netobjs = {}
    names = sorted({n for p in PARTS.values() for n in p[3].values()})
    for n in names:
        ni = pcbnew.NETINFO_ITEM(board, "/" + n)
        board.Add(ni)
        netobjs[n] = ni

    # ---- outline (rounded corners: CORNER_R); a copy on the mask layers, 2 x MASK_EDGE_SETBACK
    # wide, opens the solder mask along the edge so it can't chip when the boards are cut out
    rr = CORNER_R
    segs = [((rr, 0), (BW - rr, 0)), ((BW, rr), (BW, BH - rr)), ((BW - rr, BH), (rr, BH)), ((0, BH - rr), (0, rr))]
    arcs = [((BW - rr, rr), (BW - rr, 0)), ((BW - rr, BH - rr), (BW, BH - rr)), ((rr, BH - rr), (rr, BH)),
            ((rr, rr), (0, rr))] if rr > 0 else []
    layers = [(pcbnew.Edge_Cuts, 0.1)]
    if MASK_EDGE_SETBACK > 0:
        layers += [(pcbnew.F_Mask, 2 * MASK_EDGE_SETBACK), (pcbnew.B_Mask, 2 * MASK_EDGE_SETBACK)]
    for lay, w in layers:
        for a, b in segs:
            s = pcbnew.PCB_SHAPE(board)
            s.SetShape(pcbnew.SHAPE_T_SEGMENT)
            s.SetStart(P(*a))
            s.SetEnd(P(*b))
            s.SetLayer(lay)
            s.SetWidth(pcbnew.FromMM(w))
            board.Add(s)
        for c, st in arcs:
            s = pcbnew.PCB_SHAPE(board)
            s.SetShape(pcbnew.SHAPE_T_ARC)
            s.SetCenter(P(*c))
            s.SetStart(P(*st))
            s.SetArcAngleAndEnd(pcbnew.EDA_ANGLE(90.0, pcbnew.DEGREES_T), True)
            s.SetLayer(lay)
            s.SetWidth(pcbnew.FromMM(w))
            board.Add(s)
    for cx, cy, d in CUTOUTS:          # round cutout (e.g. screwdriver access)
        s = pcbnew.PCB_SHAPE(board)
        s.SetShape(pcbnew.SHAPE_T_CIRCLE)
        s.SetCenter(P(cx, cy))
        s.SetEnd(P(cx + d / 2, cy))
        s.SetLayer(pcbnew.Edge_Cuts)
        s.SetWidth(pcbnew.FromMM(0.1))
        board.Add(s)

    # ---- footprints
    fps = {}
    for ref, (value, _sym, fpid, pins, _mpn) in PARTS.items():
        lib, name = fpid.split(":")
        from kicadgen import projlib
        libdir = BOARD_DIR / f"{lib}.pretty" if lib == projlib.get().LIB else Path(FPLIB) / f"{lib}.pretty"
        fp = pcbnew.FootprintLoad(str(libdir), name)
        fp.SetFPID(pcbnew.LIB_ID(lib, name))
        fp.SetReference(ref)
        if "ROOT_UUID" in globals():   # link to the schematic symbol, as "Update PCB from Schematic" does
            from kicadgen.schematic import symbol_uuid
            fp.SetPath(pcbnew.KIID_PATH("/" + symbol_uuid(ROOT_UUID, ref)))
            fp.SetSheetname("/")
            fp.SetSheetfile(f"{PROJECT}.kicad_sch")
        fp.SetValue(value)
        if ref in MODEL_SUBST:
            if len(fp.Models()):
                fp.Models()[0].m_Filename = MODEL_SUBST[ref]
            else:
                _m = pcbnew.FP_3DMODEL()
                _m.m_Filename = MODEL_SUBST[ref]
                fp.Add3DModel(_m)
        x, y, rot = PLACE[ref]
        fp.SetPosition(P(x, y))
        fp.SetOrientationDegrees(rot)
        fp.Value().SetVisible(False)
        _h, _th = silk_size(0.8, 0.12 / 0.8)
        fp.Reference().SetTextSize(pcbnew.VECTOR2I(pcbnew.FromMM(_h), pcbnew.FromMM(_h)))
        fp.Reference().SetTextThickness(pcbnew.FromMM(_th))
        for pad in fp.Pads():
            num = pad.GetNumber()
            if num in pins:
                pad.SetNet(netobjs[pins[num]])
            elif num == "" and pad.GetAttribute() == pcbnew.PAD_ATTRIB_SMD and pad.IsOnLayer(pcbnew.F_Cu) and "5" in pins:
                pad.SetNet(netobjs[pins["5"]])   # Power33 drain leads 5..8 are unnumbered SMD pads
        board.Add(fp)
        fps[ref] = fp

    # ---- global fiducials (board-only, excluded from BOM/CPL and schematic parity)
    for idx, (fx, fy) in enumerate(FIDUCIALS, 1):
        fid = pcbnew.FootprintLoad(str(Path(FPLIB) / "Fiducial.pretty"), "Fiducial_1mm_Mask2mm")
        fid.SetFPID(pcbnew.LIB_ID("Fiducial", "Fiducial_1mm_Mask2mm"))
        fid.SetReference(f"FID{idx}")
        fid.SetValue("Fiducial")
        fid.SetPosition(P(fx, fy))
        fid.SetBoardOnly(True)
        fid.SetExcludedFromBOM(True)
        fid.SetExcludedFromPosFiles(True)
        fid.Reference().SetVisible(False)
        fid.Value().SetVisible(False)
        board.Add(fid)

    # ---- courtyard / edge check
    problems = []
    boxes = {}
    for ref, fp in fps.items():
        xs, ys = [], []
        for g in fp.GraphicalItems():
            if g.GetLayer() == pcbnew.F_CrtYd:
                b = g.GetBoundingBox()
                xs += [mm(b.GetLeft()) - OX, mm(b.GetRight()) - OX]
                ys += [mm(b.GetTop()) - OY, mm(b.GetBottom()) - OY]
        boxes[ref] = (min(xs), min(ys), max(xs), max(ys))
        x0, y0, x1, y1 = boxes[ref]
        if ref not in OVERHANG and (x0 < EDGE_KEEP or x1 > BW - EDGE_KEEP or y0 < 0.25 or y1 > BH - 0.25):
            problems.append(f"{ref} courtyard outside keep-in: {boxes[ref]}")
    refs = list(boxes)
    for a in range(len(refs)):
        for b in range(a + 1, len(refs)):
            A, B = boxes[refs[a]], boxes[refs[b]]
            if A[0] < B[2] - 0.01 and B[0] < A[2] - 0.01 and A[1] < B[3] - 0.01 and B[1] < A[3] - 0.01:
                problems.append(f"courtyard overlap {refs[a]} / {refs[b]}")
    for kx0, ky0, kx1, ky1, why in PART_KEEPOUTS:
        for ref, (x0, y0, x1, y1) in boxes.items():
            if x0 < kx1 and kx0 < x1 and y0 < ky1 and ky0 < y1 and ref not in why.split(":")[0].split(","):
                problems.append(f"{ref} reaches into the part keepout '{why}'")
    if problems:
        print("PLACEMENT PROBLEMS:\n  " + "\n  ".join(problems))

    place_references(fps, boxes)
    if os.environ.get("KICADGEN_PLACE_ONLY"):     # quick look at placement + silkscreen, no routing
        for lab in LABELS:
            board_label(board, *lab)
        out = Path(os.environ["KICADGEN_PLACE_ONLY"])
        board.Save(str(out))
        return out, []

    router = Router(board, netobjs)
    router.add_pad_shapes()

    # ---- pours, fixed copper
    for pour in POURS:
        net, prio, poly = pour[:3]
        lay = pour[3] if len(pour) > 3 else "F"
        poly = inset_poly(poly)
        add_zone(board, netobjs[net], LAYER[lay], poly, prio)
        router.add_zone(net, 0 if lay == "F" else 1, poly)
    def octagon16(cx, cy, r):           # 16-gon circumscribing a circle of radius r
        return [(cx + r / math.cos(math.pi / 16) * math.cos(2 * math.pi * k / 16),
                 cy + r / math.cos(math.pi / 16) * math.sin(2 * math.pi * k / 16)) for k in range(16)]
    cut_keepouts = [octagon16(cx, cy, d / 2 + 0.5) for cx, cy, d in CUTOUTS]
    for cx, cy, d in CUTOUTS:          # the router keeps a track width further away
        router.add_zone("<keepout>", 0, octagon16(cx, cy, d / 2 + 1.0))
        router.add_zone("<keepout>", 1, octagon16(cx, cy, d / 2 + 1.0))

    def grow(poly, m):                 # miter offset of a simple polygon by m (either winding)
        n = len(poly)
        area = sum(poly[i][0] * poly[(i + 1) % n][1] - poly[(i + 1) % n][0] * poly[i][1] for i in range(n))
        sgn = 1.0 if area > 0 else -1.0
        out = []
        for i in range(n):
            (x0, y0), (x1, y1), (x2, y2) = poly[i - 1], poly[i], poly[(i + 1) % n]
            def nrm(ax, ay, bx, by):
                dx, dy = bx - ax, by - ay
                ln = math.hypot(dx, dy) or 1.0
                return sgn * dy / ln, -sgn * dx / ln
            n1, n2 = nrm(x0, y0, x1, y1), nrm(x1, y1, x2, y2)
            bx, by = n1[0] + n2[0], n1[1] + n2[1]
            k = m / max(0.2, (1 + n1[0] * n2[0] + n1[1] * n2[1]))
            out.append((x1 + bx * k, y1 + by * k))
        return out
    for poly in KEEPOUTS:              # same margin for the layout's own keepouts
        router.add_zone("<keepout>", 0, grow(poly, 0.5))
        router.add_zone("<keepout>", 1, grow(poly, 0.5))
    for lay, poly in ROUTE_KEEPOUTS:   # router only: tracks and vias stay out, the GND fill does not
        router.add_zone("<keepout>", 0 if lay == "F" else 1, poly)
    for poly in list(KEEPOUTS) + cut_keepouts:   # no copper at all (antenna, board cutouts)
        z = pcbnew.ZONE(board)
        z.SetIsRuleArea(True)
        z.SetDoNotAllowCopperPour(True)
        z.SetDoNotAllowTracks(True)
        z.SetDoNotAllowVias(True)
        z.SetDoNotAllowPads(False)
        z.SetDoNotAllowFootprints(False)
        ls = pcbnew.LSET()
        for lay in (pcbnew.F_Cu, pcbnew.In1_Cu, pcbnew.In2_Cu, pcbnew.B_Cu):
            ls.AddLayer(lay)
        z.SetLayerSet(ls)
        o = z.Outline()
        o.NewOutline()
        for x, y in poly:
            o.Append(pcbnew.FromMM(OX + x), pcbnew.FromMM(OY + y))
        board.Add(z)
        router.add_zone("<keepout>", 0, poly)
        router.add_zone("<keepout>", 1, poly)
    for net, lay, w, pts in FIXED_TRACKS:
        for a, b in zip(pts, pts[1:]):
            t = pcbnew.PCB_TRACK(board)
            t.SetStart(P(*a))
            t.SetEnd(P(*b))
            t.SetWidth(pcbnew.FromMM(w))
            t.SetLayer(LAYER[lay])
            t.SetNet(netobjs[net])
            board.Add(t)
        if lay in ("In1", "In2"):
            # inner-layer hop between two FIXED_VIAS (the router only sees F/B): it just joins the
            # vias at its ends into one component; keep router vias off its path with ROUTE_KEEPOUTS
            router.comps.setdefault(net, []).append(
                {(l, int(round(x / GRID)), int(round(y / GRID))) for l in (0, 1) for x, y in (pts[0], pts[-1])})
            continue
        router.add_track(net, 0 if lay == "F" else 1, pts, w)
        # hand-placed copper counts as already routed: pads it touches join one component
        cells = set()
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            n = max(1, int(math.hypot(bx - ax, by - ay) / (GRID / 2)))
            for k in range(n + 1):
                cells.add((0 if lay == "F" else 1, int(round((ax + (bx - ax) * k / n) / GRID)),
                           int(round((ay + (by - ay) * k / n) / GRID))))
        router.comps.setdefault(net, []).append(cells)
    for net, (x, y) in FIXED_VIAS:
        add_via(board, netobjs[net], x, y)
        router.add_via(net, x, y)
        i, j = int(round(x / GRID)), int(round(y / GRID))
        router.comps.setdefault(net, []).append({(0, i, j), (1, i, j)})
    for net, (x0, y0, x1, y1), pitch in VIA_FIELDS:   # stitching / thermal vias where they fit
        vb = router.blocked(net, CLEAR + VIA_D / 2 + RMARGIN)
        free = ~(vb[0] | vb[1] | router.smd_via_mask())
        n = 0
        for y in np.arange(y0, y1 + 1e-6, pitch):
            for x in np.arange(x0, x1 + 1e-6, pitch):
                i, j = int(round(x / GRID)), int(round(y / GRID))
                if free[j, i] and router.via_far(i, j, pitch - 0.05):
                    add_via(board, netobjs[net], router.xs[i], router.ys[j])
                    router.add_via(net, router.xs[i], router.ys[j])
                    n += 1
        print(f"  via field {net} {(x0, y0, x1, y1)}: {n} vias")

    def pad(ref, num):
        for p in fps[ref].Pads():
            if p.GetNumber() == num:
                return p
        raise KeyError(f"{ref}.{num}")

    def in_poly(x, y, poly):
        inside = False
        for (ax, ay), (bx, by) in zip(poly, poly[1:] + poly[:1]):
            if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
                inside = not inside
        return inside

    failures = []

    # ---- 0. fanout: stub + via next to pads that would otherwise be boxed in
    fanouts = []
    for item in FANOUT:
        ref, num = item.split(".")
        p = pad(ref, num)
        net = p.GetNetname().lstrip("/")
        pos = p.GetPosition()
        px, py = mm(pos.x) - OX, mm(pos.y) - OY
        fpos = p.GetParentFootprint().GetPosition()
        ax, ay = px - (mm(fpos.x) - OX), py - (mm(fpos.y) - OY)
        an = math.hypot(ax, ay) or 1.0
        w = NET_WIDTH.get(net, DEFAULT_WIDTH)
        tb = router.blocked(net, CLEAR + w / 2 + RMARGIN)[0]
        vb = router.blocked(net, CLEAR + VIA_D / 2 + RMARGIN)
        vfree = ~(vb[0] | vb[1] | router.smd_via_mask())
        own = set((i, j) for (_L, i, j) in router.cells_of_pad(p))
        i0, j0 = int(round(px / GRID)), int(round(py / GRID))
        best = None
        for dj in range(-20, 21):
            for di in range(-20, 21):
                i, j = i0 + di, j0 + dj
                if not (0 <= i < router.nx and 0 <= j < router.ny) or not vfree[j, i] or not router.via_far(i, j):
                    continue
                d = math.hypot(di, dj) * GRID
                score = d - 0.3 * (di * ax + dj * ay) * GRID / (an * max(d, 1e-6))   # prefer away from the part
                if best and score >= best[0]:
                    continue
                n = max(1, int(d / (GRID / 2)))   # straight stub must be clear on F.Cu
                ok = True
                for k in range(n + 1):
                    ci, cj = int(round(i0 + di * k / n)), int(round(j0 + dj * k / n))
                    if (ci, cj) not in own and tb[cj, ci]:
                        ok = False
                        break
                if ok:
                    best = (score, i, j)
        if best is None:
            print(f"  warning: no fanout via for {item}")
            continue
        _s, i, j = best
        vx, vy = router.xs[i], router.ys[j]
        t = pcbnew.PCB_TRACK(board)
        t.SetStart(P(px, py))
        t.SetEnd(P(vx, vy))
        t.SetWidth(pcbnew.FromMM(w))
        t.SetLayer(pcbnew.F_Cu)
        t.SetNet(netobjs[net])
        board.Add(t)
        router.add_track(net, 0, [(px, py), (vx, vy)], w)
        add_via(board, netobjs[net], vx, vy)
        router.add_via(net, vx, vy)
        fanouts.append((net, vx, vy, t))
        n = max(1, int(math.hypot(vx - px, vy - py) / (GRID / 2)))
        cells = {(0, int(round((px + (vx - px) * k / n) / GRID)), int(round((py + (vy - py) * k / n) / GRID)))
                 for k in range(n + 1)} | {(1, i, j)} | {(0, a, b) for a, b in own}
        router.comps.setdefault(net, []).append(cells)

    def route(net, src_cells, dst_cells, width, label):
        path = router.astar(net, width, src_cells, dst_cells)
        if path is None:
            failures.append(label)
            print("  FAILED", label, "expanded=%d open=%d" % router.last_stats)
            if DEBUG_DIR:
                from PIL import Image
                r = CLEAR + width / 2 + RMARGIN
                bl = router.blocked(net, r)
                L, i0, j0 = src_cells[0]
                win = (slice(max(0, j0 - 80), j0 + 80), slice(max(0, i0 - 80), i0 + 80))
                for Lx in (0, 1):
                    img = np.where(bl[Lx][win], 0, 255).astype(np.uint8)
                    rgb = np.stack([img] * 3, -1)
                    for (l2, i, j) in src_cells:
                        if l2 == Lx:
                            rgb[j - win[0].start, i - win[1].start] = (255, 0, 0)
                    Image.fromarray(rgb).resize((640, 640), Image.NEAREST).save(
                        f"{DEBUG_DIR}/fail_{len(failures)}_{net}_L{Lx}.png")
            return None
        return router.commit(netobjs[net], width, path)

    # ---- 1. Kelvin / sense connections (pad -> specific pad)
    for r1, p1, r2, p2 in KELVIN:
        a, b = pad(r1, p1), pad(r2, p2)
        net = a.GetNetname().lstrip("/")
        ca, cb = router.cells_of_pad(a), router.cells_of_pad(b)
        path = route(net, ca, cb, 0.2, f"{net}: {r1}.{p1}->{r2}.{p2}")
        if path:
            router.comps.setdefault(net, []).append(set(path) | set(ca) | set(cb))

    # ---- 2. all other non-GND nets: connect every pad to the growing tree
    netpads = {}
    for ref, fp in fps.items():
        for p in fp.Pads():
            n = p.GetNetname().lstrip("/")
            if n:
                netpads.setdefault(n, []).append(p)
    pour_of = {}
    for pour in POURS:
        if len(pour) == 3 or pour[3] == "F":
            pour_of.setdefault(pour[0], []).append(pour[2])
    first = list(dict.fromkeys(list(promote) + ROUTE_ORDER_FIRST))
    order = first + sorted(n for n in netpads if n not in first and n not in ROUTE_ORDER_LAST and n != "GND")
    order += [n for n in ROUTE_ORDER_LAST if n not in first]
    for net in order:
        pads = netpads[net]
        width = NET_WIDTH.get(net, DEFAULT_WIDTH)
        tree_cells = set()
        todo = []
        for p in pads:
            pos = p.GetPosition()
            x, y = mm(pos.x) - OX, mm(pos.y) - OY
            if any(in_poly(x, y, poly) for poly in pour_of.get(net, [])):
                tree_cells |= set(router.cells_of_pad(p))
            else:
                todo.append(p)
        # pours themselves are part of the tree: sample cells well inside them
        for poly in pour_of.get(net, []):
            xs_ = [q[0] for q in poly]
            ys_ = [q[1] for q in poly]
            for x in np.arange(min(xs_) + 0.5, max(xs_) - 0.4, 0.3):
                for y in np.arange(min(ys_) + 0.5, max(ys_) - 0.4, 0.3):
                    if in_poly(x, y, poly) and in_poly(x - 0.4, y, poly) and in_poly(x + 0.4, y, poly) \
                            and in_poly(x, y - 0.4, poly) and in_poly(x, y + 0.4, poly):
                        tree_cells.add((0, int(round(x / GRID)), int(round(y / GRID))))
        # components: [main tree] + Kelvin components + single pads; merge overlaps
        comps = [set(c) for c in router.comps.get(net, [])] + [set(router.cells_of_pad(p)) for p in todo]
        k = 0                          # join components that already touch (pads on hand-placed copper)
        while k < len(comps):
            for m in range(len(comps) - 1, k, -1):
                if comps[k] & comps[m]:
                    comps[k] |= comps.pop(m)
                    break
            else:
                k += 1
        if not tree_cells:
            tree_cells = comps.pop(0)
        merged = True
        while merged:
            merged = False
            for c in comps:
                if c & tree_cells:
                    tree_cells |= c
                    comps.remove(c)
                    merged = True
                    break
        while comps:
            sample = list(tree_cells)[:: max(1, len(tree_cells) // 1500)]
            def dist(c):
                L, i, j = next(iter(c))
                return min(abs(i - a) + abs(j - b) for (_l, a, b) in sample)
            comps.sort(key=dist)
            c = comps.pop(0)
            if c & tree_cells:
                tree_cells |= c
                continue
            path = route(net, list(c), list(tree_cells), width, f"{net}: component near {sorted(c)[0]}")
            tree_cells |= c
            if path:
                tree_cells |= set(path)

    if failures:
        return None, failures

    # ---- 3. GND: a via (with a short stub) next to every SMD GND pad
    gnd = netobjs["GND"]
    gnd_poly = [pour[2] for pour in POURS if pour[0] == "GND" and (len(pour) == 3 or pour[3] == "F")]
    for p in netpads["GND"]:
        if p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH or (p.GetParentFootprint().GetReference(), p.GetNumber()) in GND_VIA_SKIP \
                or f"{p.GetParentFootprint().GetReference()}.{p.GetNumber()}" in FANOUT:
            continue  # through-hole pads reach the planes; exposed pads have thermal vias
        pos = p.GetPosition()
        x, y = mm(pos.x) - OX, mm(pos.y) - OY
        if any(in_poly(x, y, poly) for poly in gnd_poly):
            continue
        vb = router.blocked("GND", CLEAR + VIA_D / 2 + RMARGIN)
        vok = ~(vb[0] | vb[1] | router.smd_via_mask() | router._via_near.view(bool))
        src = router.cells_of_pad(p)
        src = [c for c in src if c[0] == 0]
        i0, j0 = int(round(x / GRID)), int(round(y / GRID))
        win = (max(0, i0 - 60), min(router.nx, i0 + 61), max(0, j0 - 60), min(router.ny, j0 + 61))
        tmask = np.zeros((router.ny, router.nx), dtype=np.uint8)
        wi0, wi1, wj0, wj1 = win
        di = np.arange(wi0, wi1) - i0
        dj = np.arange(wj0, wj1) - j0
        far6 = (di[None, :] * di[None, :] + dj[:, None] * dj[:, None]) > 36
        tmask[wj0:wj1, wi0:wi1] = (vok[wj0:wj1, wi0:wi1] & far6).astype(np.uint8)
        path = router.astar("GND", 0.3, src, [], via_ok=False, window=win, target_mask=tmask)
        if path is None:   # not fatal: the GND fill usually reaches it; the DRC checks connectivity
            print(f"  warning: no GND via next to {p.GetParentFootprint().GetReference()}.{p.GetNumber()}")
            continue
        router.commit(gnd, 0.3, path)
        L, i, j = path[-1]
        add_via(board, gnd, router.xs[i], router.ys[j])
        router.add_via("GND", router.xs[i], router.ys[j])

    # ---- 3a. fanout vias that the routing didn't use: drop them with their stub
    def seg_d(px_, py_, t):
        ax_, ay_ = mm(t.GetStart().x) - OX, mm(t.GetStart().y) - OY
        bx_, by_ = mm(t.GetEnd().x) - OX, mm(t.GetEnd().y) - OY
        vx_, vy_ = bx_ - ax_, by_ - ay_
        L2 = vx_ * vx_ + vy_ * vy_
        u = max(0.0, min(1.0, ((px_ - ax_) * vx_ + (py_ - ay_) * vy_) / L2)) if L2 else 0.0
        return math.hypot(px_ - ax_ - u * vx_, py_ - ay_ - u * vy_)
    # a signal via needs copper of its net below F.Cu (a B.Cu or inner track, or a B.Cu pour); one that only touches
    # F.Cu does nothing: drop it, and the fanout stub that led to it
    b_pours = [(znet, poly) for znet, L, poly in router.zones if L == 1]
    stubs = {(round(vx, 3), round(vy, 3)): stub for _n, vx, vy, stub in fanouts}
    tracks = [t for t in board.GetTracks() if t.GetClass() != "PCB_VIA"]
    dropped = []
    for v in list(board.GetTracks()):
        if v.GetClass() != "PCB_VIA" or v.GetNetname().lstrip("/") == "GND":
            continue
        net = v.GetNetname().lstrip("/")
        vx, vy = mm(v.GetPosition().x) - OX, mm(v.GetPosition().y) - OY
        if any(t.GetLayer() != pcbnew.F_Cu and t.GetNetname().lstrip("/") == net and seg_d(vx, vy, t) < VIA_D / 2
               for t in tracks):
            continue
        if any(znet == net and in_poly(vx, vy, poly) for znet, poly in b_pours):
            continue
        board.Remove(v)
        stub = stubs.get((round(vx, 3), round(vy, 3)))
        f_users = [t for t in tracks if t is not stub and t.GetNetname().lstrip("/") == net
                   and seg_d(vx, vy, t) < 0.05]
        if stub is not None and not f_users:
            board.Remove(stub)
        router.vias = [w for w in router.vias if abs(w[0] - vx) > 1e-3 or abs(w[1] - vy) > 1e-3]
        dropped.append(f"{net}@({vx:.2f},{vy:.2f})")
    if dropped:
        router.rebuild_via_near()
    print(f"  unused signal vias removed: {len(dropped)} {' '.join(dropped)}")

    # ---- 3b. return vias: a GND via close to every via of another net, so a signal that changes
    # layer has its return current path (the inner GND planes) right next to it
    if RETURN_VIAS:
        vb = router.blocked("GND", CLEAR + VIA_D / 2 + RMARGIN)
        free = ~(vb[0] | vb[1] | router.smd_via_mask())
        gnd_v = []
        for t in board.GetTracks():
            if t.GetClass() == "PCB_VIA" and t.GetNetname().lstrip("/") == "GND":
                gnd_v.append((mm(t.GetPosition().x) - OX, mm(t.GetPosition().y) - OY))
        sig = []
        for t in board.GetTracks():
            if t.GetClass() == "PCB_VIA" and t.GetNetname().lstrip("/") != "GND":
                sig.append((mm(t.GetPosition().x) - OX, mm(t.GetPosition().y) - OY))
        R = int(RETURN_VIA_MAX / GRID)
        added = missing = 0
        for sx, sy in sig:
            if any(math.hypot(sx - gx, sy - gy) <= RETURN_VIA_MAX for gx, gy in gnd_v):
                continue   # a GND via is already close enough
            i0, j0 = int(round(sx / GRID)), int(round(sy / GRID))
            best = None
            for dj in range(-R, R + 1):
                for di in range(-R, R + 1):
                    d = math.hypot(di, dj) * GRID
                    if d > RETURN_VIA_MAX or (best and d >= best[0]):
                        continue
                    i, j = i0 + di, j0 + dj
                    if 0 <= i < router.nx and 0 <= j < router.ny and free[j, i] and router.via_far(i, j):
                        best = (d, i, j)
            if best is None:
                missing += 1
                continue
            _d, i, j = best
            add_via(board, gnd, router.xs[i], router.ys[j])
            router.add_via("GND", router.xs[i], router.ys[j])
            gnd_v.append((router.xs[i], router.ys[j]))
            added += 1
        print(f"  return vias: {added} added, {len(sig) - added - missing} already had one, {missing} without room")

    # ---- 3c. optional perimeter GND via fence
    if VIA_FENCE:
        fpitch, finset = VIA_FENCE
        vb = router.blocked("GND", CLEAR + VIA_D / 2 + RMARGIN)
        free = ~(vb[0] | vb[1] | router.smd_via_mask())
        pts = []
        x = finset
        while x <= BW - finset + 1e-6:
            pts.append((x, finset))
            pts.append((x, BH - finset))
            x += fpitch
        y = finset + fpitch
        while y <= BH - finset - fpitch + 1e-6:
            pts.append((finset, y))
            pts.append((BW - finset, y))
            y += fpitch
        fadded = 0
        for fx, fy in pts:
            if any(in_poly(fx, fy, poly) for poly in KEEPOUTS):
                continue
            i, j = int(round(fx / GRID)), int(round(fy / GRID))
            if 0 <= i < router.nx and 0 <= j < router.ny and free[j, i] and router.via_far(i, j):
                add_via(board, gnd, router.xs[i], router.ys[j])
                router.add_via("GND", router.xs[i], router.ys[j])
                fadded += 1
        print(f"  perimeter GND via fence: {fadded} added")

    # ---- 4. GND everywhere else: inner planes + top/bottom fill
    k = edge_keep() if (MASK_EDGE_SETBACK or CORNER_R) else 0.0
    full = rounded_rect(k, k, BW - k, BH - k, max(CORNER_R - k, 0.0)) if k else [(0.0, 0.0), (BW, 0.0), (BW, BH), (0.0, BH)]
    for lay in (pcbnew.In1_Cu, pcbnew.In2_Cu, pcbnew.B_Cu, pcbnew.F_Cu):
        add_zone(board, gnd, lay, full, 0, clearance=0.25, min_w=0.25)

    # ---- silkscreen info
    for lab in LABELS:                 # (text, x, y, size[, "B"])
        board_label(board, *lab)

    # ---- fill + DRC
    if failures:
        return None, failures
    out = outdir / f"{PROJECT}.kicad_pcb"
    assign_unconnected_nets(board, outdir / f"{PROJECT}.kicad_sch", fps)
    if TEARDROPS:
        for fp in board.GetFootprints():
            for pad in fp.Pads():
                pad.SetTeardropsEnabled(True)
                pad.SetTeardropCurved(True)
        for t in board.GetTracks():
            if t.GetClass() == "PCB_VIA":
                t.SetTeardropsEnabled(True)
                t.SetTeardropCurved(True)
    board.Save(str(out))
    print("saved unfilled board, filling zones ...", flush=True)
    # filling a board built in memory crashes pcbnew 7; reload it from disk first
    board = pcbnew.LoadBoard(str(out))
    filler = pcbnew.ZONE_FILLER(board)
    filler.Fill(board.Zones())
    # drop track pieces left dangling (stubs to vias that were removed, router odds and ends)
    removed = 0
    for _ in range(5):
        board.BuildConnectivity()
        conn = board.GetConnectivity()
        dang = [t for t in board.GetTracks() if t.GetClass() == "PCB_TRACK" and conn.TestTrackEndpointDangling(t, False)]
        if not dang:
            break
        for t in dang:
            board.Remove(t)
        removed += len(dang)
    if removed:
        print(f"  dangling track pieces removed: {removed}")
        filler.Fill(board.Zones())
    board.Save(str(out))
    # pcbnew overwrites .kicad_pro on Save() with defaults (e.g. 0.5 mm edge clearance);
    # restore the project rules BEFORE running kicad-cli DRC!
    from kicadgen import project as _project
    if "ROOT_UUID" in globals():
        _project.write_project(PROJECT, outdir, ROOT_UUID, FAB_RULES, COPPER_OZ)
    rpt = outdir / "drc_report.txt"
    # kicad-cli's DRC is what KiCad itself runs, including the footprint-vs-library & schematic-parity checks
    import subprocess
    subprocess.run(["kicad-cli", "pcb", "drc", "--severity-all", "--schematic-parity", "-o", str(rpt), str(out)],
                   capture_output=True, text=True)
    import collections
    rpt_txt = rpt.read_text()
    kinds = collections.Counter(ln.split("]")[0] + "]" for ln in rpt_txt.splitlines() if ln.startswith("["))
    n_err = sum(1 for ln in rpt_txt.splitlines() if ln.strip().endswith("; error"))
    print(f"DRC: {n_err} errors, {dict(kinds)}")
    from pcbtools import viainpad
    hits = viainpad.check(str(out))
    bad = [h for own, name, h in dict.fromkeys(hits) if not (own and name in VIA_IN_PAD_OK)]
    print(f"via-in-pad: {len(bad)}" + "".join("\n    " + h for h in bad))
    print(f"routed tracks: {router.added}, failures: {len(failures)}")
    for f in failures:
        print("   ", f)
    return out, failures


def run(tools_dir, board_dir, attempts=6):
    """route in child processes (pcbnew dislikes a 2nd board per process), promoting failed nets."""
    import json
    import os
    import subprocess
    tools_dir, board_dir = Path(tools_dir).resolve(), Path(board_dir).resolve()
    promote = []
    code = ("import sys, json, os; sys.path[:0] = [%r, %r]; import design, layout; from kicadgen import pcb; "
            "pcb.configure(design, layout, %r); out, f = pcb.build(pcb.BOARD_DIR, json.loads(os.environ['P'])); "
            "print('RESULT ' + json.dumps(f))") % (str(tools_dir), str(Path(__file__).resolve().parents[1]),
                                                   str(board_dir))
    for attempt in range(attempts):
        r = subprocess.run([sys.executable, "-c", code], env=dict(os.environ, P=json.dumps(promote)),
                           capture_output=True, text=True)
        print(r.stdout.replace("RESULT", "  result"), r.stderr[-3000:], end="")
        res = [ln for ln in r.stdout.splitlines() if ln.startswith("RESULT ")]
        if not res:
            sys.exit(f"attempt {attempt + 1} crashed (rc={r.returncode})")
        failures = json.loads(res[-1][7:])
        if not failures:
            print(f"attempt {attempt + 1}: all nets routed")
            return True
        nets_failed = list(dict.fromkeys(f.split(":")[0] for f in failures if not f.startswith("GND via")))
        print(f"attempt {attempt + 1}: {len(failures)} failures -> promoting {nets_failed}")
        promote = list(dict.fromkeys(nets_failed + promote))
    return False

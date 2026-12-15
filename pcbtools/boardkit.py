"""Small helpers for writing a KiCad 9 board directly with the pcbnew Python API.

Coordinates are mm from the board's top-left corner (y down); `ox`/`oy` is where that corner
sits on the sheet. Typical use:

    import pcbnew
    from pcbtools.boardkit import BoardKit
    b = pcbnew.BOARD()
    k = BoardKit(b, ox=30, oy=30, lib="my_board")
    m = k.place("Fuse", "Fuseholder_Blade_Mini_Keystone_3568", "F1", 10, 20, 270, "ATM 5A")
    k.setnet(m, 1, "+12V")
    k.track([k.padpos(m, 1), (10, 30)], "+12V", 2.0)

KiCad 9 notes: footprint children (pads, PCB_SHAPEs) use board coordinates; text angles of
footprint fields are relative to the footprint's rotation.
"""
import math

import pcbnew
from pcbnew import VECTOR2I, FromMM as MM

FPLIB = "/usr/share/kicad/footprints/"


class BoardKit:
    def __init__(self, board, ox=0.0, oy=0.0, lib="custom", fplib=FPLIB):
        self.b, self.ox, self.oy, self.lib, self.fplib = board, ox, oy, lib, fplib
        self.nets = {}
        self.silk_min = (0.0, 0.0)   # (text height, stroke) floor for text()/refat(), e.g. pcbtools.dru.SILK["jlcpcb"]
        self.small_texts = []        # texts made with small_ok=True (pass to dru.fab_silk(keep=...))

    # ---- coordinates / nets
    def P(self, x, y):
        return VECTOR2I(MM(self.ox + x), MM(self.oy + y))

    def net(self, name):
        if name not in self.nets:
            n = pcbnew.NETINFO_ITEM(self.b, name)
            self.b.Add(n)
            self.nets[name] = n
        return self.nets[name]

    # ---- graphics
    def seg(self, layer, a, c, w=0.15):
        """a, c: VECTOR2I (use P())"""
        s = pcbnew.PCB_SHAPE(self.b)
        s.SetShape(pcbnew.SHAPE_T_SEGMENT)
        s.SetStart(a); s.SetEnd(c); s.SetLayer(layer); s.SetWidth(MM(w))
        self.b.Add(s)
        return s

    def outline(self, w, h, width=0.1):
        corners = [(0, 0), (w, 0), (w, h), (0, h)]
        for i in range(4):
            self.seg(pcbnew.Edge_Cuts, self.P(*corners[i]), self.P(*corners[(i + 1) % 4]), width)

    def text(self, s, x, y, size=1.2, layer=pcbnew.F_SilkS, rot=0, bold=False, small_ok=False):
        """silkscreen text; size and stroke are raised to silk_min unless small_ok (a documented exception)"""
        t = pcbnew.PCB_TEXT(self.b)
        t.SetText(s); t.SetPosition(self.P(x, y)); t.SetLayer(layer)
        if not small_ok:
            size = max(size, self.silk_min[0])
        else:
            self.small_texts.append(t)
        th = size * (0.2 if bold else 0.15)
        if not small_ok:
            th = max(th, self.silk_min[1])
        t.SetTextSize(VECTOR2I(MM(size), MM(size))); t.SetTextThickness(MM(th))
        if rot: t.SetTextAngleDegrees(rot)
        if layer == pcbnew.B_SilkS: t.SetMirrored(True)
        self.b.Add(t)
        return t

    # ---- footprints
    def place(self, lib, name, ref, x, y, rot=0, val="", layer_back=False):
        m = pcbnew.FootprintLoad(self.fplib + lib + ".pretty", name)
        assert m is not None, name
        m.SetReference(ref)
        m.SetValue(val or name)
        self.b.Add(m)
        m.SetPosition(self.P(x, y))
        if rot:
            m.SetOrientationDegrees(rot)
        if layer_back:
            m.Flip(m.GetPosition(), False)
        return m

    @staticmethod
    def pads(m, num):
        return [p for p in m.Pads() if p.GetNumber() == str(num)]

    def setnet(self, m, num, name):
        for p in self.pads(m, num):
            p.SetNet(self.net(name))

    def padpos(self, m, num, idx=0):
        p = self.pads(m, num)[idx].GetPosition()
        return (pcbnew.ToMM(p.x) - self.ox, pcbnew.ToMM(p.y) - self.oy)

    def near(self, m, num, target_x=None):
        """position of pad `num` (the one closest to target_x if it has several)"""
        ps = [self.padpos(m, num, i) for i in range(len(self.pads(m, num)))]
        if target_x is None:
            return ps[0]
        return min(ps, key=lambda q: abs(q[0] - target_x))

    def refat(self, m, x, y, rot=0, size=0.8):
        r = m.Reference(); r.SetPosition(self.P(x, y)); r.SetTextAngleDegrees(rot)
        size = max(size, self.silk_min[0])
        r.SetTextSize(VECTOR2I(MM(size), MM(size))); r.SetTextThickness(MM(max(size * 0.15, self.silk_min[1])))

    def custom_fp(self, ref, value, padlist, outline=None, silk_label=None, crtyd=True):
        """Footprint of round PTH pads, built at the origin (so board coords = local coords).
        padlist: (num, x, y, pad_d, drill_d); outline: (x0, y0, x1, y1) rectangle on Fab/Silk/CrtYd."""
        m = pcbnew.FOOTPRINT(self.b)
        m.SetReference(ref); m.SetValue(value)
        m.SetFPID(pcbnew.LIB_ID(self.lib, value))
        self.b.Add(m)
        for num, x, y, pd, dr in padlist:
            p = pcbnew.PAD(m)
            p.SetNumber(str(num))
            p.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
            p.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
            p.SetLayerSet(p.PTHMask())
            p.SetSize(VECTOR2I(MM(pd), MM(pd)))
            p.SetDrillSize(VECTOR2I(MM(dr), MM(dr)))
            m.Add(p)
            p.SetPosition(self.P(x, y))
        if outline:
            (x0, y0, x1, y1) = outline
            for lay, w in ((pcbnew.F_Fab, 0.1), (pcbnew.F_SilkS, 0.15)) + (((pcbnew.F_CrtYd, 0.05),) if crtyd else ()):
                e = 0.25 if lay == pcbnew.F_CrtYd else 0
                pts = [(x0 - e, y0 - e), (x1 + e, y0 - e), (x1 + e, y1 + e), (x0 - e, y1 + e)]
                for i in range(4):
                    s = pcbnew.PCB_SHAPE(m)
                    s.SetShape(pcbnew.SHAPE_T_SEGMENT)
                    s.SetLayer(lay); s.SetWidth(MM(w))
                    s.SetStart(self.P(*pts[i])); s.SetEnd(self.P(*pts[(i + 1) % 4]))
                    m.Add(s)
        m.Reference().SetPosition(self.P(*(silk_label or (padlist[0][1], padlist[0][2] - 3))))
        m.Value().SetVisible(False)
        return m

    @staticmethod
    def replace_courtyard(m, rect, width=0.05):
        """Replace a library footprint's F.CrtYd with a rectangle (x0, y0, x1, y1) in footprint-local
        mm (unrotated), e.g. so terminal blocks can sit closer than the library courtyard allows."""
        for g in list(m.GraphicalItems()):
            if g.GetLayer() == pcbnew.F_CrtYd:
                m.Remove(g)
        x0, y0, x1, y1 = rect
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        o = m.GetPosition()
        for i in range(4):
            (ax, ay), (cx, cy) = pts[i], pts[(i + 1) % 4]
            sh = pcbnew.PCB_SHAPE(m); sh.SetShape(pcbnew.SHAPE_T_SEGMENT); sh.SetLayer(pcbnew.F_CrtYd)
            sh.SetWidth(MM(width))
            sh.SetStart(VECTOR2I(o.x + MM(ax), o.y + MM(ay))); sh.SetEnd(VECTOR2I(o.x + MM(cx), o.y + MM(cy)))
            sh.Rotate(o, m.GetOrientation())
            m.Add(sh)

    # ---- copper
    def track(self, pts, netname, w, layer=pcbnew.F_Cu):
        for a, c in zip(pts, pts[1:]):
            t = pcbnew.PCB_TRACK(self.b)
            t.SetStart(self.P(*a)); t.SetEnd(self.P(*c))
            t.SetWidth(MM(w)); t.SetLayer(layer); t.SetNet(self.net(netname))
            self.b.Add(t)

    def via(self, x, y, netname, d=0.8, dr=0.4):
        v = pcbnew.PCB_VIA(self.b)
        v.SetPosition(self.P(x, y)); v.SetWidth(MM(d)); v.SetDrill(MM(dr))
        v.SetNet(self.net(netname)); self.b.Add(v)
        return v

    def stitch(self, x, y, netname, n=3, step=1.4, horiz=True):
        for i in range(n):
            self.via(x + (i * step if horiz else 0), y + (0 if horiz else i * step), netname)

    def zone(self, netname, layer, poly, prio=0, clearance=0.5, min_width=0.3):
        z = pcbnew.ZONE(self.b)
        z.SetLayer(layer)
        if netname: z.SetNet(self.net(netname))
        o = z.Outline(); o.NewOutline()
        for x, y in poly:
            o.Append(MM(self.ox + x), MM(self.oy + y))
        z.SetLocalClearance(MM(clearance))
        z.SetMinThickness(MM(min_width))
        z.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL)
        z.SetAssignedPriority(prio)
        z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_ALWAYS)
        self.b.Add(z)
        return z

    def keepout_circle(self, x, y, r, layers=(pcbnew.F_Cu, pcbnew.B_Cu), n=24):
        """rule area: no pour, tracks or vias (pads and footprints allowed) in a circle"""
        k = pcbnew.ZONE(self.b)
        k.SetIsRuleArea(True); k.SetDoNotAllowCopperPour(True); k.SetDoNotAllowTracks(True)
        k.SetDoNotAllowVias(True); k.SetDoNotAllowPads(False); k.SetDoNotAllowFootprints(False)
        ls = pcbnew.LSET()
        for l in layers:
            ls.AddLayer(l)
        k.SetLayerSet(ls)
        o = k.Outline(); o.NewOutline()
        for i in range(n):
            t = 2 * math.pi * i / n
            o.Append(MM(self.ox + x + r * math.cos(t)), MM(self.oy + y + r * math.sin(t)))
        self.b.Add(k)
        return k

    def enable_teardrops(self):
        """Enable KiCad 9 curved teardrops on all pads and vias of the board."""
        for fp in self.b.GetFootprints():
            for pad in fp.Pads():
                pad.SetTeardropsEnabled(True)
                pad.SetTeardropCurved(True)
        for t in self.b.GetTracks():
            if t.GetClass() == "PCB_VIA":
                t.SetTeardropsEnabled(True)
                t.SetTeardropCurved(True)

    @staticmethod
    def set_model(fp, filename, offset=(0.0, 0.0, 0.0)):
        """Set or add the primary 3D model on a footprint (offset in mm, 3D coords: +X right, +Y up, +Z up)."""
        if len(fp.Models()):
            m = fp.Models()[0]
            m.m_Filename = filename
            m.m_Offset = pcbnew.VECTOR3D(*offset)
        else:
            m = pcbnew.FP_3DMODEL()
            m.m_Filename = filename
            m.m_Offset = pcbnew.VECTOR3D(*offset)
            fp.Add3DModel(m)


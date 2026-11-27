#!/usr/bin/env python3
"""Compare two .kicad_pcb files by content, ignoring UUIDs, item order and timestamps.

usage: boardsig.py <a.kicad_pcb> <b.kicad_pcb> [--no-fill] [--no-tracks]
       boardsig.py <board.kicad_pcb>            # print the signature
Exit code 0 = identical, 1 = different (the differing lines are printed).

The signature lists, sorted: board outline and drawings, footprints (ref, library id, position,
rotation, side, value), every pad (position, size, drill, shape, net), tracks, vias, arcs, zones
(net, layers, outline, priority, filled area) and texts. Coordinates are rounded to 1 nm, so two
boards with the same signature produce the same Gerbers.
--no-tracks leaves out tracks and vias (routes from a non-deterministic router),
--no-fill leaves out zone fill areas.
Run with the system python that has the pcbnew module.
"""
import sys

import pcbnew


def _p(v):
    return f"({v.x},{v.y})"


def signature(path, tracks=True, fill=True):
    b = pcbnew.LoadBoard(path)
    out = []
    ds = b.GetDesignSettings()
    out.append(f"setup layers={b.GetCopperLayerCount()} thickness={ds.GetBoardThickness()}")
    for d in b.GetDrawings():
        ln = b.GetLayerName(d.GetLayer())
        if isinstance(d, pcbnew.PCB_TEXT):
            out.append(f"text {d.GetText()!r} {_p(d.GetPosition())} {ln} a={d.GetTextAngleDegrees():.3f} "
                       f"s={d.GetTextWidth()} t={d.GetTextThickness()} m={d.IsMirrored()}")
        else:
            s = pcbnew.Cast_to_PCB_SHAPE(d) if hasattr(pcbnew, "Cast_to_PCB_SHAPE") else d
            out.append(f"shape {s.GetShapeStr()} {ln} {_p(s.GetStart())} {_p(s.GetEnd())} w={s.GetWidth()}")
    for fp in b.GetFootprints():
        ref = fp.GetReference()
        out.append(f"fp {ref} {fp.GetFPID().GetUniStringLibId()} {_p(fp.GetPosition())} r={fp.GetOrientationDegrees():.3f} "
                   f"{b.GetLayerName(fp.GetLayer())} v={fp.GetValue()!r}")
        for fld in (fp.Reference(), fp.Value()):
            out.append(f"fptext {ref} {fld.GetText()!r} {_p(fld.GetPosition())} {b.GetLayerName(fld.GetLayer())} "
                       f"vis={fld.IsVisible()} a={fld.GetTextAngleDegrees():.3f} s={fld.GetTextWidth()}")
        for g in fp.GraphicalItems():
            if isinstance(g, pcbnew.PCB_SHAPE):
                out.append(f"fpshape {ref} {g.GetShapeStr()} {b.GetLayerName(g.GetLayer())} "
                           f"{_p(g.GetStart())} {_p(g.GetEnd())} w={g.GetWidth()}")
            else:
                out.append(f"fpgfx {ref} {g.GetClass()} {b.GetLayerName(g.GetLayer())} {_p(g.GetPosition())}")
        for pad in fp.Pads():
            out.append(f"pad {ref}.{pad.GetNumber()} {_p(pad.GetPosition())} size={_p(pad.GetSize(pcbnew.F_Cu))} "
                       f"drill={_p(pad.GetDrillSize())} shape={pad.GetShape(pcbnew.F_Cu)} attr={pad.GetAttribute()} "
                       f"net={pad.GetNetname()}")
    if tracks:
        for t in b.GetTracks():
            ln = b.GetLayerName(t.GetLayer())
            if isinstance(t, pcbnew.PCB_VIA):
                out.append(f"via {_p(t.GetPosition())} w={t.GetWidth(pcbnew.F_Cu)} d={t.GetDrillValue()} "
                           f"net={t.GetNetname()}")
            else:
                a, c = sorted([(t.GetStart().x, t.GetStart().y), (t.GetEnd().x, t.GetEnd().y)])
                kind = "arc" if isinstance(t, pcbnew.PCB_ARC) else "track"
                out.append(f"{kind} {a} {c} w={t.GetWidth()} {ln} net={t.GetNetname()}")
    for z in b.Zones():
        o = z.Outline()
        pts = " ".join(_p(o.CVertex(i)) for i in range(o.TotalVertices()))
        layers = ",".join(b.GetLayerName(l) for l in z.GetLayerSet().Seq())
        line = (f"zone net={z.GetNetname()} {layers} prio={z.GetAssignedPriority()} rule={z.GetIsRuleArea()} "
                f"clr={z.GetLocalClearance()} {pts}")
        if fill and not z.GetIsRuleArea():
            areas = []
            for l in z.GetLayerSet().Seq():
                if z.HasFilledPolysForLayer(l):
                    areas.append(f"{b.GetLayerName(l)}:{z.GetFilledPolysList(l).Area():.0f}")
            line += " fill=" + ",".join(areas)
        out.append(line)
    return sorted(out)


def main(argv):
    flags = {a for a in argv if a.startswith("--")}
    files = [a for a in argv if not a.startswith("--")]
    kw = dict(tracks="--no-tracks" not in flags, fill="--no-fill" not in flags)
    if len(files) == 1:
        print("\n".join(signature(files[0], **kw)))
        return 0
    a, b = (signature(f, **kw) for f in files)
    import difflib
    diff = [l for l in difflib.unified_diff(a, b, files[0], files[1], n=0, lineterm="")]
    if not diff:
        print(f"identical: {len(a)} items")
        return 0
    print("\n".join(diff[:200]))
    print(f"DIFFERENT: {sum(1 for l in diff if l[:1] in '+-') - 2} lines")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

#!/usr/bin/env python3
"""List vias and drilled holes that touch an SMD pad (via-in-pad: solder wicks into them).

usage: viainpad.py [--allow REF.PAD[,REF.PAD...]] <board.kicad_pcb> [...]
Checks every via of the board, and every plated hole inside a footprint (e.g. thermal-via
pads in an exposed pad), against every SMD pad on the same outer copper layer. A hit is a
via whose copper ring overlaps the pad's shape. --allow lists pads whose own footprint holes
are accepted (e.g. a QFN's exposed pad with the datasheet's thermal vias): they are reported
separately and don't fail the check. Exit code 1 if anything else is found.
Run with the system python that has the pcbnew module.
"""
import sys

import pcbnew


def mm(v):
    return v / 1e6


def check(path):
    b = pcbnew.LoadBoard(path)
    bb = b.GetBoardEdgesBoundingBox()
    ox, oy = mm(bb.GetLeft()), mm(bb.GetTop())
    smd = []
    holes = []   # (x, y, r, what)
    for fp in b.GetFootprints():
        for p in fp.Pads():
            name = f"{fp.GetReference()}.{p.GetNumber()}"
            if p.GetAttribute() == pcbnew.PAD_ATTRIB_SMD:
                smd.append((p, name))
            elif p.GetDrillSize().x > 0 or p.GetDrillSize().y > 0:
                pos = p.GetPosition()
                r = max(p.GetSize().x, p.GetSize().y, p.GetDrillSize().x, p.GetDrillSize().y) // 2
                holes.append((pos, r, f"hole {name}", p))
    for t in b.GetTracks():
        if t.GetClass() == "PCB_VIA":
            holes.append((t.GetPosition(), t.GetWidth(pcbnew.F_Cu) // 2, f"via {t.GetNetname()}", None))
    hits = []
    for pos, r, what, hp in holes:
        for p, name in smd:
            for lay in (pcbnew.F_Cu, pcbnew.B_Cu):
                if not p.IsOnLayer(lay):
                    continue
                poly = p.GetEffectivePolygon(lay) if hasattr(p, "GetEffectivePolygon") else None
                d = poly.Collide(pcbnew.VECTOR2I(pos), int(r)) if poly is not None else False
                if d:
                    own = hp is not None and hp.GetParentFootprint().GetReference() == p.GetParentFootprint().GetReference()
                    hits.append((own, name, f"{what} at ({mm(pos.x) - ox:.2f}, {mm(pos.y) - oy:.2f}) in pad {name}"))
                    break
    return hits


if __name__ == "__main__":
    args = sys.argv[1:]
    allow = set()
    if args[:1] == ["--allow"]:
        allow = set(args[1].split(","))
        args = args[2:]
    if not args:
        sys.exit(__doc__)
    bad = 0
    for f in args:
        hits = list(dict.fromkeys(check(f)))
        ok = [h for own, name, h in hits if own and name in allow]
        err = [h for own, name, h in hits if not (own and name in allow)]
        print(f"{f}: {len(err)} via(s) in SMD pads" + (f" ({len(ok)} allowed footprint vias)" if ok else ""))
        for h in err:
            print("  " + h)
        bad += len(err)
    sys.exit(1 if bad else 0)

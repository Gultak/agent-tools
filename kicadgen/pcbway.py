"""PCBWay assembly files: BOM and centroid (pick & place) in PCBWay's column layout.

    fab/pcbway/<project>_pcbway_bom.xlsx / .csv
    fab/pcbway/<project>_pcbway_cpl.xlsx / .csv

Parts in the design's NOT_IN_ORDER_BOM that are "at hand" (or mounting holes) are listed
as DNP: the customer fits them. Everything else, SMD and through-hole, is for PCBWay to
source and place. Centroids are the centre of each part's pads, in mm from the board's
lower-left corner (Y up), top side, rotation as in KiCad.
Usage: python3 -m kicadgen.pcbway <board tools dir>   (also run by build.py)
"""
import csv
import importlib
import sys
from pathlib import Path

from . import projlib


def lookup(value, fp):
    for key in ((value, fp), (None, fp), (value, None)):
        if key in projlib.get().MPN:
            return projlib.get().MPN[key]
    raise KeyError(f"no part number for {value!r} / {fp!r}: add it to the project library's MPN dict")


def write(rows, path):
    with open(path.with_suffix(".csv"), "w", newline="") as f:
        csv.writer(f).writerows(rows)
    try:
        import openpyxl
        from openpyxl.styles import Font, PatternFill
    except ImportError:
        return
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="DDDDDD")
    for col in ws.columns:
        ws.column_dimensions[col[0].column_letter].width = min(60, max(10, max(len(str(c.value or "")) for c in col) + 2))
    ws.freeze_panes = "A2"
    wb.save(path.with_suffix(".xlsx"))


def run(design, layout, board_dir):
    import pcbnew
    board_dir = Path(board_dir)
    out = board_dir / "fab" / "pcbway"
    out.mkdir(parents=True, exist_ok=True)
    project = layout.PROJECT
    exclude = getattr(design, "NOT_IN_ORDER_BOM", {})
    dnp = {r: why for r, why in exclude.items()
           if why.startswith(("at hand", "DNP", "optional")) or why == "mounting hole"}

    def key(r):
        p = r.rstrip("0123456789")
        return (p, int(r[len(p):]))

    board = pcbnew.LoadBoard(str(board_dir / f"{project}.kicad_pcb"))
    fp_by_ref = {fp.GetReference(): fp for fp in board.GetFootprints()}

    def is_smd_fp(ref, fpn):
        bfp = fp_by_ref.get(ref)
        if bfp is not None:
            if bfp.GetAttributes() & pcbnew.FP_THROUGH_HOLE:
                return False
            if bfp.GetAttributes() & pcbnew.FP_SMD:
                return True
            return all(p.GetAttribute() == pcbnew.PAD_ATTRIB_SMD for p in bfp.Pads())
        return not any(t in fpn for t in ("THT", "PinHeader", "Terminal", "XT30", "JST_XH", "JST_VH", "JST_PH",
                                          "Fan", "Buzzer", "Fuseholder", "Socket", "Axial", "Converter"))

    # ---- BOM, grouped by part number
    groups = {}
    for ref, (value, _sym, fp, _pins, _note) in design.PARTS.items():
        if ref.startswith("H") and dnp.get(ref) == "mounting hole":
            continue
        if fp.startswith(("TestPoint:", "Fiducial:")):   # bare copper pads, nothing to place
            continue
        fpn = fp.split(":")[1]
        man, mpn, desc = lookup(value, fpn)
        smd = "SMD" if is_smd_fp(ref, fpn) else "THT"
        g = groups.setdefault((man, mpn, fpn, ref in dnp), {"refs": [], "desc": desc, "type": smd, "values": []})
        g["refs"].append(ref)
        if value not in g["values"]:
            g["values"].append(value)
    rows = [["Item #", "Designator", "Qty", "Manufacturer", "Mfg Part #", "Description / Value", "Package/Footprint",
             "Type", "Your Instructions / Notes"]]
    items = sorted(groups.items(), key=lambda kv: (kv[0][3], kv[1]["type"], key(min(kv[1]["refs"], key=key))))
    for i, ((man, mpn, fpn, is_dnp), g) in enumerate(items, 1):
        value = " / ".join(g["values"])
        refs = sorted(g["refs"], key=key)
        note = "DO NOT PLACE (customer fits it)" if is_dnp else ""
        note = getattr(projlib.get(), "PCBWAY_NOTES", {}).get(mpn, note)
        rows.append([i, ",".join(refs), len(refs), man, mpn, f"{g['desc']} ({value})", fpn, g["type"], note])
    write(rows, out / f"{project}_pcbway_bom")

    # ---- centroid: centre of the pads, mm from the lower-left board corner
    bb = board.GetBoardEdgesBoundingBox()
    x0, y1 = pcbnew.ToMM(bb.GetLeft()), pcbnew.ToMM(bb.GetBottom())
    cpl = [["Designator", "Mid X (mm)", "Mid Y (mm)", "Layer", "Rotation", "Footprint"]]
    for fp in sorted(board.GetFootprints(), key=lambda f: key(f.GetReference())):
        ref = fp.GetReference()
        if ref in dnp or ref not in design.PARTS:
            continue
        if design.PARTS[ref][2].startswith(("TestPoint:", "Fiducial:", "MountingHole:")):
            continue
        pads = list(fp.Pads())
        if not pads:
            continue
        xs = [pcbnew.ToMM(p.GetPosition().x) for p in pads]
        ys = [pcbnew.ToMM(p.GetPosition().y) for p in pads]
        cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        layer = "Top" if fp.GetLayer() == pcbnew.F_Cu else "Bottom"
        cpl.append([ref, round(cx - x0, 3), round(y1 - cy, 3), layer, round(fp.GetOrientationDegrees() % 360, 1),
                    str(fp.GetFPID().GetLibItemName())])
    write(cpl, out / f"{project}_pcbway_cpl")
    print(f"PCBWay: {len(rows) - 1} BOM lines, {len(cpl) - 1} placements -> {out}")


if __name__ == "__main__":
    tools = Path(sys.argv[1]).resolve()
    sys.path[:0] = [str(tools), str(Path(__file__).resolve().parent.parent)]
    run(importlib.import_module("design"), importlib.import_module("layout"), tools.parent)

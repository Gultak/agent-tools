"""Build a whole board: schematic -> netlist check -> project -> PCB (routing,
fill, DRC) -> fab outputs -> renders.  Usage (from a board's tools/ dir):
    /usr/bin/python3 build.py            # everything
    /usr/bin/python3 build.py sch        # schematic + netlist check only
Needs KiCad 9 (kicad-cli + the pcbnew python module).
lib: path of the project library file (see projlib.py), e.g. electronics/pcl_lib.py."""
import importlib
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main(tools_dir, steps=("sch", "pcb", "fab", "img"), lib=None):
    tools_dir = Path(tools_dir).resolve()
    from kicadgen import projlib
    if lib:
        projlib.use(Path(lib).resolve())
    board_dir = tools_dir.parent
    sys.path[:0] = [str(tools_dir), str(HERE.parent)]
    design = importlib.import_module("design")
    layout = importlib.import_module("layout")
    from kicadgen import check_netlist, fab, footprints, pcb, project, render, schematic

    footprints.write_library(board_dir)
    fabrules = (getattr(layout, "FAB_RULES", None), getattr(layout, "COPPER_OZ", 1))
    if "sch" in steps:
        sch = schematic.build(design, layout, board_dir, layout.PROJECT, layout.ROOT_UUID)
        project.write_project(layout.PROJECT, board_dir, layout.ROOT_UUID, *fabrules)
        with tempfile.NamedTemporaryFile(suffix=".net") as t:
            subprocess.run(["kicad-cli", "sch", "export", "netlist", "-o", t.name, str(sch)],
                           check=True, capture_output=True)
            problems, ncomp, nnets = check_netlist.check(t.name, design.PARTS)
        if problems:
            sys.exit("SCHEMATIC NETLIST MISMATCH:\n  " + "\n  ".join(problems))
        with tempfile.NamedTemporaryFile(suffix=".rpt") as er:
            subprocess.run(["kicad-cli", "sch", "erc", "--severity-all", "-o", er.name, str(sch)],
                           check=True, capture_output=True)
            erc_txt = Path(er.name).read_text()
            erc_errs = [ln.strip() for ln in erc_txt.splitlines() if ln.strip().endswith("; error")]
            if erc_errs:
                sys.exit(f"SCHEMATIC ERC FAILED ({len(erc_errs)} errors):\n" + erc_txt)
        print(f"schematic OK: {ncomp} parts, {nnets} nets match design.py, ERC 0 errors")
    if "pcb" in steps:
        project.write_project(layout.PROJECT, board_dir, layout.ROOT_UUID, *fabrules)   # rules + .kicad_dru for the DRC
        if not pcb.run(tools_dir, board_dir, getattr(layout, "ROUTE_ATTEMPTS", 6)):
            sys.exit("routing failed")
        project.write_project(layout.PROJECT, board_dir, layout.ROOT_UUID, *fabrules)  # pcbnew rewrites it on save
    if "fab" in steps:
        fab.run_fab(design.PARTS, layout.PROJECT, board_dir, getattr(design, "NOT_IN_ORDER_BOM", {}))
    if "fab" in steps:
        from kicadgen import pcbway
        pcbway.run(design, layout, board_dir)
    if "img" in steps:
        render.render(str(board_dir / f"{layout.PROJECT}.kicad_pcb"), str(board_dir / "img"))
        render.render_extra(layout.PROJECT, board_dir)
    for f in board_dir.glob("*.kicad_prl"):
        f.unlink()


if __name__ == "__main__":
    main(sys.argv[1], tuple(sys.argv[2:]) or ("sch", "pcb", "fab", "img"))

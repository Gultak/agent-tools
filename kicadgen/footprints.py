"""Custom footprints of the project library (see kicadgen.projlib), written to <board>/<LIB>.pretty."""
from pathlib import Path

from . import projlib


def write_library(board_dir):
    lib = projlib.get()
    d = Path(board_dir) / f"{lib.LIB}.pretty"
    d.mkdir(parents=True, exist_ok=True)
    for name, fn in lib.FOOTPRINTS.items():
        (d / f"{name}.kicad_mod").write_text(fn())
    (Path(board_dir) / "fp-lib-table").write_text(
        f'(fp_lib_table\n  (lib (name "{lib.LIB}")(type "KiCad")(uri "${{KIPRJMOD}}/{lib.LIB}.pretty")'
        f'(options "")(descr "{lib.DESCR} custom footprints"))\n)\n')
    return d

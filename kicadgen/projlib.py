"""The board family's own data, kept in the board repository rather than in kicadgen.

A project library is a Python file (e.g. parkside-charger/electronics/pcl_lib.py) defining:

    LIB = "pcl"                  nickname of the custom symbol + footprint libraries
    DESCR = "..."                description in the generated sym-lib-table / fp-lib-table
    COMPANY = "..."              schematic title block "company" line
    SYMBOLS = {name: text}       custom symbols (kicad_sym s-expressions, see kicadgen.symbols)
    FOOTPRINTS = {name: fn}      custom footprints: fn() -> kicad_mod text
    MPN = {(value, fp): (manufacturer, part number, description)}   for the PCBWay BOM;
                                 value or fp may be None (= any)
    PCBWAY_NOTES = {mpn: note}   optional: notes column of the PCBWay BOM
    NET_COLORS = {net: (r, g, b)}  optional: fixed colours in the copper renders

kicadgen.build.main(..., lib=path) selects it; the path travels in the KICADGEN_PROJECT_LIB
environment variable so the router's child processes load the same file.
"""
import importlib.util
import os

ENV = "KICADGEN_PROJECT_LIB"
_mod = None


def use(path):
    global _mod
    os.environ[ENV] = str(path)
    _mod = None


def get():
    global _mod
    if _mod is None:
        path = os.environ.get(ENV)
        if not path:
            raise RuntimeError(f"no project library: pass lib= to kicadgen.build.main or set {ENV}")
        spec = importlib.util.spec_from_file_location("kicadgen_project_lib", path)
        _mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_mod)
    return _mod

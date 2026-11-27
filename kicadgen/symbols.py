"""Helpers for writing custom KiCad symbols (kicad_sym s-expressions), and the project library's
symbol file. The symbols themselves live in the project library (see kicadgen.projlib)."""
from . import projlib


def F(x):
    return f"{x:.2f}".rstrip("0").rstrip(".")


def eff(hide=False, justify=None, size=1.27):
    j = f" (justify {justify})" if justify else ""
    h = " hide" if hide else ""
    return f"(effects (font (size {size} {size})){j}{h})"


def pin(num, name, x, y, ang, typ="passive", length=2.54, hide=False):
    hd = " hide" if hide else ""
    return (f'(pin {typ} line (at {F(x)} {F(y)} {ang}) (length {length}){hd} '
            f'(name "{name}" {eff()}) (number "{num}" {eff()}))')


def ic_symbol(name, ref, value, fp, ds, left, right, bottom=(), width=25.4, desc=""):
    """left/right: lists of (num, name, type) top-to-bottom; None = gap."""
    rows = max(len(left), len(right), 1)
    h = (rows + 1) * 2.54
    top = round(h / 2 / 2.54) * 2.54
    w2 = width / 2
    pins = []
    for side, lst in (("L", left), ("R", right)):
        for i, p in enumerate(lst):
            if p is None:
                continue
            y = top - 2.54 * (i + 1)
            x = -w2 - 2.54 if side == "L" else w2 + 2.54
            pins.append(pin(p[0], p[1], x, y, 0 if side == "L" else 180, p[2]))
    bot = top - h
    for i, p in enumerate(bottom):
        x = (i - (len(bottom) - 1) / 2) * 2.54
        pins.append(pin(p[0], p[1], x, bot - 2.54, 90, p[2]))
    body = "\n".join("      " + p for p in pins)
    return f'''  (symbol "{name}" (in_bom yes) (on_board yes)
    (property "Reference" "{ref}" (at {F(-w2)} {F(top + 1.27)} 0) {eff(justify="left bottom")})
    (property "Value" "{value}" (at {F(w2)} {F(top + 1.27)} 0) {eff(justify="right bottom")})
    (property "Footprint" "{fp}" (at 0 0 0) {eff(hide=True)})
    (property "Datasheet" "{ds}" (at 0 0 0) {eff(hide=True)})
    (property "ki_description" "{desc}" (at 0 0 0) {eff(hide=True)})
    (symbol "{name}_0_1"
      (rectangle (start {F(-w2)} {F(top)}) (end {F(w2)} {F(bot)}) (stroke (width 0.254) (type default)) (fill (type background)))
    )
    (symbol "{name}_1_1"
{body}
    )
  )'''


def library_text():
    return ("(kicad_symbol_lib (version 20220914) (generator kicadgen)\n"
            + "\n".join(projlib.get().SYMBOLS.values()) + "\n)\n")

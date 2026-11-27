"""Building blocks for generating BOM.md and DigiKey upload CSVs from a Python parts list.

The parts list itself (and the wording of BOM.md) stays in each project, in a small
gen_bom.py next to its data; this module does the formatting that every project repeats:

    from bom.bomgen import md_table, OrderList, eur
    print(md_table(["Qty", "Part"], [[2, "Fuse"]], align="r-"))
    order = OrderList()                       # DigiKey upload lines, merged by part number
    order.add(2, "F2561-ND", "Littelfuse", "0297010.WXNV", "F1")
    order.write("digikey.csv")

DigiKey's cart / BOM Manager upload maps columns by header, so the column order is free;
`columns` picks it (default: the order DigiKey's own template uses).
"""
import csv

DIGIKEY_COLUMNS = ("qty", "dk", "man", "mpn", "ref")
HEADERS = {"qty": "Quantity", "dk": "Digi-Key Part Number", "man": "Manufacturer",
           "mpn": "Manufacturer Part Number", "ref": "Customer Reference"}


def md_table(header, rows, align=None, compact_empty=False):
    """GitHub markdown table. align: one char per column, 'r' = right, anything else = left
    (None: all left, written as ---). compact_empty: write empty cells as "| |" not "|  |"."""
    a = align or "-" * len(header)
    sep = ["---:" if c == "r" else "---" for c in a]
    out = ["| " + " | ".join(str(h) for h in header) + " |", "|" + "|".join(sep) + "|"]
    for r in rows:
        cells = ["" if c is None else str(c) for c in r]
        if compact_empty:
            out.append("".join(f"| {c} " if c else "| " for c in cells) + "|")
        else:
            out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out)


def eur(v):
    """2-decimal price, '' for None"""
    return "" if v is None else f"{v:.2f}"


def digikey_link(dk, url=None):
    return f"[{dk}]({url})" if url else dk


class OrderList:
    """DigiKey upload lines. add() merges lines with the same DigiKey part number (quantities
    summed, references joined with '; ') unless merge=False."""

    def __init__(self, columns=DIGIKEY_COLUMNS, headers=None, ref_max=100, lineterminator="\r\n"):
        self.columns, self.ref_max, self.lineterminator = columns, ref_max, lineterminator
        self.headers = dict(HEADERS, **(headers or {}))
        self.lines = {}

    def add(self, qty, dk, man, mpn, ref="", merge=True):
        key = dk if merge else (dk, len(self.lines))
        if key in self.lines:
            self.lines[key]["qty"] += qty
            self.lines[key]["refs"].append(ref)
        else:
            self.lines[key] = {"qty": qty, "dk": dk, "man": man, "mpn": mpn, "refs": [ref]}

    def rows(self):
        for ln in self.lines.values():
            v = dict(ln, ref="; ".join(r for r in ln["refs"] if r)[:self.ref_max])
            yield [v[c] for c in self.columns]

    def write(self, path):
        with open(path, "w", newline="") as f:
            w = csv.writer(f, lineterminator=self.lineterminator)
            w.writerow([self.headers[c] for c in self.columns])
            w.writerows(self.rows())
        return path

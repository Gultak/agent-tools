#!/usr/bin/env python3
"""Fill all zones of a board, save it, and write a DRC report.

usage: post.py <board.kicad_pcb> <drc-report.txt>
Use it after a pcbnew script that builds a board: zone fill can segfault inside the same
process that created the board, so it runs here on the saved file. Prints the report's head.
Run with the system python that has the pcbnew module.
"""
import sys

import pcbnew


def post(pcb, report):
    b = pcbnew.LoadBoard(pcb)
    b.BuildConnectivity()
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    b.BuildConnectivity()
    pcbnew.SaveBoard(pcb, b)
    pcbnew.WriteDRCReport(b, report, pcbnew.EDA_UNITS_MM, True)
    return open(report).read()


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    print(post(sys.argv[1], sys.argv[2])[:200])

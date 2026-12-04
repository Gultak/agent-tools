# Fab DRC rules

`jlcpcb.kicad_dru` is [labtroll/KiCad-DesignRules](https://github.com/labtroll/KiCad-DesignRules)
`JLCPCB/JLCPCB.kicad_dru` at commit 9203afe (2024-11-29), copied unchanged below a 3-line source header.
That repo has no licence file; it is used here as a reference copy for our own boards.
Don't edit it: `pcbtools/dru.py` adds copper-weight overrides and board rules after it
(in a `.kicad_dru` the last matching rule wins). To update, copy the new upstream file over it and
note the commit in the header.

The repo has one JLCPCB set (1 oz outer copper; inner-layer rules for 4+ layers) and a PCBWay set
(not copied). For 2 oz outer copper `dru.py` adds JLCPCB's 8 mil (0.2 mm) track width and spacing.

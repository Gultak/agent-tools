#!/bin/bash
# Export renders, 3D GLB, assembly PDF and a Gerber + drill zip for a 2-layer board (KiCad 9 kicad-cli).
# usage: export.sh <board.kicad_pcb> <docs dir> <gerbers.zip>
# Writes: <docs>/top.png, <docs>/bottom.png, <docs>/3d_top.png, <docs>/3d_bottom.png,
#         <docs>/<board>.glb, <docs>/assembly-top.pdf, <gerbers.zip>.
# Needs kicad-cli, rsvg-convert (librsvg2-bin), Pillow, numpy, zip (and kicad-packages3d for GLB).
set -e
[ $# -eq 3 ] || { sed -n 2,6p "$0"; exit 2; }
HERE="$(cd "$(dirname "$0")" && pwd)"
PCB="$1"; DOCS="$2"; ZIP="$(realpath -m "$3")"; T=$(mktemp -d)
STEM="$(basename "$PCB" .kicad_pcb)"
mkdir -p "$DOCS"
python3 "$HERE/render.py" "$PCB" "$T"
cp "$T/top.png" "$DOCS/top.png"; cp "$T/bottom.png" "$DOCS/bottom.png"
cp "$T/3d_top.png" "$DOCS/3d_top.png"; cp "$T/3d_bottom.png" "$DOCS/3d_bottom.png"
/usr/bin/python3 "$HERE/pcb2glb.py" --optional "$PCB" "$DOCS/$STEM.glb"
mkdir -p "$T/g"
kicad-cli pcb export gerbers -o "$T/g/" --layers F.Cu,B.Cu,F.Mask,B.Mask,F.Silkscreen,B.Silkscreen,F.Paste,Edge.Cuts --subtract-soldermask "$PCB" >/dev/null
kicad-cli pcb export drill -o "$T/g/" --format excellon --excellon-separate-th "$PCB" >/dev/null
rm -f "$ZIP"; (cd "$T/g" && zip -q -r - .) > "$ZIP"
kicad-cli pcb export pdf -o "$DOCS/assembly-top.pdf" --layers F.Cu,F.Silkscreen,F.Fab,Edge.Cuts "$PCB" >/dev/null
rm -rf "$T"
echo "done: $DOCS/top.png $DOCS/bottom.png $DOCS/3d_top.png $DOCS/3d_bottom.png $DOCS/$STEM.glb $DOCS/assembly-top.pdf $3"

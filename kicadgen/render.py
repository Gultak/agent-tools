"""Render a board's copper layers coloured by net (PNG) for review/docs.
Fixed colours per net come from the project library's NET_COLORS (see kicadgen.projlib)."""
import colorsys
import zlib
import sys
from pathlib import Path

import pcbnew
from PIL import Image, ImageDraw, ImageFont

SCALE = 20  # px per mm


def _fixed():
    try:
        from kicadgen import projlib
        return getattr(projlib.get(), "NET_COLORS", {})
    except RuntimeError:
        return {}


def color(net):
    if net in _fixed():
        return _fixed()[net]
    h = (zlib.crc32(net.encode()) % 997) / 997.0   # stable across runs (hash() is salted per process)
    r, g, b = colorsys.hsv_to_rgb(h, 0.55, 0.95)
    return int(r * 255), int(g * 255), int(b * 255)


def render(pcb, outdir, layers=("top", "inner1", "inner2", "bottom")):
    board = pcbnew.LoadBoard(pcb)
    bb = board.GetBoardEdgesBoundingBox()
    x0, y0 = pcbnew.ToMM(bb.GetX()), pcbnew.ToMM(bb.GetY())
    W, H = pcbnew.ToMM(bb.GetWidth()), pcbnew.ToMM(bb.GetHeight())

    def px(v):
        return ((pcbnew.ToMM(v.x) - x0) * SCALE, (pcbnew.ToMM(v.y) - y0) * SCALE)

    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 13)
    except OSError:
        font = ImageFont.load_default()
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    for lname, layer in (("top", pcbnew.F_Cu), ("bottom", pcbnew.B_Cu), ("inner1", pcbnew.In1_Cu),
                          ("inner2", pcbnew.In2_Cu)):
        if lname not in layers:
            continue
        img = Image.new("RGB", (int(W * SCALE) + 1, int(H * SCALE) + 1), (15, 15, 20))
        d = ImageDraw.Draw(img)
        for z in board.Zones():
            if not z.IsOnLayer(layer):
                continue
            net = z.GetNetname().lstrip("/")
            polys = z.GetFilledPolysList(layer)
            for k in range(polys.OutlineCount()):
                o = polys.Outline(k)
                d.polygon([px(o.CPoint(i)) for i in range(o.PointCount())], fill=color(net))
                for h in range(polys.HoleCount(k)):
                    ho = polys.Hole(k, h)
                    d.polygon([px(ho.CPoint(i)) for i in range(ho.PointCount())], fill=(15, 15, 20))
        for t in board.GetTracks():
            if not t.IsOnLayer(layer):
                continue
            net = t.GetNetname().lstrip("/")
            if t.GetClass() == "PCB_VIA":
                cx, cy = px(t.GetPosition())
                try:
                    r = pcbnew.ToMM(t.GetWidth(pcbnew.F_Cu)) / 2 * SCALE    # KiCad 9: per layer
                except TypeError:
                    r = pcbnew.ToMM(t.GetWidth()) / 2 * SCALE
                d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color(net), outline=(255, 255, 255))
                continue
            w = max(1, int(pcbnew.ToMM(t.GetWidth()) * SCALE))
            a, b = px(t.GetStart()), px(t.GetEnd())
            d.line([a, b], fill=color(net), width=w)
            for p in (a, b):
                d.ellipse([p[0] - w / 2, p[1] - w / 2, p[0] + w / 2, p[1] + w / 2], fill=color(net))
        for fp in board.GetFootprints():
            for pad in fp.Pads():
                if not pad.IsOnLayer(layer):
                    continue
                net = pad.GetNetname().lstrip("/")
                try:
                    poly = pad.GetEffectivePolygon(layer)     # KiCad 9: per layer
                except TypeError:
                    poly = pad.GetEffectivePolygon()          # KiCad 7
                for k in range(poly.OutlineCount()):
                    o = poly.Outline(k)
                    d.polygon([px(o.CPoint(i)) for i in range(o.PointCount())],
                              fill=color(net) if net else (120, 120, 120), outline=(255, 255, 255))
            if layer == pcbnew.F_Cu:
                cx, cy = px(fp.GetPosition())
                d.text((cx + 4, cy - 16), fp.GetReference(), fill=(255, 255, 255), font=font)
        # legend
        ly = 6
        for net in sorted({p.GetNetname().lstrip("/") for f in board.GetFootprints() for p in f.Pads()} - {""}):
            if net in _fixed():
                d.rectangle([6, ly, 18, ly + 12], fill=color(net))
                d.text((22, ly - 1), net, fill=(255, 255, 255), font=font)
                ly += 16
        img.save(out / f"pcb_{lname}.png")
        print("wrote", out / f"pcb_{lname}.png")


if __name__ == "__main__":
    render(sys.argv[1], sys.argv[2])


def render_3d(pcb_path, out_dir, prefix="pcb_3d"):
    """Render isometric 3D top & bottom PNGs via KiCad 9 kicad-cli pcb render."""
    import subprocess
    from pathlib import Path
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for side, rot in (("top", "-35,0,-25"), ("bottom", "-35,0,25")):
        dst = out / f"{prefix}_{side}.png"
        subprocess.run([
            "kicad-cli", "pcb", "render",
            "--side", side, "--perspective", "--quality", "high", "--floor",
            "--background", "opaque", "--width", "1600", "--height", "1000",
            "--rotate", rot, "--zoom", "1.1",
            "-o", str(dst), str(pcb_path),
        ], check=True, capture_output=True)
        print("wrote", dst)


def render_extra(project, board_dir):
    """Silkscreen view (kicad-cli SVG -> PNG via rsvg-convert), 3D renders (kicad-cli pcb render),
    full-color 3D GLB model (pcbtools.pcb2glb), and a schematic PNG (from the schematic PDF via
    pdftoppm), so the README pictures and 3D models always match."""
    import subprocess
    import tempfile
    from pathlib import Path
    from pcbtools.pcb2glb import export_pcb_glb
    board_dir = Path(board_dir)
    out = board_dir / "img"
    out.mkdir(exist_ok=True)
    pcb_path = board_dir / f"{project}.kicad_pcb"
    with tempfile.TemporaryDirectory() as tmp:
        svg = Path(tmp) / "silk.svg"
        subprocess.run(["kicad-cli", "pcb", "export", "svg", "--layers", "F.Cu,F.Mask,F.Silkscreen,Edge.Cuts",
                        "--page-size-mode", "2", "--exclude-drawing-sheet", "-o", str(svg),
                        str(pcb_path)], check=True, capture_output=True)
        subprocess.run(["rsvg-convert", "-w", "1500", "-b", "#0d1117", str(svg),
                        "-o", str(out / "pcb_top_silkscreen.png")], check=True)
        print("wrote", out / "pcb_top_silkscreen.png")
    render_3d(pcb_path, out)
    export_pcb_glb(pcb_path, board_dir / f"{project}.glb")
    pdf = board_dir / f"{project}_schematic.pdf"
    if pdf.exists():
        for old in out.glob("schematic-*.png"):
            old.unlink()
        subprocess.run(["pdftoppm", "-r", "60", "-png", str(pdf), str(out / "schematic")], check=True)
        print("wrote", ", ".join(str(p) for p in sorted(out.glob("schematic-*.png"))))

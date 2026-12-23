#!/usr/bin/env python3
"""Generate parametric VRML 2.0 (.wrl) and STEP AP214 (.step) 3D models for KiCad footprints
that lack stock 3D models.

KiCad VRML 2.0 convention:
  - 1 VRML unit = 2.54 mm (0.1 inch)
  - X_vrml = +X_pcb / 2.54
  - Y_vrml = -Y_pcb / 2.54  (PCB +Y is down; 3D +Y is up)
  - Z_vrml = +Z_up  / 2.54  (Z=0 is F.Cu top surface)

KiCad STEP AP214 convention (mm):
  - X_step = +X_pcb, Y_step = -Y_pcb, Z_step = +Z_up

Having matching .step files alongside .wrl lets `kicad-cli pcb export glb --subst-models`
and `kicad-cli pcb export step --subst-models` include all custom parts with colors.

Run: /usr/bin/python3 gen_models.py
"""
from pathlib import Path
import math

SCALE = 1.0 / 2.54
OUT = Path(__file__).resolve().parent

# Materials: (diffuseColor, specularColor, shininess, ambientIntensity)
MATS = {
    "white":      ((0.92, 0.91, 0.87), (0.25, 0.25, 0.25), 0.30, 0.35),
    "yellow":     ((0.95, 0.76, 0.06), (0.35, 0.30, 0.10), 0.35, 0.30),
    "black":      ((0.12, 0.12, 0.13), (0.20, 0.20, 0.20), 0.25, 0.25),
    "dark_grey":  ((0.24, 0.24, 0.26), (0.25, 0.25, 0.25), 0.30, 0.25),
    "ceramic":    ((0.88, 0.84, 0.74), (0.20, 0.20, 0.20), 0.25, 0.35),
    "tin":        ((0.76, 0.77, 0.79), (0.85, 0.85, 0.85), 0.75, 0.30),
    "silver":     ((0.82, 0.83, 0.85), (0.90, 0.90, 0.90), 0.80, 0.30),
    "gold":       ((0.86, 0.70, 0.22), (0.95, 0.82, 0.35), 0.80, 0.30),
    "copper":     ((0.78, 0.44, 0.24), (0.85, 0.55, 0.35), 0.70, 0.30),
    "pcb_green":  ((0.06, 0.34, 0.16), (0.20, 0.25, 0.20), 0.30, 0.25),
    "pcb_blue":   ((0.07, 0.20, 0.48), (0.20, 0.25, 0.35), 0.30, 0.25),
    "mlcc":       ((0.55, 0.38, 0.24), (0.30, 0.25, 0.20), 0.35, 0.30),
    "cavity":     ((0.06, 0.06, 0.06), (0.05, 0.05, 0.05), 0.10, 0.10),
}


def _sf(v: float) -> str:
    """Format a float as a STEP REAL literal (always contains a decimal point, no -0.)."""
    if abs(v) < 1e-12:
        return "0."
    s = f"{v:.6f}".rstrip("0")
    return s if "." in s else s + "."


def _cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm(v):
    m = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    return (v[0] / m, v[1] / m, v[2] / m)


class StepBuilder:
    """Pure-Python STEP AP214 writer for boxes, extruded prisms, and cylinders with per-face RGB."""

    def __init__(self):
        self.entities = []
        self.solids = []
        self.face_mats = []  # (face_id, mat_name)
        self._next_id = 21   # #1..#20 reserved for header boilerplate

    def _add(self, body: str) -> int:
        eid = self._next_id
        self._next_id += 1
        self.entities.append(f"#{eid}={body};")
        return eid

    def _pt(self, p) -> int:
        return self._add(f"CARTESIAN_POINT('',({_sf(p[0])},{_sf(p[1])},{_sf(p[2])}))")

    def _dir(self, d) -> int:
        return self._add(f"DIRECTION('',({_sf(d[0])},{_sf(d[1])},{_sf(d[2])}))")

    def _axis2(self, origin, axis, ref) -> int:
        return self._add(f"AXIS2_PLACEMENT_3D('',#{self._pt(origin)},#{self._dir(axis)},#{self._dir(ref)})")

    def _line_edge(self, v0_id: int, v1_id: int, p0, p1) -> int:
        d = _norm((p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]))
        vec = self._add(f"VECTOR('',#{self._dir(d)},1.)")
        line = self._add(f"LINE('',#{self._pt(p0)},#{vec})")
        return self._add(f"EDGE_CURVE('',#{v0_id},#{v1_id},#{line},.T.)")

    def _plane_face(self, origin, normal, ref, edges_orient, mat: str) -> int:
        oes = [self._add(f"ORIENTED_EDGE('',*,*,#{eid},{'.T.' if same else '.F.'})")
               for eid, same in edges_orient]
        loop = self._add(f"EDGE_LOOP('',({','.join(f'#{o}' for o in oes)}))")
        bound = self._add(f"FACE_OUTER_BOUND('',#{loop},.T.)")
        plane = self._add(f"PLANE('',#{self._axis2(origin, normal, ref)})")
        face = self._add(f"ADVANCED_FACE('',(#{bound}),#{plane},.T.)")
        self.face_mats.append((face, mat))
        return face

    def _prism_uvw(self, pts_uv, w0: float, w1: float, u, v, w, mat: str):
        """Extrude 2D polygon in right-handed basis (u, v, w) from w0 to w1 (w0 < w1)."""
        pts = list(pts_uv)
        area = sum(pts[i][0] * pts[(i + 1) % len(pts)][1] -
                   pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts)))
        if area < 0:
            pts.reverse()
        if w0 > w1:
            w0, w1 = w1, w0
        n = len(pts)

        def to3(pu, pv, pw):
            return (
                pu * u[0] + pv * v[0] + pw * w[0],
                pu * u[1] + pv * v[1] + pw * w[1],
                pu * u[2] + pv * v[2] + pw * w[2],
            )

        b_pts = [to3(pu, pv, w0) for pu, pv in pts]
        t_pts = [to3(pu, pv, w1) for pu, pv in pts]
        bv = [self._add(f"VERTEX_POINT('',#{self._pt(p)})") for p in b_pts]
        tv = [self._add(f"VERTEX_POINT('',#{self._pt(p)})") for p in t_pts]

        eb = [self._line_edge(bv[i], bv[(i + 1) % n], b_pts[i], b_pts[(i + 1) % n]) for i in range(n)]
        et = [self._line_edge(tv[i], tv[(i + 1) % n], t_pts[i], t_pts[(i + 1) % n]) for i in range(n)]
        es = [self._line_edge(bv[i], tv[i], b_pts[i], t_pts[i]) for i in range(n)]

        faces = []
        # Top (+w) and bottom (-w) caps
        faces.append(self._plane_face(t_pts[0], w, u, [(et[i], True) for i in range(n)], mat))
        faces.append(self._plane_face(b_pts[0], (-w[0], -w[1], -w[2]), u,
                                      [(eb[i], False) for i in range(n - 1, -1, -1)], mat))
        # Side quads
        for i in range(n):
            j = (i + 1) % n
            ed = _norm((b_pts[j][0] - b_pts[i][0],
                        b_pts[j][1] - b_pts[i][1],
                        b_pts[j][2] - b_pts[i][2]))
            nrm = _norm(_cross(ed, w))
            faces.append(self._plane_face(
                b_pts[i], nrm, ed,
                [(eb[i], True), (es[j], True), (et[i], False), (es[i], False)],
                mat,
            ))
        shell = self._add(f"CLOSED_SHELL('',({','.join(f'#{f}' for f in faces)}))")
        solid = self._add(f"MANIFOLD_SOLID_BREP('',#{shell})")
        self.solids.append(solid)

    def _cylinder(self, p0, p1, r: float, axis, ref, mat: str):
        vb_p = (p0[0] + r * ref[0], p0[1] + r * ref[1], p0[2] + r * ref[2])
        vt_p = (p1[0] + r * ref[0], p1[1] + r * ref[1], p1[2] + r * ref[2])
        vb = self._add(f"VERTEX_POINT('',#{self._pt(vb_p)})")
        vt = self._add(f"VERTEX_POINT('',#{self._pt(vt_p)})")

        c_bot = self._add(f"CIRCLE('',#{self._axis2(p0, axis, ref)},{_sf(r)})")
        c_top = self._add(f"CIRCLE('',#{self._axis2(p1, axis, ref)},{_sf(r)})")
        eb = self._add(f"EDGE_CURVE('',#{vb},#{vb},#{c_bot},.T.)")
        et = self._add(f"EDGE_CURVE('',#{vt},#{vt},#{c_top},.T.)")
        es = self._line_edge(vb, vt, vb_p, vt_p)

        # Bottom cap (-axis), top cap (+axis), and cylindrical wall
        f_bot = self._plane_face(p0, (-axis[0], -axis[1], -axis[2]), ref, [(eb, False)], mat)
        f_top = self._plane_face(p1, axis, ref, [(et, True)], mat)

        oes = [
            self._add(f"ORIENTED_EDGE('',*,*,#{eb},.T.)"),
            self._add(f"ORIENTED_EDGE('',*,*,#{es},.T.)"),
            self._add(f"ORIENTED_EDGE('',*,*,#{et},.F.)"),
            self._add(f"ORIENTED_EDGE('',*,*,#{es},.F.)"),
        ]
        loop = self._add(f"EDGE_LOOP('',({','.join(f'#{o}' for o in oes)}))")
        bound = self._add(f"FACE_OUTER_BOUND('',#{loop},.T.)")
        cyl = self._add(f"CYLINDRICAL_SURFACE('',#{self._axis2(p0, axis, ref)},{_sf(r)})")
        f_side = self._add(f"ADVANCED_FACE('',(#{bound}),#{cyl},.T.)")
        self.face_mats.append((f_side, mat))

        shell = self._add(f"CLOSED_SHELL('',(#{f_bot},#{f_side},#{f_top}))")
        solid = self._add(f"MANIFOLD_SOLID_BREP('',#{shell})")
        self.solids.append(solid)

    def box(self, x0, x1, y0, y1, z0, z1, mat):
        ax0, ax1 = min(x0, x1), max(x0, x1)
        ay0, ay1 = -max(y0, y1), -min(y0, y1)
        self._prism_uvw(
            [(ax0, ay0), (ax1, ay0), (ax1, ay1), (ax0, ay1)],
            z0, z1, (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), mat,
        )

    def cyl_z(self, x, y, z0, z1, r, mat):
        az0, az1 = min(z0, z1), max(z0, z1)
        self._cylinder((x, -y, az0), (x, -y, az1), r, (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), mat)

    def cyl_y(self, x, y0, y1, z, r, mat):
        ay0, ay1 = -max(y0, y1), -min(y0, y1)
        self._cylinder((x, ay0, z), (x, ay1, z), r, (0.0, 1.0, 0.0), (1.0, 0.0, 0.0), mat)

    def prism_z(self, pts_xy, z0, z1, mat):
        self._prism_uvw(
            [(x, -y) for x, y in pts_xy],
            z0, z1, (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), mat,
        )

    def prism_y(self, pts_xz, y0, y1, mat):
        # Right-handed basis: u=+Z, v=+X, w=+Y (STEP), so u x v = (0,0,1) x (1,0,0) = (0,1,0) = w
        self._prism_uvw(
            [(z, x) for x, z in pts_xz],
            -max(y0, y1), -min(y0, y1),
            (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), mat,
        )

    def write(self, path: Path):
        name = path.stem
        # Create one PRESENTATION_STYLE_ASSIGNMENT per used material
        mat_psa = {}
        for _fid, mat in self.face_mats:
            if mat not in mat_psa:
                d = MATS[mat][0]
                col = self._add(f"COLOUR_RGB('',{_sf(d[0])},{_sf(d[1])},{_sf(d[2])})")
                fc = self._add(f"FILL_AREA_STYLE_COLOUR('',#{col})")
                fas = self._add(f"FILL_AREA_STYLE('',(#{fc}))")
                ssfa = self._add(f"SURFACE_STYLE_FILL_AREA(#{fas})")
                sss = self._add(f"SURFACE_SIDE_STYLE('',(#{ssfa}))")
                ssu = self._add(f"SURFACE_STYLE_USAGE(.BOTH.,#{sss})")
                mat_psa[mat] = self._add(f"PRESENTATION_STYLE_ASSIGNMENT((#{ssu}))")
        styled = [self._add(f"STYLED_ITEM('color',(#{mat_psa[mat]}),#{fid})")
                  for fid, mat in self.face_mats]
        self._add(
            f"MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION('',"
            f"({','.join(f'#{s}' for s in styled)}),#15)"
        )
        solid_refs = ",".join(["#11"] + [f"#{s}" for s in self.solids])
        header = [
            "ISO-10303-21;",
            "HEADER;",
            f"FILE_DESCRIPTION(('model of {name}'),'2;1');",
            f"FILE_NAME('{path.name}','2026-01-01T00:00:00',('agent-tools'),(''),'gen_models.py','gen_models.py','');",
            "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));",
            "ENDSEC;",
            "DATA;",
            "#1=APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,#2);",
            "#2=APPLICATION_CONTEXT('core data for automotive mechanical design processes');",
            "#3=SHAPE_DEFINITION_REPRESENTATION(#4,#10);",
            "#4=PRODUCT_DEFINITION_SHAPE('','',#5);",
            "#5=PRODUCT_DEFINITION('design','',#6,#9);",
            "#6=PRODUCT_DEFINITION_FORMATION('','',#7);",
            f"#7=PRODUCT('{name}','{name}','',(#8));",
            "#8=PRODUCT_CONTEXT('',#2,'mechanical');",
            "#9=PRODUCT_DEFINITION_CONTEXT('part definition',#2,'design');",
            f"#10=ADVANCED_BREP_SHAPE_REPRESENTATION('',({solid_refs}),#15);",
            "#11=AXIS2_PLACEMENT_3D('',#12,#13,#14);",
            "#12=CARTESIAN_POINT('',(0.,0.,0.));",
            "#13=DIRECTION('',(0.,0.,1.));",
            "#14=DIRECTION('',(1.,0.,0.));",
            "#15=(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((#19))"
            "GLOBAL_UNIT_ASSIGNED_CONTEXT((#16,#17,#18))REPRESENTATION_CONTEXT('Context #1','3D'));",
            "#16=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));",
            "#17=(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.));",
            "#18=(NAMED_UNIT(*)SI_UNIT($,.STERADIAN.)SOLID_ANGLE_UNIT());",
            "#19=UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-07),#16,'distance_accuracy_value','confusion accuracy');",
            "#20=PRODUCT_RELATED_PRODUCT_CATEGORY('part',$,(#7));",
        ]
        text = "\n".join(header + self.entities + ["ENDSEC;", "END-ISO-10303-21;", ""])
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path.name} ({len(text)} bytes)")


class VrmlBuilder:
    """Dual VRML 2.0 + STEP AP214 builder; write(<name>.wrl) emits both .wrl and .step."""

    def __init__(self):
        self.nodes = []
        self._step = StepBuilder()

    def _app(self, mat):
        d, s, sh, amb = MATS[mat]
        return (
            f"appearance Appearance {{ material Material {{ "
            f"diffuseColor {d[0]:.3f} {d[1]:.3f} {d[2]:.3f} "
            f"specularColor {s[0]:.3f} {s[1]:.3f} {s[2]:.3f} "
            f"shininess {sh:.2f} ambientIntensity {amb:.2f} }} }}"
        )

    def box(self, x0, x1, y0, y1, z0, z1, mat):
        """Axis-aligned box in PCB mm coords (x0..x1, y0..y1, z0..z1)."""
        self._step.box(x0, x1, y0, y1, z0, z1, mat)
        cx = 0.5 * (x0 + x1) * SCALE
        cy = -0.5 * (y0 + y1) * SCALE
        cz = 0.5 * (z0 + z1) * SCALE
        sx = abs(x1 - x0) * SCALE
        sy = abs(y1 - y0) * SCALE
        sz = abs(z1 - z0) * SCALE
        self.nodes.append(
            f"Transform {{ translation {cx:.5f} {cy:.5f} {cz:.5f} children [\n"
            f"  Shape {{ {self._app(mat)} geometry Box {{ size {sx:.5f} {sy:.5f} {sz:.5f} }} }}\n"
            f"] }}"
        )

    def cyl_z(self, x, y, z0, z1, r, mat):
        """Vertical cylinder along Z in PCB mm coords."""
        self._step.cyl_z(x, y, z0, z1, r, mat)
        cx = x * SCALE
        cy = -y * SCALE
        cz = 0.5 * (z0 + z1) * SCALE
        h = abs(z1 - z0) * SCALE
        rs = r * SCALE
        self.nodes.append(
            f"Transform {{ translation {cx:.5f} {cy:.5f} {cz:.5f} rotation 1 0 0 1.5707963 children [\n"
            f"  Shape {{ {self._app(mat)} geometry Cylinder {{ radius {rs:.5f} height {h:.5f} }} }}\n"
            f"] }}"
        )

    def cyl_y(self, x, y0, y1, z, r, mat):
        """Horizontal cylinder along PCB Y in PCB mm coords."""
        self._step.cyl_y(x, y0, y1, z, r, mat)
        cx = x * SCALE
        cy = -0.5 * (y0 + y1) * SCALE
        cz = z * SCALE
        h = abs(y1 - y0) * SCALE
        rs = r * SCALE
        self.nodes.append(
            f"Transform {{ translation {cx:.5f} {cy:.5f} {cz:.5f} children [\n"
            f"  Shape {{ {self._app(mat)} geometry Cylinder {{ radius {rs:.5f} height {h:.5f} }} }}\n"
            f"] }}"
        )

    def prism_z(self, pts_xy, z0, z1, mat):
        """Extrude 2D polygon in PCB (x, y) from z0 to z1."""
        self._step.prism_z(pts_xy, z0, z1, mat)
        # Convert to VRML (vx, vy)
        vpts = [(x * SCALE, -y * SCALE) for x, y in pts_xy]
        # Ensure CCW in VRML XY plane (signed area > 0)
        area = sum(vpts[i][0] * vpts[(i + 1) % len(vpts)][1] -
                   vpts[(i + 1) % len(vpts)][0] * vpts[i][1] for i in range(len(vpts)))
        if area < 0:
            vpts.reverse()
        n = len(vpts)
        vz0, vz1 = min(z0, z1) * SCALE, max(z0, z1) * SCALE
        coords = []
        for vx, vy in vpts:
            coords.append(f"{vx:.5f} {vy:.5f} {vz0:.5f}")
        for vx, vy in vpts:
            coords.append(f"{vx:.5f} {vy:.5f} {vz1:.5f}")
        faces = []
        # Bottom face (CW from top = outward -Z)
        faces.append(" ".join(str(i) for i in range(n - 1, -1, -1)) + " -1")
        # Top face (CCW from top = outward +Z)
        faces.append(" ".join(str(n + i) for i in range(n)) + " -1")
        # Side quads
        for i in range(n):
            j = (i + 1) % n
            faces.append(f"{i} {j} {n + j} {n + i} -1")
        self.nodes.append(
            f"Shape {{ {self._app(mat)} geometry IndexedFaceSet {{ solid FALSE creaseAngle 0.5\n"
            f"  coord Coordinate {{ point [ {', '.join(coords)} ] }}\n"
            f"  coordIndex [ {', '.join(faces)} ]\n"
            f"}} }}"
        )

    def prism_y(self, pts_xz, y0, y1, mat):
        """Extrude 2D polygon in PCB (x, z) along PCB Y from y0 to y1."""
        self._step.prism_y(pts_xz, y0, y1, mat)
        # In VRML, PCB +X -> +X, PCB +Z -> +Z, PCB Y -> -Y
        vpts = [(x * SCALE, z * SCALE) for x, z in pts_xz]
        n = len(vpts)
        vy0, vy1 = -max(y0, y1) * SCALE, -min(y0, y1) * SCALE  # vy0 < vy1
        coords = []
        for vx, vz in vpts:
            coords.append(f"{vx:.5f} {vy0:.5f} {vz:.5f}")
        for vx, vz in vpts:
            coords.append(f"{vx:.5f} {vy1:.5f} {vz:.5f}")
        faces = []
        faces.append(" ".join(str(i) for i in range(n)) + " -1")
        faces.append(" ".join(str(n + i) for i in range(n - 1, -1, -1)) + " -1")
        for i in range(n):
            j = (i + 1) % n
            faces.append(f"{i} {n + i} {n + j} {j} -1")
        self.nodes.append(
            f"Shape {{ {self._app(mat)} geometry IndexedFaceSet {{ solid FALSE creaseAngle 0.5\n"
            f"  coord Coordinate {{ point [ {', '.join(coords)} ] }}\n"
            f"  coordIndex [ {', '.join(faces)} ]\n"
            f"}} }}"
        )

    def write(self, path: Path):
        text = "#VRML V2.0 utf8\n" + "\n".join(self.nodes) + "\n"
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path.name} ({len(text)} bytes)")
        self._step.write(path.with_suffix(".step"))


def gen_jst_vh_b6p():
    """JST B6P-VH: 6-pin 3.96mm vertical header, pads at x=0..19.80, y=0.
    F.Fab rect: x=[-1.95, 21.75], y=[-2.0, 4.8]. Locking wall on +Y side."""
    b = VrmlBuilder()
    # Base wafer
    b.box(-1.95, 21.75, -2.0, 4.8, 0.0, 3.2, "white")
    # Back locking wall (+Y side)
    b.box(-1.95, 21.75, 2.8, 4.8, 3.2, 10.5, "white")
    # Top locking lip projecting toward -Y
    b.box(-1.95, 21.75, 1.9, 2.9, 8.6, 10.5, "white")
    # Small side cheeks
    b.box(-1.95, -0.75, -1.6, 2.8, 3.2, 6.2, "white")
    b.box(20.55, 21.75, -1.6, 2.8, 3.2, 6.2, "white")
    # 6 square tin-plated pins (1.14 mm)
    for i in range(6):
        px = i * 3.96
        b.box(px - 0.57, px + 0.57, -0.57, 0.57, -3.2, 9.5, "tin")
    b.write(OUT / "JST_VH_B6P-VH_1x06_P3.96mm_Vertical.wrl")


def gen_molex_8981():
    """Molex 8981 right-angle 4-pin 5.08mm disk-drive header.
    Origin at center of pins (pin 1..4 at x=-7.62, -2.54, +2.54, +7.62, y=0).
    Mounting tabs at x=+-12.70, y=-5.08. Open mating face sits at y=-8.0 (board edge)."""
    b = VrmlBuilder()
    w, h, ch = 12.2, 7.8, 2.2
    y_front, y_back = -8.0, 2.2
    # Main chamfered housing body
    b.prism_y([(-w, 0.2), (w, 0.2), (w, h - ch), (w - ch, h), (-w + ch, h), (-w, h - ch)],
              y_front, y_back, "white")
    # Recessed dark interior cavity facing -Y (front mating opening)
    b.box(-w + 1.2, w - 1.2, y_front - 0.05, y_front + 6.5, 1.3, h - 1.3, "cavity")
    # Side mounting ears at x=+-12.70, y=-5.08
    for sx in (-1, 1):
        x_in = sx * w
        x_out = sx * 14.2
        b.box(min(x_in, x_out), max(x_in, x_out), -6.8, -3.4, 0.0, 2.4, "white")
        b.cyl_z(sx * 12.70, -5.08, -2.8, 0.2, 0.75, "white")
    # 4 round gold/brass pins: horizontal inside cavity + right-angle drop into PCB pads at y=0
    for px in (-7.62, -2.54, 2.54, 7.62):
        b.cyl_y(px, y_front + 0.8, 0.0, 4.0, 0.85, "gold")
        b.cyl_z(px, 0.0, -3.2, 4.0, 0.65, "gold")
    b.write(OUT / "Molex_8981_1x04_P5.08mm_Horizontal.wrl")


def gen_pololu_d24v90f5():
    """Pololu D24V90F5 step-down module (40.6 x 20.3 mm) mounted flat on 2x 4-pin 0.1" headers
    + 4 solid copper wire links with 5 mm air gap. Origin at module center (0, 0)."""
    b = VrmlBuilder()
    # 2x 4-pin 0.1" headers at x=+-15.24, y=-3.81..+3.81, z=0..5.0
    for hx in (-15.24, 15.24):
        b.box(hx - 1.27, hx + 1.27, -5.08, 5.08, 0.0, 2.5, "black")
        for iy in (-3.81, -1.27, 1.27, 3.81):
            b.box(hx - 0.32, hx + 0.32, iy - 0.32, iy + 0.32, -2.8, 7.2, "gold")
    # 4 solid copper wire links at x=+-17.76, y=+-2.54
    for lx in (-17.76, 17.76):
        for ly in (-2.54, 2.54):
            b.cyl_z(lx, ly, -2.8, 7.2, 0.65, "copper")
    # Module PCB (40.6 x 20.3 x 1.6 mm) at z=5.0..6.6
    b.box(-20.3, 20.3, -10.15, 10.15, 5.0, 6.6, "pcb_green")
    # Gold ring pads on top of module for the 4 large holes
    for lx in (-17.76, 17.76):
        for ly in (-2.54, 2.54):
            b.cyl_z(lx, ly, 6.55, 6.68, 1.35, "gold")
    # Big shielded power inductor (10 x 10 x 5.0 mm) near center-left (VOUT side)
    b.box(-9.0, 1.0, -5.5, 4.5, 6.6, 11.6, "dark_grey")
    # Main buck controller IC (QFN 5x5 mm) right of inductor
    b.box(3.5, 8.5, -3.0, 2.0, 6.6, 7.6, "black")
    # Output & input ceramic capacitor banks (1210 MLCCs)
    for cy in (-7.0, -4.0, -1.0, 2.0, 5.0):
        b.box(-13.2, -10.4, cy - 1.1, cy + 1.1, 6.6, 8.8, "mlcc")
    for cy in (-6.5, -3.5, -0.5, 2.5):
        b.box(10.2, 13.0, cy - 1.1, cy + 1.1, 6.6, 8.8, "mlcc")
    # FB / PG / EN 3-pin column pads near +Y (front) edge, VIN side
    for px in (4.0, 6.54, 9.08):
        b.cyl_z(px, 7.6, 6.55, 6.70, 0.8, "gold")
    b.write(OUT / "Pololu_D24V90F5_headers.wrl")


def gen_nano2_fuse():
    """Littelfuse NANO2 451/453 SMD ceramic fuse (6.10 x 2.69 x 2.69 mm), pads at x=+-2.46."""
    b = VrmlBuilder()
    # Ceramic center body
    b.box(-1.65, 1.65, -1.34, 1.34, 0.05, 2.69, "ceramic")
    # Silver tin end caps
    b.box(-3.05, -1.65, -1.36, 1.36, 0.0, 2.72, "silver")
    b.box(1.65, 3.05, -1.36, 1.36, 0.0, 2.72, "silver")
    b.write(OUT / "Fuse_Littelfuse-NANO2-451_453.wrl")


def _xt30_shroud_xz(x_neg, x_pos, z0, z1):
    """Return 2D (x, z) polygon for XT30 cross-section: flat on x_pos (+), beveled on x_neg (-)."""
    # Width = 10.2 mm centered at 0.5*(x_neg + x_pos)
    cx = 0.5 * (x_neg + x_pos)
    x0, x1 = cx - 5.1, cx + 5.1
    b = 1.4  # bevel on negative side
    if x_neg < x_pos:
        # Left side (x0) is negative (beveled)
        return [(x0 + b, z0), (x1, z0), (x1, z1), (x0 + b, z1), (x0, z1 - b), (x0, z0 + b)]
    else:
        # Right side (x1) is negative (beveled)
        return [(x0, z0), (x1 - b, z0), (x1, z0 + b), (x1, z1 - b), (x1 - b, z1), (x0, z1)]


def gen_xt30pw_m():
    """AMASS XT30PW-M right-angle male:
    pad 1 (-) at (0, 0), pad 2 (+) at (-5, 0), alignment posts at (-8, -10) and (3, -10).
    Body flush on PCB (z=0..5.2), nose facing -Y to y=-13.2."""
    b = VrmlBuilder()
    # Main yellow D-keyed shroud body (x=-7.6..+2.6, y=-13.2..-2.0, z=0..5.2)
    # Rear solid block (y=-5.5..-2.0)
    b.prism_y(_xt30_shroud_xz(0.0, -5.0, 0.0, 5.2), -5.5, -2.0, "yellow")
    # Front open hood (y=-13.2..-5.5) — outer walls + dark interior cavity
    b.prism_y(_xt30_shroud_xz(0.0, -5.0, 0.0, 5.2), -13.2, -5.5, "yellow")
    b.box(-6.7, 1.7, -13.25, -5.6, 0.85, 4.35, "cavity")
    # Side mounting ears at y=-10.0, x=-8.0 and x=+3.0
    b.box(-9.2, -7.5, -11.4, -8.6, 0.0, 3.0, "yellow")
    b.box(2.5, 4.2, -11.4, -8.6, 0.0, 3.0, "yellow")
    b.cyl_z(-8.0, -10.0, -2.2, 0.2, 0.45, "yellow")
    b.cyl_z(3.0, -10.0, -2.2, 0.2, 0.45, "yellow")
    # Two 2.0 mm gold bullet pins inside hood + rear L-pins into PCB pads (0,0) and (-5,0)
    for px in (0.0, -5.0):
        b.cyl_y(px, -11.8, 0.0, 2.6, 0.95, "gold")
        b.cyl_z(px, 0.0, -3.2, 2.6, 0.75, "gold")
    b.write(OUT / "AMASS_XT30PW-M_1x02_P2.50mm_Horizontal.wrl")


def gen_xt30pw_f():
    """AMASS XT30PW-F right-angle female:
    pad 1 (-) at (0, 0), pad 2 (+) at (+5, 0), alignment posts at (-3, -5) and (+8, -5).
    Body flush on PCB (z=0..5.2), nose facing -Y to y=-14.2."""
    b = VrmlBuilder()
    # Main yellow D-keyed body (x=-2.6..+7.6, y=-14.2..-2.0, z=0..5.2)
    b.prism_y(_xt30_shroud_xz(0.0, 5.0, 0.0, 5.2), -14.2, -2.0, "yellow")
    # Recessed mating sockets on front face (y=-14.25)
    for px in (0.0, 5.0):
        b.cyl_y(px, -14.26, -13.9, 2.6, 1.35, "gold")
        b.cyl_y(px, -14.28, -14.1, 2.6, 0.90, "cavity")
        # Rear L-pins into PCB pads (0,0) and (+5,0)
        b.cyl_y(px, -2.2, 0.0, 2.6, 0.80, "gold")
        b.cyl_z(px, 0.0, -3.2, 2.6, 0.75, "gold")
    # Side mounting ears at y=-5.0, x=-3.0 and x=+8.0
    b.box(-4.2, -2.5, -6.4, -3.6, 0.0, 3.0, "yellow")
    b.box(7.5, 9.2, -6.4, -3.6, 0.0, 3.0, "yellow")
    b.cyl_z(-3.0, -5.0, -2.2, 0.2, 0.45, "yellow")
    b.cyl_z(8.0, -5.0, -2.2, 0.2, 0.45, "yellow")
    b.write(OUT / "AMASS_XT30UPB-F_temp_unused.wrl") if False else None
    b.write(OUT / "AMASS_XT30PW-F_1x02_P2.50mm_Horizontal.wrl")


def gen_xt30upb_f():
    """AMASS XT30UPB-F vertical female:
    pad 1 (-) at (0, 0), pad 2 (+) at (+5, 0).
    Body centered at x=+2.5, y=0 (10.2 x 5.2 x 10.5 mm tall, vertical)."""
    b = VrmlBuilder()
    # D-keyed polygon in PCB (x, y): beveled on x=-2.6 (-), square on x=+7.6 (+)
    ch = 1.4
    pts_xy = [
        (-2.6 + ch, -2.6), (7.6, -2.6), (7.6, 2.6),
        (-2.6 + ch, 2.6), (-2.6, 2.6 - ch), (-2.6, -2.6 + ch),
    ]
    b.prism_z(pts_xy, 0.0, 10.5, "yellow")
    # Top socket rings + dark cavities + bottom PCB pins
    for px in (0.0, 5.0):
        b.cyl_z(px, 0.0, 10.2, 10.55, 1.35, "gold")
        b.cyl_z(px, 0.0, 10.45, 10.58, 0.90, "cavity")
        b.cyl_z(px, 0.0, -3.2, 0.2, 0.75, "gold")
    b.write(OUT / "AMASS_XT30UPB-F_1x02_P5.0mm_Vertical.wrl")


def gen_esp32_c6_d1_socket():
    """ESP32-C6 D1-mini module plugged into 2x 1x8 female sockets.
    Pads at x=+-11.43, y=-8.89..+8.89.
    Antenna overhangs -Y (y=-18.0..-12.0), USB-C faces +Y (y=+10..+17.5)."""
    b = VrmlBuilder()
    # 2x 1x8 black female headers (z=0..8.5) + gold pins
    for hx in (-11.43, 11.43):
        b.box(hx - 1.27, hx + 1.27, -10.16, 10.16, 0.0, 8.5, "black")
        # Male header black spacer on underside of module (z=8.5..11.0)
        b.box(hx - 1.27, hx + 1.27, -10.16, 10.16, 8.5, 11.0, "black")
        for i in range(8):
            py = -8.89 + i * 2.54
            b.box(hx - 0.32, hx + 0.32, py - 0.32, py + 0.32, -3.0, 13.0, "gold")
    # D1-mini blue PCB (25.4 x 34.4 x 1.6 mm) at z=11.0..12.6, y=-17.6..+16.8
    b.box(-12.7, 12.7, -17.6, 16.8, 11.0, 12.6, "pcb_blue")
    # Keepout / antenna zone lighter PCB + gold meander antenna trace (y=-17.4..-11.6)
    b.box(-9.0, 9.0, -17.4, -11.6, 12.55, 12.66, "dark_grey")
    for ax in (-7.0, -4.2, -1.4, 1.4, 4.2, 7.0):
        b.box(ax - 0.4, ax + 0.4, -16.8, -12.4, 12.62, 12.72, "gold")
    b.box(-7.4, 7.4, -16.9, -16.2, 12.62, 12.72, "gold")
    # ESP32-C6 metal RF shield can (12.0 x 13.0 x 2.8 mm) at y=-11.2..+1.8
    b.box(-6.0, 6.0, -11.2, 1.8, 12.6, 15.4, "silver")
    # USB-C metallic receptacle at +Y edge (y=+9.5..+17.2, z=12.6..15.8)
    b.box(-4.5, 4.5, 9.5, 17.2, 12.6, 15.8, "silver")
    b.box(-3.7, 3.7, 16.8, 17.25, 13.2, 15.2, "cavity")
    # AMS1117-3.3 SOT-223 regulator + Reset/Boot tactile buttons
    b.box(-8.5, -4.5, 4.0, 7.5, 12.6, 14.1, "black")
    b.box(-8.5, -5.5, 11.5, 14.5, 12.6, 14.2, "dark_grey")
    b.box(5.5, 8.5, 11.5, 14.5, 12.6, 14.2, "dark_grey")
    b.write(OUT / "ESP32_C6_D1_Socket.wrl")


def gen_rj45_rjhse538x_02():
    """Amphenol RJHSE538002 dual-port 1x2 right-angle shielded RJ45 jack (no LEDs).
    Footprint coords (rot=0): F.Fab x=[-4.75, 27.61], y=[-8.05, 7.80], height 13.5 mm,
    mating openings facing -Y at y=-8.05. Port A center x=3.55, Port B center x=19.30."""
    b = VrmlBuilder()
    # Outer metallic EMI shield housing
    b.box(-4.75, 27.61, -8.05, 7.80, 0.0, 13.5, "silver")
    # Black plastic rear face insert
    b.box(-4.45, 27.31, 6.8, 7.85, 0.2, 13.2, "black")
    # Two 8P8C modular jack cavities facing -Y (tab notch at top of each port)
    for cx in (3.55, 19.30):
        # Main plug cavity (11.8 x 8.4 mm)
        b.box(cx - 5.9, cx + 5.9, -8.10, 2.5, 2.0, 10.4, "cavity")
        # Latch keyway notch at top of cavity
        b.box(cx - 2.3, cx + 2.3, -8.10, 2.5, 10.4, 12.2, "cavity")
        # 8 gold spring contact fingers inside cavity
        for i in range(8):
            px = cx - 3.55 + i * 1.016
            b.box(px - 0.18, px + 0.18, -5.0, 1.5, 2.2, 3.0, "gold")
    # Shield ground legs at (-4.57, 0.89) and (27.43, 0.89) + plastic locating pegs
    for sx in (-4.57, 27.43):
        b.box(sx - 0.3, sx + 0.3, 0.3, 1.5, -3.2, 0.2, "silver")
    for px in (-2.79, 25.66):
        b.cyl_z(px, -2.54, -3.0, 0.2, 1.5, "black")
    b.write(OUT / "RJ45_Amphenol_RJHSE538X-02.wrl")


def main():
    gen_jst_vh_b6p()
    gen_molex_8981()
    gen_pololu_d24v90f5()
    gen_nano2_fuse()
    gen_xt30pw_m()
    gen_xt30pw_f()
    gen_xt30upb_f()
    gen_esp32_c6_d1_socket()
    gen_rj45_rjhse538x_02()


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Export a KiCad 9 PCB to a full-color, PBR-shaded binary glTF 2.0 (.glb) file.

KiCad 9's built-in `kicad-cli pcb export glb` uses OpenCASCADE's RWGltf_CafWriter,
which currently drops component materials (rendering all parts flat white) and cannot
load VRML (.wrl) models. Instead, this script exports full-color triangulated VRML 2.0
via `kicad-cli pcb export vrml --units m` (which includes copper, pads, translucent
soldermask, silkscreen, and both stock STEP and custom VRML 3D models with full colors)
and packs it into a compact, instanced, Y-up, origin-centered glTF 2.0 binary (.glb).

Usage:
    /usr/bin/python3 pcb2glb.py <board.kicad_pcb|board.wrl> <out.glb>
"""
import json
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np


_TOK_RE = re.compile(
    r'#[^\n]*'            # comment
    r'|"(?:[^"\\]|\\.)*"' # quoted string
    r'|[{}\[\]]'          # punctuation
    r'|[^\s,{}\[\]]+'     # word / number
)


def _tokenize(text: str):
    return [m.group(0) for m in _TOK_RE.finditer(text) if not m.group(0).startswith("#")]


class _VrmlParser:
    """Fast recursive-descent parser for KiCad-exported VRML 2.0."""

    def __init__(self, tokens):
        self.toks = tokens
        self.i = 0
        self.n = len(tokens)
        self.defs = {}

    def peek(self):
        return self.toks[self.i] if self.i < self.n else None

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def expect(self, val):
        t = self.next()
        if t != val:
            raise ValueError(f"Expected {val!r}, got {t!r} at token {self.i}")

    def parse_root(self):
        roots = []
        while self.i < self.n:
            node = self.parse_node()
            if node is not None:
                roots.append(node)
        return roots

    def parse_node(self):
        t = self.next()
        if t == "USE":
            name = self.next()
            return ("USE", name, self.defs[name])
        def_name = None
        if t == "DEF":
            def_name = self.next()
            ntype = self.next()
        else:
            ntype = t
        self.expect("{")
        fields = {}
        while self.peek() != "}":
            fname = self.next()
            fields[fname] = self.parse_field_value(ntype, fname)
        self.expect("}")
        node = (ntype, def_name, fields)
        if def_name is not None:
            self.defs[def_name] = node
        return node

    def parse_field_value(self, ntype, fname):
        p = self.peek()
        if fname == "children":
            if p == "[":
                self.next()
                items = []
                while self.peek() != "]":
                    items.append(self.parse_node())
                self.next()
                return items
            return [self.parse_node()]
        if fname in ("appearance", "material", "geometry", "coord", "normal"):
            return self.parse_node()
        if fname in ("point", "vector"):
            self.expect("[")
            start = self.i
            while self.toks[self.i] != "]":
                self.i += 1
            vals = self.toks[start:self.i]
            self.i += 1  # consume ']'
            return np.fromiter((float(x) for x in vals), dtype=np.float32, count=len(vals)).reshape(-1, 3)
        if fname == "coordIndex":
            self.expect("[")
            start = self.i
            while self.toks[self.i] != "]":
                self.i += 1
            vals = self.toks[start:self.i]
            self.i += 1
            return [int(x) for x in vals]
        if fname in ("translation", "center", "scale", "diffuseColor", "specularColor", "emissiveColor"):
            return (float(self.next()), float(self.next()), float(self.next()))
        if fname in ("rotation", "scaleOrientation"):
            return (float(self.next()), float(self.next()), float(self.next()), float(self.next()))
        if fname in ("ambientIntensity", "shininess", "transparency", "creaseAngle"):
            return float(self.next())
        if fname in ("normalPerVertex", "ccw", "solid", "convex"):
            return self.next() == "TRUE"
        # Generic fallback: skip bracketed list, nested node, or single token
        if p == "[":
            self.next()
            out = []
            while self.peek() != "]":
                out.append(self.next())
            self.next()
            return out
        return self.next()


def _axis_angle_to_mat4(ax, ay, az, angle):
    m = np.eye(4, dtype=np.float64)
    if abs(angle) < 1e-12:
        return m
    ln = math.sqrt(ax * ax + ay * ay + az * az)
    if ln < 1e-12:
        return m
    x, y, z = ax / ln, ay / ln, az / ln
    c = math.cos(angle)
    s = math.sin(angle)
    t = 1.0 - c
    m[0, 0] = t * x * x + c
    m[0, 1] = t * x * y - s * z
    m[0, 2] = t * x * z + s * y
    m[1, 0] = t * x * y + s * z
    m[1, 1] = t * y * y + c
    m[1, 2] = t * y * z - s * x
    m[2, 0] = t * x * z - s * y
    m[2, 1] = t * y * z + s * x
    m[2, 2] = t * z * z + c
    return m


def _axis_angle_to_quat(ax, ay, az, angle):
    if abs(angle) < 1e-12:
        return [0.0, 0.0, 0.0, 1.0]
    ln = math.sqrt(ax * ax + ay * ay + az * az)
    if ln < 1e-12:
        return [0.0, 0.0, 0.0, 1.0]
    half = 0.5 * angle
    s = math.sin(half) / ln
    return [ax * s, ay * s, az * s, math.cos(half)]


def _vrml_transform_mat4(fields):
    tx, ty, tz = fields.get("translation", (0.0, 0.0, 0.0))
    cx, cy, cz = fields.get("center", (0.0, 0.0, 0.0))
    rx, ry, rz, ra = fields.get("rotation", (0.0, 0.0, 1.0, 0.0))
    sx, sy, sz = fields.get("scale", (1.0, 1.0, 1.0))
    sox, soy, soz, soa = fields.get("scaleOrientation", (0.0, 0.0, 1.0, 0.0))

    T = np.eye(4, dtype=np.float64)
    T[:3, 3] = (tx + cx, ty + cy, tz + cz)
    R = _axis_angle_to_mat4(rx, ry, rz, ra)
    SR = _axis_angle_to_mat4(sox, soy, soz, soa)
    S = np.diag([sx, sy, sz, 1.0])
    C_inv = np.eye(4, dtype=np.float64)
    C_inv[:3, 3] = (-cx, -cy, -cz)
    return T @ R @ SR @ S @ SR.T @ C_inv


def _srgb_to_linear(c: float) -> float:
    c = max(0.0, min(1.0, float(c)))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _material_key(mat_fields):
    d = mat_fields.get("diffuseColor", (0.8, 0.8, 0.8))
    s = mat_fields.get("specularColor", (0.0, 0.0, 0.0))
    e = mat_fields.get("emissiveColor", (0.0, 0.0, 0.0))
    sh = mat_fields.get("shininess", 0.2)
    tr = mat_fields.get("transparency", 0.0)
    return (
        round(d[0], 4), round(d[1], 4), round(d[2], 4),
        round(s[0], 4), round(s[1], 4), round(s[2], 4),
        round(e[0], 4), round(e[1], 4), round(e[2], 4),
        round(sh, 3), round(tr, 3),
    )


def _vrml_mat_to_gltf(mkey, idx):
    dr, dg, db, sr, sg, sb, er, eg, eb, sh, tr = mkey
    alpha = max(0.0, min(1.0, 1.0 - tr))
    base = [_srgb_to_linear(dr), _srgb_to_linear(dg), _srgb_to_linear(db), alpha]
    spec_max = max(sr, sg, sb)
    is_metal = (sh >= 0.60 and spec_max >= 0.60 and tr < 0.01)
    if is_metal:
        metallic = 0.72
        roughness = max(0.22, min(0.45, 1.0 - sh * 0.72))
    else:
        metallic = 0.0
        roughness = max(0.35, min(0.85, 0.88 - sh * 0.55))
    mat = {
        "name": f"mat_{idx}",
        "pbrMetallicRoughness": {
            "baseColorFactor": [round(x, 5) for x in base],
            "metallicFactor": round(metallic, 3),
            "roughnessFactor": round(roughness, 3),
        },
        "doubleSided": True,
    }
    if tr > 0.005:
        mat["alphaMode"] = "BLEND"
    if max(er, eg, eb) > 0.001:
        mat["emissiveFactor"] = [round(_srgb_to_linear(er), 5),
                                 round(_srgb_to_linear(eg), 5),
                                 round(_srgb_to_linear(eb), 5)]
    return mat


def _triangulate_indices(coord_index):
    """Fan-triangulate VRML coordIndex (supports triangles and convex n-gons)."""
    tris = []
    face = []
    for idx in coord_index:
        if idx < 0:
            if len(face) == 3:
                tris.extend(face)
            elif len(face) > 3:
                v0 = face[0]
                for k in range(1, len(face) - 1):
                    tris.extend((v0, face[k], face[k + 1]))
            face.clear()
        else:
            face.append(idx)
    if len(face) >= 3:
        v0 = face[0]
        for k in range(1, len(face) - 1):
            tris.extend((v0, face[k], face[k + 1]))
    return np.asarray(tris, dtype=np.uint32)


def _resolve(node):
    while node is not None and node[0] == "USE":
        node = node[2]
    return node


def _extract_shape(shape_node):
    """Return (mkey, positions_f32[N,3], normals_f32[N,3], indices_u32[M]) or None."""
    shape = _resolve(shape_node)
    if not shape or shape[0] != "Shape":
        return None
    fields = shape[2]
    geom = _resolve(fields.get("geometry"))
    if not geom or geom[0] != "IndexedFaceSet":
        return None
    gfields = geom[2]
    coord = _resolve(gfields.get("coord"))
    if not coord or "point" not in coord[2]:
        return None
    pts = coord[2]["point"]
    if len(pts) == 0:
        return None
    idx = _triangulate_indices(gfields.get("coordIndex", []))
    if len(idx) == 0:
        return None

    norm_node = _resolve(gfields.get("normal"))
    if norm_node and "vector" in norm_node[2] and len(norm_node[2]["vector"]) == len(pts):
        nrm = norm_node[2]["vector"].copy()
        lens = np.linalg.norm(nrm, axis=1, keepdims=True)
        bad = lens[:, 0] < 1e-8
        nrm[~bad] /= lens[~bad]
        nrm[bad] = (0.0, 0.0, 1.0)
    else:
        # Compute flat/smooth vertex normals from triangle faces
        nrm = np.zeros_like(pts)
        tri_pts = pts[idx.reshape(-1, 3)]
        fn = np.cross(tri_pts[:, 1] - tri_pts[:, 0], tri_pts[:, 2] - tri_pts[:, 0])
        for c in range(3):
            np.add.at(nrm, idx[c::3], fn)
        lens = np.linalg.norm(nrm, axis=1, keepdims=True)
        bad = lens[:, 0] < 1e-8
        nrm[~bad] /= lens[~bad]
        nrm[bad] = (0.0, 0.0, 1.0)

    app = _resolve(fields.get("appearance"))
    mat_fields = {}
    if app and "material" in app[2]:
        mnode = _resolve(app[2]["material"])
        if mnode:
            mat_fields = mnode[2]
    return (_material_key(mat_fields), pts, nrm, idx)


def vrml_to_glb(wrl_path: Path, glb_path: Path):
    tokens = _tokenize(wrl_path.read_text(encoding="utf-8", errors="replace"))
    roots = _VrmlParser(tokens).parse_root()

    materials = []
    mat_index = {}

    def get_mat(mkey):
        idx = mat_index.get(mkey)
        if idx is None:
            idx = len(materials)
            mat_index[mkey] = idx
            materials.append(_vrml_mat_to_gltf(mkey, idx))
        return idx

    # Binary buffer builder (4-byte aligned chunks)
    bin_chunks = []
    bin_len = 0
    buffer_views = []
    accessors = []

    def add_accessor(arr: np.ndarray, comp_type: int, acc_type: str, target: int, with_minmax=False):
        nonlocal bin_len
        raw = np.ascontiguousarray(arr).tobytes()
        pad = (-bin_len) & 3
        if pad:
            bin_chunks.append(b"\x00" * pad)
            bin_len += pad
        bv_idx = len(buffer_views)
        buffer_views.append({
            "buffer": 0,
            "byteOffset": bin_len,
            "byteLength": len(raw),
            "target": target,
        })
        bin_chunks.append(raw)
        bin_len += len(raw)
        acc = {
            "bufferView": bv_idx,
            "componentType": comp_type,
            "count": int(arr.shape[0]),
            "type": acc_type,
        }
        if with_minmax:
            acc["min"] = [float(x) for x in arr.min(axis=0)]
            acc["max"] = [float(x) for x in arr.max(axis=0)]
        acc_idx = len(accessors)
        accessors.append(acc)
        return acc_idx

    meshes = []
    # Cache compiled glTF mesh index + local bbox per DEF Transform (for USE instancing!)
    mesh_cache = {}
    nodes = []
    world_min = np.array([math.inf, math.inf, math.inf], dtype=np.float64)
    world_max = np.array([-math.inf, -math.inf, -math.inf], dtype=np.float64)

    def build_mesh_from_shapes(shapes, name):
        by_mat = {}
        for sh in shapes:
            parsed = _extract_shape(sh)
            if parsed is None:
                continue
            mkey, pts, nrm, idx = parsed
            by_mat.setdefault(get_mat(mkey), []).append((pts, nrm, idx))
        if not by_mat:
            return None, None
        prims = []
        bmin = np.array([math.inf, math.inf, math.inf], dtype=np.float64)
        bmax = np.array([-math.inf, -math.inf, -math.inf], dtype=np.float64)
        for midx, parts in by_mat.items():
            pts_list, nrm_list, idx_list = [], [], []
            voff = 0
            for pts, nrm, idx in parts:
                pts_list.append(pts)
                nrm_list.append(nrm)
                idx_list.append(idx + voff)
                voff += len(pts)
            all_pts = np.concatenate(pts_list, axis=0).astype(np.float32, copy=False)
            all_nrm = np.concatenate(nrm_list, axis=0).astype(np.float32, copy=False)
            all_idx = np.concatenate(idx_list, axis=0)
            bmin = np.minimum(bmin, all_pts.min(axis=0))
            bmax = np.maximum(bmax, all_pts.max(axis=0))

            pos_acc = add_accessor(all_pts, 5126, "VEC3", 34962, with_minmax=True)
            nrm_acc = add_accessor(all_nrm, 5126, "VEC3", 34962, with_minmax=False)
            if len(all_pts) <= 65535:
                idx_acc = add_accessor(all_idx.astype(np.uint16), 5123, "SCALAR", 34963)
            else:
                idx_acc = add_accessor(all_idx.astype(np.uint32), 5125, "SCALAR", 34963)
            prims.append({
                "attributes": {"POSITION": pos_acc, "NORMAL": nrm_acc},
                "indices": idx_acc,
                "material": midx,
                "mode": 4,
            })
        mesh_idx = len(meshes)
        meshes.append({"name": name or f"mesh_{mesh_idx}", "primitives": prims})
        return mesh_idx, (bmin, bmax)

    def update_world_bounds(bbox, M):
        nonlocal world_min, world_max
        bmin, bmax = bbox
        corners = np.array([
            [x, y, z, 1.0]
            for x in (bmin[0], bmax[0])
            for y in (bmin[1], bmax[1])
            for z in (bmin[2], bmax[2])
        ], dtype=np.float64)
        wc = (corners @ M.T)[:, :3]
        world_min = np.minimum(world_min, wc.min(axis=0))
        world_max = np.maximum(world_max, wc.max(axis=0))

    def build_node(vnode, parent_M):
        is_use = vnode[0] == "USE"
        target = _resolve(vnode)
        if not target:
            return None
        ntype, def_name, fields = target
        if ntype == "Shape":
            mesh_idx, bbox = build_mesh_from_shapes([target], def_name)
            if mesh_idx is None:
                return None
            update_world_bounds(bbox, parent_M)
            nid = len(nodes)
            nodes.append({"mesh": mesh_idx})
            return nid
        if ntype != "Transform":
            return None

        local_M = _vrml_transform_mat4(fields)
        cur_M = parent_M @ local_M

        direct_shapes = []
        child_txfms = []
        for ch in fields.get("children", []):
            r = _resolve(ch)
            if r and r[0] == "Shape":
                direct_shapes.append(ch)
            elif r and r[0] == "Transform":
                child_txfms.append(ch)

        mesh_idx = None
        if direct_shapes:
            if def_name and def_name in mesh_cache:
                mesh_idx, bbox = mesh_cache[def_name]
            else:
                mesh_idx, bbox = build_mesh_from_shapes(direct_shapes, def_name)
                if def_name:
                    mesh_cache[def_name] = (mesh_idx, bbox)
            if bbox is not None:
                update_world_bounds(bbox, cur_M)

        child_ids = []
        for ch in child_txfms:
            cid = build_node(ch, cur_M)
            if cid is not None:
                child_ids.append(cid)

        if mesh_idx is None and not child_ids:
            return None

        gnode = {}
        if def_name and not is_use:
            gnode["name"] = def_name
        if mesh_idx is not None:
            gnode["mesh"] = mesh_idx
        if child_ids:
            gnode["children"] = child_ids

        # Encode transform compactly with TRS when center==0 and scaleOrientation==id
        cx, cy, cz = fields.get("center", (0.0, 0.0, 0.0))
        _, _, _, soa = fields.get("scaleOrientation", (0.0, 0.0, 1.0, 0.0))
        if max(abs(cx), abs(cy), abs(cz), abs(soa)) < 1e-9:
            t = fields.get("translation", (0.0, 0.0, 0.0))
            r = fields.get("rotation", (0.0, 0.0, 1.0, 0.0))
            s = fields.get("scale", (1.0, 1.0, 1.0))
            if max(abs(x) for x in t) > 1e-12:
                gnode["translation"] = [float(x) for x in t]
            if abs(r[3]) > 1e-12:
                gnode["rotation"] = [float(x) for x in _axis_angle_to_quat(*r)]
            if max(abs(x - 1.0) for x in s) > 1e-12:
                gnode["scale"] = [float(x) for x in s]
        else:
            gnode["matrix"] = [float(x) for x in local_M.T.reshape(-1)]

        nid = len(nodes)
        nodes.append(gnode)
        return nid

    ident = np.eye(4, dtype=np.float64)
    root_children = []
    for rn in roots:
        nid = build_node(rn, ident)
        if nid is not None:
            root_children.append(nid)

    # Center the board at origin and rotate KiCad Z-up -> glTF Y-up (-90 deg around X)
    center = 0.5 * (world_min + world_max) if np.all(np.isfinite(world_min)) else np.zeros(3)
    center_node_idx = len(nodes)
    nodes.append({
        "name": "pcb_centered",
        "translation": [float(-center[0]), float(-center[1]), float(-center[2])],
        "children": root_children,
    })
    root_node_idx = len(nodes)
    s2 = math.sqrt(0.5)
    nodes.append({
        "name": glb_path.stem,
        "rotation": [-s2, 0.0, 0.0, s2],
        "children": [center_node_idx],
    })

    # Pad binary buffer to 4-byte boundary
    pad = (-bin_len) & 3
    if pad:
        bin_chunks.append(b"\x00" * pad)
        bin_len += pad
    bin_data = b"".join(bin_chunks)

    gltf = {
        "asset": {"version": "2.0", "generator": "agent-tools/pcbtools/pcb2glb.py"},
        "scene": 0,
        "scenes": [{"name": glb_path.stem, "nodes": [root_node_idx]}],
        "nodes": nodes,
        "meshes": meshes,
        "materials": materials,
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [{"byteLength": bin_len}],
    }
    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    jpad = (-len(json_bytes)) & 3
    if jpad:
        json_bytes += b" " * jpad

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_data)
    glb_path.parent.mkdir(parents=True, exist_ok=True)
    with open(glb_path, "wb") as f:
        f.write(struct.pack("<4sII", b"glTF", 2, total_len))
        f.write(struct.pack("<II", len(json_bytes), 0x4E4F534A))  # JSON
        f.write(json_bytes)
        f.write(struct.pack("<II", len(bin_data), 0x004E4942))    # BIN
        f.write(bin_data)


def export_pcb_glb(pcb_path: Path, glb_path: Path) -> bool:
    """Export a .kicad_pcb to full-color .glb. Returns False if stock 3D models are missing."""
    models_dir = os.environ.get("KICAD9_3DMODEL_DIR", "/usr/share/kicad/3dmodels")
    if not Path(models_dir).is_dir():
        print(f"warning: skipping GLB export ({models_dir} not found; install kicad-packages3d)",
              file=sys.stderr)
        return False
    with tempfile.TemporaryDirectory() as tmp:
        wrl = Path(tmp) / f"{pcb_path.stem}.wrl"
        subprocess.run(
            ["kicad-cli", "pcb", "export", "vrml", "--units", "m", "-f", "-o", str(wrl), str(pcb_path)],
            check=True, capture_output=True, text=True,
        )
        vrml_to_glb(wrl, glb_path)
    print(f"wrote {glb_path} ({glb_path.stat().st_size / 1e6:.2f} MB)")
    return True


def main():
    args = sys.argv[1:]
    optional = False
    if "--optional" in args:
        optional = True
        args.remove("--optional")
    if len(args) != 2:
        sys.exit(f"usage: {sys.argv[0]} [--optional] <board.kicad_pcb|board.wrl> <out.glb>")
    src, dst = Path(args[0]), Path(args[1])
    if src.suffix.lower() == ".wrl":
        vrml_to_glb(src, dst)
        print(f"wrote {dst} ({dst.stat().st_size / 1e6:.2f} MB)")
    else:
        if not export_pcb_glb(src, dst) and not optional:
            sys.exit(1)


if __name__ == "__main__":
    main()

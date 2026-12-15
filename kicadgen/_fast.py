"""ctypes wrapper around _astar_fast.c (auto-compiled with gcc -O3)."""
import ctypes
import subprocess
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
SRC = HERE / "_astar_fast.c"
SO = HERE / "_astar_fast.so"


class CShape(ctypes.Structure):
    _fields_ = [
        ("kind", ctypes.c_int32),
        ("layer_mask", ctypes.c_int32),
        ("p0", ctypes.c_float),
        ("p1", ctypes.c_float),
        ("p2", ctypes.c_float),
        ("p3", ctypes.c_float),
        ("p4", ctypes.c_float),
    ]


_lib = None
_tried = False


def get_lib():
    global _lib, _tried
    if _tried:
        return _lib
    _tried = True
    if not SRC.exists():
        return None
    if not SO.exists() or SO.stat().st_mtime < SRC.stat().st_mtime:
        try:
            subprocess.run(
                ["gcc", "-O3", "-shared", "-fPIC", "-o", str(SO), str(SRC), "-lm"],
                check=True, capture_output=True, text=True,
            )
        except (OSError, subprocess.CalledProcessError):
            return None
    try:
        lib = ctypes.CDLL(str(SO))
    except OSError:
        return None

    u8p = ctypes.POINTER(ctypes.c_uint8)
    i32p = ctypes.POINTER(ctypes.c_int32)
    f32p = ctypes.POINTER(ctypes.c_float)

    lib.rasterize_shapes.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_float, ctypes.c_float,
        ctypes.POINTER(CShape), ctypes.c_int, u8p, u8p,
    ]
    lib.rasterize_shapes.restype = None

    lib.compute_octile_h.argtypes = [
        ctypes.c_int, ctypes.c_int, i32p, ctypes.c_int, ctypes.c_float, f32p,
    ]
    lib.compute_octile_h.restype = None

    lib.astar_search.argtypes = [
        ctypes.c_int, ctypes.c_int,
        u8p, u8p, u8p, u8p, u8p, f32p,
        i32p, ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_int,
        i32p, ctypes.c_int, i32p,
    ]
    lib.astar_search.restype = ctypes.c_int
    _lib = lib
    return _lib


def rasterize_shapes(nx, ny, grid, r, shapes_buf, nshapes, bl0, bl1):
    lib = get_lib()
    lib.rasterize_shapes(
        nx, ny, float(grid), float(r),
        shapes_buf, nshapes,
        bl0.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
        bl1.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
    )


def compute_octile_h(nx, ny, tpts_i32, hw):
    lib = get_lib()
    H = np.empty((ny, nx), dtype=np.float32)
    lib.compute_octile_h(
        nx, ny,
        tpts_i32.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),
        len(tpts_i32),
        float(hw),
        H.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
    )
    return H


def astar_search(nx, ny, bl0, bl1, vblock, via_near, tmask, H, srcs_i32, via_ok, win, max_exp=1500000):
    lib = get_lib()
    x0, x1, y0, y1 = win if win else (0, nx, 0, ny)
    x0, x1 = max(0, x0), min(nx, x1)
    y0, y1 = max(0, y0), min(ny, y1)
    max_path = 65536
    out_path = np.empty((max_path, 3), dtype=np.int32)
    out_exp = ctypes.c_int32(0)
    h_ptr = H.ctypes.data_as(ctypes.POINTER(ctypes.c_float)) if H is not None else ctypes.POINTER(ctypes.c_float)()
    u8p = ctypes.POINTER(ctypes.c_uint8)
    plen = lib.astar_search(
        nx, ny,
        bl0.ctypes.data_as(u8p),
        bl1.ctypes.data_as(u8p),
        vblock.ctypes.data_as(u8p),
        via_near.ctypes.data_as(u8p),
        tmask.ctypes.data_as(u8p),
        h_ptr,
        srcs_i32.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),
        len(srcs_i32),
        1 if via_ok else 0,
        x0, x1, y0, y1,
        max_exp,
        out_path.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),
        max_path,
        ctypes.byref(out_exp),
    )
    if plen <= 0:
        return None, out_exp.value
    return [tuple(int(v) for v in row) for row in out_path[:plen]], out_exp.value

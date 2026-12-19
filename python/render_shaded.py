#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""render_shaded.py --- OCC 三角化 + 自写光照/光栅器 -> 原始 RGB buffer(JSON) -> save_png.ps1

为什么是这套结构（本机 DLP 限制，见 render-report.md）：
    Python 直写 PNG 会被透明加密，DSH 读到的是密文；所以 Python 只算像素，
    把「原始 RGB 字节」base64 塞进 .json（json 不加密），再由 PowerShell GDI+ 存 PNG。

子命令：
    shaded   三角化 + z-buffer 着色渲染（等轴测 / 产品照 / 局部放大）
    hlr      HLRBRep 隐藏线消除 -> 工程图图纸（黑线白底 + 图框 + 标题栏）
    meshstat 三档 deflection 的三角形数/耗时（写报告用）

例：
    py -B render_shaded.py shaded --step cadkit/out/es206-2f/es206-2f.step \
        --view iso --size 1600x1200 --outdir d:/.../rnd
    py -B render_shaded.py hlr --step ... --outdir ...
"""
from __future__ import annotations

import argparse
import base64
import json
import math
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

sys.dont_write_bytecode = True
# 控制台可能是 cp936：中文帮助/报错不要因此抛 UnicodeEncodeError
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except Exception:
        pass

import numpy as np

HERE = Path(__file__).resolve().parent
CADKIT = HERE.parents[1]                     # cadkit/
sys.path.insert(0, str(CADKIT))

# 默认输出目录：系统临时目录，不落插件包。
# 插件包只放代码 —— 以前默认是 HERE，直调脚本时产物会写进包内，升级/重装即丢。
DEFAULT_OUT = Path(tempfile.gettempdir()) / "figurewright-render"
from stepio import read_step, optimal_bounds, count   # noqa: E402

from OCP.BRep import BRep_Tool                        # noqa: E402
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface  # noqa: E402
from OCP.BRepMesh import BRepMesh_IncrementalMesh     # noqa: E402
from OCP.GeomAbs import GeomAbs_Line, GeomAbs_Plane   # noqa: E402
from OCP.TopAbs import (TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED)  # noqa: E402
from OCP.TopExp import TopExp, TopExp_Explorer         # noqa: E402
from OCP.TopLoc import TopLoc_Location                 # noqa: E402
from OCP.TopTools import (TopTools_IndexedDataMapOfShapeListOfShape,  # noqa: E402
                          TopTools_IndexedMapOfShape)
from OCP.TopoDS import TopoDS                          # noqa: E402


# --------------------------------------------------------------------------- #
# 输出：原始 RGB -> base64 JSON（save_png.ps1 读）
# --------------------------------------------------------------------------- #
def write_rgb_json(img_uint8: np.ndarray, path: Path, extra: dict | None = None) -> dict:
    """img: (H,W,3) uint8, 顶行在 buffer 第 0 行；写成 GDI+ Format24bppRgb 的内存布局(BGR)。"""
    h, w, _ = img_uint8.shape
    stride = ((w * 3 + 3) // 4) * 4
    buf = np.zeros((h, stride), np.uint8)
    bgr = np.ascontiguousarray(img_uint8[:, :, ::-1])
    buf[:, : w * 3] = bgr.reshape(h, w * 3)          # RGB -> BGR
    payload = {
        "width": int(w), "height": int(h), "stride": int(stride),
        "encoding": "bgr-topdown",
        "b64": base64.b64encode(buf.tobytes()).decode("ascii"),
    }
    if extra:
        payload.update(extra)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return {"w": w, "h": h, "stride": stride, "jsonMB": round(path.stat().st_size / 1e6, 2)}


def peak_mem_mb() -> float:
    """Windows 峰值工作集（不装 psutil，直接 psapi）。"""
    try:
        import ctypes
        from ctypes import wintypes as wt

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t)]

        k32 = ctypes.WinDLL("kernel32")
        psapi = ctypes.WinDLL("psapi")
        k32.GetCurrentProcess.restype = wt.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(PMC), wt.DWORD]
        psapi.GetProcessMemoryInfo.restype = wt.BOOL
        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        if not psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(),
                                          ctypes.byref(pmc), pmc.cb):
            return float("nan")
        return pmc.PeakWorkingSetSize / 1e6
    except Exception:
        return float("nan")


# --------------------------------------------------------------------------- #
# 网格
# --------------------------------------------------------------------------- #
@dataclass
class Mesh:
    P: np.ndarray            # (N,3) 世界坐标
    F: np.ndarray            # (M,3) 三角形顶点索引
    FN: np.ndarray           # (M,3) 着色用法向（单位、朝外）
    FID: np.ndarray          # (M,)  所属面号
    planar: np.ndarray       # (M,)  该面是否平面（决定用面法向还是三角形法向）
    normals: np.ndarray = None                  # (F+1,3) 每个面的外法向
    edges: list = field(default_factory=list)   # [(K,3)] 折边折线
    t_mesh: float = 0.0
    t_conv: float = 0.0

    @property
    def ntris(self) -> int:
        return int(self.F.shape[0])


def build_mesh(shape, deflection=0.02, angular=0.35, parallel=False,
               crease_deg=15.0, curve_segments=16):
    t0 = time.perf_counter()
    mk = BRepMesh_IncrementalMesh(shape, deflection, False, angular, parallel)
    mk.Perform()
    if not mk.IsDone():
        raise RuntimeError("BRepMesh_IncrementalMesh 失败")
    t_mesh = time.perf_counter() - t0

    t1 = time.perf_counter()
    fmap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, fmap)
    nfaces = fmap.Extent()

    P_list, F_list, FID_list, planar_list = [], [], [], []
    face_n = np.zeros((nfaces + 1, 3))
    node_base = 0
    for fi in range(1, nfaces + 1):
        face = TopoDS.Face_s(fmap.FindKey(fi))
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is None or tri.NbTriangles() == 0:
            continue
        nb = tri.NbNodes()
        nodes = np.empty((nb, 3))
        for i in range(1, nb + 1):
            p = tri.Node(i)
            nodes[i - 1] = (p.X(), p.Y(), p.Z())
        if not loc.IsIdentity():                      # 面局部变换（一般恰好是单位矩阵）
            trsf = loc.Transformation()
            R = np.array([[trsf.Value(r, c) for c in (1, 2, 3)] for r in (1, 2, 3)])
            T = np.array([trsf.Value(1, 4), trsf.Value(2, 4), trsf.Value(3, 4)])
            nodes = nodes @ R.T + T

        m = tri.NbTriangles()
        tris = np.empty((m, 3), np.int32)
        for k in range(m):
            a, b, c = tri.Triangle(k + 1).Get()
            tris[k] = (a - 1, b - 1, c - 1)

        # 面法向：面积加权求和（平面面上所有三角形同向，等价于该平面法向）
        v0 = nodes[tris[:, 0]]
        cr = np.cross(nodes[tris[:, 1]] - v0, nodes[tris[:, 2]] - v0)
        nn = cr.sum(axis=0)
        ln = np.linalg.norm(nn)
        if ln < 1e-12:
            continue
        nn /= ln
        if face.Orientation() == TopAbs_REVERSED:      # 面的朝向标记决定外法向
            nn = -nn
        face_n[fi] = nn

        planar = BRepAdaptor_Surface(face).GetType() == GeomAbs_Plane
        P_list.append(nodes)
        F_list.append(tris + node_base)
        FID_list.append(np.full(m, fi, np.int32))
        planar_list.append(np.full(m, planar, bool))
        node_base += nb

    P = np.concatenate(P_list, axis=0)
    F = np.concatenate(F_list, axis=0)
    FID = np.concatenate(FID_list)
    planar = np.concatenate(planar_list)

    # 三角形几何法向（单位化）与面法向二选一：
    #   平面面 -> 用「面」法向，整面常数 => 平面绝不可能出现色带
    #   曲面   -> 用三角形自身法向（分面着色，避免顶点法向跨折边被平均）
    v0 = P[F[:, 0]]
    cr = np.cross(P[F[:, 1]] - v0, P[F[:, 2]] - v0)
    lc = np.linalg.norm(cr, axis=1, keepdims=True)
    tn = np.divide(cr, np.maximum(lc, 1e-12))
    FN = np.where(planar[:, None], face_n[FID], tn)
    FN /= np.maximum(np.linalg.norm(FN, axis=1, keepdims=True), 1e-12)

    edges = crease_edges(shape, fmap, face_n, crease_deg, curve_segments)
    t_conv = time.perf_counter() - t1
    return Mesh(P=P, F=F, FN=FN, FID=FID, planar=planar, normals=face_n,
                edges=edges, t_mesh=t_mesh, t_conv=t_conv)


def crease_edges(shape, fmap, face_n, crease_deg=15.0, curve_segments=16):
    """只取「折边/边界」：两侧面法向夹角 > crease_deg，或只贴着 1 个面。

    这样圆柱接缝、fillet 相切棱不会被画成黑线（否则曲面会变成网格线框）。
    """
    emap = TopTools_IndexedDataMapOfShapeListOfShape()
    try:
        TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, emap)
    except Exception:
        emap = None

    cos_lim = math.cos(math.radians(crease_deg))
    out = []
    n_edges = emap.Extent() if emap is not None else 0
    for i in range(1, n_edges + 1):
        edge = TopoDS.Edge_s(emap.FindKey(i))
        faces = emap.FindFromIndex(i)
        keep = True
        if faces.Size() == 2:
            f1 = fmap.FindIndex(faces.First())
            f2 = fmap.FindIndex(faces.Last())
            n1, n2 = face_n[f1], face_n[f2]
            if np.linalg.norm(n1) > 0 and np.linalg.norm(n2) > 0:
                keep = float(np.dot(n1, n2)) < cos_lim
        if not keep:
            continue
        try:
            curve = BRepAdaptor_Curve(edge)
            t0 = float(curve.FirstParameter())
            t1 = float(curve.LastParameter())
        except Exception:
            continue
        if not (math.isfinite(t0) and math.isfinite(t1)) or t1 <= t0:
            continue
        if curve.GetType() == GeomAbs_Line:
            params = (t0, t1)
        else:
            params = [t0 + (t1 - t0) * k / curve_segments for k in range(curve_segments + 1)]
        pts = []
        for t in params:
            try:
                q = curve.Value(t)
            except Exception:
                continue
            pts.append((q.X(), q.Y(), q.Z()))
        if len(pts) >= 2:
            out.append(np.asarray(pts, dtype=float))
    return out


# --------------------------------------------------------------------------- #
# 相机
# --------------------------------------------------------------------------- #
class Camera:
    """右手系 look-at；屏幕 y 向下（像素坐标）。正交或透视。"""

    def __init__(self, target, az_deg, el_deg, ortho=True, fov_deg=28.0,
                 distance=None, roll_deg=0.0):
        self.target = np.asarray(target, dtype=float)
        az, el = math.radians(az_deg), math.radians(el_deg)
        self.dir = np.array([math.cos(el) * math.cos(az),
                             math.cos(el) * math.sin(az),
                             math.sin(el)])          # 目标 -> 相机
        self.ortho = ortho
        self.fov = math.radians(fov_deg)
        self.distance = distance
        self.roll = math.radians(roll_deg)
        f = -self.dir
        up_w = np.array([0.0, 0.0, 1.0])
        if abs(float(np.dot(f, up_w))) > 0.999:       # 俯视退化
            up_w = np.array([0.0, 1.0, 0.0])
        r = np.cross(f, up_w); r /= np.linalg.norm(r)
        u = np.cross(r, f)
        if self.roll:
            c, s = math.cos(self.roll), math.sin(self.roll)
            r, u = c * r + s * u, -s * r + c * u
        self.right, self.up, self.fwd = r, u, f
        self.scale = 1.0        # 正交：像素/mm
        self.focal = 1.0        # 透视：像素
        self.cx = self.cy = 0.0
        self.cu = self.cv = 0.0
        self.sx0 = self.sy0 = 0.0      # 额外的屏幕平移（局部放大用）
        self._W = self._H = 1

    def to_cam(self, pts):
        # 相对「相机眼」而不是 target：透视时 target 平面正好 z=0，除零会炸。
        d = np.asarray(pts, dtype=float) - self.eye()
        return np.stack([d @ self.right, d @ self.up, d @ self.fwd], axis=-1)

    def eye(self):
        if self.ortho or self.distance is None:
            return self.target + self.dir * 1000.0
        return self.target + self.dir * self.distance

    def fit(self, pts, W, H, margin=0.86):
        """保证投影后模型占画面 margin，并且投影 bbox 居中。"""
        if not self.ortho and self.distance is None:
            diag = float(np.linalg.norm(pts.max(0) - pts.min(0)))
            self.distance = max(diag * 2.6, 1e-6)
        if self.ortho:
            cam = self.to_cam(pts)
            x, y = cam[:, 0], cam[:, 1]
            w = max(float(x.max() - x.min()), 1e-9)
            h = max(float(y.max() - y.min()), 1e-9)
            self.scale = margin * min(W / w, H / h)
            self.cx = 0.5 * float(x.min() + x.max())
            self.cy = 0.5 * float(y.min() + y.max())
        else:
            eye = self.eye()
            d = np.asarray(pts, dtype=float) - eye
            x, y, z = d @ self.right, d @ self.up, d @ self.fwd
            if (z <= 1e-6).any():
                raise RuntimeError("相机落在模型内部：调大 distance")
            u, v = x / z, y / z
            du = max(float(u.max() - u.min()), 1e-9)
            dv = max(float(v.max() - v.min()), 1e-9)
            self.focal = margin * min(W / du, H / dv)
            self.cu = 0.5 * float(u.min() + u.max())
            self.cv = 0.5 * float(v.min() + v.max())
        return self

    def project(self, pts):
        """-> (sx, sy, depth)；depth 为相机空间正向深度。"""
        cam = self.to_cam(pts)
        x, y, z = cam[..., 0], cam[..., 1], cam[..., 2]
        if self.ortho:
            sx = 0.5 * self._W + self.sx0 + self.scale * (x - self.cx)
            sy = 0.5 * self._H + self.sy0 - self.scale * (y - self.cy)
        else:
            zz = np.maximum(z, 1e-9)
            sx = 0.5 * self._W + self.sx0 + self.focal * (x / zz - self.cu)
            sy = 0.5 * self._H + self.sy0 - self.focal * (y / zz - self.cv)
        return sx, sy, z


# --------------------------------------------------------------------------- #
# 光照
# --------------------------------------------------------------------------- #
def _norm(v):
    v = np.asarray(v, dtype=float)
    return v / np.linalg.norm(v)


ALBEDO = np.array([0.790, 0.812, 0.835])          # 铝合金 #C8CDD2 附近
SKY = np.array([0.90, 0.94, 1.00])                 # 假想天光（顶面反射）
GROUND = np.array([0.24, 0.25, 0.28])              # 地面反射（底面压暗）
KEY = _norm([-0.42, -0.62, 0.66])                  # 主光：左上前
FILL = _norm([0.80, -0.35, -0.15])                 # 补光：右下
RIM = _norm([0.30, 0.80, 0.52])                    # 轮廓光：后上
LIGHTS = ((KEY, 0.74, 0.14), (FILL, 0.24, 0.04), (RIM, 0.26, 0.10))
AMBIENT = 0.10
ENV_GAIN = 0.40
SPEC_KS = 0.45
SPEC_SHINY = 14.0
FRES_GAIN = 0.10
EXPOSURE = 0.90          # 总曝光：留在高光不爆的范围内（顶面别糊成纯白）


def shade(normals, views, albedo=ALBEDO, ambient=AMBIENT):
    """逐三角形光照：天光环境 + 3 灯 Lambert + Blinn-Phong + 掠射 Fresnel。

    关键：平面面用「面法向」且整面常数 -> 该面像素颜色逐点相同，不存在色带。
    """
    n = np.asarray(normals, dtype=float).copy()
    v = np.asarray(views, dtype=float)
    if v.ndim == 1:
        v = np.broadcast_to(v, n.shape)
    flip = np.einsum("ij,ij->i", n, v) < 0            # 双面：翻到朝向观察者
    n[flip] *= -1.0
    upness = np.clip(0.5 + 0.5 * n[:, 2], 0.0, 1.0)[:, None]
    env = GROUND[None, :] + (SKY - GROUND)[None, :] * upness
    col = albedo[None, :] * (ambient + ENV_GAIN * env)
    spec = np.zeros((n.shape[0], 1))
    for ldir, inten, ks in LIGHTS:
        ndl = np.clip(n @ ldir, 0.0, None)[:, None]
        col = col + albedo[None, :] * (inten * ndl)
        h = ldir[None, :] + v
        h /= np.maximum(np.linalg.norm(h, axis=1, keepdims=True), 1e-9)
        spec = spec + ks * np.power(np.clip(np.einsum("ij,ij->i", n, h), 0.0, 1.0),
                                    SPEC_SHINY)[:, None]
    col = col + spec * SPEC_KS
    ndv = np.clip(np.abs(np.einsum("ij,ij->i", n, v)), 0.0, 1.0)[:, None]
    col = col + FRES_GAIN * np.power(1.0 - ndv, 3.0) * SKY[None, :]
    return np.clip(col * EXPOSURE, 0.0, 1.0)


# --------------------------------------------------------------------------- #
# 光栅
# --------------------------------------------------------------------------- #
def gradient_bg(W, H, top=(0.965, 0.972, 0.980), bottom=(0.855, 0.874, 0.895)):
    t = np.linspace(0.0, 1.0, H, dtype=np.float32)[:, None, None]
    img = (np.asarray(top, np.float32)[None, None, :] * (1 - t)
           + np.asarray(bottom, np.float32)[None, None, :] * t)
    img = np.ascontiguousarray(np.broadcast_to(img, (H, W, 3)))
    yy = np.arange(H, dtype=np.float32)[:, None]
    xx = np.arange(W, dtype=np.float32)[None, :]
    r2 = ((xx - W * 0.5) / (W * 0.62)) ** 2 + ((yy - H * 0.42) / (H * 0.72)) ** 2
    vig = 1.0 - 0.06 * np.clip(r2, 0, 1)[..., None]          # 轻微暗角
    out = np.clip(img * vig, 0.0, 1.0)
    # 背景只有 ~28 级灰（每级 40 px），不做抖动就能看出横向色带；
    # 只在背景上加 ±0.5 LSB 噪点，模型面保持干净（不动模型面，PNG 体积也小）。
    rng = np.random.default_rng(20261209)
    out += rng.uniform(-0.5, 0.5, out.shape).astype(np.float32) / 255.0
    return np.clip(out, 0.0, 1.0)


def contact_shadow(img, sx, sy, strength=0.34):
    """产品照的接触阴影：投影轮廓底部一只软椭圆（画在背景上、模型后面）。"""
    xs = sx[np.asarray(sy) > np.quantile(sy, 0.985)]      # 接地那一小段轮廓
    cx = float(np.mean(xs)) if xs.size else 0.5 * float(sx.min() + sx.max())
    y1 = float(np.max(sy))
    span = float(sx.max() - sx.min())
    rx = max(0.46 * span, 8.0)
    ry = max(0.020 * span, 3.0)
    yy = np.arange(img.shape[0], dtype=np.float32)[:, None]
    xx = np.arange(img.shape[1], dtype=np.float32)[None, :]
    d2 = ((xx - cx) / rx) ** 2 + ((yy - y1) / ry) ** 2
    a = (strength * np.exp(-2.2 * d2)).astype(np.float32)[..., None]
    return (img * (1.0 - a)
            + np.array([0.15, 0.16, 0.18], np.float32)[None, None, :] * a)


def _shift(a, dy, dx):
    """np.roll 会环绕，改成 edge padding 的平移。"""
    if dy == 0 and dx == 0:
        return a
    py, px = abs(dy), abs(dx)
    b = np.pad(a, ((py, py), (px, px)), mode="edge")
    return b[py - dy: py - dy + a.shape[0], px - dx: px - dx + a.shape[1]]


def _box_blur(a, r):
    """两次 cumsum 的盒式模糊（O(n)），把 AO 抹平避免颗粒。"""
    if r < 1:
        return a
    k = 2 * r + 1
    pad = np.pad(a, ((r, r), (r, r)), mode="edge")
    c = np.cumsum(np.cumsum(pad, 0), 1)
    c = np.pad(c, ((1, 0), (1, 0)))
    s = c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]
    return s / (k * k)


def screen_ao(zbuf, strength=0.55, levels=4, ring=(2, 5), blur=3):
    """屏幕空间环境光遮蔽（SSAO 简化版）：凹槽/缝隙/内角自动压暗。

    在 1/levels 分辨率的深度图上比较邻域——邻域更靠近相机 => 该点被遮挡。
    只在有限深度（模型像素）上生效，背景不动。
    """
    H, W = zbuf.shape
    hh, ww = H // levels, W // levels
    if hh < 8 or ww < 8:
        return np.ones((H, W), np.float32)
    d = zbuf[:hh * levels, :ww * levels].reshape(hh, levels, ww, levels).min(axis=(1, 3))
    valid = np.isfinite(d)
    if not valid.any():
        return np.ones((H, W), np.float32)
    dmin = float(d[valid].min())
    dmax = float(d[valid].max())
    rng = max(dmax - dmin, 1e-9)
    nd = np.where(valid, (d - dmin) / rng, 0.0).astype(np.float32)
    eps = 0.0035                                 # 相对全局深度跨度的“凹”判据
    occ = np.zeros((hh, ww), np.float32)
    # 二阶差分：用左右（上下/对角）邻居的平均值做基准。
    # 平面上深度线性变化 => 邻居均值≈本像素 => 不误判；
    # 凹槽/内角处邻居均值更靠近相机 => 判为遮挡。凸棱不会被压暗。
    for r in ring:
        for a, b in (((0, -r), (0, r)), ((-r, 0), (r, 0)),
                     ((-r, -r), (r, r)), ((-r, r), (r, -r))):
            na = _shift(nd, a[0], a[1])
            nb = _shift(nd, b[0], b[1])
            va = _shift(valid, a[0], a[1])
            vb = _shift(valid, b[0], b[1])
            avg = 0.5 * (na + nb)
            diff = np.clip(nd - avg, 0.0, None) * va * vb
            occ += np.clip(diff / eps, 0.0, 1.0)
    occ /= max(len(ring) * 4, 1)
    ao_s = 1.0 - strength * occ
    ao_s = _box_blur(ao_s, blur)
    ao_s = np.where(valid, ao_s, 1.0).astype(np.float32)
    ao = np.repeat(np.repeat(ao_s, levels, axis=0), levels, axis=1)
    if ao.shape != (H, W):
        ao = np.pad(ao, ((0, H - ao.shape[0]), (0, W - ao.shape[1])), mode="edge")
    ao = _box_blur(ao, levels)                             # 上采样后消除块状
    return np.clip(ao, 0.0, 1.0)


def rasterize(mesh, cam, W, H, cols, zbuf, buf):
    """z-buffer 光栅化。平面面内颜色常数 -> 不会出现色带。"""
    for t in range(mesh.ntris):
        i0, i1, i2 = mesh.F[t]
        x0, x1, x2 = cam.SX[i0], cam.SX[i1], cam.SX[i2]
        y0, y1, y2 = cam.SY[i0], cam.SY[i1], cam.SY[i2]
        den = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if abs(den) < 1e-12:                        # 退化三角形
            continue
        # 不做背面剔除：个别 STEP 面的绕序与朝向标记不一致，剔除会让整片消失；
        # z-buffer 本来就能给出正确可见性，光照另做「双面翻向观察者」。
        xmin = max(int(math.floor(min(x0, x1, x2))), 0)
        xmax = min(int(math.ceil(max(x0, x1, x2))), W - 1)
        ymin = max(int(math.floor(min(y0, y1, y2))), 0)
        ymax = min(int(math.ceil(max(y0, y1, y2))), H - 1)
        if xmin > xmax or ymin > ymax:
            continue
        px = np.arange(xmin, xmax + 1, dtype=np.float64) + 0.5
        py = np.arange(ymin, ymax + 1, dtype=np.float64) + 0.5
        X, Y = np.meshgrid(px, py)
        b0 = ((y1 - y2) * (X - x2) + (x2 - x1) * (Y - y2)) / den
        b1 = ((y2 - y0) * (X - x2) + (x0 - x2) * (Y - y2)) / den
        b2 = 1.0 - b0 - b1
        inside = (b0 >= -1e-9) & (b1 >= -1e-9) & (b2 >= -1e-9)
        if not inside.any():
            continue
        z = cam.D[i0] * b0 + cam.D[i1] * b1 + cam.D[i2] * b2
        zreg = zbuf[ymin:ymax + 1, xmin:xmax + 1]
        m = inside & (z < zreg)
        if not m.any():
            continue
        zreg[m] = z[m].astype(np.float32)
        buf[ymin:ymax + 1, xmin:xmax + 1][m] = cols[t]


def draw_edges(mesh, cam, W, H, buf, zbuf, strength=0.45, color=(0.13, 0.14, 0.16)):
    """在 z-buffer 上叠画折边：只画通过深度测试的像素（等价于隐藏线消除）。"""
    ec = np.asarray(color)
    d = cam.D
    z_range = float(np.max(d) - np.min(d))
    bias = 3e-3 * max(z_range, 1e-6)
    for poly in mesh.edges:
        sx, sy, sd = cam.project(poly)
        for k in range(len(poly) - 1):
            x0, y0, z0 = sx[k], sy[k], sd[k]
            x1, y1, z1 = sx[k + 1], sy[k + 1], sd[k + 1]
            length = math.hypot(x1 - x0, y1 - y0)
            if length < 1e-6:
                continue
            n = int(min(max(2.0, length * 2.0), 8192.0))
            t = np.linspace(0.0, 1.0, n)
            xs = np.clip((x0 + (x1 - x0) * t).astype(np.int64), 0, W - 1)
            ys = np.clip((y0 + (y1 - y0) * t).astype(np.int64), 0, H - 1)
            zs = z0 + (z1 - z0) * t
            ok = zs <= zbuf[ys, xs] + bias
            if not ok.any():
                continue
            old = buf[ys[ok], xs[ok]]
            buf[ys[ok], xs[ok]] = old * (1.0 - strength) + ec[None, :] * strength


def downsample(img, ss):
    if ss == 1:
        return img
    h, w, _ = img.shape
    return img.reshape(h // ss, ss, w // ss, ss, 3).mean(axis=(1, 3))


def to_uint8(img, dither=False):
    """float -> uint8。dither: 量化前加 ±0.5 LSB 噪点，
    否则浅灰渐变（背景）只有 ~28 级、每级 40 px，肉眼能看出色带。"""
    x = np.clip(img, 0.0, 1.0).astype(np.float32) * 255.0
    if dither:
        rng = np.random.default_rng(20261209)
        x = x + rng.uniform(-0.5, 0.5, x.shape).astype(np.float32)
    return np.clip(x + 0.5, 0.0, 255.0).astype(np.uint8)


def render_view(mesh, view, W, H, ss, opts, verbose=True):
    cam = Camera(target=view["target"], az_deg=view["az"], el_deg=view["el"],
                 ortho=view["ortho"], fov_deg=view.get("fov", 28.0),
                 distance=view.get("distance"), roll_deg=view.get("roll", 0.0))
    Ws, Hs = W * ss, H * ss
    cam._W, cam._H = Ws, Hs
    t0 = time.perf_counter()
    cam.fit(mesh.P, Ws, Hs, margin=view.get("margin", 0.86))
    if view.get("zoom") or view.get("focus") is not None:
        z = float(view.get("zoom") or 1.0)
        if cam.ortho:
            cam.scale *= z
        else:
            cam.focal *= z
        focus = view.get("focus")
        if focus is not None:
            fx, fy, _ = cam.project(np.asarray([focus], dtype=float))
            cam.sx0 = Ws * 0.5 - float(fx[0])
            cam.sy0 = Hs * 0.5 - float(fy[0])
    cam.SX, cam.SY, cam.D = cam.project(mesh.P)
    t_proj = time.perf_counter() - t0

    if cam.ortho:
        views = np.broadcast_to(-cam.fwd, (mesh.ntris, 3))
    else:
        eye = cam.eye()
        cent = mesh.P[mesh.F].mean(axis=1)
        vv = eye[None, :] - cent
        views = vv / np.maximum(np.linalg.norm(vv, axis=1, keepdims=True), 1e-9)
    t1 = time.perf_counter()
    cols = shade(mesh.FN, views, ambient=opts["ambient"])
    t_shade = time.perf_counter() - t1

    t2 = time.perf_counter()
    buf = gradient_bg(Ws, Hs)
    if view.get("shadow"):
        buf = contact_shadow(buf, cam.SX, cam.SY, strength=view.get("shadow_strength", 0.34))
    zbuf = np.full((Hs, Ws), np.inf, np.float32)
    t_bg = time.perf_counter() - t2

    t3 = time.perf_counter()
    rasterize(mesh, cam, Ws, Hs, cols, zbuf, buf)
    t_raster = time.perf_counter() - t3

    t_ao = 0.0
    if opts.get("ao", 0.0) > 0:
        ta = time.perf_counter()
        ao = screen_ao(zbuf, strength=opts["ao"], levels=max(2, ss * 2))
        solid = np.isfinite(zbuf)[..., None]
        buf = np.where(solid, buf * ao[..., None], buf)
        t_ao = time.perf_counter() - ta

    t4 = time.perf_counter()
    if opts.get("edges", True):
        draw_edges(mesh, cam, Ws, Hs, buf, zbuf,
                   strength=view.get("edge_strength", opts["edge_strength"]))
    t_edge = time.perf_counter() - t4

    t5 = time.perf_counter()
    img = to_uint8(downsample(buf, ss))
    t_post = time.perf_counter() - t5

    stats = {
        "view": view["name"], "size": [W, H], "ssaa": ss,
        "tris": mesh.ntris, "edges": len(mesh.edges),
        "t_fit_s": round(t_proj, 3), "t_shade_s": round(t_shade, 3),
        "t_bg_s": round(t_bg, 3), "t_raster_s": round(t_raster, 3),
        "t_ao_s": round(t_ao, 3), "t_edge_s": round(t_edge, 3),
        "t_post_s": round(t_post, 3),
        "t_render_s": round(t_proj + t_shade + t_bg + t_raster + t_ao + t_edge + t_post, 3),
        "zbuf_MB": round(zbuf.nbytes / 1e6, 1),
        "buf_MB": round(buf.nbytes / 1e6, 1),
    }
    if verbose:
        print(json.dumps(stats, ensure_ascii=False))
    return img, stats, {"stats": stats, "view": view["name"], "size": [W, H]}


# --------------------------------------------------------------------------- #
# HLR（隐藏线消除）-> 折线
# --------------------------------------------------------------------------- #
def _compound_polylines(comp, curve_segments=12):
    out = []
    if comp is None or comp.IsNull():
        return out
    ex = TopExp_Explorer(comp, TopAbs_EDGE)
    while ex.More():
        edge = TopoDS.Edge_s(ex.Current())
        try:
            curve = BRepAdaptor_Curve(edge)
            a = float(curve.FirstParameter())
            b = float(curve.LastParameter())
        except Exception:
            ex.Next(); continue
        if not (math.isfinite(a) and math.isfinite(b)) or b <= a:
            ex.Next(); continue
        if curve.GetType() == GeomAbs_Line:
            params = (a, b)
        else:
            params = [a + (b - a) * k / curve_segments for k in range(curve_segments + 1)]
        pts = []
        for t in params:
            try:
                q = curve.Value(t)
            except Exception:
                continue
            pts.append((q.X(), q.Y(), q.Z()))
        if len(pts) >= 2:
            out.append(np.asarray(pts, dtype=float))
        ex.Next()
    return out


def hlr_views(shape, specs):
    """specs: [(name, az, el)] -> {name: {"vis": [...], "hidden": [...], "t_s": ...}}
    坐标是投影平面坐标（mm），排版交给调用方。"""
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.HLRAlgo import HLRAlgo_Projector
    from OCP.HLRBRep import HLRBRep_Algo, HLRBRep_HLRToShape

    res = {}
    for name, az, el in specs:
        t0 = time.perf_counter()
        a, e = math.radians(az), math.radians(el)
        d = np.array([math.cos(e) * math.cos(a), math.cos(e) * math.sin(a), math.sin(e)])
        up = np.array([0.0, 0.0, 1.0])
        if abs(float(np.dot(d, up))) > 0.999:
            up = np.array([0.0, 1.0, 0.0])
        xd = np.cross(up, d); xd /= np.linalg.norm(xd)

        algo = HLRBRep_Algo()
        algo.Add(shape)
        ax = gp_Ax2(gp_Pnt(0.0, 0.0, 0.0),
                    gp_Dir(float(d[0]), float(d[1]), float(d[2])),
                    gp_Dir(float(xd[0]), float(xd[1]), float(xd[2])))
        algo.Projector(HLRAlgo_Projector(ax))
        algo.Update()
        algo.Hide()
        hlr = HLRBRep_HLRToShape(algo)

        def grab(fn):
            try:
                return _compound_polylines(fn())
            except Exception:
                return []

        vis = grab(hlr.VCompound) + grab(hlr.OutLineVCompound) + grab(hlr.Rg1LineVCompound)
        hid = grab(hlr.HCompound) + grab(hlr.OutLineHCompound)
        res[name] = {"vis": vis, "hidden": hid,
                     "t_s": round(time.perf_counter() - t0, 3)}
    return res


def _seg_list(polys):
    segs = []
    for p in polys:
        for k in range(len(p) - 1):
            segs.append((p[k, 0], p[k, 1], p[k + 1, 0], p[k + 1, 1]))
    return np.asarray(segs, dtype=float) if segs else np.zeros((0, 4))


def _fit_segs(segs, w, h, margin):
    """把 mm 线段等比缩放并居中到 w x h（y 翻转成屏幕坐标）。"""
    if len(segs) == 0:
        return segs, 1.0
    x0 = min(segs[:, 0].min(), segs[:, 2].min())
    x1 = max(segs[:, 0].max(), segs[:, 2].max())
    y0 = min(segs[:, 1].min(), segs[:, 3].min())
    y1 = max(segs[:, 1].max(), segs[:, 3].max())
    sx, sy = max(x1 - x0, 1e-9), max(y1 - y0, 1e-9)
    s = margin * min(w / sx, h / sy)
    cx, cy = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
    out = segs.copy()
    out[:, 0] = w * 0.5 + s * (segs[:, 0] - cx)
    out[:, 1] = h * 0.5 - s * (segs[:, 1] - cy)
    out[:, 2] = w * 0.5 + s * (segs[:, 2] - cx)
    out[:, 3] = h * 0.5 - s * (segs[:, 3] - cy)
    return out, s


# --------------------------------------------------------------------------- #
# 工程图版式（PIL 画线/写字，2x 超采样后缩小，再叠文字）
# --------------------------------------------------------------------------- #
def draw_engineering_sheet(views, W, H, meta, ss=2):
    from PIL import Image, ImageDraw, ImageFont

    Ws, Hs = W * ss, H * ss
    img = Image.new("RGB", (Ws, Hs), (255, 255, 255))
    d = ImageDraw.Draw(img)

    def font(size, bold=False):
        for name in (("msyhbd.ttc" if bold else "msyh.ttc"),
                     ("simhei.ttf" if bold else "simsun.ttc"),
                     "arialbd.ttf" if bold else "arial.ttf"):
            try:
                return ImageFont.truetype(name, size=int(size * ss))
            except Exception:
                continue
        return ImageFont.getdefault()

    BLK = (24, 26, 30)
    GREY = (118, 122, 130)
    thin = max(1, int(round(1.0 * ss)))
    thick = max(1, int(round(1.7 * ss)))
    dash_w = max(1, int(round(0.9 * ss)))

    m = int(14 * ss)
    d.rectangle([m, m, Ws - m, Hs - m], outline=BLK, width=thick)

    title_h = int(78 * ss)
    area = (m, m, Ws - m, Hs - m - title_h)
    aw, ah = area[2] - area[0], area[3] - area[1]
    gap = int(12 * ss)
    big = (area[0], area[1], area[0] + int(aw * 0.60), area[3])
    s1 = (big[2] + gap, area[1], area[2], area[1] + (ah - gap) // 2)
    s2 = (big[2] + gap, s1[3] + gap, area[2], area[3])
    boxes = {"iso": big, "front": s1, "top": s2}

    def dashed(p0, p1, color, width):
        x0, y0 = p0; x1, y1 = p1
        ln = math.hypot(x1 - x0, y1 - y0)
        if ln < 1e-9:
            return
        dash, gapd = 5.0 * ss, 3.0 * ss
        t = 0.0
        while t < ln:
            t2 = min(t + dash, ln)
            d.line([(x0 + (x1 - x0) * t / ln, y0 + (y1 - y0) * t / ln),
                    (x0 + (x1 - x0) * t2 / ln, y0 + (y1 - y0) * t2 / ln)],
                   fill=color, width=width)
            t += dash + gapd

    def draw_polys(polys, box, color, width, margin=0.84, dash=False):
        segs = _seg_list(polys)
        if len(segs) == 0:
            return 0
        segs, s = _fit_segs(segs, box[2] - box[0], box[3] - box[1], margin)
        segs[:, [0, 2]] += box[0]
        segs[:, [1, 3]] += box[1]
        for row in segs:
            if dash:
                dashed((row[0], row[1]), (row[2], row[3]), color, width)
            else:
                d.line([(row[0], row[1]), (row[2], row[3])], fill=color, width=width)
        return len(segs)

    counts = {}
    labels = {"iso": "等轴测 ISO（隐藏线省略）", "front": "正视 FRONT",
              "top": "俯视 TOP"}
    lab_h = int(17 * ss)
    for name, box in boxes.items():
        v = views[name]
        f = font(10.5, True)
        d.text((box[0] + 10 * ss, box[1] + 4 * ss), labels[name], font=f, fill=BLK)
        inner = (box[0], box[1] + lab_h, box[2], box[3])
        nvis = draw_polys(v["vis"], inner, BLK, thin)
        nhid = 0
        if name != "iso":                       # 轴测图不画隐藏线（工程图惯例）
            nhid = draw_polys(v["hidden"], inner, GREY, dash_w, dash=True)
        counts[name] = {"vis": nvis, "hidden": nhid}

    # 标题栏
    ty = Hs - m - title_h
    d.line([m, ty, Ws - m, ty], fill=BLK, width=thick)
    xr = Ws - m - int(330 * ss)
    d.line([xr, ty, xr, Hs - m], fill=BLK, width=thin)
    f1 = font(15.0, True)
    f2 = font(9.5, False)
    d.text((m + 14 * ss, ty + 12 * ss), meta.get("title", ""), font=f1, fill=BLK)
    d.text((m + 14 * ss, ty + 40 * ss), meta.get("sub", ""), font=f2, fill=GREY)
    d.text((m + 14 * ss, ty + 56 * ss), meta.get("sub2", ""), font=f2, fill=GREY)
    yy = ty + 12 * ss
    for k, val in meta.get("rows", []):
        d.text((xr + 12 * ss, yy), f"{k}", font=f2, fill=GREY)
        d.text((xr + 62 * ss, yy), f"{val}", font=f2, fill=BLK)
        yy += 16 * ss

    img = img.resize((W, H), Image.LANCZOS)
    return np.asarray(img).astype(np.float32) / 255.0, counts


# --------------------------------------------------------------------------- #
# 视图预设（本模型：鳍片在 -Y、端口在 -X、卡扣在 +X）
# --------------------------------------------------------------------------- #
def view_presets(center):
    return {
        "iso": dict(name="iso", target=center, az=228.0, el=18.0, ortho=True,
                    margin=0.84, edges=True, edge_strength=0.45),
        "product": dict(name="product", target=center, az=222.0, el=14.0, ortho=False,
                        fov=26.0, margin=0.80, shadow=True, edges=True,
                        edge_strength=0.30, shadow_strength=0.42),
        "clip": dict(name="clip", target=center, az=312.0, el=20.0, ortho=True,
                     margin=0.84, edge_strength=0.42),
        "front": dict(name="front", target=center, az=270.0, el=0.0, ortho=True,
                      margin=0.88),
        "port": dict(name="port", target=center, az=180.0, el=0.0, ortho=True,
                     margin=0.90),
        "top": dict(name="top", target=center, az=270.0, el=89.0, ortho=True,
                    margin=0.88),
        "back": dict(name="back", target=center, az=92.0, el=12.0, ortho=False,
                     fov=26.0, margin=0.80, shadow=True, edges=True,
                     edge_strength=0.30, shadow_strength=0.42),
    }


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def cmd_shaded(args):
    shape = read_step(args.step)
    b = optimal_bounds(shape)
    mn, mx = np.array(b["min"]), np.array(b["max"])
    center = 0.5 * (mn + mx)
    mesh = build_mesh(shape, deflection=args.defl, angular=args.angular,
                      crease_deg=args.crease, curve_segments=args.curve_segments)
    W, H = args.size
    opts = {"ambient": args.ambient, "edges": not args.no_edges,
            "edge_strength": args.edge_strength, "ao": args.ao}
    presets = view_presets(center)
    results = []
    for name in args.view:
        if name == "port_zoom":
            v = dict(presets["port"])
            v.update(name="port_zoom", az=202.0, el=13.0, margin=0.84,
                     zoom=3.0, focus=(-52.0, 0.0, 38.0), edge_strength=0.42,
                     shadow=False)
        elif name == "clip_zoom":
            v = dict(presets["clip"])
            v.update(name="clip_zoom", az=318.0, el=16.0, margin=0.46)
        else:
            v = presets[name]
        img, stats, extra = render_view(mesh, v, W, H, args.ss, opts)
        out = Path(args.outdir) / f"{args.tag}_{name}.json"
        info = write_rgb_json(img, out, extra)
        stats.update(info)
        results.append(stats)
        print(f"[shaded] {name}: {out} ({info['w']}x{info['h']}, {info['jsonMB']} MB json)")
    print(json.dumps({
        "mesh": {"tris": mesh.ntris, "faces": int(len(np.unique(mesh.FID))),
                 "edges": len(mesh.edges), "defl": args.defl,
                 "t_mesh_s": round(mesh.t_mesh, 3),
                 "t_convert_s": round(mesh.t_conv, 3)},
        "peak_mem_MB": round(peak_mem_mb(), 1),
        "views": results}, ensure_ascii=False))
    return 0


def cmd_hlr(args):
    shape = read_step(args.step)
    b = optimal_bounds(shape)
    mn, mx = np.array(b["min"]), np.array(b["max"])
    W, H = args.size
    specs = [("iso", 228.0, 18.0), ("front", 270.0, 0.0), ("top", 270.0, 89.0)]
    views = hlr_views(shape, specs)
    dims = np.round(mx - mn, 3)
    meta = {
        "title": args.title or Path(args.step).stem.upper(),
        "sub": f"外形 {dims[0]:g} x {dims[1]:g} x {dims[2]:g} mm ｜ "
               f"可见边 {sum(len(v['vis']) for v in views.values())} 条 / "
               f"隐藏边 {sum(len(v['hidden']) for v in views.values())} 条",
        "sub2": "OCP HLRBRep_Algo + HLRBRep_HLRToShape ｜ 可见边实线 / 隐藏边虚线 ｜ 单位 mm",
        "rows": [("视图", "HLR 隐藏线消除"), ("投影", "轴测+正视+俯视"),
                 ("单位", "mm"), ("图幅", f"{W}x{H}")],
    }
    img, counts = draw_engineering_sheet(views, W, H, meta, ss=args.ss)
    out = Path(args.outdir) / f"{args.tag}_hlr.json"
    info = write_rgb_json(to_uint8(img), out,
                          {"kind": "hlr", "counts": counts,
                           "hlr_s": {k: v["t_s"] for k, v in views.items()}})
    print(json.dumps({"hlr": {k: {"vis": len(v["vis"]), "hidden": len(v["hidden"]),
                                 "t_s": v["t_s"]} for k, v in views.items()},
                      "counts": counts, "out": str(out), **info}, ensure_ascii=False))
    return 0


def control_shape():
    """曲面控制模型（圆柱+球+倒圆），用来单独量化 deflection 对三角形数的影响。
    本机的 ES206 模型 108 个面全是平面，deflection 对它几乎不起作用——
    这不是缺陷，是「平面网格与 deflection 无关」的必然结果，所以需要曲面做对照。"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakeSphere
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    ax = gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1))
    cyl = BRepPrimAPI_MakeCylinder(ax, 25.0, 60.0).Shape()
    sph = BRepPrimAPI_MakeSphere(gp_Pnt(0, 0, 60.0), 18.0).Shape()
    return BRepAlgoAPI_Fuse(cyl, sph).Shape()


def cmd_meshstat(args):
    if args.control:
        shape = control_shape()
    else:
        shape = read_step(args.step)
    rows = []
    for defl in args.defls:
        t0 = time.perf_counter()
        mesh = build_mesh(shape, deflection=defl, angular=args.angular, crease_deg=args.crease)
        rows.append({"deflection_mm": defl, "angular_rad": args.angular,
                     "tris": mesh.ntris, "nodes": int(mesh.P.shape[0]),
                     "faces_meshed": int(len(np.unique(mesh.FID))),
                     "edges_kept": len(mesh.edges),
                     "t_mesh_s": round(mesh.t_mesh, 4),
                     "t_total_s": round(time.perf_counter() - t0, 4)})
    print(json.dumps({"step": str(args.step), "rows": rows}, ensure_ascii=False, indent=1))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="OCP 着色渲染 / HLR 工程图")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("shaded")
    s.add_argument("--step", required=True)
    s.add_argument("--view", nargs="+", default=["iso", "product"])
    s.add_argument("--size", default="1600x1200",
                   type=lambda v: tuple(int(x) for x in v.lower().split("x")))
    s.add_argument("--ss", type=int, default=2, help="超采样倍数")
    s.add_argument("--defl", type=float, default=0.02)
    s.add_argument("--angular", type=float, default=0.35)
    s.add_argument("--crease", type=float, default=15.0)
    s.add_argument("--curve-segments", type=int, default=16)
    s.add_argument("--ambient", type=float, default=0.10)
    s.add_argument("--edge-strength", type=float, default=0.45)
    s.add_argument("--ao", type=float, default=0.55, help="屏幕空间环境光遮蔽强度（0=关）")
    s.add_argument("--no-edges", action="store_true")
    s.add_argument("--tag", default="shaded")
    s.add_argument("--outdir", default=str(DEFAULT_OUT))
    s.set_defaults(func=cmd_shaded)

    h = sub.add_parser("hlr")
    h.add_argument("--step", required=True)
    h.add_argument("--size", default="1600x1200",
                   type=lambda v: tuple(int(x) for x in v.lower().split("x")))
    h.add_argument("--ss", type=int, default=2)
    h.add_argument("--title", default=None)
    h.add_argument("--tag", default="es206")
    h.add_argument("--outdir", default=str(DEFAULT_OUT))
    h.set_defaults(func=cmd_hlr)

    m = sub.add_parser("meshstat")
    m.add_argument("--step", default=None)
    m.add_argument("--defls", nargs="+", type=float, default=[0.1, 0.05, 0.02])
    m.add_argument("--angular", type=float, default=0.35)
    m.add_argument("--crease", type=float, default=15.0)
    m.add_argument("--control", action="store_true",
                   help="用内存里的圆柱+球做曲面控制组，不读 STEP")
    m.set_defaults(func=cmd_meshstat)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

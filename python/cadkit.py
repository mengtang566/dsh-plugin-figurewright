"""cadkit —— 参数化零件建模库（box / stack 层叠 / cylinder / slot）。

自包含：不依赖任何外部技能目录，几何度量与 STEP 读写全部来自同目录 stepio.py，
换机器可整体拷贝/安装。

设计约定：
  - 坐标一律 mm，`[下限, 上限]` 表示区间。
  - 先用 add 图元建实体，再逐个施加 cut 图元；stack 的每一层都是独立实体，
    布尔切除逐层进行，不会被合并成一块，保留叠层语义。
  - 包围盒一律用 AddOptimal_s + SetGap(0)（见 stepio.optimal_bounds）。
"""
from __future__ import annotations
import json, math, sys
sys.dont_write_bytecode = True
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from stepio import (DEFAULT_SCHEMA, DEFAULT_UNIT, count, evidence,  # noqa: E402
                    export_step, optimal_bounds, read_step, volume)

from OCP.BRep import BRep_Builder  # noqa: E402
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse  # noqa: E402
from OCP.BRepFilletAPI import (BRepFilletAPI_MakeFillet,  # noqa: E402
                                BRepFilletAPI_MakeFillet2d)
from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections  # noqa: E402
from OCP.BRepBuilderAPI import (BRepBuilderAPI_MakeFace,  # noqa: E402
                                BRepBuilderAPI_MakePolygon)
from OCP.BRepPrimAPI import (BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone,  # noqa: E402
                             BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism,
                             BRepPrimAPI_MakeRevol, BRepPrimAPI_MakeSphere,
                             BRepPrimAPI_MakeTorus)
from OCP.gp import gp_Vec  # noqa: E402
from OCP.TopAbs import TopAbs_SOLID, TopAbs_VERTEX  # noqa: E402
from OCP.TopExp import TopExp, TopExp_Explorer  # noqa: E402
from OCP.TopTools import TopTools_IndexedMapOfShape  # noqa: E402
from OCP.TopoDS import TopoDS, TopoDS_Compound  # noqa: E402
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf  # noqa: E402

SUPPORTED = ("box", "stack", "cylinder", "slot", "prism", "extrude", "loft", "fillet",
             "revolve", "pattern", "sphere", "cone", "torus")
AXIS_INDEX = {"x": 0, "y": 1, "z": 2}
PLANE_AXES = {"xz": (0, 2), "xy": (0, 1), "yz": (1, 2)}


@dataclass
class BuildResult:
    shape: object
    parts: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    theoretical_volume: float | None = None
    # 每个请求的 cut/fillet 都有显式执行结果，供 run.py 阻止“未执行却 pass”。
    operations: list = field(default_factory=list)


def _span(v, what):
    if not (isinstance(v, (list, tuple)) and len(v) == 2):
        raise ValueError(f"{what} 必须是 [下限, 上限]，收到 {v!r}")
    a, b = float(v[0]), float(v[1])
    if b <= a:
        raise ValueError(f"{what} 上限必须大于下限，收到 {v!r}")
    return [a, b]


def _box(x, y, z):
    return BRepPrimAPI_MakeBox(
        gp_Pnt(x[0], y[0], z[0]), x[1] - x[0], y[1] - y[0], z[1] - z[0]).Shape()


def _cyl(x, y, z, diameter, axis="z"):
    """axis='z': (x,y)=轴线位置, z=Z 区间；'y': (x,y)=X 与 Z 位置, z=Y 区间；'x': (x,y)=Y 与 Z 位置, z=X 区间。"""
    return _cyl_taper(x, y, z, diameter, axis)


def _cyl_taper(x, y, z, diameter, axis="z", diameter2=None, inner_diameter=None):
    """圆柱 / 圆锥台 / 空心圆柱（P1）。

    - `diameter2` 缺省时与原 `_cyl` 完全等价（直柱），旧行为一字不改。
    - `diameter2` 表示轴线终点端的直径（起点端是 `diameter`），走 BRepPrimAPI_MakeCone。
    - `inner_diameter` 表示沿同一轴线贯通的空心孔（环形槽），用布尔切除实现；
      外锥 + 内孔的组合也支持，内孔一律按直孔做（内孔锥度未定义，不瞎猜）。
    """
    z0, z1 = float(z[0]), float(z[1])
    h = z1 - z0
    if h <= 0:
        raise ValueError(f"cylinder 高度必须 > 0，收到 z={z!r}")
    if axis == "z":
        origin, direction = gp_Pnt(x, y, z0), gp_Dir(0, 0, 1)
    elif axis == "y":
        origin, direction = gp_Pnt(x, z0, y), gp_Dir(0, 1, 0)
    elif axis == "x":
        origin, direction = gp_Pnt(z0, x, y), gp_Dir(1, 0, 0)
    else:
        raise ValueError(f"cylinder.axis 只支持 x/y/z，收到 {axis!r}")

    r1 = float(diameter) / 2.0
    r2 = r1
    if diameter2 is None:
        if r1 <= 0:
            raise ValueError(f"cylinder.diameter 必须 > 0，收到 {diameter!r}")
    else:
        r2 = float(diameter2) / 2.0
        # 圆锥/锥台允许恰好一个端面收缩成尖点；两端都为 0 或任一端为负仍无意义。
        if r1 < 0 or r2 < 0:
            raise ValueError(
                f"cylinder/cone 两端直径必须 >= 0，收到 {diameter!r} → {diameter2!r}")
        if r1 <= 0 and r2 <= 0:
            raise ValueError("cone 两端直径不能同时为 0")

    ax = gp_Ax2(origin, direction)
    if abs(r2 - r1) <= 1e-9:
        outer = BRepPrimAPI_MakeCylinder(ax, r1, h).Shape()
    else:
        outer = BRepPrimAPI_MakeCone(ax, r1, r2, h).Shape()

    if inner_diameter is None:
        return outer
    ri = float(inner_diameter) / 2.0
    if ri <= 0:
        raise ValueError(f"cylinder.inner_diameter 必须 > 0，收到 {inner_diameter!r}")
    r_min = min(r1, r2)
    if ri >= r_min - 1e-9:
        raise ValueError(
            f"cylinder.inner_diameter（Φ{float(inner_diameter):g}）必须小于外径的最小半径端"
            f"（Φ{2 * r_min:g}）")
    inner = BRepPrimAPI_MakeCylinder(ax, ri, h).Shape()
    op = BRepAlgoAPI_Cut(outer, inner)
    op.Build()
    if not op.IsDone():
        raise RuntimeError("cylinder 空心（环形槽）布尔切除失败")
    return op.Shape()


def _fuse(a, b):
    op = BRepAlgoAPI_Fuse(a, b)
    op.Build()
    if not op.IsDone():
        raise RuntimeError("槽/复合工具构造失败：Fuse 未完成")
    return op.Shape()


def _solid_count(shape):
    ex = TopExp_Explorer(shape, TopAbs_SOLID)
    n = 0
    while ex.More():
        n += 1
        ex.Next()
    return n


def _fuse_checked(a, b, name, stray):
    """布尔并集；多出一个独立实体说明这块加料与主体没有体积交集。

    旧版这种"飘在外面的加料"会静默变成独立实体（体积照样求和），
    表面看通过、实际零件多了一块——必须显式提示。
    名字收集到 stray，由 build 末尾合并成一条警告（网罩件有 7 个同心环，逐条刷屏）。
    """
    before = _solid_count(a)
    out = _fuse(a, b)
    after = _solid_count(out)
    if after > before:
        stray.append(str(name))
    return out


def _single_shape(q, name):
    """单图元 → shape（pattern.source 用；不含 stack/fillet/slot/pattern 自身）。"""
    t = str(q.get("type") or "").lower()
    if t == "box":
        x, y, z = (_span(q[k], f"{name}.{k}") for k in ("x", "y", "z"))
        return _box(x, y, z)
    if t == "cylinder":
        axis = str(q.get("axis", "z")).lower()
        z = _span(q["z"], f"{name}.z")
        return _cyl_taper(float(q["x"]), float(q["y"]), z, float(q["diameter"]), axis,
                          q.get("diameter2"), q.get("inner_diameter"))
    if t == "cone":
        return _cone_shape(q, name)
    if t == "sphere":
        return _sphere_shape(q, name)
    if t == "torus":
        return _torus_shape(q, name)
    if t == "revolve":
        return _revolve_shape(q, name)
    if t == "loft":
        return _loft_shape(q, name)
    if t == "prism":
        x, y, z = (_span(q[k], f"{name}.{k}") for k in ("x", "y", "z"))
        return _prism_z(x, y, z, float(q.get("radius", 0.0) or 0.0))
    if t == "extrude":
        loops = _section_loops(q.get("section") or q.get("points"), name)
        ax = str(q.get("axis", "y")).lower()
        if ax not in AXIS_INDEX:
            raise ValueError(f"{name}.axis 必须是 x/y/z，实际 {ax!r}")
        plane = str(q.get("plane", "xz")).lower()
        if plane not in PLANE_AXES:
            raise ValueError(f"{name}.plane 只支持 xy/xz/yz，实际 {plane!r}")
        u_ax, v_ax = PLANE_AXES[plane]
        axis_idx = AXIS_INDEX[ax]
        if axis_idx in (u_ax, v_ax):
            raise ValueError(f"{name}: axis={ax} 不能与 plane={plane} 的截面方向重叠")
        rng = q.get("range") or q.get("z")
        if not isinstance(rng, list) or len(rng) != 2:
            raise ValueError(f"{name}.range 需要 [下限, 上限]")
        r0, r1 = float(rng[0]), float(rng[1])
        face = _make_section_face(loops, u_ax, v_ax, axis_idx, r0, name)
        vec = [0.0, 0.0, 0.0]
        vec[axis_idx] = r1 - r0
        op = BRepPrimAPI_MakePrism(face, gp_Vec(vec[0], vec[1], vec[2]))
        if not op.IsDone():
            raise RuntimeError(f"{name}: extrude 拉伸失败")
        return op.Shape()
    raise ValueError(
        f"{name}: pattern.source 不支持类型 {t!r}；"
        f"可用 box/cylinder/cone/sphere/torus/extrude/loft/revolve/prism")


def _pattern_shape(q, name, warnings):
    """阵列（P3）：把 source 图元按环形或线性复制 count 份。

    环形以 (cx, cy) 为心、绕 Z 轴；线性按 step 向量逐份平移。
    复制出来的实体先并成一体再交给上层布尔——切孔时用 operation=cut。
    """
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform

    source = q.get("source")
    if not isinstance(source, dict):
        raise ValueError(f"{name}: pattern 需要 source（内联一个图元定义）")
    base = _single_shape(source, source.get("name") or f"{name}_src")
    count = int(q.get("count") or 1)
    if count < 1:
        raise ValueError(f"{name}.count 必须 >= 1")
    if count > 2000:
        raise ValueError(f"{name}.count={count} 过大（上限 2000），先分组成多个 pattern")
    mode = str(q.get("mode", "polar")).lower()

    shapes = []
    if mode == "polar":
        center = q.get("center") or [0.0, 0.0]
        if not isinstance(center, (list, tuple)) or len(center) != 2:
            raise ValueError(f"{name}.center 需要 [x, y]")
        step_deg = q.get("angleStepDeg")
        step_deg = 360.0 / count if step_deg is None else float(step_deg)
        start_deg = float(q.get("startAngleDeg") or 0.0)
        axis = gp_Ax1(gp_Pnt(float(center[0]), float(center[1]), 0.0), gp_Dir(0.0, 0.0, 1.0))
        # 首件（i=0）也必须带 startAngleDeg；旧实现从 i=1 开始，漏转了首件。
        for i in range(count):
            tr = gp_Trsf()
            tr.SetRotation(axis, math.radians(start_deg + i * step_deg))
            shapes.append(BRepBuilderAPI_Transform(base, tr, True).Shape())
    elif mode == "linear":
        shapes = [base]
        step = q.get("step") or [0.0, 0.0, 0.0]
        if not isinstance(step, (list, tuple)) or len(step) != 3:
            raise ValueError(f"{name}.step 需要 [dx, dy, dz]")
        for i in range(1, count):
            tr = gp_Trsf()
            tr.SetTranslation(gp_Vec(float(step[0]) * i, float(step[1]) * i,
                                     float(step[2]) * i))
            shapes.append(BRepBuilderAPI_Transform(base, tr, True).Shape())
    else:
        raise ValueError(f"{name}.mode 只支持 polar / linear，实际 {mode!r}")

    out = shapes[0]
    for extra in shapes[1:]:
        out = _fuse(out, extra)
    warnings.append(f"{name}: 阵列生成 {count} 份（{mode}）")
    return out


def _append_solid(q, kind, shape, g_adds, g_cuts, parts):
    """把图元产出的 shape 归到加料或切削（默认 add；cylinder/slot 的默认在各自分支处理）。"""
    if q.get("operation", "add") == "cut":
        g_cuts.append((q["name"], shape, q))
        return
    bnd = optimal_bounds(shape)
    g_adds.append((q["name"], kind, shape, False))
    parts.append({"name": q["name"], "kind": kind,
                  "box": [bnd["min"][0], bnd["max"][0], bnd["min"][1], bnd["max"][1],
                          bnd["min"][2], bnd["max"][2]],
                  "layerIndex": None})


def _stack_layers(p):
    x = _span(p["x"], f"{p['name']}.x")
    y = _span(p["y"], f"{p['name']}.y")
    z = _span(p["z"], f"{p['name']}.z")
    n = int(p["layers"])
    if n < 1:
        raise ValueError(f"{p['name']}.layers 必须 >= 1")
    gap = float(p.get("gap", 0.0) or 0.0)
    t = (z[1] - z[0] - (n - 1) * gap) / n
    if t <= 0:
        raise ValueError(f"{p['name']}: 层厚为负，间距 {gap} x {n - 1} 过大")
    inset = p.get("inset")
    out = []
    for i in range(n):
        z0 = z[0] + i * (t + gap)
        if isinstance(inset, (list, tuple)) and inset:
            ins = float(inset[i % len(inset)])
        elif isinstance(inset, (int, float)):
            ins = float(inset)
        else:
            ins = 0.0
        if 2 * ins >= (x[1] - x[0]):
            raise ValueError(f"{p['name']} 第 {i} 层 inset 过大")
        bbox = [x[0] + ins, x[1] - ins, y[0], y[1], z0, z0 + t]
        out.append((f"{p['name']}_{i:02d}", bbox,
                    _box([bbox[0], bbox[1]], [y[0], y[1]], [z0, z0 + t]), i))
    return out


def _slot_tool(p):
    axis = p.get("axis", "x")
    if axis not in ("x", "y"):
        raise ValueError(f"{p['name']}.axis 只支持 x / y")
    cx, cy = [float(v) for v in p["center"]]
    length = float(p["length"])
    width = float(p["width"])
    z = _span(p["z"], f"{p['name']}.z")
    straight = length - width
    if straight < 0:
        raise ValueError(f"{p['name']}: length 必须 >= width")
    if axis == "x":
        c1, c2 = (cx - straight / 2, cy), (cx + straight / 2, cy)
        bx, by = [cx - straight / 2, cx + straight / 2], [cy - width / 2, cy + width / 2]
    else:
        c1, c2 = (cx, cy - straight / 2), (cx, cy + straight / 2)
        bx, by = [cx - width / 2, cx + width / 2], [cy - straight / 2, cy + straight / 2]
    return _fuse(_fuse(_cyl(c1[0], c1[1], z, width), _cyl(c2[0], c2[1], z, width)),
                 _box(bx, by, z))


# ---------------- 截面：折线 + 圆弧（P2） ----------------
#
# section 的两种写法都支持：
#   点列（单环）  [[u, v], [u, v], ...]  或带凸度 [[u, v, bulge], ...]
#   环列表（多环） [[[u, v], ...], [[u, v], ...], ...]   第 1 环是外环，其余是孔
# bulge 用 DXF 约定：tan(圆心角/4)，正值表示从本点到下一点逆时针。

def _bulge_mid(u1, v1, u2, v2, bulge):
    """由起止点 + 凸度算出圆弧中点（三点法定圆弧用）。"""
    dx, dy = u2 - u1, v2 - v1
    chord = math.hypot(dx, dy)
    if chord < 1e-12:
        raise ValueError("section 相邻两点重合，无法定义圆弧段")
    theta = 4.0 * math.atan(float(bulge))        # 带符号圆心角
    alpha = theta / 2.0
    sin_alpha = math.sin(alpha)
    if abs(sin_alpha) < 1e-9:
        raise ValueError(f"section 的 bulge={bulge!r} 退化（换算出的圆心角接近 0）")
    radius = chord / (2.0 * sin_alpha)           # 带符号：正 = 逆时针
    nx, ny = -dy / chord, dx / chord             # 弦的左法向
    mid_u, mid_v = (u1 + u2) / 2.0, (v1 + v2) / 2.0
    centre_u = mid_u + radius * math.cos(alpha) * nx
    centre_v = mid_v + radius * math.cos(alpha) * ny
    a1 = math.atan2(v1 - centre_v, u1 - centre_u)
    a_mid = a1 + alpha
    r_abs = abs(radius)
    return (centre_u + r_abs * math.cos(a_mid), centre_v + r_abs * math.sin(a_mid))


def _bulge_segment_area(u1, v1, u2, v2, bulge):
    """圆弧段相对弦的弓形面积（带符号，正 = 逆时针凸出）。"""
    chord = math.hypot(u2 - u1, v2 - v1)
    if chord < 1e-12:
        return 0.0
    theta = 4.0 * math.atan(float(bulge))
    at = abs(theta)
    radius = chord / (2.0 * math.sin(at / 2.0))
    area = radius * radius / 2.0 * (at - math.sin(at))
    return area if bulge > 0 else -area


def _loop_signed_area(loop):
    """闭合环的带符号面积（含圆弧弓形修正），逆时针为正。"""
    chord_sum = 0.0
    arc_sum = 0.0
    n = len(loop)
    for i in range(n):
        a = loop[i]
        b = loop[(i + 1) % n]
        chord_sum += a[0] * b[1] - b[0] * a[1]
        if len(a) > 2 and abs(a[2]) > 1e-12:
            arc_sum += _bulge_segment_area(a[0], a[1], b[0], b[1], a[2])
    return chord_sum / 2.0 + arc_sum


def _section_loops(raw, name):
    """规范化 section：[点列] 或 [环列表] → 环列表，每点补齐成 [u, v, bulge]。

    一个环最少 2 个点：整圆可以写成两段 bulge=1 的半圆弧；
    纯直线环至少要 3 点，否则围不出面（在 _section_wire 里报）。
    """
    if not isinstance(raw, list) or len(raw) < 2:
        raise ValueError(f"{name}.section 需要至少 2 个点（纯直线环至少 3 个）")

    def is_point(p):
        return (isinstance(p, (list, tuple)) and len(p) in (2, 3)
                and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in p))

    if all(is_point(p) for p in raw):
        loops = [raw]
    elif all(isinstance(p, (list, tuple)) and len(p) >= 2 and all(is_point(q) for q in p)
             for p in raw):
        loops = list(raw)
    else:
        raise ValueError(
            f"{name}.section 必须是点列 [[u, v(, bulge)], ...] 或环列表 [[...], [...]]")

    normalized = []
    for index, loop in enumerate(loops):
        if len(loop) < 2:
            raise ValueError(
                f"{name}.section 第 {index + 1} 个环只有 {len(loop)} 个点，至少需要 2 个")
        points = []
        for p in loop:
            values = [float(x) for x in p]
            if len(values) == 2:
                values.append(0.0)
            if abs(values[2]) < 1e-12:
                values[2] = 0.0
            points.append(values)
        if len(points) == 2 and all(abs(p[2]) < 1e-12 for p in points):
            raise ValueError(
                f"{name}.section 第 {index + 1} 个环是 2 个直线点，围不出面："
                f"要么补到 3 点以上，要么给 bulge 画成圆弧")
        normalized.append(points)
    return normalized


def _segment_cross(p1, p2, p3, p4):
    """两线段严格相交（不含端点接触）。"""
    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    d1 = cross(p3, p4, p1)
    d2 = cross(p3, p4, p2)
    d3 = cross(p1, p2, p3)
    d4 = cross(p1, p2, p4)
    if min(abs(d1), abs(d2), abs(d3), abs(d4)) < 1e-12:
        return False      # 端点接触 / 共线不算自交
    return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0))


def _self_intersections(loop):
    """返回自交的段号对（0 基）。只对直线段判定，圆弧段按弦跳过以免误报。"""
    def straight(a):
        return len(a) <= 2 or abs(a[2]) < 1e-12

    n = len(loop)
    hits = []
    for i in range(n):
        a, b = loop[i], loop[(i + 1) % n]
        if not straight(a):
            continue
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            c, d = loop[j], loop[(j + 1) % n]
            if not straight(c):
                continue
            if _segment_cross((a[0], a[1]), (b[0], b[1]), (c[0], c[1]), (d[0], d[1])):
                hits.append((i, j))
    return hits


def _section_wire(loop, u_ax, v_ax, axis_idx, plane_val, name):
    """把点列编成 TopoDS_Wire（直线段 + 圆弧段混排）。"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire
    from OCP.GC import GC_MakeArcOfCircle

    def to_pnt(u, v):
        q = [0.0, 0.0, 0.0]
        q[u_ax], q[v_ax], q[axis_idx] = float(u), float(v), float(plane_val)
        return gp_Pnt(q[0], q[1], q[2])

    n = len(loop)
    maker = BRepBuilderAPI_MakeWire()
    for i in range(n):
        a, b = loop[i], loop[(i + 1) % n]
        bulge = a[2] if len(a) > 2 else 0.0
        if abs(bulge) < 1e-12:
            if math.hypot(b[0] - a[0], b[1] - a[1]) < 1e-12:
                raise ValueError(f"{name}.section 第 {i + 1} 段两点重合")
            edge_builder = BRepBuilderAPI_MakeEdge(to_pnt(a[0], a[1]), to_pnt(b[0], b[1]))
        else:
            mu, mv = _bulge_mid(a[0], a[1], b[0], b[1], bulge)
            arc = GC_MakeArcOfCircle(to_pnt(a[0], a[1]), to_pnt(mu, mv), to_pnt(b[0], b[1]))
            if not arc.IsDone():
                raise RuntimeError(
                    f"{name}.section 第 {i + 1} 段圆弧构造失败（bulge={bulge:g}）")
            edge_builder = BRepBuilderAPI_MakeEdge(arc.Value())
        if not edge_builder.IsDone():
            raise RuntimeError(f"{name}.section 第 {i + 1} 段无法生成边")
        maker.Add(edge_builder.Edge())
    if not maker.IsDone():
        raise RuntimeError(
            f"{name}.section 无法闭合为 wire（点序错误、相邻点不连续，或圆弧端点对不上）")
    return maker.Wire()


def _make_section_face(loops, u_ax, v_ax, axis_idx, plane_val, name):
    """多环截面：第 1 环外环（逆时针），其余为孔环（顺时针）。"""
    from OCP.BRepCheck import BRepCheck_Analyzer

    wires = []
    for index, loop in enumerate(loops):
        wire = _section_wire(loop, u_ax, v_ax, axis_idx, plane_val, name)
        is_ccw = _loop_signed_area(loop) > 0
        if is_ccw != (index == 0):
            # Reversed() 返回 TopoDS_Shape，Add() 只收 TopoDS_Wire，必须显式转回来
            wire = TopoDS.Wire_s(wire.Reversed())
        wires.append(wire)

    maker = BRepBuilderAPI_MakeFace(wires[0], True)
    for wire in wires[1:]:
        maker.Add(wire)
    if not maker.IsDone():
        raise RuntimeError(
            f"{name}: 截面无法成面（自交、退化，或内外环方向/包络冲突）")
    face = maker.Face()
    if face.IsNull():
        raise RuntimeError(f"{name}: 截面成面结果为空（自交或退化）")
    if not BRepCheck_Analyzer(face).IsValid():
        raise ValueError(f"{name}: 截面自交或退化，请检查 section 点序")
    return face


def _loft_shape(q, name):
    """用两个或更多闭合单环截面构造真实放样实体。

    每个截面独立声明 plane/offset；offset 是截面平面法向轴上的坐标。
    初版明确不支持孔环，绝不把第二环及后续环静默丢掉。
    """
    sections = q.get("sections")
    if not isinstance(sections, list) or len(sections) < 2:
        raise ValueError(f"{name}: loft.sections 至少需要 2 个闭合截面")
    ruled = q.get("ruled", False)
    if not isinstance(ruled, bool):
        raise ValueError(f"{name}.ruled 必须是布尔值（默认 false）")

    maker = BRepOffsetAPI_ThruSections(True, ruled, 1.0e-6)
    for index, item in enumerate(sections):
        label = f"{name}.sections[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{label} 必须是 {{plane, offset, section}} 对象")
        plane = str(item.get("plane", "")).lower()
        if plane not in PLANE_AXES:
            raise ValueError(f"{label}.plane 只支持 xy/xz/yz，实际 {item.get('plane')!r}")
        offset_raw = item.get("offset")
        if isinstance(offset_raw, bool) or not isinstance(offset_raw, (int, float)):
            raise ValueError(f"{label}.offset 必须是有限数字")
        offset = float(offset_raw)
        if not math.isfinite(offset):
            raise ValueError(f"{label}.offset 必须是有限数字")

        loops = _section_loops(item.get("section"), label)
        if len(loops) != 1:
            raise ValueError(
                f"{label}: loft 初版每个截面只支持单环，检测到 {len(loops)} 个环；"
                "孔环不会被忽略，请拆成独立 loft 后显式布尔切除")
        loop = loops[0]
        hits = _self_intersections(loop)
        if hits:
            detail = "、".join(f"第 {a + 1} 段×第 {b + 1} 段" for a, b in hits[:4])
            raise ValueError(f"{label}.section 自交：{detail}")

        u_ax, v_ax = PLANE_AXES[plane]
        normal_idx = 3 - u_ax - v_ax
        # 临时成面只用于验证（含圆弧截面的退化/自交），实际放样输入仍是 wire。
        try:
            _make_section_face(loops, u_ax, v_ax, normal_idx, offset, label)
            wire = _section_wire(loop, u_ax, v_ax, normal_idx, offset, label)
        except (ValueError, RuntimeError) as exc:
            raise ValueError(f"{label}: 闭合截面无效（可能自交或退化）：{exc}") from None
        if _loop_signed_area(loop) < 0:
            wire = TopoDS.Wire_s(wire.Reversed())
        try:
            maker.AddWire(wire)
        except Exception as exc:
            raise RuntimeError(f"{label}: loft 添加截面失败：{type(exc).__name__}: {exc}") from None

    try:
        maker.Build()
    except Exception as exc:
        raise RuntimeError(f"{name}: loft 构造异常：{type(exc).__name__}: {exc}") from None
    if not maker.IsDone():
        raise RuntimeError(
            f"{name}: loft 构造失败（检查截面顺序、对应边数、偏移间距及是否自穿）")
    try:
        shape = maker.Shape()
    except Exception as exc:
        raise RuntimeError(f"{name}: loft 取结果失败：{type(exc).__name__}: {exc}") from None
    from OCP.BRepCheck import BRepCheck_Analyzer
    if shape.IsNull() or _solid_count(shape) != 1 or volume(shape) <= 0:
        raise RuntimeError(f"{name}: loft 未生成唯一正体积实体")
    if not BRepCheck_Analyzer(shape).IsValid():
        raise RuntimeError(f"{name}: loft 产出的 B-Rep 无效（可能自穿或截面退化）")
    return shape


def load_spec(path):
    # utf-8-sig 兼容 Windows PowerShell 写出的 BOM（Set-Content -Encoding UTF8 会带 BOM）
    spec = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if spec.get("schemaVersion") != "1.0":
        raise ValueError(f"schemaVersion 必须为 '1.0'，收到 {spec.get('schemaVersion')!r}")
    if not spec.get("name"):
        raise ValueError("缺少 name")
    solids_mode = spec.get("solidsMode")
    if solids_mode is not None and str(solids_mode).lower() not in ("keep", "largest"):
        raise ValueError(f"solidsMode 只支持 keep / largest，收到 {solids_mode!r}")
    prims = spec.get("primitives")
    if not isinstance(prims, list) or not prims:
        raise ValueError("primitives 必须是非空数组")
    for i, p in enumerate(prims):
        t = p.get("type")
        if t not in SUPPORTED:
            raise ValueError(f"primitives[{i}].type={t!r} 不支持，可选 {SUPPORTED}")
        if not p.get("name"):
            raise ValueError(f"primitives[{i}] 缺少 name")
        if p.get("rotationDeg"):
            raise ValueError(f"primitives[{i}]: rotationDeg 第一版未实现")
        if t in ("box", "stack"):
            for k in ("x", "y", "z"):
                _span(p.get(k), f"{p['name']}.{k}")
        if t == "stack" and int(p.get("layers", 0)) < 1:
            raise ValueError(f"{p['name']}.layers 必须 >= 1")
        if t == "cylinder":
            for k in ("diameter", "diameter2", "inner_diameter"):
                if p.get(k) is not None:
                    try:
                        float(p[k])
                    except (TypeError, ValueError):
                        raise ValueError(f"{p['name']}.{k} 必须是数字，收到 {p[k]!r}") from None
        if p.get("operation") is not None and p["operation"] not in ("cut", "add"):
            raise ValueError(f"{p['name']}.operation 只支持 cut / add")
    return spec


def build(spec):
    """按 phase 分组顺序执行：每个 phase 内先 fuse 该 phase 的 add，再施加该 phase 的 cut。

    phase 默认 0。phase 的意义是支持"先挖槽、再填凸台"这类必须有序的操作：
      phase 0: 主体（add）
      phase 1: 环槽（cut）
      phase 2: 中心凸盘（add）
      phase 3: 孔（cut）
    stack 图元的每一层始终独立，不受 phase 影响。
    """
    prims = spec["primitives"]
    parts, warnings, operations = [], [], []
    stray_adds = []            # 与主体无体积交集的加料图元名（末尾合并成一条警告）
    layer_solids = []          # stack 层，始终独立
    base = None                # 累积的单一实体

    phases = sorted({int(p.get("phase", 0)) for p in prims})

    for ph in phases:
        group = [q for q in prims if int(q.get("phase", 0)) == ph]
        g_adds, g_cuts, g_fillets = [], [], []

        for q in group:
            t = q["type"]
            kind = q.get("kind") or ("hard" if t == "box" else
                                    "foil" if t == "stack" else "feature")
            if t == "box":
                x, y, z = (_span(q[k], f"{q['name']}.{k}") for k in ("x", "y", "z"))
                if q.get("operation", "add") == "cut":
                    g_cuts.append((q["name"], _box(x, y, z), q))
                else:
                    g_adds.append((q["name"], kind, _box(x, y, z), False))
                    parts.append({"name": q["name"], "kind": kind,
                                  "box": [x[0], x[1], y[0], y[1], z[0], z[1]],
                                  "layerIndex": None})
            elif t == "stack":
                for layer_name, bbox, shape, idx in _stack_layers(q):
                    if q.get("operation", "add") == "cut":
                        # 也允许把每一层当成独立切削工具，不再把 operation=cut 静默当成 add。
                        g_cuts.append((layer_name, shape, q))
                    else:
                        layer_solids.append((layer_name, kind, shape))
                        parts.append({"name": layer_name, "kind": kind, "box": bbox,
                                      "layerIndex": idx, "pattern": q["name"]})
            elif t == "cylinder":
                axis = q.get("axis", "z")
                cx, cy = float(q["x"]), float(q["y"])
                z = _span(q["z"], f"{q['name']}.z")
                d = float(q["diameter"])
                if d <= 0:
                    raise ValueError(f"{q['name']}.diameter 必须 > 0")
                d2 = q.get("diameter2")
                inner = q.get("inner_diameter")
                shape = _cyl_taper(cx, cy, z, d, axis, d2, inner)
                rmax = max(d, float(d2)) / 2.0 if d2 is not None else d / 2.0
                if q.get("operation", "cut") == "cut":
                    g_cuts.append((q["name"], shape, q))
                else:
                    g_adds.append((q["name"], kind, shape, False))
                    parts.append({"name": q["name"], "kind": kind,
                                  "box": [cx - rmax, cx + rmax, cy - rmax, cy + rmax,
                                          z[0], z[1]], "layerIndex": None})
            elif t == "slot":
                shape = _slot_tool(q)
                if q.get("operation", "cut") != "cut":
                    raise ValueError(f"{q['name']}: slot 目前只支持 operation=cut")
                g_cuts.append((q["name"], shape, q))
            elif t == "prism":
                x, y, z = (_span(q[k], f"{q['name']}.{k}") for k in ("x", "y", "z"))
                r = float(q.get("radius", 0.0) or 0.0)
                shape = _prism_z(x, y, z, r)
                # prism 语义是"主体"，默认 add（与 cylinder 默认 cut 相反）
                if q.get("operation", "add") == "cut":
                    g_cuts.append((q["name"], shape, q))
                else:
                    g_adds.append((q["name"], kind, shape, False))
                    parts.append({"name": q["name"], "kind": kind,
                                  "box": [x[0], x[1], y[0], y[1], z[0], z[1]],
                                  "layerIndex": None})
            elif t == "extrude":
                # 任意闭合截面沿指定轴拉伸（折线 + 圆弧，可多环带孔）
                loops = _section_loops(q.get("section") or q.get("points"), q["name"])
                ax = str(q.get("axis", "y")).lower()
                if ax not in AXIS_INDEX:
                    raise ValueError(f"{q['name']}.axis 必须是 x/y/z，实际 {ax!r}")
                rng = q.get("range") or q.get("z")
                if not isinstance(rng, list) or len(rng) != 2:
                    raise ValueError(f"{q['name']}.range 需要 [下限, 上限]")
                r0, r1 = float(rng[0]), float(rng[1])
                plane = str(q.get("plane", "xz")).lower()
                maps = {"xz": (0, 2), "xy": (0, 1), "yz": (1, 2)}
                if plane not in maps:
                    raise ValueError(f"{q['name']}.plane 只支持 xy/xz/yz，实际 {plane!r}")
                u_ax, v_ax = maps[plane]
                axis_idx = AXIS_INDEX[ax]
                if axis_idx in (u_ax, v_ax):
                    raise ValueError(
                        f"{q['name']}: axis={ax} 不能与 plane={plane} 的截面方向重叠")
                for loop_index, loop in enumerate(loops):
                    hits = _self_intersections(loop)
                    if hits:
                        detail = "、".join(f"第 {a + 1} 段×第 {b + 1} 段" for a, b in hits[:4])
                        more = f"（另有 {len(hits) - 4} 处）" if len(hits) > 4 else ""
                        raise ValueError(
                            f"{q['name']}.section 第 {loop_index + 1} 个环自交：{detail}{more}")
                face = _make_section_face(loops, u_ax, v_ax, axis_idx, r0, q["name"])
                vec = [0.0, 0.0, 0.0]
                vec[axis_idx] = r1 - r0
                pr = BRepPrimAPI_MakePrism(face, gp_Vec(vec[0], vec[1], vec[2]))
                if not pr.IsDone():
                    raise RuntimeError(f"{q['name']}: extrude 拉伸失败")
                shape = pr.Shape()
                _append_solid(q, kind, shape, g_adds, g_cuts, parts)
            elif t == "loft":
                shape = _loft_shape(q, q["name"])
                _append_solid(q, kind, shape, g_adds, g_cuts, parts)
            elif t == "revolve":
                shape = _revolve_shape(q, q["name"])
                _append_solid(q, kind, shape, g_adds, g_cuts, parts)
            elif t == "pattern":
                shape = _pattern_shape(q, q["name"], warnings)
                _append_solid(q, kind, shape, g_adds, g_cuts, parts)
            elif t in ("sphere", "torus", "cone"):
                if t == "sphere":
                    shape = _sphere_shape(q, q["name"])
                elif t == "torus":
                    shape = _torus_shape(q, q["name"])
                else:
                    shape = _cone_shape(q, q["name"])
                _append_solid(q, kind, shape, g_adds, g_cuts, parts)
            elif t == "fillet":
                r = float(q.get("radius") or 0.0)
                if r <= 0:
                    raise ValueError(f"{q['name']}.radius 必须 > 0")
                on_failure = str(q.get("onFailure", "error")).lower()
                if on_failure not in ("error", "warn"):
                    raise ValueError(f"{q['name']}.onFailure 只支持 error / warn")
                g_fillets.append((q["name"], r, q.get("edges", "all"), on_failure))
            else:
                # 不能静默跳过：未知类型会让"没有 add 图元"的报错误导排查方向
                raise ValueError(
                    f"{q.get('name', '?')}: 未支持的图元类型 {t!r}，"
                    f"可选 {', '.join(SUPPORTED)}")

        # 本 phase 的 add 逐个并入 base（并集满足结合律，与先组内合并等价），
        # 无体积交集的加料在这里变成显式警告，不再静默。
        for a_name, _k, shp, _isl in g_adds:
            base = shp if base is None else _fuse_checked(base, shp, a_name, stray_adds)

        # 本 phase 的 cut 同时施加到主体和已经存在的每个 stack 层。
        # 无材料去除按“整个切削请求”判定：局部孔只切到部分层时，不要求每层都有体积变化。
        for cname, tool, cut_q in g_cuts:
            allow_noop = bool(cut_q.get("allowNoOp", False))
            target_count = (1 if base is not None else 0) + len(layer_solids)
            if target_count == 0:
                msg = f"{cname}: 布尔切除没有可作用的主体或 stack 层 (phase {ph})"
                if not allow_noop:
                    raise RuntimeError(msg + "；如确属有意空操作，设 allowNoOp=true")
                warnings.append(msg + "；allowNoOp=true，保留当前模型")
                operations.append({"type": "cut", "name": cname, "phase": ph,
                                   "status": "skipped", "targetCount": 0,
                                   "reason": "没有可作用目标"})
                continue

            before_total = ((volume(base) if base is not None else 0.0)
                            + sum(volume(item[2]) for item in layer_solids))
            failures = []
            deltas = []

            def cut_target(current, label):
                try:
                    op = BRepAlgoAPI_Cut(current, tool)
                    op.Build()
                    if not op.IsDone():
                        raise RuntimeError("OCC BRepAlgoAPI_Cut.IsDone=false")
                    return _keep_cut_result(op.Shape(), f"{cname}/{label}", warnings,
                                            spec.get("solidsMode", "keep"))
                except Exception as exc:
                    if not allow_noop:
                        raise RuntimeError(
                            f"{cname}: 布尔切除失败（目标 {label}，phase {ph}）："
                            f"{type(exc).__name__}: {exc}") from None
                    failures.append(f"{label}: {type(exc).__name__}: {exc}")
                    return current

            next_base = base
            if base is not None:
                next_base = cut_target(base, "base")
                deltas.append(volume(base) - volume(next_base))
            next_layers = []
            for layer_name, layer_kind, layer_shape in layer_solids:
                next_shape = cut_target(layer_shape, layer_name)
                deltas.append(volume(layer_shape) - volume(next_shape))
                next_layers.append((layer_name, layer_kind, next_shape))

            after_total = before_total - sum(deltas)
            removed = before_total - after_total
            threshold = max(abs(before_total) * 1.0e-9, 1.0e-9)
            changed = sum(1 for delta in deltas if delta > threshold)
            if failures:
                status = "failed"
                warnings.append(
                    f"{cname}: allowNoOp=true，{len(failures)} 个目标布尔失败并保留原形："
                    + "；".join(failures[:4]))
            elif removed <= threshold:
                if not allow_noop:
                    raise RuntimeError(
                        f"{cname}: 布尔切除未去除材料（切除前 {before_total:.12g} mm³，"
                        f"切除后 {after_total:.12g} mm³，体积变化 {removed:.6g} mm³，"
                        f"阈值 {threshold:.6g} mm³）；如确属有意空操作，设 allowNoOp=true")
                status = "noop"
                warnings.append(
                    f"{cname}: 布尔切除体积变化 {removed:.6g} mm³ ≤ {threshold:.6g} mm³，"
                    "allowNoOp=true，已显式允许空操作")
            else:
                status = "applied"
            base, layer_solids = next_base, next_layers
            operations.append({"type": "cut", "name": cname, "phase": ph,
                               "status": status, "targetCount": target_count,
                               "changedTargetCount": changed,
                               "removedVolumeMm3": float(removed),
                               "noOpThresholdMm3": float(threshold),
                               "failedTargetCount": len(failures)})

        # 本 phase 的 3D 圆角（在 cut 之后、下一个 phase 之前）。
        for fname, radius, which, on_failure in g_fillets:
            if base is None:
                msg = "未执行：没有可倒圆的主体（stack-only 模型请逐层建模后选择主体）"
                if on_failure != "warn":
                    raise RuntimeError(f"{fname}: {msg}")
            else:
                base, msg = _apply_fillet(base, radius, which, name=fname,
                                          on_failure=on_failure)
            applied = not msg.startswith("未执行")
            if msg:
                warnings.append(f"{fname}: {msg}")
            operations.append({"type": "fillet", "name": fname, "phase": ph,
                               "status": "applied" if applied else "skipped",
                               "selector": which, "detail": msg})

    if base is None and not layer_solids:
        raise ValueError("没有任何 add 图元，无法生成实体")

    if len(phases) > 1:
        warnings.append(f"分 {len(phases)} 个 phase 顺序执行：{phases}")

    if stray_adds:
        shown = "、".join(stray_adds[:10]) + ("…" if len(stray_adds) > 10 else "")
        warnings.append(
            f"{len(stray_adds)} 个加料图元与主体没有体积交集，已按独立实体保留：{shown}"
            f"（若是同心环/独立件，属正常；若本意是并入主体，请检查坐标）")

    solids = []
    if base is not None:
        if volume(base) <= 0.0:
            warnings.append("主体被切除后体积为 0，已跳过")
        else:
            solids.append(base)
    solids.extend(s[2] for s in layer_solids)

    comp = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(comp)
    for s in solids:
        builder.Add(comp, s)

    cuts_total = sum(1 for q in prims
                     if q.get("operation", "cut" if q["type"] in ("cylinder", "slot") else "add") == "cut")
    theo = None
    if cuts_total == 0:
        # 按图元真实截面算（bbox 对 extrude / 圆弧截面会虚胖），不认识的图元返回 None
        try:
            theo = theoretical_volume(spec)
        except Exception:
            theo = None
    else:
        warnings.append("含布尔切除：理论体积未解析计算，请用首次实测值填入 expect.volumeMm3")
    return BuildResult(shape=comp, parts=parts, warnings=warnings,
                       theoretical_volume=theo, operations=operations)


def _revolve_shape(q, name):
    """剖面绕平面内的轴旋转（P3）。默认 xz 平面剖面，绕 Z 轴转 360°。"""
    loops = _section_loops(q.get("profile") or q.get("section") or q.get("points"), name)
    if len(loops) > 1:
        raise ValueError(
            f"{name}: revolve 只接受单环 profile（多环请拆成多个 revolve 再用布尔组合）")
    plane = str(q.get("plane", "xz")).lower()
    if plane not in PLANE_AXES:
        raise ValueError(f"{name}.plane 只支持 xy/xz/yz，实际 {plane!r}")
    u_ax, v_ax = PLANE_AXES[plane]
    ax = str(q.get("axis", "z")).lower()
    if ax not in AXIS_INDEX:
        raise ValueError(f"{name}.axis 必须是 x/y/z，实际 {ax!r}")
    axis_idx = AXIS_INDEX[ax]
    normal_idx = 3 - u_ax - v_ax
    if axis_idx == normal_idx:
        raise ValueError(
            f"{name}: axis={ax} 垂直于 profile 平面 {plane}，无法绕它旋转剖面")
    angle = float(q.get("angle", 360.0))
    if abs(angle) <= 1e-9:
        raise ValueError(f"{name}.angle 不能为 0")

    loop = loops[0]
    # 到旋转轴的距离坐标取决于轴是截面 u 轴还是 v 轴；旧版永远检查 u，
    # 因而 plane=xy/axis=x 时会漏掉 v(y) 跨轴的自穿剖面。
    radial_is_u = axis_idx == v_ax
    radial = [p[0] if radial_is_u else p[1] for p in loop]
    radial_name = "u" if radial_is_u else "v"
    if min(radial) < -1e-9 < max(radial):
        raise ValueError(
            f"{name}: profile 跨在旋转轴上（{plane} 平面内 {radial_name} 坐标有正有负），"
            f"旋转体会自穿；请把剖面整体移到轴的一侧")

    face = _make_section_face(loops, u_ax, v_ax, normal_idx, 0.0, name)
    vec = [0.0, 0.0, 0.0]
    vec[axis_idx] = 1.0
    axis1 = gp_Ax1(gp_Pnt(0.0, 0.0, 0.0), gp_Dir(vec[0], vec[1], vec[2]))
    center = q.get("center") or [0.0, 0.0, 0.0]
    if not isinstance(center, (list, tuple)) or len(center) != 3:
        raise ValueError(f"{name}.center 需要 [x, y, z]")
    center = [float(v) for v in center]
    if not all(math.isfinite(v) for v in center):
        raise ValueError(f"{name}.center 必须是有限坐标")

    op = BRepPrimAPI_MakeRevol(face, axis1, math.radians(angle), True)
    if not op.IsDone():
        raise RuntimeError(f"{name}: revolve 失败（剖面压在轴上或几何自穿）")
    shape = op.Shape()
    if any(abs(v) > 1.0e-15 for v in center):
        from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
        tr = gp_Trsf()
        tr.SetTranslation(gp_Vec(*center))
        shape = BRepBuilderAPI_Transform(shape, tr, True).Shape()
    return shape


def _sphere_shape(q, name):
    """球：radius 或 diameter + center。"""
    radius = q.get("radius")
    if radius is None:
        diameter = q.get("diameter")
        if diameter is None:
            raise ValueError(f"{name}: sphere 需要 radius 或 diameter")
        radius = float(diameter) / 2.0
    radius = float(radius)
    if radius <= 0:
        raise ValueError(f"{name}.radius 必须 > 0")
    center = q.get("center") or [0.0, 0.0, 0.0]
    if not isinstance(center, (list, tuple)) or len(center) != 3:
        raise ValueError(f"{name}.center 需要 [x, y, z]")
    return BRepPrimAPI_MakeSphere(gp_Pnt(*[float(c) for c in center]), radius).Shape()


def _torus_shape(q, name):
    """圆环：radius（环中心半径）+ tube_radius/diameter，可选 center/axis。"""
    radius = float(q.get("radius") or 0.0)
    tube = q.get("tube_radius")
    if tube is None:
        tube_d = q.get("tube_diameter") or q.get("diameter")
        if tube_d is None:
            raise ValueError(f"{name}: torus 需要 tube_radius（或 tube_diameter/diameter）")
        tube = float(tube_d) / 2.0
    tube = float(tube)
    if radius <= 0 or tube <= 0:
        raise ValueError(f"{name}: torus 的 radius 与 tube_radius 都必须 > 0")
    if tube >= radius:
        raise ValueError(f"{name}: torus 的 tube_radius 必须小于 radius（否则自穿）")
    center = q.get("center") or [0.0, 0.0, 0.0]
    if not isinstance(center, (list, tuple)) or len(center) != 3:
        raise ValueError(f"{name}.center 需要 [x, y, z]")
    ax = str(q.get("axis", "z")).lower()
    if ax not in AXIS_INDEX:
        raise ValueError(f"{name}.axis 必须是 x/y/z，实际 {ax!r}")
    vec = [0.0, 0.0, 0.0]
    vec[AXIS_INDEX[ax]] = 1.0
    axes = gp_Ax2(gp_Pnt(*[float(c) for c in center]), gp_Dir(vec[0], vec[1], vec[2]))
    return BRepPrimAPI_MakeTorus(axes, radius, tube).Shape()


def _cone_shape(q, name):
    """圆锥台：等价于带 diameter2 的 cylinder（单列出来只为语义清楚）。"""
    if q.get("diameter2") is None:
        raise ValueError(f"{name}: cone 需要 diameter2（大端/小端两个直径，允许一端为 0）")
    axis = str(q.get("axis", "z")).lower()
    cx, cy = float(q["x"]), float(q["y"])
    z = _span(q["z"], f"{name}.z")
    return _cyl_taper(cx, cy, z, float(q["diameter"]), axis,
                      float(q["diameter2"]), q.get("inner_diameter"))


def _prism_z(x, y, z, radius=0.0):
    """矩形截面（可四角 2D 圆角）沿 +Z 从 z[0] 拉伸到 z[1]。"""
    w = BRepBuilderAPI_MakePolygon(
        gp_Pnt(x[0], y[0], 0.0), gp_Pnt(x[1], y[0], 0.0),
        gp_Pnt(x[1], y[1], 0.0), gp_Pnt(x[0], y[1], 0.0), True).Wire()
    face = BRepBuilderAPI_MakeFace(w).Face()
    if radius > 0:
        mk = BRepFilletAPI_MakeFillet2d(face)
        vm = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(face, TopAbs_VERTEX, vm)
        if vm.Extent() == 0:
            raise ValueError("prism 圆角失败：截面没有顶点")
        for i in range(vm.Extent()):
            mk.AddFillet(TopoDS.Vertex_s(vm.FindKey(i + 1)), float(radius))
        mk.Build()
        if not mk.IsDone():
            raise RuntimeError(f"prism 四角圆角 R{radius} 失败：status={mk.Status()}")
        face = mk.Shape()
    op = BRepPrimAPI_MakePrism(face, gp_Vec(0.0, 0.0, z[1] - z[0]))
    if not op.IsDone():
        raise RuntimeError("prism 拉伸失败")
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Trsf
    tr = gp_Trsf()
    tr.SetTranslation(gp_Vec(0.0, 0.0, z[0]))
    return BRepBuilderAPI_Transform(op.Shape(), tr, True).Shape()


def _fillet_edge_data(edge, need_direction=False):
    """返回边质心、长度；直线边在需要时还返回单位方向。"""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepGProp import BRepGProp
    from OCP.GeomAbs import GeomAbs_Line
    from OCP.GProp import GProp_GProps

    props = GProp_GProps()
    BRepGProp.LinearProperties_s(edge, props)
    center = props.CentreOfMass()
    point = (float(center.X()), float(center.Y()), float(center.Z()))
    length = float(props.Mass())
    direction = None
    if need_direction:
        curve = BRepAdaptor_Curve(edge)
        if curve.GetType() == GeomAbs_Line:
            raw = curve.Line().Direction()
            direction = (float(raw.X()), float(raw.Y()), float(raw.Z()))
    return point, length, direction


def _select_fillet_edges(edges, selector):
    """按边质心/长度/可行直线方向筛选；返回 (选中边, 可读选择器说明)。"""
    if isinstance(selector, str):
        if selector.lower() != "all":
            raise ValueError(f"fillet.edges 字符串只支持 'all'，收到 {selector!r}")
        return list(edges), "all"
    if not isinstance(selector, dict):
        raise ValueError("fillet.edges 必须是 'all' 或对象选择器")
    allowed = {"axis", "center", "tolerance", "bbox", "minLength", "maxLength"}
    unknown = sorted(set(selector) - allowed)
    if unknown:
        raise ValueError(f"fillet.edges 含未知字段 {unknown}；可用 {sorted(allowed)}")

    axis = selector.get("axis")
    if axis is not None:
        axis = str(axis).lower()
        if axis not in AXIS_INDEX:
            raise ValueError(f"fillet.edges.axis 只支持 x/y/z，收到 {selector.get('axis')!r}")
    tolerance = float(selector.get("tolerance", 1.0e-6))
    if not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError("fillet.edges.tolerance 必须是 >=0 的有限数字")

    center = selector.get("center")
    if center is not None:
        if not isinstance(center, (list, tuple)) or len(center) != 3:
            raise ValueError("fillet.edges.center 需要 [x, y, z]")
        center = tuple(float(v) for v in center)
        if not all(math.isfinite(v) for v in center):
            raise ValueError("fillet.edges.center 必须是有限坐标")
    bbox = selector.get("bbox")
    if bbox is not None:
        if not isinstance(bbox, dict) or "min" not in bbox or "max" not in bbox:
            raise ValueError("fillet.edges.bbox 需要 {min:[x,y,z], max:[x,y,z]}")
        lo, hi = bbox["min"], bbox["max"]
        if not all(isinstance(v, (list, tuple)) and len(v) == 3 for v in (lo, hi)):
            raise ValueError("fillet.edges.bbox.min/max 都必须是长度 3 的数组")
        lo, hi = tuple(float(v) for v in lo), tuple(float(v) for v in hi)
        if not all(math.isfinite(v) for v in lo + hi) or any(lo[i] > hi[i] for i in range(3)):
            raise ValueError("fillet.edges.bbox 坐标无效或 min 大于 max")
        bbox = (lo, hi)

    min_length = selector.get("minLength")
    max_length = selector.get("maxLength")
    if min_length is not None:
        min_length = float(min_length)
    if max_length is not None:
        max_length = float(max_length)
    for label, value in (("minLength", min_length), ("maxLength", max_length)):
        if value is not None and (not math.isfinite(value) or value < 0):
            raise ValueError(f"fillet.edges.{label} 必须是 >=0 的有限数字")
    if min_length is not None and max_length is not None and min_length > max_length:
        raise ValueError("fillet.edges.minLength 不能大于 maxLength")

    selected = []
    for edge in edges:
        point, length, direction = _fillet_edge_data(edge, axis is not None)
        if axis is not None:
            # 曲线边没有唯一轴向，不在 axis 选择器下猜测“可行方向”。
            if direction is None or abs(direction[AXIS_INDEX[axis]]) < 1.0 - 1.0e-7:
                continue
        if center is not None:
            distance = math.sqrt(sum((point[i] - center[i]) ** 2 for i in range(3)))
            if distance > tolerance:
                continue
        if bbox is not None:
            lo, hi = bbox
            if any(point[i] < lo[i] - tolerance or point[i] > hi[i] + tolerance
                   for i in range(3)):
                continue
        if min_length is not None and length < min_length - 1.0e-9:
            continue
        if max_length is not None and length > max_length + 1.0e-9:
            continue
        selected.append(edge)
    return selected, "object"


def _apply_fillet(shape, radius, which="all", name="fillet", on_failure="error"):
    """选择性倒 3D 圆角，返回 (shape, 执行信息)。

    默认任何无匹配或构造失败都抛错；只有 onFailure='warn' 才保留原形并返回警告。
    """
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopoDS import TopoDS as _T

    on_failure = str(on_failure).lower()
    if on_failure not in ("error", "warn"):
        raise ValueError(f"{name}.onFailure 只支持 error / warn")
    edges = []
    em = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_EDGE, em)
    for i in range(em.Extent()):
        edges.append(_T.Edge_s(em.FindKey(i + 1)))
    selected = []

    def fail(reason):
        detail = f"未执行：{reason}；筛选后 {len(selected)}/{len(edges)} 条边"
        if on_failure == "warn":
            return shape, detail
        raise RuntimeError(f"{name}: {detail}")

    if not edges:
        return fail("没有可倒圆的棱边")
    try:
        selected, _selector_kind = _select_fillet_edges(edges, which)
    except Exception as exc:
        return fail(f"边选择器无效：{type(exc).__name__}: {exc}")
    if not selected:
        return fail("选择器没有匹配任何棱边")

    try:
        mk = BRepFilletAPI_MakeFillet(shape)
    except Exception as exc:
        return fail(f"R{radius:g} 圆角器构造异常：{type(exc).__name__}: {exc}")
    for index, edge in enumerate(selected):
        try:
            mk.Add(float(radius), edge)
        except Exception as exc:
            return fail(
                f"R{radius:g} 第 {index + 1} 条目标边添加失败：{type(exc).__name__}: {exc}")
    try:
        mk.Build()
    except Exception as exc:
        return fail(f"R{radius:g} 圆角构造异常：{type(exc).__name__}: {exc}")
    if not mk.IsDone():
        return fail(f"R{radius:g} 圆角构造失败（目标边相切、过窄或半径过大）")
    try:
        out = mk.Shape()
    except Exception as exc:
        return fail(f"R{radius:g} 圆角取结果异常：{type(exc).__name__}: {exc}")
    if out.IsNull() or volume(out) <= 0 or not BRepCheck_Analyzer(out).IsValid():
        return fail(f"R{radius:g} 圆角产出无效实体")
    return out, f"已应用 R{radius:g} 圆角：筛选后 {len(selected)}/{len(edges)} 条边"


def _largest_if_compound(shape):
    solids = []
    ex = TopExp_Explorer(shape, TopAbs_SOLID)
    while ex.More():
        solids.append(TopoDS.Solid_s(ex.Current()))
        ex.Next()
    if len(solids) <= 1:
        return shape
    return max(solids, key=volume)


def _keep_cut_result(shape, cname, warnings, mode="keep"):
    """保留布尔切除后的全部实体，只丢弃数值噪声级碎片。

    旧版一律取"最大块"，会把真空出来的实体静默丢掉——贯穿环形槽把方块切成
    「中心柱 + 4 个角柱」时，体积直接少掉 4/5（P1 实测 493.14 → 235.62）。
    真正该丢的只有布尔残留的极小碎片，阈值取总体积的 1e-6。

    mode="largest" 回到旧行为（只留最大块），用于既有 spec 需要逐位复现旧结果时，
    在 spec 顶层写 `"solidsMode": "largest"`。
    """
    solids = []
    ex = TopExp_Explorer(shape, TopAbs_SOLID)
    while ex.More():
        solids.append(TopoDS.Solid_s(ex.Current()))
        ex.Next()
    if len(solids) <= 1:
        return shape
    if str(mode).lower() == "largest":
        measured = [(volume(s), s) for s in solids]
        kept_volume, kept = max(measured, key=lambda item: item[0])
        discarded_volume = sum(v for v, _s in measured) - kept_volume
        warnings.append(
            f"{cname}: solidsMode=largest 丢弃 {len(solids) - 1} 个实体，"
            f"丢弃体积 {discarded_volume:.9g} mm³，保留最大实体 {kept_volume:.9g} mm³")
        return kept
    measured = [(volume(s), s) for s in solids]
    total = sum(v for v, _ in measured)
    floor = max(total * 1e-6, 1e-9)
    keep = [(v, s) for v, s in measured if v > floor]
    dropped = len(solids) - len(keep)
    if dropped:
        warnings.append(f"{cname}: 切除后丢弃 {dropped} 个碎片（单块体积 < 总体积 1e-6）")
    if len(keep) == 1:
        return keep[0][1]
    warnings.append(
        f"{cname}: 切除后留下 {len(keep)} 个分离实体（总体积 {total:.3f} mm³），已全部保留"
        f"；若这就是旧版的「只留最大块」语义，请在 spec 顶层加 \"solidsMode\": \"largest\"")
    comp = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(comp)
    for _v, s in keep:
        builder.Add(comp, s)
    return comp


def export(shape, step_path, lock_path=None):
    unit, schema = DEFAULT_UNIT, DEFAULT_SCHEMA
    if lock_path:
        lock = json.loads(Path(lock_path).read_text(encoding="utf-8-sig"))["step"]
        unit, schema = lock["unit"], lock["schema"]
    p = export_step(shape, step_path, unit=unit, schema=schema)
    return evidence(read_step(p))


def theoretical_volume(spec):
    """无布尔切除时的解析体积（含 extrude 截面面积 × 拉伸高度）。

    有 cut 时返回 None——布尔后的体积交给首次实测值，不猜。
    """
    total = 0.0
    for p in spec["primitives"]:
        if p["type"] == "box":
            if p.get("operation", "add") == "cut":
                return None
            x, y, z = (_span(p[k], k) for k in ("x", "y", "z"))
            total += (x[1] - x[0]) * (y[1] - y[0]) * (z[1] - z[0])
        elif p["type"] == "stack":
            if p.get("operation", "add") == "cut":
                return None
            for _, bbox, _, _ in _stack_layers(p):
                total += (bbox[1] - bbox[0]) * (bbox[3] - bbox[2]) * (bbox[5] - bbox[4])
        elif p["type"] == "extrude":
            if p.get("operation", "add") == "cut":
                return None
            loops = _section_loops(p.get("section") or p.get("points"), p["name"])
            area = abs(_loop_signed_area(loops[0]))
            for hole in loops[1:]:
                area -= abs(_loop_signed_area(hole))
            if area <= 0:
                raise ValueError(
                    f"{p['name']}: 内环面积不小于外环，截面无实体（检查 hole 环或点序）")
            rng = p.get("range") or p.get("z")
            if not isinstance(rng, list) or len(rng) != 2:
                raise ValueError(f"{p['name']}.range 需要 [下限, 上限]")
            total += area * abs(float(rng[1]) - float(rng[0]))
        else:
            return None
    return total

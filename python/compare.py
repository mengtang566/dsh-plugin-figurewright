"""模型比对工具：把我建的模型与供应商 STEP（正确答案）做几何偏差量化。

用途：图纸 → 我的模型 vs 供应商模型，输出可复核的偏差报告。

三层比对：
  1) 全局：包围盒 / 体积 / 面数 / 实体数 / 面类型分布
  2) 表面偏差：双向采样 + Hausdorff 距离（最远点、均值、分位数）
  3) 特征对应：圆柱面（孔径/轴位）逐一配对，平面法向分布比对

「只比外表面」模式（--outer-only，默认关闭）：
  供应商件常常是「薄壳 + 内部结构」——本仓实测 HFE88P-600 参考件有 7 个壳、4023 面，
  其中 2794 面属于 6 个内腔壳。实心模型对它的体积差（+12%~45%）完全不代表外形错误；
  拿「到整个参考件」的距离同样会误导：一个点可能正好贴在内腔壁上，距离显示 0 mm，
  而外形其实差 20 mm。开启后：
    * 不输出体积差（volume.skipped = "outer-only mode"）
    * 两侧都只取「最外层壳」的面做采样，内腔壳的面一律不参与
    * forward：我的外表面采样点 → 参考外表面的精确最近距离
    * backward：参考外表面采样点 → 我的外表面的精确最近距离（双向都报）
    * coverage：参考外表面被我的模型覆盖（距离 < 1 mm）的比例
    * notes：偏差最大的区域，按 20 mm 网格分箱给出坐标范围
  「最外层壳」的判定：对每个壳算有向体积（GProp VolumeProperties），外表面壳法向朝外，
  有向体积为正且约等于整个实体体积；内腔壳法向朝腔体，有向体积为负（本仓实测 -22.2 / -16.6）。
  该判定再用 BRepClass3d_SolidClassifier 交叉验证：外表面壳上点的状态应为 ON，
  内腔壳上点的状态应为 IN。

用法：
  python compare.py --mine <my.step> --ref <supplier.step> --report <out.json> [--samples 4000]
  python compare.py --mine ... --ref ... --report ... --outer-only --samples 1200
"""
from __future__ import annotations
import argparse, bisect, json, math, random, sys, time
sys.dont_write_bytecode = True
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from stepio import read_step, optimal_bounds, count, volume  # noqa

from OCP.BRepAdaptor import BRepAdaptor_Surface  # noqa
from OCP.BRep import BRep_Tool  # noqa
from OCP.BRepMesh import BRepMesh_IncrementalMesh  # noqa
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid  # noqa
from OCP.BRepClass3d import BRepClass3d_SolidClassifier  # noqa
from OCP.BRepExtrema import BRepExtrema_DistShapeShape  # noqa
from OCP.BRepGProp import BRepGProp  # noqa
from OCP.GProp import GProp_GProps  # noqa
from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID  # noqa
from OCP.TopExp import TopExp_Explorer  # noqa
from OCP.TopLoc import TopLoc_Location  # noqa
from OCP.TopoDS import TopoDS  # noqa
from OCP.gp import gp_Pnt  # noqa
from OCP.BRep import BRep_Builder  # noqa
from OCP.TopoDS import TopoDS_Vertex  # noqa


def _r(v, n=4):
    try:
        return round(float(v), n)
    except Exception:
        return None


def bounds_of(shape):
    b = optimal_bounds(shape)
    return {"min": [round(v, 4) for v in b["min"]],
            "max": [round(v, 4) for v in b["max"]],
            "size": [round(b["max"][i] - b["min"][i], 4) for i in range(3)]}


def face_type_stats(shape):
    stat = {}
    ex = TopExp_Explorer(shape, TopAbs_FACE)
    while ex.More():
        s = BRepAdaptor_Surface(TopoDS.Face_s(ex.Current()), True)
        k = str(s.GetType()).split(".")[-1]
        stat[k] = stat.get(k, 0) + 1
        ex.Next()
    return stat


def cylinders(shape):
    """所有圆柱面：半径 + 轴线位置 + 轴向。"""
    out = []
    ex = TopExp_Explorer(shape, TopAbs_FACE)
    while ex.More():
        s = BRepAdaptor_Surface(TopoDS.Face_s(ex.Current()), True)
        if s.GetType() == 1:
            c = s.Cylinder(); ax = c.Axis(); loc = ax.Location(); d = ax.Direction()
            out.append({"r": round(c.Radius(), 4),
                        "loc": [round(loc.X(), 3), round(loc.Y(), 3), round(loc.Z(), 3)],
                        "axis": [round(d.X(), 4), round(d.Y(), 4), round(d.Z(), 4)]})
        ex.Next()
    out.sort(key=lambda c: (-c["r"], c["loc"]))
    return out


def sample_points(shape, n):
    """在三角化后的表面上均匀采样点（按三角形面积加权）。

    默认（全量）模式沿用旧实现，保证历史报告可复现；--outer-only 走下面
    mesh_triangles + sample_from_tris 的等价实现（带种子、按累积面积二分）。
    """
    import random as _random
    BRepMesh_IncrementalMesh(shape, 0.15, False, 0.35, True)
    tris = []
    ex = TopExp_Explorer(shape, TopAbs_FACE)
    while ex.More():
        f = TopoDS.Face_s(ex.Current())
        loc = TopLoc_Location()
        try:
            tri = BRep_Tool.Triangulation_s(f, loc)
        except Exception:
            tri = None
        if tri is not None:
            trsf = loc.Transformation() if not loc.IsIdentity() else None
            for i in range(1, tri.NbTriangles() + 1):
                a, b, c = tri.Triangle(i).Get()
                pa = _pt(tri, a, trsf); pb = _pt(tri, b, trsf); pc = _pt(tri, c, trsf)
                area = _area(pa, pb, pc)
                if area > 1e-9:
                    tris.append((pa, pb, pc, area))
        ex.Next()
    if not tris:
        return []
    weights = [t[3] for t in tris]
    total = sum(weights)
    pts = []
    for _ in range(n):
        r = _random.random() * total
        acc = 0.0
        for pa, pb, pc, ar in tris:
            acc += ar
            if acc >= r:
                u, v = _random.random(), _random.random()
                if u + v > 1:
                    u, v = 1 - u, 1 - v
                pts.append((pa[0] + u * (pb[0] - pa[0]) + v * (pc[0] - pa[0]),
                            pa[1] + u * (pb[1] - pa[1]) + v * (pc[1] - pa[1]),
                            pa[2] + u * (pb[2] - pa[2]) + v * (pc[2] - pa[2])))
                break
    return pts


def _pt(tri, idx, trsf):
    p = tri.Node(idx)
    if trsf is not None:
        p = p.Transformed(trsf)
    return (p.X(), p.Y(), p.Z())


def _area(a, b, c):
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    cx, cy, cz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
    return 0.5 * math.sqrt(cx * cx + cy * cy + cz * cz)


# ---------------------------------------------------------------- 外表面判定
def shell_inventory(shape):
    """列出 shape 的所有壳：面数、是否闭合、有向体积（法向朝外为正）。"""
    rows = []
    ex = TopExp_Explorer(shape, TopAbs_SHELL)
    i = 0
    while ex.More():
        sh = TopoDS.Shell_s(ex.Current())
        props = GProp_GProps()
        sv = None
        try:
            BRepGProp.VolumeProperties_s(sh, props)
            sv = float(props.Mass())
        except Exception:
            sv = None
        try:
            closed = bool(BRep_Tool.IsClosed_s(sh))
        except Exception:
            closed = False
        rows.append({"index": i, "shell": sh, "faces": count(sh, TopAbs_FACE),
                     "closed": closed, "signedVolume": sv})
        i += 1
        ex.Next()
    return rows


def pick_outer_shell(shape):
    """挑出最外层的壳。

    规则（按优先级）：
      1) 有向体积为正（法向朝外）的壳里体积最大者 = 外表面壳
      2) 若所有壳有向体积都非正（装配体常整体反向），取 |体积| 最大者，并标注 reversedOrientation
      3) 完全没有壳（散面/壳体拼接）：整件当外表面用，confidence = none
    """
    rows = shell_inventory(shape)
    total_faces = count(shape, TopAbs_FACE)
    if not rows:
        return {"shell": None, "count": 0, "faces": total_faces, "excludedFaces": 0,
                "closed": False, "signedVolume": None, "method": "no-shell: 整件当外表面",
                "confidence": "none", "reversedOrientation": False, "allShells": []}

    finite = [r for r in rows if r["signedVolume"] is not None and r["signedVolume"] == r["signedVolume"]]
    positive = [r for r in finite if r["signedVolume"] > 0]
    reversed_orientation = False
    if positive:
        best = max(positive, key=lambda r: r["signedVolume"])
    elif finite:
        best = max(finite, key=lambda r: abs(r["signedVolume"]))
        reversed_orientation = True
    else:
        best = max(rows, key=lambda r: r["faces"])
        reversed_orientation = True

    max_faces = max(r["faces"] for r in rows)
    if best["closed"] and not reversed_orientation and best["faces"] == max_faces:
        confidence = "high"
    elif best["closed"]:
        confidence = "medium"
    else:
        confidence = "low"

    return {
        "shell": best["shell"],
        "count": len(rows),
        "faces": best["faces"],
        "excludedFaces": max(0, total_faces - best["faces"]),
        "closed": best["closed"],
        "signedVolume": _r(best["signedVolume"], 1) if best["signedVolume"] is not None else None,
        "method": "有向体积最大的正体积壳（法向朝外）",
        "confidence": confidence,
        "reversedOrientation": reversed_orientation,
        "allShells": [{"faces": r["faces"], "closed": r["closed"],
                       "signedVolume": _r(r["signedVolume"], 1) if r["signedVolume"] is not None else None}
                      for r in rows],
    }


def mesh_triangles(shape, lin=0.15, ang=0.35):
    """三角化并返回 (pa, pb, pc, area) 列表。弦高偏差实测 < 0.05 mm（本仓参考件）。"""
    BRepMesh_IncrementalMesh(shape, lin, False, ang, True)
    tris = []
    ex = TopExp_Explorer(shape, TopAbs_FACE)
    while ex.More():
        f = TopoDS.Face_s(ex.Current())
        loc = TopLoc_Location()
        try:
            tri = BRep_Tool.Triangulation_s(f, loc)
        except Exception:
            tri = None
        if tri is not None:
            trsf = loc.Transformation() if not loc.IsIdentity() else None
            for i in range(1, tri.NbTriangles() + 1):
                a, b, c = tri.Triangle(i).Get()
                pa = _pt(tri, a, trsf); pb = _pt(tri, b, trsf); pc = _pt(tri, c, trsf)
                ar = _area(pa, pb, pc)
                if ar > 1e-9:
                    tris.append((pa, pb, pc, ar))
        ex.Next()
    return tris


def sample_from_tris(tris, n, rng):
    """按三角形面积加权在三角面上均匀采样（累积面积 + 二分，O(n log m)）。"""
    if not tris:
        return []
    cum = []
    acc = 0.0
    for t in tris:
        acc += t[3]
        cum.append(acc)
    total = acc
    pts = []
    for _ in range(n):
        k = bisect.bisect_left(cum, rng.random() * total)
        pa, pb, pc, _ar = tris[min(k, len(tris) - 1)]
        u, v = rng.random(), rng.random()
        if u + v > 1:
            u, v = 1 - u, 1 - v
        pts.append((pa[0] + u * (pb[0] - pa[0]) + v * (pc[0] - pa[0]),
                    pa[1] + u * (pb[1] - pa[1]) + v * (pc[1] - pa[1]),
                    pa[2] + u * (pb[2] - pa[2]) + v * (pc[2] - pa[2])))
    return pts


def _vertex(pt):
    b = BRep_Builder()
    v = TopoDS_Vertex()
    b.MakeVertex(v, gp_Pnt(*pt), 1e-6)
    return v


def dist_point_to_shape(shape, pt):
    d = BRepExtrema_DistShapeShape(_vertex(pt), shape)
    d.Perform()
    return d.Value() if d.IsDone() else float("nan")


def _state_key(clf):
    """SolidClassifier 状态 → 'IN' / 'OUT' / 'ON'（顶层枚举字符串带 TopAbs_State. 前缀）。"""
    return str(clf.State()).split(".")[-1].replace("TopAbs_", "")


def _file_info(p):
    try:
        st = Path(p).stat()
        return {"sizeBytes": st.st_size,
                "mtime": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(st.st_mtime))}
    except Exception:
        return None


def classify_inside(shape, pts, tol=1e-6):
    """点相对 shape 的内外状态统计（BRepClass3d_SolidClassifier）。

    返回 (统计, 每点是否在实体内/上)；分类器初始化失败返回 (None, [])。
    """
    try:
        clf = BRepClass3d_SolidClassifier(shape)
    except Exception:
        return None, []
    st = {"IN": 0, "OUT": 0, "ON": 0, "ERR": 0}
    flags = []
    for p in pts:
        try:
            clf.Perform(gp_Pnt(*p), tol)
            key = _state_key(clf)
        except Exception:
            key = "ERR"
        if key not in st:
            key = "ERR"
        st[key] += 1
        flags.append(key in ("IN", "ON"))
    return st, flags


def validate_outer_classification(ref_shape, ref_outer, tol=1e-6):
    """交叉验证「外壳 = 外表面」的判定：外壳点应 ON，内腔壳点应 IN。

    用三角化节点（精确落在 BRep 面上，无网格弦高偏差），故容差可取 1e-6。
    """
    info = {"method": "外表面 = 最大正有向体积壳；交叉验证 = BRepClass3d_SolidClassifier",
            "toleranceMm": tol}
    shell = ref_outer.get("shell")
    if shell is None:
        info["skipped"] = "参考件无壳，无法验证"
        return info
    try:
        mk = BRepBuilderAPI_MakeSolid(shell)
        solid = mk.Solid() if mk.IsDone() else None
    except Exception:
        solid = None
    if solid is None:
        info["skipped"] = "最外层壳无法合成为实体"
        return info
    info["outerSolidBuilt"] = True
    try:
        clf = BRepClass3d_SolidClassifier(solid)
    except Exception:
        info["skipped"] = "SolidClassifier 初始化失败"
        return info

    # 外表面点：取外壳三角化的节点
    out_nodes = []
    ex = TopExp_Explorer(shell, TopAbs_FACE)
    while ex.More() and len(out_nodes) < 40:
        f = TopoDS.Face_s(ex.Current())
        loc = TopLoc_Location()
        try:
            tri = BRep_Tool.Triangulation_s(f, loc)
        except Exception:
            tri = None
        if tri is not None and tri.NbNodes() > 0:
            out_nodes.append(_pt(tri, 1, loc.Transformation() if not loc.IsIdentity() else None))
        ex.Next()
    out_st = {"ON": 0, "IN": 0, "OUT": 0, "ERR": 0}
    for p in out_nodes:
        try:
            clf.Perform(gp_Pnt(*p), tol)
            k = _state_key(clf)
        except Exception:
            k = "ERR"
        out_st[k if k in out_st else "ERR"] += 1

    # 内腔点：取有向体积为负的壳的节点
    inner_nodes = []
    for row in shell_inventory(ref_shape):
        if row["shell"].IsSame(shell) or inner_nodes:
            continue
        if row["signedVolume"] is None or row["signedVolume"] >= 0:
            continue
        try:
            BRepMesh_IncrementalMesh(row["shell"], 0.2, False, 0.35, True)
        except Exception:
            continue
        ex = TopExp_Explorer(row["shell"], TopAbs_FACE)
        while ex.More() and len(inner_nodes) < 20:
            f = TopoDS.Face_s(ex.Current())
            loc = TopLoc_Location()
            try:
                tri = BRep_Tool.Triangulation_s(f, loc)
            except Exception:
                tri = None
            if tri is not None and tri.NbNodes() > 0:
                inner_nodes.append(_pt(tri, 1, loc.Transformation() if not loc.IsIdentity() else None))
            ex.Next()
    in_st = {"ON": 0, "IN": 0, "OUT": 0, "ERR": 0}
    for p in inner_nodes:
        try:
            clf.Perform(gp_Pnt(*p), tol)
            k = _state_key(clf)
        except Exception:
            k = "ERR"
        in_st[k if k in in_st else "ERR"] += 1

    info["outerSamples"] = len(out_nodes)
    info["outerStates"] = out_st
    info["outerOnPct"] = _r(100.0 * out_st["ON"] / len(out_nodes), 1) if out_nodes else None
    info["innerSamples"] = len(inner_nodes)
    info["innerStates"] = in_st
    info["innerInPct"] = _r(100.0 * in_st["IN"] / len(inner_nodes), 1) if inner_nodes else None
    ok = (info["outerOnPct"] is not None and info["outerOnPct"] >= 90.0
          and (info["innerInPct"] is None or info["innerInPct"] >= 90.0))
    info["verdict"] = "pass" if ok else "check"
    return info


def dist_stats(dists):
    d = sorted(x for x in dists if x == x)
    if not d:
        return {"samples": 0, "max": None, "mean": None, "p50": None, "p95": None,
                "over0_5mm": 0, "over1mm": 0, "over2mm": 0}
    n = len(d)
    return {"samples": n,
            "max": _r(d[-1]), "mean": _r(sum(d) / n),
            "p50": _r(d[n // 2]), "p95": _r(d[min(n - 1, int(n * 0.95))]),
            "over0_5mm": sum(1 for x in d if x > 0.5),
            "over1mm": sum(1 for x in d if x > 1.0),
            "over2mm": sum(1 for x in d if x > 2.0)}


def region_notes(points, dists, bbox, side, tol=1.0, bin_mm=20.0):
    """偏差最大的区域：20 mm 网格分箱 + 轴向分布 + 最差点。坐标用参考件坐标系。"""
    pairs = [(d, p) for d, p in zip(dists, points) if d == d]
    if not pairs:
        return {"side": side, "regions": [], "summary": "无有效采样"}
    pairs.sort(key=lambda t: -t[0])
    n = len(pairs)
    ds = sorted(t[0] for t in pairs)
    cut = max(tol, ds[min(n - 1, int(n * 0.9))])
    outl = [t for t in pairs if t[0] > cut]

    bins = {}
    for d, p in outl:
        key = (int(math.floor(p[0] / bin_mm)),
               int(math.floor(p[1] / bin_mm)),
               int(math.floor(p[2] / bin_mm)))
        bins.setdefault(key, []).append((d, p))
    regions = []
    for items in bins.values():
        xs = [p[0] for _, p in items]
        ys = [p[1] for _, p in items]
        zs = [p[2] for _, p in items]
        regions.append({
            "count": len(items),
            "meanMm": _r(sum(d for d, _ in items) / len(items)),
            "maxMm": _r(max(d for d, _ in items)),
            "range": {"x": [_r(min(xs)), _r(max(xs))],
                      "y": [_r(min(ys)), _r(max(ys))],
                      "z": [_r(min(zs)), _r(max(zs))]},
            "sharePct": _r(100.0 * len(items) / len(outl), 1) if outl else None,
        })
    regions.sort(key=lambda r: (-r["count"], -(r["meanMm"] or 0)))

    axis_dist = {}
    for i, ax in enumerate("xyz"):
        lo, hi = bbox["min"][i], bbox["max"][i]
        third = (hi - lo) / 3.0 if hi > lo else 1.0
        buckets = [0, 0, 0]
        for _d, p in outl:
            k = int((p[i] - lo) / third)
            k = 0 if k < 0 else (2 if k > 2 else k)
            buckets[k] += 1
        axis_dist[ax] = {"low": buckets[0], "mid": buckets[1], "high": buckets[2]}

    top = regions[:3]
    tag = side.split("（")[0]
    text = []
    for i, r in enumerate(top):
        rg = r["range"]
        prefix = ("%s：" % tag) if i == 0 else ""
        text.append("%sx∈[%.2f, %.2f] y∈[%.2f, %.2f] z∈[%.2f, %.2f]：%d 点，均值 %.2f mm，最大 %.2f mm"
                    % (prefix, rg["x"][0], rg["x"][1], rg["y"][0], rg["y"][1],
                       rg["z"][0], rg["z"][1], r["count"], r["meanMm"], r["maxMm"]))
    return {
        "side": side,
        "outlierThresholdMm": _r(cut),
        "outlierCount": len(outl),
        "outlierSharePct": _r(100.0 * len(outl) / n, 1),
        "regions": top,
        "axisDistribution": axis_dist,
        "worstPoints": [{"distMm": _r(d), "point": [_r(c, 3) for c in p]} for d, p in pairs[:5]],
        "summary": "；".join(text) if text else "无超限区域（全部采样点都在阈值内）",
    }


def translate_to(shape, target_center, src_center):
    """把 shape 平移，使其包围盒中心从 src_center 移到 target_center。"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Trsf, gp_Vec
    t = gp_Trsf()
    t.SetTranslation(gp_Vec(target_center[0] - src_center[0],
                            target_center[1] - src_center[1],
                            target_center[2] - src_center[2]))
    return BRepBuilderAPI_Transform(shape, t, True).Shape()


def compare_outer_surface(mine, ref, a, timing):
    """--outer-only 核心：两侧只取最外层壳，双向精确距离 + coverage + 区域说明。"""
    bbox_ref = optimal_bounds(ref)

    ref_outer = pick_outer_shell(ref)
    mine_outer = pick_outer_shell(mine)
    ref_surface = ref_outer["shell"] if ref_outer["shell"] is not None else ref
    mine_surface = mine_outer["shell"] if mine_outer["shell"] is not None else mine

    t0 = time.time()
    mine_tris = mesh_triangles(mine_surface)
    ref_tris = mesh_triangles(ref_surface)
    timing["meshS"] = round(time.time() - t0, 2)
    if not mine_tris or not ref_tris:
        raise RuntimeError("三角化失败，无法采样（检查模型是否为空）")

    rng = random.Random(a.seed)
    fpts = sample_from_tris(mine_tris, a.samples, rng)
    bpts = sample_from_tris(ref_tris, a.samples, rng)

    t0 = time.time()
    fd = [dist_point_to_shape(ref_surface, p) for p in fpts]
    timing["forwardS"] = round(time.time() - t0, 2)
    t0 = time.time()
    bd = [dist_point_to_shape(mine_surface, p) for p in bpts]
    timing["backwardS"] = round(time.time() - t0, 2)

    bd_ok = [d for d in bd if d == d]
    by_tol = {}
    for tol in (0.5, 1.0, 2.0):
        c = sum(1 for d in bd_ok if d < tol)
        by_tol[str(tol)] = {"covered": c,
                            "ratio": _r(c / len(bd_ok)) if bd_ok else None}
    cov = by_tol["1.0"]

    t0 = time.time()
    inside, inside_flags = classify_inside(mine, bpts)
    timing["classifyMineS"] = round(time.time() - t0, 2)
    if inside is not None and inside_flags:
        covered_or_inside = cov["covered"] + sum(
            1 for flag, d in zip(inside_flags, bd) if flag and not (d == d and d < 1.0))
    else:
        covered_or_inside = None

    t0 = time.time()
    validation = validate_outer_classification(ref, ref_outer)
    timing["validateS"] = round(time.time() - t0, 2)

    fwd = dist_stats(fd)
    fwd["surface"] = "mine.outer"
    fwd["distanceTo"] = "ref.outer"
    bwd = dist_stats(bd)
    bwd["surface"] = "ref.outer"
    bwd["distanceTo"] = "mine.outer"
    bwd["insideMine"] = None if inside is None else {
        "IN": inside["IN"], "ON": inside["ON"], "OUT": inside["OUT"], "ERR": inside["ERR"],
        "inPct": _r(100.0 * inside["IN"] / max(1, sum(inside.values())), 1),
        "note": "参考外表面点落在我的模型实体内部的占比（我比参考厚的地方）",
    }

    notes_f = region_notes(fpts, fd, bbox_ref, "forward（我的→参考）")
    notes_b = region_notes(bpts, bd, bbox_ref, "backward（参考→我的）")

    out = {
        "mode": "outer-only",
        "frame": "参考件坐标系：mine 已按包围盒中心平移 %s" % (a._align_vec or [0, 0, 0]),
        "shells": {"ref": {k: v for k, v in ref_outer.items() if k != "shell"},
                   "mine": {k: v for k, v in mine_outer.items() if k != "shell"}},
        "sampling": {"pointsPerSide": a.samples, "seed": a.seed,
                     "meshDeflectionMm": 0.15,
                     "mineTriangles": len(mine_tris), "refTriangles": len(ref_tris)},
        "classification": validation,
        "forward": fwd,
        "backward": bwd,
        "coverage": {"toleranceMm": 1.0,
                     "ratio": cov["ratio"], "covered": cov["covered"], "total": len(bd_ok),
                     "byTolerance": by_tol,
                     "supplementaryCoveredOrInside": covered_or_inside,
                     "note": "coverage = 参考外表面点中距离我的外表面 <1mm 的比例；"
                             "若我的模型比参考厚，参考点会落在我的实体内部，距离反而 >1mm，"
                             "此时看 supplementaryCoveredOrInside"},
        "notes": {"forward": notes_f, "backward": notes_b,
                  "summary": notes_f["summary"] + " || " + notes_b["summary"]},
    }
    return out


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="模型比对：默认全量；--outer-only 只比外表面")
    ap.add_argument("--mine", type=Path, required=True)
    ap.add_argument("--ref", type=Path, required=True)
    ap.add_argument("--report", type=Path, required=True)
    ap.add_argument("--samples", type=int, default=2000)
    ap.add_argument("--no-align", action="store_true", help="不按包围盒中心对齐")
    ap.add_argument("--bbox-align", action="store_true",
                    help="按包围盒中心对齐（默认已开启，显式声明用；与 --no-align 同给时以 --no-align 为准）")
    ap.add_argument("--skip-surface", action="store_true", help="仅默认模式生效：跳过表面偏差")
    ap.add_argument("--outer-only", action="store_true",
                    help="只比外表面：不算体积差，两侧只取最外层壳，双向距离 + coverage")
    ap.add_argument("--seed", type=int, default=2026, help="--outer-only 采样随机种子")
    a = ap.parse_args()

    t_start = time.time()
    timing = {}
    t0 = time.time()
    mine = read_step(a.mine)
    ref = read_step(a.ref)
    timing["readS"] = round(time.time() - t0, 2)

    out = {"mine": str(a.mine), "ref": str(a.ref),
           "inputs": {"mine": _file_info(a.mine), "ref": _file_info(a.ref)}}
    bm, br = bounds_of(mine), bounds_of(ref)
    out["bounds"] = {"mine": bm, "ref": br,
                     "deltaSize": [round(bm["size"][i] - br["size"][i], 4) for i in range(3)]}
    a._align_vec = None
    if not a.no_align:
        cm = [round((bm["min"][i] + bm["max"][i]) / 2, 4) for i in range(3)]
        cr = [round((br["min"][i] + br["max"][i]) / 2, 4) for i in range(3)]
        mine = translate_to(mine, cr, cm)
        a._align_vec = [round(cr[i] - cm[i], 4) for i in range(3)]
        out["alignment"] = {"translatedBy": a._align_vec}

    out["faces"] = {"mine": count(mine, TopAbs_FACE), "ref": count(ref, TopAbs_FACE)}
    out["solids"] = {"mine": count(mine, TopAbs_SOLID), "ref": count(ref, TopAbs_SOLID)}
    out["faceTypes"] = {"mine": face_type_stats(mine), "ref": face_type_stats(ref)}

    if a.outer_only:
        out["volume"] = {"skipped": "outer-only mode",
                         "reason": "参考件为薄壳+内部结构时体积差不代表外形差"}
        out["cylinders"] = {"skipped": "outer-only mode"}
        out["outerSurface"] = compare_outer_surface(mine, ref, a, timing)
        report = out
    else:
        vm, vr = volume(mine), volume(ref)
        out["volume"] = {"mine": round(vm, 3), "ref": round(vr, 3),
                         "deltaPct": round((vm - vr) / vr * 100, 4) if vr else None,
                         "note": "供应商为薄壁+内部结构时，体积差不代表外形差"}
        cm, cr = cylinders(mine), cylinders(ref)
        out["cylinders"] = {"mine": cm, "ref": cr, "countMine": len(cm), "countRef": len(cr)}
        if not a.skip_surface:
            t0 = time.time()
            pts = sample_points(mine, a.samples)
            dists = [dist_point_to_shape(ref, p) for p in pts]
            timing["surfaceS"] = round(time.time() - t0, 2)
            dists = [d for d in dists if d == d]
            dists.sort()
            out["surface"] = {
                "samples": len(dists),
                "max": round(dists[-1], 4) if dists else None,
                "mean": round(sum(dists) / len(dists), 4) if dists else None,
                "p50": round(dists[len(dists) // 2], 4) if dists else None,
                "p95": round(dists[int(len(dists) * 0.95)], 4) if dists else None,
                "over1mm": sum(1 for d in dists if d > 1.0),
                "over0_5mm": sum(1 for d in dists if d > 0.5),
            }
        report = out

    timing["totalS"] = round(time.time() - t_start, 2)
    report["timing"] = timing
    a.report.parent.mkdir(parents=True, exist_ok=True)
    a.report.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    if a.outer_only:
        os_ = report["outerSurface"]
        compact = {
            "mode": "outer-only",
            "shells": {k: {"count": v["count"], "faces": v["faces"],
                           "excludedFaces": v["excludedFaces"],
                           "confidence": v["confidence"]} for k, v in os_["shells"].items()},
            "forward": os_["forward"],
            "backward": os_["backward"],
            "coverage": os_["coverage"],
            "classification": os_["classification"].get("verdict"),
            "timing": timing,
        }
        print(json.dumps(compact, ensure_ascii=False, indent=1))
    else:
        print(json.dumps({k: report[k] for k in ("bounds", "volume", "faces", "solids", "surface")
                          if k in report}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()

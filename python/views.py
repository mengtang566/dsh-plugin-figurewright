"""STEP -> 四视图投影数据（只出 JSON 数据，不出图）。

出图交给 draw.ps1 用 GDI+ 做：本机文档加密会把 Python 直写的 PNG 变成密文。

    <python> views.py --step <step> [--spec <params.json>] --out <views.json>

输出（契约见 SPEC.md §4）：
    {"views": {"top"|"front"|"end"|"iso": {"segments": [[x1,y1,x2,y2], ...],
                                           "extentMm": [w, h]}},
     "parts": [{"name", "kind", "box": [x0,x1,y0,y1,z0,z1]}],
     "extras": {"title": ..., "footer": ..., "segments": [...可选...]}}

坐标约定：X 长、Y 宽、Z 厚，单位 mm。每视图独立归一化到 [0,1]、保持长宽比、
居中留白（所以归一化后 bbox 的中心恒为 (0.5, 0.5)，draw.ps1 依赖这一点）。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.dont_write_bytecode = True
# 控制台可能是 cp936：spec 里的生僻字/emoji 不要因此抛 UnicodeEncodeError
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except Exception:
        pass
# 自包含：只用本目录的 stepio，不依赖任何技能目录。
sys.path.insert(0, str(Path(__file__).resolve().parent))

from stepio import count, optimal_bounds, read_step  # noqa: E402

from OCP.BRepAdaptor import BRepAdaptor_Curve  # noqa: E402
from OCP.GeomAbs import GeomAbs_Line  # noqa: E402
from OCP.TopAbs import TopAbs_EDGE, TopAbs_SOLID  # noqa: E402
from OCP.TopExp import TopExp, TopExp_Explorer  # noqa: E402
from OCP.TopTools import TopTools_IndexedMapOfShape  # noqa: E402
from OCP.TopoDS import TopoDS  # noqa: E402

# 等轴测角：绕 Z 转 30°、抬 18°。draw.ps1 里有一份同样的常数，改这里必须同步。
ISO_AZ_DEG = 30.0
ISO_EL_DEG = 18.0
CURVE_SEGMENTS = 20          # 曲线离散段数（SPEC 要求 ~20）
NDIGITS = 6                  # 归一化坐标小数位
MATERIAL_KINDS = ("hard", "foil")
FOIL_SPLIT_MM = 1.0          # 无 spec 时：z 跨度 > 1 mm 判 hard，否则 foil

_ca = math.cos(math.radians(ISO_AZ_DEG))
_sa = math.sin(math.radians(ISO_AZ_DEG))
_ce = math.cos(math.radians(ISO_EL_DEG))
_se = math.sin(math.radians(ISO_EL_DEG))


# --------------------------------------------------------------------------- #
# 投影
# --------------------------------------------------------------------------- #
def _proj_top(p):
    return (p[0], p[1])


def _proj_front(p):
    return (p[0], p[2])


def _proj_end(p):
    return (p[1], p[2])


def _proj_iso(p):
    x, y, z = p
    return (x * _ca - y * _sa, z * _ce + (x * _sa + y * _ca) * _se)


VIEWS = (
    ("top", _proj_top),
    ("front", _proj_front),
    ("end", _proj_end),
    ("iso", _proj_iso),
)


# --------------------------------------------------------------------------- #
# STEP -> 边折线（去重）
# --------------------------------------------------------------------------- #
def edge_polylines(shape, curve_segments=CURVE_SEGMENTS):
    """所有边去重后转成折线：直线 2 点，曲线 curve_segments 段离散。"""
    emap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_EDGE, emap)
    polylines = []
    for i in range(1, emap.Extent() + 1):
        edge = TopoDS.Edge_s(emap.FindKey(i))
        try:
            curve = BRepAdaptor_Curve(edge)
            t0 = float(curve.FirstParameter())
            t1 = float(curve.LastParameter())
        except Exception:                                   # 退化边
            continue
        if not (math.isfinite(t0) and math.isfinite(t1)) or t1 <= t0:
            continue
        if curve.GetType() == GeomAbs_Line:
            params = (t0, t1)
        else:
            n = max(1, int(curve_segments))
            params = [t0 + (t1 - t0) * k / n for k in range(n + 1)]
        pts = []
        for t in params:
            try:
                q = curve.Value(t)
            except Exception:
                q = None
            if q is None:
                continue
            pts.append((q.X(), q.Y(), q.Z()))
        if len(pts) < 2:
            continue
        polylines.append(pts)
    return polylines


def project_view(polylines, proj):
    """折线 -> 该视图的 2D 线段（mm 原尺度）+ 投影 bbox。"""
    segs = []
    minx = miny = math.inf
    maxx = maxy = -math.inf
    for pts in polylines:
        prev = None
        for p in pts:
            q = proj(p)
            if minx > q[0]:
                minx = q[0]
            if maxx < q[0]:
                maxx = q[0]
            if miny > q[1]:
                miny = q[1]
            if maxy < q[1]:
                maxy = q[1]
            if prev is not None and (prev[0] != q[0] or prev[1] != q[1]):
                segs.append([prev[0], prev[1], q[0], q[1]])
            prev = q
    if not segs:
        return [], (0.0, 0.0, 0.0, 0.0)
    return segs, (minx, miny, maxx, maxy)


def normalize(segs, bbox):
    """保持长宽比 + 居中：bbox 中心 -> (0.5, 0.5)，长边 -> 1.0。"""
    minx, miny, maxx, maxy = bbox
    w = maxx - minx
    h = maxy - miny
    span = max(w, h)
    s = 1.0 / span if span > 1e-12 else 1.0
    cx = (minx + maxx) / 2.0
    cy = (miny + maxy) / 2.0
    out = []
    for x1, y1, x2, y2 in segs:
        out.append([
            round((x1 - cx) * s + 0.5, NDIGITS),
            round((y1 - cy) * s + 0.5, NDIGITS),
            round((x2 - cx) * s + 0.5, NDIGITS),
            round((y2 - cy) * s + 0.5, NDIGITS),
        ])
    return out, [round(w, 4), round(h, 4)]


# --------------------------------------------------------------------------- #
# parts
# --------------------------------------------------------------------------- #
def _pair(value, field, name):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"primitive {name!r}: 字段 {field} 必须是 [下限, 上限]")
    return float(value[0]), float(value[1])


def _inset_at(inset, index):
    if inset is None:
        return 0.0
    if isinstance(inset, (int, float)):
        return float(inset)
    if not inset:
        return 0.0
    return float(inset[index % len(inset)])


def _box_of(prim):
    """普通 box 图元。"""
    name = prim.get("name") or "box"
    x0, x1 = _pair(prim.get("x"), "x", name)
    y0, y1 = _pair(prim.get("y"), "y", name)
    z0, z1 = _pair(prim.get("z"), "z", name)
    return x0, x1, y0, y1, z0, z1


def parts_from_spec(spec):
    """按 spec 的 primitives 展开（stack 展开成逐层）。"""
    parts = []
    for prim in spec.get("primitives") or []:
        typ = (prim.get("type") or "box").lower()
        name = prim.get("name") or typ
        cut = (prim.get("operation") or "").lower() == "cut"

        # cylinder / slot 的 x/y 是轴线位置（标量），不是区间，不能按 bbox 展开
        if typ not in ("box", "stack"):
            continue

        if typ == "stack":
            x0, x1 = _pair(prim.get("x"), "x", name)
            y0, y1 = _pair(prim.get("y"), "y", name)
            z0, z1 = _pair(prim.get("z"), "z", name)
            layers = int(prim.get("layers") or 1)
            if layers < 1:
                raise ValueError(f"primitive {name!r}: layers 必须 >= 1")
            gap = float(prim.get("gap") or 0.0)
            # 层厚由总厚反算，保证 layers*t + (layers-1)*gap == z1-z0
            t = ((z1 - z0) - (layers - 1) * gap) / layers
            inset = prim.get("inset")
            kind = prim.get("kind") or ("foil" if not cut else "slot")
            for i in range(layers):
                ins = _inset_at(inset, i)
                zz0 = z0 + i * (t + gap)
                parts.append({
                    "name": name if layers == 1 else f"{name}_{i:02d}",
                    "kind": kind,
                    "box": [x0 + ins, x1 - ins, y0, y1, zz0, zz0 + t],
                })
            continue

        if typ == "cylinder":
            name = prim.get("name") or "cyl"
            axis = (prim.get("axis") or "z").lower()
            r = float(prim.get("diameter") or 0.0) / 2.0
            kind = prim.get("kind") or ("hole" if cut else "hard")
            if axis == "z":
                x = float(prim.get("x") or 0.0)
                y = float(prim.get("y") or 0.0)
                z0, z1 = _pair(prim.get("z"), "z", name)
                box = [x - r, x + r, y - r, y + r, z0, z1]
            elif axis == "x":
                x0, x1 = _pair(prim.get("x"), "x", name)
                y = float(prim.get("y") or 0.0)
                z = float(prim.get("z") or 0.0)
                box = [x0, x1, y - r, y + r, z - r, z + r]
            else:  # axis == "y"
                y0, y1 = _pair(prim.get("y"), "y", name)
                x = float(prim.get("x") or 0.0)
                z = float(prim.get("z") or 0.0)
                box = [x - r, x + r, y0, y1, z - r, z + r]
            parts.append({"name": name, "kind": kind,
                          "box": [float(v) for v in box]})
            continue

        if typ == "slot":
            name = prim.get("name") or "slot"
            axis = (prim.get("axis") or "x").lower()
            center = prim.get("center") or [0.0, 0.0]
            c0, c1 = float(center[0]), float(center[1])
            length = float(prim.get("length") or 0.0)
            width = float(prim.get("width") or 0.0)
            z0, z1 = _pair(prim.get("z"), "z", name)
            kind = prim.get("kind") or ("slot" if cut else "hard")
            if axis == "y":
                box = [c1 - width / 2.0, c1 + width / 2.0,
                       c0 - length / 2.0, c0 + length / 2.0, z0, z1]
            else:
                box = [c0 - length / 2.0, c0 + length / 2.0,
                       c1 - width / 2.0, c1 + width / 2.0, z0, z1]
            parts.append({"name": name, "kind": kind,
                          "box": [float(v) for v in box]})
            continue

        # box 及未知类型：按 box 处理
        x0, x1, y0, y1, z0, z1 = _box_of(prim)
        kind = prim.get("kind") or ("hard" if not cut else "hole")
        parts.append({"name": name, "kind": kind,
                      "box": [x0, x1, y0, y1, z0, z1]})
    return parts


def parts_from_step(shape):
    """无 spec 时：按 solid 反读 bbox，kind 用启发式。"""
    parts = []
    ex = TopExp_Explorer(shape, TopAbs_SOLID)
    i = 0
    while ex.More():
        solid = ex.Current()
        try:
            b = optimal_bounds(solid)
        except Exception:
            ex.Next()
            continue
        mn, mx = b["min"], b["max"]
        dz = mx[2] - mn[2]
        parts.append({
            "name": f"solid_{i:02d}",
            "kind": "hard" if dz > FOIL_SPLIT_MM else "foil",
            "box": [round(mn[0], 6), round(mx[0], 6),
                    round(mn[1], 6), round(mx[1], 6),
                    round(mn[2], 6), round(mx[2], 6)],
        })
        i += 1
        ex.Next()
    return parts


# --------------------------------------------------------------------------- #
# extras
# --------------------------------------------------------------------------- #
def fmt_num(value, digits=3):
    """140.0 -> '140'，0.3991666 -> '0.399'。"""
    if value is None or not math.isfinite(value):
        return "?"
    r = round(float(value), digits)
    if abs(r - round(r)) < 1e-9:
        return str(int(round(r)))
    return f"{r:.{digits}f}".rstrip("0").rstrip(".")


def build_footer(spec, parts, bounds, solid_count):
    bits = []
    w = bounds["max"][0] - bounds["min"][0]
    h = bounds["max"][1] - bounds["min"][1]
    t = bounds["max"][2] - bounds["min"][2]
    bits.append(f"{fmt_num(w)} x {fmt_num(h)} x {fmt_num(t)} mm")

    stacks = [p for p in (spec or {}).get("primitives") or []
              if (p.get("type") or "").lower() == "stack"]
    for prim in stacks[:2]:
        layers = int(prim.get("layers") or 1)
        gap = float(prim.get("gap") or 0.0)
        z0, z1 = _pair(prim.get("z"), "z", prim.get("name") or "stack")
        layer_t = ((z1 - z0) - (layers - 1) * gap) / layers
        text = f"{layers} 层 x {fmt_num(layer_t)} mm"
        if gap > 0:
            text += f"，层间 {fmt_num(gap)} mm"
        bits.append(text)
    if len(stacks) > 2:
        bits.append(f"另 {len(stacks) - 2} 组叠层")

    bits.append(f"{solid_count} 个实体")
    return "｜".join(bits)


def main(argv=None):
    ap = argparse.ArgumentParser(description="STEP -> 四视图投影数据 JSON")
    ap.add_argument("--step", required=True, help="输入 STEP 文件")
    ap.add_argument("--spec", default=None, help="参数 JSON（可选）")
    ap.add_argument("--out", required=True, help="输出 views.json")
    ap.add_argument("--curve-segments", type=int, default=CURVE_SEGMENTS,
                    help=f"曲线离散段数（默认 {CURVE_SEGMENTS}）")
    args = ap.parse_args(argv)

    step_path = Path(args.step)
    if not step_path.is_file():
        print(f"views.py: 找不到 STEP 文件：{step_path}", file=sys.stderr)
        return 2

    spec = None
    if args.spec:
        spec_path = Path(args.spec)
        if not spec_path.is_file():
            print(f"views.py: 找不到 spec 文件：{spec_path}", file=sys.stderr)
            return 2
        try:
            spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"views.py: spec 读取失败：{exc}", file=sys.stderr)
            return 2

    try:
        shape = read_step(step_path)
    except Exception as exc:
        print(f"views.py: STEP 读取失败：{exc}", file=sys.stderr)
        return 2

    polylines = edge_polylines(shape, args.curve_segments)
    if not polylines:
        print("views.py: STEP 里没有可用边", file=sys.stderr)
        return 2

    views = {}
    seg_total = 0
    for name, proj in VIEWS:
        raw, bbox = project_view(polylines, proj)
        segs, extent = normalize(raw, bbox)
        views[name] = {"segments": segs, "extentMm": extent}
        seg_total += len(segs)

    try:
        shape_bounds = optimal_bounds(shape)
    except Exception:
        shape_bounds = {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0]}

    parts = []
    warnings = []
    if spec is not None:
        try:
            parts = parts_from_spec(spec)
        except (ValueError, TypeError, KeyError) as exc:
            print(f"views.py: spec primitives 展开失败：{exc}", file=sys.stderr)
            return 2
    if not parts:
        parts = parts_from_step(shape)

    bounds = (spec or {}).get("expect", {}).get("boundsMm")
    if not (isinstance(bounds, dict) and "min" in bounds and "max" in bounds):
        bounds = shape_bounds

    step_solid_count = count(shape, TopAbs_SOLID)
    solid_count = (((spec or {}).get("expect") or {}).get("solidCount")
                   or len([p for p in parts if p["kind"] in MATERIAL_KINDS])
                   or step_solid_count)

    title = (spec or {}).get("name") or step_path.stem
    extras = {
        "title": title,
        "footer": build_footer(spec, parts, bounds, solid_count),
        "step": step_path.name,
        "boundsMm": bounds,
    }
    seg_annotations = (spec or {}).get("segments")
    if isinstance(seg_annotations, list) and seg_annotations:
        extras["segments"] = seg_annotations     # 俯视/正视的分段虚线标注
    if warnings:
        extras["warnings"] = warnings

    payload = {"views": views, "parts": parts, "extras": extras}

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                        encoding="utf-8")

    print(json.dumps({
        "out": str(out_path),
        "step": str(step_path),
        "spec": str(args.spec) if args.spec else None,
        "edges": len(polylines),
        "segments": {k: len(views[k]["segments"]) for k in views},
        "segmentsTotal": seg_total,
        "extentMm": {k: views[k]["extentMm"] for k in views},
        "parts": len(parts),
        "footer": extras["footer"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""cadkit 无图纸自检：反读 STEP 几何，与参数 spec 的 expect 比对。

用法：
    <python> -B selfcheck.py --step <step> --spec <params.json> [--report <json>]

退出码：
    0 全部通过 / 1 存在失败项 / 2 执行错误（文件缺失、STEP/JSON 无效、依赖不可用等）

实现约束（SPEC §3）：
    - 独立实现，不 import cadkit.py；STEP 读写与几何度量复用同目录 stepio.py。
    - 包围盒走 stepio.optimal_bounds（BRepBndLib.AddOptimal_s + Bnd_Box.SetGap(0)）。
      不得换成 BRepBndLib.Add_s：它对未裁剪曲面按 UV 矩形取界，实测会虚胖，
      从而误杀正确的倾斜孔/曲面件。
    - 孔位用圆柱面轴线 gp_Ax1 的 Location 反算，不用 SolidClassifier 的 IN/OUT：
      孔整体平移后 IN/OUT 仍然成立，无法发现孔位错误。
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import json
import math
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

# 依赖在模块级导入（便于直接运行），但失败时不让解释器崩掉：main() 会转成退出码 2。
_IMPORT_ERROR = None
try:
    from stepio import count, evidence, optimal_bounds, read_step, volume

    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
except Exception as _exc:  # pragma: no cover - 仅在解释器缺 OCP 时触发
    _IMPORT_ERROR = _exc

LENGTH_TOL_MM = 5e-3
VOLUME_REL_TOL = 1e-6
STACK_TOL_MM = 1e-6
STACK_GEOMETRY_TOL_MM = 0.01
HOLE_TOL_MM = 0.02
RADIUS_TOL_MM = 1e-3
DIRECTION_TOL = 1e-6

SURFACE_TYPE_STANDARD = ("GeomAbs_Plane", "GeomAbs_Cylinder", "GeomAbs_Cone",
                         "GeomAbs_Sphere", "GeomAbs_Torus")
AXIS_INDEX = {"x": 0, "y": 1, "z": 2}

# expect 的键名别名。
# 历史 spec 与手写习惯常用 volume / bounds / solids；旧版只认 volumeMm3 等规范名，
# 写 volume 会被静默忽略（于是「故意写错也报 pass」）。这里做别名归一，未知键显式告警。
EXPECT_ALIASES = {
    "volume": "volumeMm3",
    "volumeMm3": "volumeMm3",
    "bounds": "boundsMm",
    "boundsMm": "boundsMm",
    "solids": "solidCount",
    "solidCount": "solidCount",
    "faces": "faces",
    "lengthToleranceMm": "lengthToleranceMm",
    "toleranceMm": "lengthToleranceMm",
    "volumeRelativeTolerance": "volumeRelativeTolerance",
    "volumeTol": "volumeRelativeTolerance",
    "allowFreeform": "allowFreeform",
}


def _normalize_expect(expect, warnings):
    """把 expect 的别名收敛到规范键；未知键进 warnings（不静默忽略）。"""
    if not isinstance(expect, dict):
        raise ValueError("spec.expect 必须是对象")
    normalized = {}
    for key, value in expect.items():
        canon = EXPECT_ALIASES.get(key)
        if canon is None:
            warnings.append(
                f"expect.{key} 不是可识别的检查项，已忽略；可用键："
                + "、".join(sorted(EXPECT_ALIASES))
            )
            continue
        if canon in normalized and normalized[canon] != value:
            raise ValueError(
                f"expect.{key} 与同义的 expect.{canon} 同时给出且取值不同"
                f"（{value!r} vs {normalized[canon]!r}）"
            )
        normalized[canon] = value
    return normalized


def _as_float(value, what):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{what} 必须是数字，实际为 {value!r}")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{what} 必须是有限数字，实际为 {value!r}")
    return result


def _clean(value):
    """JSON 友好化：浮点保留 6 位小数，非有限值转为 null。"""
    if isinstance(value, dict):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return round(value, 6)
    return value


def _add(checks, check_id, passed, actual, expected, deviation, unit="", note=""):
    checks.append({
        "id": check_id,
        "pass": bool(passed),
        "actual": _clean(actual),
        "expected": _clean(expected),
        "deviation": _clean(deviation),
        "unit": unit,
        "note": note,
    })


def _surface_type_name(surface_type):
    name = getattr(surface_type, "name", None)
    if name:
        return str(name)
    text = str(surface_type)
    return text.rsplit(".", 1)[-1]


def _inspect(shape):
    """一次性反读几何：evidence、壳闭合明细、面类型分布、圆柱面轴线。"""
    ev = evidence(shape)

    shells_total = 0
    shells_closed = 0
    explorer = TopExp_Explorer(shape, TopAbs_SHELL)
    while explorer.More():
        shells_total += 1
        if BRep_Tool.IsClosed_s(TopoDS.Shell_s(explorer.Current())):
            shells_closed += 1
        explorer.Next()

    solid_bounds = []
    explorer = TopExp_Explorer(shape, TopAbs_SOLID)
    while explorer.More():
        solid_bounds.append(optimal_bounds(TopoDS.Solid_s(explorer.Current())))
        explorer.Next()

    surface_types = {}
    cylinders = []
    cones = []
    explorer = TopExp_Explorer(shape, TopAbs_FACE)
    while explorer.More():
        face = TopoDS.Face_s(explorer.Current())
        surface = BRepAdaptor_Surface(face, True)
        surface_type = surface.GetType()
        type_name = _surface_type_name(surface_type)
        surface_types[type_name] = surface_types.get(type_name, 0) + 1
        if surface_type == GeomAbs_Cylinder:
            cylinder = surface.Cylinder()
            axis = cylinder.Axis()
            location = axis.Location()
            direction = axis.Direction()
            cylinders.append({
                "radius": float(cylinder.Radius()),
                "location": (float(location.X()), float(location.Y()), float(location.Z())),
                "direction": (float(direction.X()), float(direction.Y()), float(direction.Z())),
            })
        elif surface_type == GeomAbs_Cone:
            cone = surface.Cone()
            axis = cone.Axis()
            location = axis.Location()
            direction = axis.Direction()
            cones.append({
                "refRadius": float(cone.RefRadius()),
                "semiAngle": float(cone.SemiAngle()),
                "location": (float(location.X()), float(location.Y()), float(location.Z())),
                "direction": (float(direction.X()), float(direction.Y()), float(direction.Z())),
            })
        explorer.Next()

    return {
        "evidence": ev,
        "shellsTotal": shells_total,
        "shellsClosed": shells_closed,
        "surfaceTypes": surface_types,
        "cylinders": cylinders,
        "cones": cones,
        "solidBounds": solid_bounds,
    }


def _load_spec(path):
    spec = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(spec, dict):
        raise ValueError("spec 顶层必须是 JSON 对象")
    return spec


def _check_bounds(checks, info, expect, length_tol):
    bounds = expect.get("boundsMm")
    if bounds is None:
        return
    if not isinstance(bounds, dict):
        raise ValueError("expect.boundsMm 必须是 {min, max} 对象")
    evidence_bounds = info["evidence"]["boundsMm"]
    for side in ("min", "max"):
        values = bounds.get(side)
        if not isinstance(values, (list, tuple)) or len(values) != 3:
            raise ValueError(f"expect.boundsMm.{side} 必须是长度 3 的数组")
        for axis in range(3):
            wanted = _as_float(values[axis], f"expect.boundsMm.{side}[{axis}]")
            actual = float(evidence_bounds[side][axis])
            deviation = abs(actual - wanted)
            _add(checks, f"bounds_{side}_{axis}", deviation <= length_tol, actual, wanted,
                 deviation, "mm", f"绝对差阈值 {length_tol:g} mm")


def _stack_spec(primitive, name):
    """解析 stack 的参数；layers 非法时返回 None 而不是抛异常。"""
    z_values = primitive.get("z")
    if not isinstance(z_values, (list, tuple)) or len(z_values) != 2:
        raise ValueError(f"stack「{name}」的 z 必须是 [z0, z1]")
    z0 = _as_float(z_values[0], f"stack「{name}」.z[0]")
    z1 = _as_float(z_values[1], f"stack「{name}」.z[1]")
    gap = _as_float(primitive.get("gap", 0.0), f"stack「{name}」.gap")
    layer_values = primitive.get("layers")
    if isinstance(layer_values, bool) or not isinstance(layer_values, (int, float)):
        return None, z0, z1, gap, f"layers 无效：{layer_values!r}"
    if float(layer_values) != int(layer_values) or int(layer_values) <= 0:
        return None, z0, z1, gap, f"layers 必须是正整数：{layer_values!r}"
    layers = int(layer_values)
    thickness = (z1 - z0 - (layers - 1) * gap) / layers
    return layers, z0, z1, gap, thickness


def _check_stack_geometry(checks, info, primitive, name, layers, gap, thickness, z0, z1):
    """从 STEP 反读层叠区：solid 数 = layers、层厚 ≈ t、相邻间隙 ≈ gap。"""
    check_id = f"stack_geometry_{name}"
    tolerance = STACK_GEOMETRY_TOL_MM

    bounds_xy = {}
    for axis in ("x", "y"):
        values = primitive.get(axis)
        if not isinstance(values, (list, tuple)) or len(values) != 2:
            _add(checks, check_id, False, None, None, None, "mm",
                 f"stack「{name}」缺少可用的 {axis} 包络，无法圈定层叠区")
            return
        bounds_xy[axis] = (_as_float(values[0], f"stack「{name}」.{axis}[0]"),
                           _as_float(values[1], f"stack「{name}」.{axis}[1]"))
    x0, x1 = bounds_xy["x"]
    y0, y1 = bounds_xy["y"]

    # 用 solid 包围盒中心落在 stack 的 x/y 包络内来筛选层叠实体，
    # 这样两端硬排（x 中心在 ±52.5）不会被算进来。
    members = []
    for box in info["solidBounds"]:
        center_x = (box["min"][0] + box["max"][0]) / 2.0
        center_y = (box["min"][1] + box["max"][1]) / 2.0
        if not (x0 - tolerance <= center_x <= x1 + tolerance):
            continue
        if not (y0 - tolerance <= center_y <= y1 + tolerance):
            continue
        if box["min"][2] < z0 - tolerance or box["max"][2] > z1 + tolerance:
            continue
        members.append(box)
    members.sort(key=lambda item: item["min"][2])

    actual_count = len(members)
    thicknesses = [item["max"][2] - item["min"][2] for item in members]
    gaps = [members[index + 1]["min"][2] - members[index]["max"][2]
            for index in range(actual_count - 1)]
    thickness_deviation = max((abs(value - thickness) for value in thicknesses), default=0.0)
    gap_deviation = max((abs(value - gap) for value in gaps), default=0.0)
    count_ok = actual_count == layers
    thickness_ok = thickness_deviation <= tolerance
    gap_ok = gap_deviation <= tolerance
    passed = count_ok and thickness_ok and gap_ok

    if count_ok:
        deviation = max(thickness_deviation, gap_deviation)
        unit = "mm"
    else:
        deviation = float(abs(actual_count - layers))
        unit = "solids"

    actual = {
        "solidCount": actual_count,
        "thicknessMm": thicknesses,
        "gapsMm": gaps,
        "zRangesMm": [[item["min"][2], item["max"][2]] for item in members],
    }
    expected = {"solidCount": layers, "thicknessMm": thickness, "gapsMm": gap}

    problems = []
    if not count_ok:
        problems.append(f"层叠区 solid 数 {actual_count}≠{layers}")
    if not thickness_ok:
        problems.append(f"层厚最大偏差 {thickness_deviation:.6g} mm > {tolerance:g}")
    if not gap_ok:
        problems.append(f"相邻层间距最大偏差 {gap_deviation:.6g} mm > {tolerance:g}")
    detail = "；".join(problems) if problems else "层数、层厚、层间距均在容差内"
    _add(checks, check_id, passed, actual, expected, deviation, unit,
         f"层叠区 x=[{x0:g},{x1:g}]，y=[{y0:g},{y1:g}]：{detail}")


def _check_stacks(checks, info, primitives):
    for primitive in primitives:
        if str(primitive.get("type", "")).lower() != "stack":
            continue
        name = str(primitive.get("name") or "stack")
        layers, z0, z1, gap, thickness_or_error = _stack_spec(primitive, name)
        span = z1 - z0
        if layers is None:
            _add(checks, f"spec_consistency_{name}", False, None, span, None, "mm",
                 f"仅校验参数自洽，未反读几何；{thickness_or_error}")
            _add(checks, f"stack_geometry_{name}", False, None, None, None, "mm",
                 f"层叠参数无效（{thickness_or_error}），无法做几何反读")
            continue
        thickness = thickness_or_error
        assembled = layers * thickness + (layers - 1) * gap
        deviation = abs(assembled - span)
        passed = thickness > 0 and deviation <= STACK_TOL_MM
        _add(checks, f"spec_consistency_{name}", passed, assembled, span, deviation, "mm",
             f"仅校验参数自洽，未反读几何；layers={layers}，层厚 t={thickness:.9f} mm，"
             f"gap={gap:g} mm，z 跨度={span:g} mm")
        _check_stack_geometry(checks, info, primitive, name, layers, gap, thickness, z0, z1)


def _check_holes(checks, info, primitives):
    for primitive in primitives:
        if str(primitive.get("type", "")).lower() != "cylinder":
            continue
        # cadkit 里 cylinder 的 operation 默认是 cut（与 box/prism 相反），这里必须一致
        if str(primitive.get("operation") or "cut").lower() != "cut":
            continue
        name = str(primitive.get("name") or "cylinder")
        axis = str(primitive.get("axis", "z")).lower()
        if axis not in AXIS_INDEX:
            raise ValueError(f"cylinder「{name}」的 axis 必须是 x/y/z，实际为 {axis!r}")
        axis_index = AXIS_INDEX[axis]
        diameter = _as_float(primitive.get("diameter"), f"cylinder「{name}」.diameter")
        radius = diameter / 2.0

        # _cyl 的语义（见 cadkit._cyl docstring）：
        #   axis=z: spec_x -> X, spec_y -> Y, spec_z = Z 区间
        #   axis=y: spec_x -> X, spec_y -> Z, spec_z = Y 区间
        #   axis=x: spec_x -> Y, spec_y -> Z, spec_z = X 区间
        # 所以"垂直于轴的两个坐标"实际来自 spec 的 (x, y)，而不是按字段名排除 axis。
        pair_map = {
            "z": [("x", 0), ("y", 1)],
            "y": [("x", 0), ("y", 2)],
            "x": [("x", 1), ("y", 2)],
        }[axis]
        indices = [idx for _c, idx in pair_map]
        expected = [float(primitive[c]) for c, _idx in pair_map]

        if primitive.get("diameter2") is not None:
            # 锥孔：没有同半径圆柱面，改用圆锥面 + 轴向定位来验
            r2 = _as_float(primitive["diameter2"], f"cylinder「{name}」.diameter2") / 2.0
            r_lo, r_hi = min(radius, r2), max(radius, r2)
            candidates = [
                item for item in info["cones"]
                if abs(item["direction"][axis_index]) >= 1.0 - DIRECTION_TOL
                and r_lo - RADIUS_TOL_MM <= item["refRadius"] <= r_hi + RADIUS_TOL_MM
            ]
            if not candidates:
                _add(checks, f"hole_axis_{name}", False, None, expected, None, "mm",
                     f"axis={axis}，锥孔 Φ{diameter:g}→Φ{2 * r2:g}："
                     f"STEP 中没有匹配轴向且参考半径落在 [{r_lo:g}, {r_hi:g}] 的圆锥面")
                continue
            note_kind = f"锥孔 Φ{diameter:g}→Φ{2 * r2:g}"
        else:
            radius_matches = [item for item in info["cylinders"]
                              if abs(item["radius"] - radius) <= RADIUS_TOL_MM]
            candidates = [item for item in radius_matches
                          if abs(item["direction"][axis_index]) >= 1.0 - DIRECTION_TOL]
            if not candidates:
                reason = ("STEP 中没有该半径的圆柱面" if not radius_matches
                          else "存在同半径圆柱面但轴向与 spec 不符")
                _add(checks, f"hole_axis_{name}", False, None, expected, None, "mm",
                     f"axis={axis}，r={radius:g} mm：{reason}")
                continue
            note_kind = f"直孔 r={radius:g} mm"

        def distance(item):
            return max(abs(item["location"][index] - wanted)
                       for index, wanted in zip(indices, expected))

        best = min(candidates, key=distance)
        deviation = distance(best)
        actual = [best["location"][index] for index in indices]
        _add(checks, f"hole_axis_{name}", deviation <= HOLE_TOL_MM, actual, expected, deviation, "mm",
             f"axis={axis}，{note_kind}，比较 realXYZ[{','.join(str(i) for i in indices)}]，"
             f"候选面 {len(candidates)} 个，阈值 {HOLE_TOL_MM:g} mm")

        # inner_diameter（环形槽内孔）：内孔是独立圆柱面，单独验一次半径与同轴度
        if primitive.get("inner_diameter") is not None:
            ri = _as_float(primitive["inner_diameter"],
                           f"cylinder「{name}」.inner_diameter") / 2.0
            inner_matches = [
                item for item in info["cylinders"]
                if abs(item["radius"] - ri) <= RADIUS_TOL_MM
                and abs(item["direction"][axis_index]) >= 1.0 - DIRECTION_TOL
            ]
            if not inner_matches:
                _add(checks, f"hole_inner_{name}", False, None, ri, None, "mm",
                     f"spec 声明 inner_diameter=Φ{2 * ri:g}，"
                     f"STEP 中没有该半径的同轴圆柱面（空心未生效）")
            else:
                inner_best = min(inner_matches, key=distance)
                inner_dev = distance(inner_best)
                _add(checks, f"hole_inner_{name}", inner_dev <= HOLE_TOL_MM,
                     [inner_best["location"][index] for index in indices], expected,
                     inner_dev, "mm",
                     f"环形槽内孔 r={ri:g} mm，轴线偏差阈值 {HOLE_TOL_MM:g} mm")



def _allow_freeform(expect):
    """allowFreeform 默认 true；返回 (允许?, 是否显式给出)。"""
    if "allowFreeform" not in expect or expect["allowFreeform"] is None:
        return True, False
    value = expect["allowFreeform"]
    if not isinstance(value, bool):
        raise ValueError("expect.allowFreeform 必须是布尔值")
    return value, True


def _check_surface_types(checks, info, expect, warnings):
    surface_types = info["surfaceTypes"]
    other = {name: n for name, n in surface_types.items()
             if name not in SURFACE_TYPE_STANDARD}
    other_count = sum(other.values())
    actual = {name: n for name, n in sorted(surface_types.items())}
    actual["_total"] = sum(surface_types.values())
    actual["_nonPlaneCylinder"] = other_count
    distribution = "，".join(f"{name}={n}" for name, n in sorted(surface_types.items())) or "无面"
    detail = "、".join(f"{name}×{n}" for name, n in sorted(other.items()))
    allow, explicit = _allow_freeform(expect)
    note = f"分布：{distribution}"
    note += "（第一版只报告，不失败）" if allow else "（allowFreeform=false，出现非标准面即失败）"
    _add(checks, "surface_types", True, actual,
         "仅 GeomAbs_Plane / Cylinder / Cone / Sphere / Torus", other_count, "faces", note)

    if other_count > 0:
        suffix = ("；allowFreeform=false，已由 no_freeform 判失败"
                  if explicit and not allow else "；第一版仅报告不失败")
        warnings.append(
            f"surface_types：检出 {other_count} 个非 Plane/Cylinder 面（{detail}）{suffix}")

    if explicit and not allow:
        _add(checks, "no_freeform", other_count == 0, other_count, 0,
             float(other_count), "faces",
             f"allowFreeform=false；非 Plane/Cylinder 面 {other_count} 个"
             + (f"（{detail}）" if other_count else ""))


def _build_checks(spec, info):
    checks = []
    warnings = []
    expect = spec.get("expect")
    if expect is None:
        expect = {}
        warnings.append("spec 未提供 expect：仅执行自洽性检查")
    elif not isinstance(expect, dict):
        raise ValueError("spec.expect 必须是对象")
    if expect:
        expect = _normalize_expect(expect, warnings)

    primitives = spec.get("primitives")
    if primitives is None:
        primitives = []
        warnings.append("spec 未提供 primitives：跳过 stack/hole 检查")
    elif not isinstance(primitives, list):
        raise ValueError("spec.primitives 必须是数组")
    for index, primitive in enumerate(primitives):
        if not isinstance(primitive, dict):
            raise ValueError(f"spec.primitives[{index}] 必须是对象")
        rotation = primitive.get("rotationDeg")
        if rotation not in (None, 0):
            warnings.append(
                f"primitive「{primitive.get('name', index)}」的 rotationDeg={rotation} 未支持，几何可能已旋转")

    ev = info["evidence"]
    length_raw = expect.get("lengthToleranceMm")
    length_tol = LENGTH_TOL_MM if length_raw is None else _as_float(
        length_raw, "expect.lengthToleranceMm")
    volume_tol_raw = expect.get("volumeRelativeTolerance")
    volume_rel_tol = VOLUME_REL_TOL if volume_tol_raw is None else _as_float(
        volume_tol_raw, "expect.volumeRelativeTolerance")

    # 始终执行的检查
    valid = bool(ev["valid"])
    _add(checks, "brep_valid", valid, valid, True, 0.0 if valid else 1.0, "bool",
         "BRepCheck_Analyzer 判定")

    all_closed = bool(ev["allShellsClosed"])
    open_shells = info["shellsTotal"] - info["shellsClosed"]
    _add(checks, "closed_shells", all_closed, all_closed, True, float(open_shells),
         "shells", f"{info['shellsClosed']}/{info['shellsTotal']} 个 shell 闭合")

    measured_volume = float(ev["volumeMm3"])
    _add(checks, "positive_volume", measured_volume > 0, measured_volume, ">0",
         0.0 if measured_volume > 0 else abs(measured_volume), "mm3", "判定式：volume > 0")

    # expect 驱动的检查
    if expect.get("solidCount") is not None:
        wanted = _as_float(expect["solidCount"], "expect.solidCount")
        if wanted != int(wanted):
            raise ValueError(f"expect.solidCount 必须是整数，实际为 {wanted!r}")
        wanted_count = int(wanted)
        actual_count = int(ev["solids"])
        _add(checks, "solid_count", actual_count == wanted_count, actual_count,
             wanted_count, float(abs(actual_count - wanted_count)), "solids",
             "solid 数量必须相等")

    _check_bounds(checks, info, expect, length_tol)

    if expect.get("volumeMm3") is not None:
        wanted_volume = _as_float(expect["volumeMm3"], "expect.volumeMm3")
        if wanted_volume == 0.0:
            relative = 0.0 if measured_volume == 0.0 else math.inf
        else:
            relative = abs(measured_volume - wanted_volume) / abs(wanted_volume)
        relative_text = "inf" if not math.isfinite(relative) else f"{relative:.3e}"
        _add(checks, "volume", relative <= volume_rel_tol, measured_volume, wanted_volume,
             abs(measured_volume - wanted_volume), "mm3",
             f"相对差 {relative_text}，阈值 {volume_rel_tol:g}")

    # 面数检查（可选）：能挡住"多切一个孔"这类不改变包围盒、体积变化又很小的错误
    if expect.get("faces") is not None:
        wanted_faces = int(_as_float(expect["faces"], "expect.faces"))
        actual_faces = int(ev["faces"])
        _add(checks, "faces", actual_faces == wanted_faces, actual_faces, wanted_faces,
             float(abs(actual_faces - wanted_faces)), "faces",
             "面数必须相等（多/少一个特征都会改变面数）")

    _check_stacks(checks, info, primitives)

    _check_surface_types(checks, info, expect, warnings)

    _check_holes(checks, info, primitives)

    return checks, warnings


def run(step_path, spec_path):
    spec = _load_spec(spec_path)
    shape = read_step(Path(step_path))
    info = _inspect(shape)
    checks, warnings = _build_checks(spec, info)
    failed = [check for check in checks if not check["pass"]]
    return {
        "status": "pass" if not failed else "fail",
        "step": str(Path(step_path)),
        "checks": checks,
        "failedCount": len(failed),
        "evidence": info["evidence"],
        "warnings": warnings,
    }


def _write_report(report_path, report):
    if report_path is None:
        return
    path = Path(report_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _emit(report):
    # 强制 UTF-8 输出：Windows 下 Python 写管道默认用 cp936，中文 note 会变乱码。
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    text = json.dumps(report, ensure_ascii=False, indent=2)
    try:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
    except UnicodeEncodeError:  # 极老的 cp936 控制台兜底
        sys.stdout.write(json.dumps(report, ensure_ascii=True, indent=2) + "\n")
        sys.stdout.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(description="cadkit 无图纸自检（STEP × 参数 spec）")
    parser.add_argument("--step", required=True, help="待检查的 STEP 文件")
    parser.add_argument("--spec", required=True, help="参数 JSON（params/*.json）")
    parser.add_argument("--report", help="把报告写到该 JSON 路径（可选）")
    args = parser.parse_args(argv)

    step_path = Path(args.step)
    spec_path = Path(args.spec)
    try:
        if _IMPORT_ERROR is not None:
            raise RuntimeError(f"依赖导入失败：{type(_IMPORT_ERROR).__name__}: {_IMPORT_ERROR}")
        report = run(step_path, spec_path)
        _write_report(args.report, report)
        _emit(report)
        return 0 if report["status"] == "pass" else 1
    except Exception as exc:
        report = {
            "status": "error",
            "step": str(step_path),
            "checks": [],
            "failedCount": 0,
            "evidence": {},
            "warnings": [],
            "error": f"{type(exc).__name__}: {exc}",
        }
        try:
            _write_report(args.report, report)
        except Exception:
            pass
        try:
            _emit(report)
        except Exception:
            pass
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

"""cadkit 核心几何确定性回归测试；仅使用 unittest 与临时目录。"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import cadkit  # noqa: E402
from stepio import evidence, optimal_bounds, volume  # noqa: E402
from OCP.BRepAdaptor import BRepAdaptor_Surface  # noqa: E402
from OCP.GeomAbs import GeomAbs_Cylinder  # noqa: E402
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID  # noqa: E402
from OCP.TopExp import TopExp_Explorer  # noqa: E402
from OCP.TopoDS import TopoDS  # noqa: E402


def make_spec(primitives, **extra):
    result = {"schemaVersion": "1.0", "name": "core-test", "primitives": primitives}
    result.update(extra)
    return result


def rounded_rectangle(width, height, radius):
    """8 点、8 边的 CCW 圆角矩形；相邻放样截面保持相同点数和边序。"""
    x0, x1 = -width / 2.0, width / 2.0
    y0, y1 = -height / 2.0, height / 2.0
    b = math.tan(math.pi / 8.0)
    return [
        [x0 + radius, y0, 0.0], [x1 - radius, y0, b],
        [x1, y0 + radius, 0.0], [x1, y1 - radius, b],
        [x1 - radius, y1, 0.0], [x0 + radius, y1, b],
        [x0, y1 - radius, 0.0], [x0, y0 + radius, b],
    ]


def rounded_area(width, height, radius):
    return width * height - (4.0 - math.pi) * radius * radius


def assert_bounds_close(test, actual, expected, tolerance=2.0e-5):
    for side in ("min", "max"):
        for axis in range(3):
            test.assertAlmostEqual(actual[side][axis], expected[side][axis],
                                   delta=tolerance, msg=f"{side}[{axis}]")


class CadkitCoreTests(unittest.TestCase):
    def test_quarter_circle_bulge_midpoint(self):
        bulge = math.tan(math.pi / 8.0)
        x, y = cadkit._bulge_mid(1.0, 0.0, 0.0, 1.0, bulge)
        expected = math.sqrt(0.5)
        self.assertAlmostEqual(x, expected, delta=1.0e-9)
        self.assertAlmostEqual(y, expected, delta=1.0e-9)

    def test_loft_smooth_and_ruled_volume_bounds_validity(self):
        w0, h0, r0 = 20.0, 10.0, 2.0
        w1, h1, r1 = 30.0, 16.0, 3.0
        wm, hm, rm = (w0 + w1) / 2, (h0 + h1) / 2, (r0 + r1) / 2
        # 尺寸沿高度线性变化时截面面积是二次多项式，Simpson 积分给出精确体积。
        expected_volume = 10.0 * (rounded_area(w0, h0, r0)
                                  + 4.0 * rounded_area(wm, hm, rm)
                                  + rounded_area(w1, h1, r1)) / 6.0
        for ruled in (False, True):
            with self.subTest(ruled=ruled):
                section0 = rounded_rectangle(w0, h0, r0)
                section1 = rounded_rectangle(w1, h1, r1)
                self.assertEqual(len(section0), len(section1))
                result = cadkit.build(make_spec([{
                    "type": "loft", "name": f"loft_{ruled}", "ruled": ruled,
                    "sections": [
                        {"plane": "xy", "offset": 0.0, "section": section0},
                        {"plane": "xy", "offset": 10.0, "section": section1},
                    ],
                }]))
                ev = evidence(result.shape)
                self.assertTrue(ev["valid"])
                self.assertTrue(ev["allShellsClosed"])
                self.assertEqual(ev["solids"], 1)
                self.assertAlmostEqual(ev["volumeMm3"], expected_volume,
                                       delta=expected_volume * 2.0e-6)
                assert_bounds_close(self, ev["boundsMm"],
                                    {"min": [-15.0, -8.0, 0.0],
                                     "max": [15.0, 8.0, 10.0]})

    def test_loft_rejects_insufficient_holes_and_self_intersection(self):
        good = rounded_rectangle(20.0, 10.0, 2.0)
        with self.assertRaisesRegex(ValueError, "至少需要 2"):
            cadkit._loft_shape({"sections": [
                {"plane": "xy", "offset": 0.0, "section": good}], }, "loft_short")
        with self.assertRaisesRegex(ValueError, "只支持单环"):
            cadkit._loft_shape({"sections": [
                {"plane": "xy", "offset": 0.0,
                 "section": [good, rounded_rectangle(8.0, 4.0, 1.0)]},
                {"plane": "xy", "offset": 5.0, "section": good},
            ]}, "loft_hole")
        bowtie = [[-2.0, -1.0], [2.0, 1.0], [-2.0, 1.0], [2.0, -1.0]]
        with self.assertRaisesRegex(ValueError, "自交"):
            cadkit._loft_shape({"sections": [
                {"plane": "xy", "offset": 0.0, "section": bowtie},
                {"plane": "xy", "offset": 5.0, "section": bowtie},
            ]}, "loft_bowtie")

    def test_selective_fillet_changes_only_target_vertical_edge(self):
        result = cadkit.build(make_spec([
            {"type": "box", "name": "box", "x": [0, 10], "y": [0, 10], "z": [0, 10]},
            {"type": "fillet", "name": "one_edge", "phase": 1, "radius": 1.0,
             "edges": {"axis": "z", "center": [0, 0, 5], "tolerance": 1.0e-7}},
        ]))
        ev = evidence(result.shape)
        expected = 1000.0 - (1.0 - math.pi / 4.0) * 10.0
        self.assertTrue(ev["valid"])
        self.assertEqual(ev["solids"], 1)
        self.assertEqual(ev["faces"], 7)
        self.assertAlmostEqual(ev["volumeMm3"], expected, delta=2.0e-6)
        self.assertIn("1/12", result.operations[0]["detail"])
        cylinders = []
        explorer = TopExp_Explorer(result.shape, TopAbs_FACE)
        while explorer.More():
            surface = BRepAdaptor_Surface(TopoDS.Face_s(explorer.Current()), True)
            if surface.GetType() == GeomAbs_Cylinder:
                cylinder = surface.Cylinder()
                location = cylinder.Axis().Location()
                cylinders.append((cylinder.Radius(), location.X(), location.Y()))
            explorer.Next()
        self.assertEqual(len(cylinders), 1)
        self.assertAlmostEqual(cylinders[0][0], 1.0, delta=1.0e-7)
        self.assertAlmostEqual(cylinders[0][1], 1.0, delta=1.0e-7)
        self.assertAlmostEqual(cylinders[0][2], 1.0, delta=1.0e-7)

    def test_no_matching_fillet_fails_by_default_and_warn_is_explicit(self):
        primitives = [
            {"type": "box", "name": "box", "x": [0, 10], "y": [0, 10], "z": [0, 10]},
            {"type": "fillet", "name": "missing", "phase": 1, "radius": 1.0,
             "edges": {"center": [100, 100, 5], "tolerance": 0.01}},
        ]
        with self.assertRaisesRegex(RuntimeError, "没有匹配"):
            cadkit.build(make_spec(primitives))
        warned = json.loads(json.dumps(primitives))
        warned[1]["onFailure"] = "warn"
        result = cadkit.build(make_spec(warned))
        self.assertAlmostEqual(volume(result.shape), 1000.0, delta=1.0e-7)
        self.assertEqual(result.operations[0]["status"], "skipped")
        self.assertIn("0/12", result.operations[0]["detail"])

    def test_revolve_rejects_profile_crossing_actual_radial_coordinate(self):
        with self.assertRaisesRegex(ValueError, "跨在旋转轴"):
            cadkit._revolve_shape({
                "plane": "xy", "axis": "x",
                "profile": [[2, -1], [3, -1], [3, 1], [2, 1]],
            }, "cross_axis")

    def test_revolve_center_preserves_volume_and_translates_bounds(self):
        profile = [[2, 0], [3, 0], [3, 1], [2, 1]]
        first = cadkit._revolve_shape({
            "plane": "xz", "axis": "z", "profile": profile,
            "center": [-22.5, 3.0, 0.0],
        }, "dish_left")
        second = cadkit._revolve_shape({
            "plane": "xz", "axis": "z", "profile": profile,
            "center": [22.5, 3.0, 0.0],
        }, "dish_right")
        b0, b1 = optimal_bounds(first), optimal_bounds(second)
        self.assertAlmostEqual(volume(first), 5.0 * math.pi, delta=2.0e-6)
        self.assertAlmostEqual(volume(second), volume(first), delta=2.0e-7)
        assert_bounds_close(self, b0, {"min": [-25.5, 0.0, 0.0],
                                      "max": [-19.5, 6.0, 1.0]})
        for side in ("min", "max"):
            self.assertAlmostEqual(b1[side][0] - b0[side][0], 45.0, delta=2.0e-6)
            self.assertAlmostEqual(b1[side][1], b0[side][1], delta=2.0e-7)
            self.assertAlmostEqual(b1[side][2], b0[side][2], delta=2.0e-7)
        self.assertTrue(evidence(first)["valid"])
        self.assertTrue(evidence(second)["valid"])

    def test_pattern_start_angle_rotates_single_first_instance(self):
        result = cadkit.build(make_spec([{
            "type": "pattern", "name": "single", "mode": "polar",
            "count": 1, "startAngleDeg": 90.0,
            "source": {"type": "box", "name": "source",
                       "x": [10, 12], "y": [-1, 1], "z": [0, 1]},
        }]))
        ev = evidence(result.shape)
        assert_bounds_close(self, ev["boundsMm"],
                            {"min": [-1, 10, 0], "max": [1, 12, 1]})
        self.assertAlmostEqual(ev["volumeMm3"], 4.0, delta=1.0e-7)

    def test_pointed_cone_volume_at_either_end(self):
        for diameter, diameter2 in ((10.0, 0.0), (0.0, 10.0)):
            with self.subTest(diameter=diameter, diameter2=diameter2):
                shape = cadkit._cone_shape({
                    "x": 0.0, "y": 0.0, "z": [0.0, 12.0],
                    "diameter": diameter, "diameter2": diameter2,
                }, "pointed")
                ev = evidence(shape)
                self.assertTrue(ev["valid"])
                self.assertEqual(ev["solids"], 1)
                self.assertAlmostEqual(ev["volumeMm3"], 100.0 * math.pi, delta=2.0e-6)
                assert_bounds_close(self, ev["boundsMm"],
                                    {"min": [-5, -5, 0], "max": [5, 5, 12]})

    def test_stack_through_cut_applies_to_every_layer(self):
        result = cadkit.build(make_spec([
            {"type": "stack", "name": "foils", "x": [-5, 5], "y": [-4, 4],
             "z": [0, 7], "layers": 3, "gap": 1.0},
            {"type": "cylinder", "name": "through", "phase": 1, "operation": "cut",
             "axis": "z", "x": 0.0, "y": 0.0, "z": [-1, 8], "diameter": 2.0},
        ]))
        ev = evidence(result.shape)
        self.assertTrue(ev["valid"])
        self.assertEqual(ev["solids"], 3)
        self.assertAlmostEqual(ev["volumeMm3"], 400.0 - 5.0 * math.pi, delta=3.0e-6)
        operation = next(op for op in result.operations if op["name"] == "through")
        self.assertEqual(operation["status"], "applied")
        self.assertEqual(operation["targetCount"], 3)
        self.assertEqual(operation["changedTargetCount"], 3)
        self.assertAlmostEqual(operation["removedVolumeMm3"], 5.0 * math.pi, delta=3.0e-6)
        explorer = TopExp_Explorer(result.shape, TopAbs_SOLID)
        layer_volumes = []
        while explorer.More():
            layer_volumes.append(volume(explorer.Current()))
            explorer.Next()
        self.assertEqual(len(layer_volumes), 3)
        for measured in layer_volumes:
            self.assertAlmostEqual(measured, (80.0 - math.pi) * 5.0 / 3.0, delta=2.0e-6)

    def test_noop_cut_fails_by_default_and_allow_noop_is_recorded(self):
        primitives = [
            {"type": "box", "name": "base", "x": [0, 10], "y": [0, 10], "z": [0, 10]},
            {"type": "box", "name": "outside", "operation": "cut",
             "x": [20, 30], "y": [0, 10], "z": [0, 10]},
        ]
        with self.assertRaisesRegex(RuntimeError, "未去除材料"):
            cadkit.build(make_spec(primitives))
        allowed = json.loads(json.dumps(primitives))
        allowed[1]["allowNoOp"] = True
        result = cadkit.build(make_spec(allowed))
        self.assertAlmostEqual(volume(result.shape), 1000.0, delta=1.0e-7)
        self.assertEqual(result.operations[0]["status"], "noop")
        self.assertTrue(any("allowNoOp=true" in warning for warning in result.warnings))

    def test_largest_mode_warns_discarded_count_and_volume(self):
        result = cadkit.build(make_spec([
            {"type": "box", "name": "base", "x": [0, 10], "y": [0, 1], "z": [0, 1]},
            {"type": "box", "name": "split", "operation": "cut",
             "x": [4, 6], "y": [-1, 2], "z": [-1, 2]},
        ], solidsMode="largest"))
        self.assertAlmostEqual(volume(result.shape), 4.0, delta=1.0e-7)
        warning = next(item for item in result.warnings if "solidsMode=largest" in item)
        self.assertIn("丢弃 1 个实体", warning)
        self.assertIn("丢弃体积 4", warning)

    def test_run_build_exception_writes_summary(self):
        spec = make_spec([
            {"type": "box", "name": "base", "x": [0, 1], "y": [0, 1], "z": [0, 1]},
            {"type": "box", "name": "noop", "operation": "cut",
             "x": [2, 3], "y": [0, 1], "z": [0, 1]},
        ])
        with tempfile.TemporaryDirectory(prefix="cadkit-core-error-") as temp:
            root = Path(temp)
            spec_path = root / "bad.json"
            spec_path.write_text(json.dumps(spec), encoding="utf-8")
            out = root / "out"
            completed = subprocess.run(
                [sys.executable, "-B", str(HERE / "run.py"), str(spec_path),
                 "--out", str(out), "--no-views"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=90)
            self.assertEqual(completed.returncode, 2, completed.stdout + completed.stderr)
            summary_path = out / "summary.json"
            self.assertTrue(summary_path.is_file())
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "error")
            self.assertIn("warnings", summary)
            self.assertIn("未去除材料", summary["error"])

    def test_run_warned_unexecuted_fillet_cannot_pass(self):
        spec = make_spec([
            {"type": "box", "name": "base", "x": [0, 10], "y": [0, 10], "z": [0, 10]},
            {"type": "fillet", "name": "missing", "phase": 1, "radius": 1.0,
             "onFailure": "warn", "edges": {"center": [100, 100, 5], "tolerance": 0.01}},
        ], expect={"solidCount": 1, "volumeMm3": 1000.0, "faces": 6})
        with tempfile.TemporaryDirectory(prefix="cadkit-core-warn-") as temp:
            root = Path(temp)
            spec_path = root / "warn.json"
            spec_path.write_text(json.dumps(spec), encoding="utf-8")
            out = root / "out"
            completed = subprocess.run(
                [sys.executable, "-B", str(HERE / "run.py"), str(spec_path),
                 "--out", str(out), "--no-views"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=90)
            self.assertEqual(completed.returncode, 1, completed.stdout + completed.stderr)
            summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["selfcheck"]["status"], "pass")
            self.assertEqual(summary["status"], "fail")
            self.assertIn("operationError", summary)
            self.assertEqual(summary["operations"][0]["status"], "skipped")
            self.assertTrue(summary["warnings"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

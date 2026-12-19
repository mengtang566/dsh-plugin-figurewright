"""插件环境自检：import OCP → 建 10mm 立方体 → 导出 STEP 回读 → 报告。

退出码 0 = 可用；非 0 = 不可用（调用方据此提示安装）。
"""
from __future__ import annotations
import os, sys, tempfile, traceback
sys.dont_write_bytecode = True
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def main() -> int:
    print(f"python      : {sys.version.split()[0]} ({sys.executable})")
    try:
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.BRepGProp import BRepGProp
        from OCP.GProp import GProp_GProps
        from OCP.gp import gp_Pnt
        import OCP
        print(f"OCP         : import OK")
    except Exception as e:
        print(f"OCP         : FAILED — {e}")
        return 2

    try:
        from stepio import export_step, read_step, volume, optimal_bounds, count
        from OCP.TopAbs import TopAbs_SOLID, TopAbs_SHELL
        from OCP.BRepCheck import BRepCheck_Analyzer

        shape = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 10.0, 10.0, 10.0).Shape()
        vol = volume(shape)
        print(f"cube volume : {vol:.3f} mm3 (expect 1000.000)")

        with tempfile.TemporaryDirectory(prefix="cadprobe-") as td:
            step = Path(td) / "probe.step"
            # OCP 在 C 层直接写 fd 1，改 sys.stdout 无效；用 dup2 把 fd 1 临时指向 devnull
            saved_fd = os.dup(1)
            devnull_fd = os.open(os.devnull, os.O_WRONLY)
            try:
                os.dup2(devnull_fd, 1)
                export_step(shape, step)
            finally:
                os.dup2(saved_fd, 1)
                os.close(devnull_fd)
                os.close(saved_fd)
            back = read_step(step)
            bv = volume(back)
            b = optimal_bounds(back)
            size = [round(b["max"][i] - b["min"][i], 4) for i in range(3)]
            solids = count(back, TopAbs_SOLID)
            shells = count(back, TopAbs_SHELL)
            valid = BRepCheck_Analyzer(back).IsValid()
            print(f"step roundtrip: vol={bv:.3f} size={size} solids={solids} shells={shells} valid={valid}")

        ok = abs(vol - 1000.0) < 0.5 and abs(bv - 1000.0) < 0.5 and solids == 1 and valid
        print(f"status      : {'ok' if ok else 'FAILED'}")
        return 0 if ok else 4
    except Exception as e:
        print(f"kernel smoke: FAILED — {type(e).__name__}: {e}")
        traceback.print_exc()
        return 4


if __name__ == "__main__":
    raise SystemExit(main())

"""cadkit 唯一入口：参数 JSON → STEP + 自检报告 + 四视图 PNG。

用法：
  python run.py params/xxx.json --out out/xxx

退出码：0 全过 / 1 自检有失败项 / 2 执行错误
"""
from __future__ import annotations
import argparse, json, os, shutil, subprocess, sys
sys.dont_write_bytecode = True
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def _child(cmd, env=None):
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)


def _powershell():
    for name in ("pwsh", "powershell"):
        exe = shutil.which(name)
        if exe:
            return exe
    return None


def _emit_summary(out, summary):
    """无论成功或构建异常，都先落 summary.json，再尽量打印到控制台。"""
    summary.setdefault("warnings", [])
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    try:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    except UnicodeEncodeError:
        print(json.dumps(summary, ensure_ascii=True, indent=2))


def main():
    ap = argparse.ArgumentParser(description="cadkit：参数化零件建模 → STEP + 自检 + 视图")
    ap.add_argument("spec", type=Path, help="参数 JSON")
    ap.add_argument("--out", type=Path, required=True, help="输出目录")
    ap.add_argument("--no-draw", action="store_true", help="跳过 PNG 出图")
    ap.add_argument("--no-views", action="store_true", help="跳过视图数据")
    a = ap.parse_args()

    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    summary = {"status": "error", "spec": str(a.spec), "out": str(out), "warnings": []}

    result = None
    try:
        import OCP  # noqa: F401
        import cadkit
    except Exception as exc:
        summary["error"] = f"当前解释器无法导入构建依赖/OCP：{type(exc).__name__}: {exc}"
        summary["hint"] = "请用装了 OCP 的解释器运行；见 cadkit/README.md「环境」一节"
        _emit_summary(out, summary)
        return 2

    try:
        spec = cadkit.load_spec(a.spec)
        result = cadkit.build(spec)
        step = out / f"{spec['name']}.step"
        ev = cadkit.export(result.shape, step)
    except Exception as exc:
        summary["error"] = f"{type(exc).__name__}: {exc}"
        if result is not None:
            summary["warnings"] = list(result.warnings)
            summary["operations"] = list(result.operations)
        _emit_summary(out, summary)
        return 2

    # 参数表落盘到输出目录（D3）：
    # 内联 spec 由调用方写到系统临时目录、构建完就删，输出目录若不留副本，
    # cad_validate / 「从参数表重建」就都拿不到参数——summary.spec 还会指向一个已删除的路径。
    spec_copy = out / f"{spec['name']}.spec.json"
    try:
        if a.spec.resolve() != spec_copy.resolve():
            spec_copy.write_text(json.dumps(spec, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass

    summary.update({
        "name": spec["name"],
        "step": str(step),
        "spec": str(spec_copy),
        "specSource": str(a.spec),
        "evidence": ev,
        "theoreticalVolume": result.theoretical_volume,
        "parts": len(result.parts),
        "warnings": result.warnings,
        "operations": result.operations,
    })
    incomplete = [op for op in result.operations
                  if op.get("type") in ("cut", "fillet")
                  and op.get("status") not in ("applied", "noop")]
    if incomplete:
        summary["operationError"] = (
            f"{len(incomplete)} 个请求的 cut/fillet 未执行："
            + "、".join(str(op.get("name")) for op in incomplete[:12]))

    # ---- 自检 ----
    sc_path = HERE / "selfcheck.py"
    report = out / f"{spec['name']}.report.json"
    exit_code = 0
    if sc_path.is_file():
        r = _child([sys.executable, "-B", str(sc_path), "--step", str(step),
                    "--spec", str(spec_copy), "--report", str(report)])
        try:
            rj = json.loads(report.read_text(encoding="utf-8-sig"))
            failures = [
                {"id": c.get("id"), "actual": c.get("actual"), "expected": c.get("expected"),
                 "deviation": c.get("deviation"), "unit": c.get("unit"), "note": c.get("note")}
                for c in (rj.get("checks") or []) if not c.get("pass")
            ]
            summary["selfcheck"] = {"status": rj.get("status"),
                                    "failedCount": rj.get("failedCount"),
                                    "report": str(report),
                                    "warnings": rj.get("warnings") or [],
                                    "failures": failures[:12]}
            if rj.get("status") != "pass":
                exit_code = 1
        except Exception:
            summary["selfcheck"] = {"status": "error",
                                    "stderr": (r.stderr or r.stdout or "")[-600:], "exit": r.returncode}
            exit_code = 1
    else:
        summary["selfcheck"] = {"status": "skipped", "reason": "selfcheck.py 未就位"}

    # ---- 视图 ----
    views_json = out / f"{spec['name']}.views.json"
    png = out / f"{spec['name']}.png"
    vw_path = HERE / "views.py"
    draw_path = HERE / "draw.ps1"
    if not a.no_views and vw_path.is_file():
        r = _child([sys.executable, "-B", str(vw_path), "--step", str(step),
                    "--spec", str(spec_copy), "--out", str(views_json)])
        if r.returncode != 0 or not views_json.is_file():
            summary["views"] = {"status": "error", "stderr": (r.stderr or r.stdout or "")[-600:]}
        else:
            summary["views"] = {"status": "ok", "file": str(views_json)}
    elif a.no_views:
        summary["views"] = {"status": "skipped"}
    else:
        summary["views"] = {"status": "skipped", "reason": "views.py 未就位"}

    # ---- 出图 ----
    if a.no_draw:
        summary["draw"] = {"status": "skipped"}
    elif not draw_path.is_file():
        summary["draw"] = {"status": "skipped", "reason": "draw.ps1 未就位"}
    elif not views_json.is_file():
        summary["draw"] = {"status": "skipped", "reason": "缺少 views.json"}
    else:
        ps = _powershell()
        if not ps:
            summary["draw"] = {"status": "skipped", "reason": "未找到 pwsh/powershell"}
        else:
            env = {**os.environ,
                   "CADKIT_DRAW": str(draw_path),
                   "CADKIT_VIEWS": str(views_json),
                   "CADKIT_OUT": str(png),
                   "CADKIT_TITLE": spec["name"],
                   "PYTHONDONTWRITEBYTECODE": "1"}
            cmd = [ps, "-NoProfile", "-Command",
                   "$c=[IO.File]::ReadAllText($env:CADKIT_DRAW); Invoke-Expression $c"]
            r = _child(cmd, env=env)
            ok = png.is_file() and png.stat().st_size > 1000
            summary["draw"] = ({"status": "ok", "file": str(png)}
                               if ok else
                               {"status": "error", "stderr": (r.stderr or r.stdout or "")[-600:]})

    # ---- 汇总 ----
    sc = summary.get("selfcheck", {}).get("status")
    if incomplete:
        # 即使几何自检碰巧通过，被 onFailure=warn 跳过的圆角/切削也不能宣称 pass。
        summary["status"] = "fail"
        exit_code = 1
    elif sc == "fail":
        summary["status"] = "fail"
    elif sc == "pass":
        summary["status"] = "pass"
    elif sc == "skipped":
        summary["status"] = "partial"
        summary["note"] = "自检模块未就位，本结果仅代表建模与导出成功，未做尺寸对账"
    else:
        summary["status"] = "error"
    summary["files"] = [str(p) for p in (step, report, views_json, png) if p.is_file()]
    _emit_summary(out, summary)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())

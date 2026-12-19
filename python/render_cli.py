"""渲染 CLI：STEP → 视图 JSON（供 PowerShell GDI+ 落 PNG）。

DLP 环境约束：Python 直写 PNG 会被加密，所以这里只产出 JSON（含像素缓冲区路径），
由 PowerShell 读 JSON 并写 PNG。

用法：python -B render_cli.py <step> <outdir> [--views iso,product,top]
输出：<outdir>/<name>.views.json 与 <outdir>/<name>.png 所需的像素数据
"""
from __future__ import annotations
import json, sys, subprocess
sys.dont_write_bytecode = True
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: render_cli.py <step> <outdir> [--views a,b,c]", file=sys.stderr)
        return 2
    step = Path(sys.argv[1]).resolve()
    outdir = Path(sys.argv[2]).resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    views = "iso,product"
    if "--views" in sys.argv:
        views = sys.argv[sys.argv.index("--views") + 1]

    renderer = HERE / "render_shaded.py"
    if not renderer.exists():
        print(f"渲染器缺失：{renderer}", file=sys.stderr)
        return 2

    name = step.stem
    produced = []
    for v in [x.strip() for x in views.split(",") if x.strip()]:
        # render_shaded.py 自己会在 tag 后追加 _<view>，所以 tag 只传名字
        tag = name
        cmd = [sys.executable, "-B", str(renderer), "shaded",
               "--step", str(step), "--view", v, "--tag", tag, "--outdir", str(outdir)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        json_path = outdir / f"{tag}_{v}.json"
        if r.returncode != 0 or not json_path.exists():
            print(f"视图 {v} 渲染失败：{(r.stderr or r.stdout)[-400:]}", file=sys.stderr)
            continue
        produced.append({"view": v, "json": str(json_path)})

    if not produced:
        return 1
    print(json.dumps({"step": str(step), "views": produced}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

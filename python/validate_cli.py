"""校验 CLI：STEP + spec → 自检报告 JSON（+ 可选尺寸对照表 CSV）。

用法：python -B validate_cli.py <step> <spec.json> <out.json> [--csv <out.csv>]
退出码：0 = 全部通过；1 = 有检查项失败；2 = 执行错误。

CSV 采用 JSON 表示复合值：字符串与数组字段带双引号，按 CSV 规则解析后再比较，
不要拿带引号的原始文本直接和不带引号的文本比。
"""
from __future__ import annotations
import json, sys, traceback
sys.dont_write_bytecode = True
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

CSV_HEADER = ["checkId", "pass", "expected", "actual", "deviationMm", "unit", "note"]


def _cell(value) -> str:
    """复合值用 JSON 表示，标量直接转字符串。"""
    if value is None:
        return ""
    if isinstance(value, (list, dict, bool)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _csv_escape(text: str) -> str:
    if any(ch in text for ch in (',', '"', '\n', '\r')):
        return '"' + text.replace('"', '""') + '"'
    return text


def write_csv(report: dict, csv_path: Path) -> Path:
    checks = report.get("checks") or []
    lines = [",".join(CSV_HEADER)]
    for c in checks:
        dev = c.get("deviationMm")
        if dev is None:
            dev = c.get("deviation")
        row = [
            _cell(c.get("id")),
            "true" if c.get("pass") else "false",
            _cell(c.get("expected")),
            _cell(c.get("actual")),
            "" if dev is None else (f"{float(dev):.6g}" if isinstance(dev, (int, float)) else _cell(dev)),
            c.get("unit") or "mm",
            _cell(c.get("note")),
        ]
        lines.append(",".join(_csv_escape(x) for x in row))
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    return csv_path


def main() -> int:
    argv = sys.argv[1:]
    if len(argv) < 3:
        print("usage: validate_cli.py <step> <spec.json> <out.json> [--csv <out.csv>]", file=sys.stderr)
        return 2
    step_path, spec_path, out_path = argv[0], argv[1], argv[2]
    csv_path = None
    if "--csv" in argv:
        i = argv.index("--csv")
        if i + 1 < len(argv):
            csv_path = Path(argv[i + 1])

    try:
        import selfcheck

        # selfcheck.run(step_path, spec_path) 接的是「两个路径」
        report = selfcheck.run(step_path, spec_path)

        Path(out_path).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        if csv_path is not None:
            write_csv(report, csv_path)
        checks = report.get("checks") or []
        failed = [c for c in checks if not c.get("pass")]
        print(f"status={report.get('status')} checks={len(checks)} failed={len(failed)}")
        if csv_path is not None:
            print(f"csv={csv_path}")
        return 0 if not failed else 1
    except Exception as e:
        err = {"status": "error", "error": f"{type(e).__name__}: {e}", "checks": []}
        try:
            Path(out_path).write_text(json.dumps(err, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass
        print(f"ERROR: {type(e).__name__}: {e}", file=sys.stderr)
        traceback.print_exc()
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

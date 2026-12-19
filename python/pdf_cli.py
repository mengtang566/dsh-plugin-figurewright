"""PDF 图纸探测：页面统计 + 尺寸页候选 + 可选页面渲染。

pymupdf 在 Windows 上用 ANSI 打开路径，中文/网络路径会失败；
调用方应先用 PowerShell 把文件读成 base64，这里通过 stream 打开。

用法：
  python -B pdf_cli.py <pdf> [--b64 <base64-json>] [--render 12,14] [--outdir <dir>]
输出：JSON（stdout），含每页文字数/矢量数/图片数、尺寸页候选、渲染图路径。
"""
from __future__ import annotations
import base64, json, sys
sys.dont_write_bytecode = True
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
from pathlib import Path

HINT = ("需要 pymupdf：\n"
        "  <venv>/Scripts/python.exe -m pip install pymupdf\n"
        "插件不会自动安装。")

# 尺寸页特征词（中英）
DIM_WORDS = ("外形", "尺寸", "结构", "Dimension", "Outline", "外形图", "安装图")


def open_doc(pdf_path: str, b64_path: str | None):
    """优先直读，base64 只作回退。

    本机 ESAFENET 按进程透明解密：Python 直读同一 PDF 是明文，PowerShell
    预先读成 base64 却可能是密文。旧版只要给了 b64 就跳过直读，导致真实图纸
    以 FileDataError 失败。网络/中文路径在直读失败时仍保留原有 base64 通道。
    """
    import pymupdf
    direct_error = None
    try:
        return pymupdf.open(pdf_path)
    except Exception as exc:
        direct_error = exc
    if b64_path:
        raw = json.loads(Path(b64_path).read_text(encoding="utf-8-sig"))["b64"]
        try:
            return pymupdf.open(stream=base64.b64decode(raw), filetype="pdf")
        except Exception as exc:
            raise RuntimeError(
                f"直读失败（{type(direct_error).__name__}: {direct_error}）；"
                f"base64 回退也失败（{type(exc).__name__}: {exc}）") from exc
    if direct_error is not None:
        raise direct_error
    raise RuntimeError("无法打开 PDF")


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: pdf_cli.py <pdf> [--b64 <json>] [--render 1,2] [--outdir <dir>]", file=sys.stderr)
        return 2
    pdf = sys.argv[1]
    b64 = None
    render_pages = []
    outdir = None
    i = 2
    while i < len(sys.argv):
        a = sys.argv[i]
        if a == "--b64" and i + 1 < len(sys.argv):
            b64 = sys.argv[i + 1]; i += 2
        elif a == "--render" and i + 1 < len(sys.argv):
            render_pages = [int(x) for x in sys.argv[i + 1].split(",") if x.strip()]; i += 2
        elif a == "--outdir" and i + 1 < len(sys.argv):
            outdir = sys.argv[i + 1]; i += 2
        else:
            i += 1

    try:
        import pymupdf  # noqa: F401
    except Exception:
        print(json.dumps({"ok": False, "error": "pymupdf 未安装", "hint": HINT}, ensure_ascii=False))
        return 3

    try:
        doc = open_doc(pdf, b64)
    except Exception as e:
        return _fail(f"无法打开 PDF：{type(e).__name__}: {e}")

    pages = []
    candidates = []
    for idx, page in enumerate(doc):
        n = idx + 1
        text = page.get_text("text") or ""
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        vec = len(page.get_drawings())
        img = len(page.get_images(full=True))
        mm = [round(page.rect.width * 25.4 / 72, 1), round(page.rect.height * 25.4 / 72, 1)]
        hit = [w for w in DIM_WORDS if w in text]
        pages.append({"page": n, "mm": mm, "textLines": len(lines),
                      "vectorPaths": vec, "images": img, "dimWords": hit})
        if hit and vec > 5:
            candidates.append({"page": n, "words": hit, "vectorPaths": vec,
                               "score": len(hit) * 2 + min(vec // 10, 10)})

    candidates.sort(key=lambda c: -c["score"])

    rendered = []
    if render_pages and outdir:
        od = Path(outdir); od.mkdir(parents=True, exist_ok=True)
        for pno in render_pages:
            if pno < 1 or pno > len(doc):
                continue
            # 120 dpi：A4 约 992x1403，够看清标注，base64 约 4MB
            # 输出与 save_png.ps1 相同的契约（bgr-bottomup），PNG 由 PowerShell GDI+ 落盘
            pix = doc[pno - 1].get_pixmap(dpi=120, alpha=False)
            data = to_bgr_json(pix.samples, pix.width, pix.height, pix.n)
            json_path = od / f"page{pno}.rgb.json"
            json_path.write_text(json.dumps(data), encoding="utf-8")
            rendered.append({"page": pno, "w": pix.width, "h": pix.height,
                             "channels": pix.n, "rgbJson": str(json_path)})

    out = {"ok": True, "pdf": pdf, "pageCount": len(pages),
           "pages": pages, "dimensionCandidates": candidates[:6],
           "rendered": rendered}
    if not candidates:
        out["note"] = "未找到含尺寸关键词的页面；可能是扫描件或仅图片页，需 OCR"
    print(json.dumps(out, ensure_ascii=False))
    return 0


def to_bgr_json(samples: bytes, w: int, h: int, channels: int) -> dict:
    """把 pixmap 的原始样本转成 save_png.ps1 要的 bgr-bottomup 契约。

    save_png.ps1 期望：{"width","height","stride","encoding":"bgr-bottomup","b64"}
    stride = ((W*3 + 3) // 4) * 4，每像素 B,G,R，行序自底向上。
    """
    import base64
    if channels not in (3, 4):
        raise ValueError(f"只支持 3/4 通道，实际 {channels}")
    stride = ((w * 3 + 3) // 4) * 4
    buf = bytearray(stride * h)
    for y in range(h):
        src_row = y * w * channels
        dst_row = y * stride                    # pymupdf samples 已是自底向上，不再翻转
        for x in range(w):
            s = src_row + x * channels
            d = dst_row + x * 3
            buf[d + 0] = samples[s + 2]          # B
            buf[d + 1] = samples[s + 1]          # G
            buf[d + 2] = samples[s + 0]          # R
    return {"width": w, "height": h, "stride": stride,
            "encoding": "bgr-bottomup",
            "b64": base64.b64encode(bytes(buf)).decode("ascii")}


def _fail(msg: str) -> int:
    print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

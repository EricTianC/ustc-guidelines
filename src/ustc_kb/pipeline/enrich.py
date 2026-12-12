"""Stage-2 deterministic hygiene and targeted VLM enrichment (logic diagrams & anomaly repair only)."""

from __future__ import annotations

import base64
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

from ustc_kb import EXIT_RUNTIME, FacilityError
from ustc_kb.pipeline.ir import DocumentIR, Element
from ustc_kb.store import get_mineru_api_key
from ustc_kb.vlm import DEFAULT_VLM_MODEL, _RateLimiter, _retry_delay_for_429, get_vlm_base_url

LOGIC_DIAGRAM_RE = re.compile(
    r"(流程图|审批流程|状态图|架构图|办理流程|报销流程|转诊流程|路线图|组织架构|状态周期|督导流程)"
)
WEIRD_SCRIPT_RE = re.compile(r"[\u0900-\u09ff\u0400-\u04ff\u0600-\u06ff]")
CJK_CHAR_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
MERGED_CELL_RE = re.compile(r"(rowspan|colspan)\s*=\s*[\"']?([2-9]|\d{2,})", re.IGNORECASE)
INLINE_LATEX_RE = re.compile(r"\$([^$\n]{1,220})\$")

FLOWCHART_PROMPT = (
    "这是一张来自中国科学技术大学校内制度文档的流程图/架构图。"
    "请将图中的全部节点、阶段、判断条件、审批角色、退回/驳回分支和底部图注，完整准确地整理为结构化 Markdown 列表或步骤说明。"
    "严格要求：忠实还原图中每一个文字与流向，不要遗漏条件分支，不要编造图中没有的内容。"
)

UI_SCREENSHOT_PROMPT = (
    "这是一张校内信息系统界面操作截图。请用 1–3 句简洁中文概括截图展示的菜单入口路径、红圈标注按钮或关键填报字段，不要抄写无关测试数据。"
)

COVER_REPAIR_PROMPT = (
    "这是文档的封面或扉页图像。请完整、准确地转录页面中的书名、校训、编撰单位与日期（忽略纯装饰线条与空白），输出干净的 Markdown，不要编造内容。"
)

TABLE_REPAIR_PROMPT = (
    "下方提供了该页某张复杂表格的 OCR 初稿，可能存在公式符号、括号或合并单元格错乱。"
    "请严格对照原图逐行校对，输出修正后的干净 HTML <table>（或简单表转 Markdown 表格），严禁漏行、改写数字或编造内容。\n\nOCR 初稿：\n"
)


def clean_inline_latex(text: str) -> tuple[str, bool]:
    """Deterministically normalize OCR-generated inline `$...$` Chinese/formula shards."""
    if "$" not in text:
        return text, False
    changed = False

    def _repl(match: re.Match[str]) -> str:
        nonlocal changed
        inner = match.group(1)
        # Only rewrite shards that look like OCR Chinese/formula noise
        if not (CJK_CHAR_RE.search(inner) or any(tok in inner for tok in ("\\times", "\\star", "\\mathrm", "\\text", "\\%"))):
            return match.group(0)
        changed = True
        s = inner
        s = re.sub(r"\\(?:mathrm|text|mathbf|mathit)\s*\{([^}]*)\}", r"\1", s)
        s = re.sub(r"\\(?:mathrm|text|mathbf|mathit)\s*", "", s)
        s = s.replace("\\times", "×").replace("\\cdot", "·").replace("\\%", "%")
        s = s.replace("^{\\star}", "*").replace("^{\\star }", "*").replace("\\star", "*")
        s = s.replace("{", "").replace("}", "")
        s = re.sub(r"\s+", "", s)
        return s

    out = INLINE_LATEX_RE.sub(_repl, text)
    # Collapse adjacent pieces like `成绩分× 82.5%`
    if changed:
        out = re.sub(r"([×*+=\-])\s+(?=[0-9A-Za-z\u4e00-\u9fff])", r"\1", out)
    return out, changed


def normalize_ocr_spacing(text: str) -> str:
    """Fix common OCR spacing artifacts around decimals, fullwidth slashes, and punctuation."""
    s = text
    # `0 . 8` -> `0.8`, `10 . 5 -20` -> `10.5-20`
    s = re.sub(r"(\d)\s*\.\s*(\d)", r"\1.\2", s)
    s = re.sub(r"(\d)\s*-\s*(\d)", r"\1-\2", s)
    s = re.sub(r"(\d)\s+%", r"\1%", s)
    s = s.replace("／", "/")
    s = re.sub(r"\s*/\s*(\d)", r"/\1", s)
    return s


def run_deterministic_hygiene(ir: DocumentIR) -> dict[str, Any]:
    """Stage 2a: Zero-LLM deterministic cleaning, caption binding, figure classification, and anomaly flagging."""
    stats = {
        "headers_dropped": 0,
        "footers_dropped": 0,
        "weird_noise_dropped": 0,
        "decorative_figures_dropped": 0,
        "ui_screenshots_anchored": 0,
        "logic_diagrams_flagged": 0,
        "latex_shards_cleaned": 0,
        "merged_tables_flagged": 0,
        "broken_tables_flagged": 0,
        "cover_art_pages_flagged": 0,
    }

    # First pass: drop headers/footers and pure non-CJK drawing noise
    kept: list[Element] = []
    for el in ir.elements:
        if el.type == "header":
            stats["headers_dropped"] += 1
            continue
        if el.type == "footer":
            stats["footers_dropped"] += 1
            continue
        if el.type in ("text", "title") and WEIRD_SCRIPT_RE.search(el.text):
            if len(el.text) <= 30 and not CJK_CHAR_RE.search(el.text):
                stats["weird_noise_dropped"] += 1
                continue
            el.add_flag("weird_script")
        kept.append(el)

    # Second pass: bind captions to adjacent figures/tables and classify figures
    final: list[Element] = []
    skip_indices: set[int] = set()
    n = len(kept)

    for i, el in enumerate(kept):
        if i in skip_indices:
            continue

        if el.type == "figure":
            # Look at immediate previous / next element on the same page for caption or flowchart title
            cap = el.caption
            prev_el = final[-1] if final and final[-1].page == el.page else None
            next_el = kept[i + 1] if (i + 1 < n and kept[i + 1].page == el.page) else None

            if not cap and next_el and next_el.type == "caption" and next_el.meta.get("raw_type") != "TableCaption":
                cap = next_el.text.strip()
                skip_indices.add(i + 1)
            elif not cap and prev_el and prev_el.type == "caption" and prev_el.meta.get("raw_type") != "TableCaption":
                cap = prev_el.text.strip()
                if not LOGIC_DIAGRAM_RE.search(cap):
                    final.pop()
            el.caption = cap

            # Determine figure class: logic_diagram vs decorative vs ui_screenshot
            context_hint = " ".join(
                [
                    cap,
                    prev_el.text if (prev_el and prev_el.type in ("title", "caption")) else "",
                    el.text[:120],
                ]
            )
            w = el.meta.get("width") or 0
            h = el.meta.get("height") or 0
            area = int(w) * int(h) if (w and h) else None

            if LOGIC_DIAGRAM_RE.search(context_hint):
                el.add_flag("logic_diagram")
                stats["logic_diagrams_flagged"] += 1
                final.append(el)
            elif (area is not None and area < 40000) or (el.page <= 5 and not cap):
                stats["decorative_figures_dropped"] += 1
                continue
            else:
                el.add_flag("ui_screenshot")
                # Discard noisy screenshot OCR text by default; keep raw preview only in meta
                if el.engine != "openai-vlm":
                    el.meta["discarded_ocr_chars"] = len(el.text)
                    el.text = f"<!-- figure: {cap or f'p{el.page}'} (p{el.page}) -->"
                stats["ui_screenshots_anchored"] += 1
                final.append(el)
            continue

        if el.type == "table":
            cleaned, did_latex = clean_inline_latex(el.text)
            if did_latex:
                stats["latex_shards_cleaned"] += 1
                el.add_flag("cleaned_latex")
            el.text = normalize_ocr_spacing(cleaned)
            if MERGED_CELL_RE.search(el.text):
                el.add_flag("merged_table")
                stats["merged_tables_flagged"] += 1
            low = el.text.lower()
            if "<table" in low and "</table>" not in low:
                el.add_flag("broken_table")
                stats["broken_tables_flagged"] += 1
            final.append(el)
            continue

        # Text / title / table caption
        cleaned, did_latex = clean_inline_latex(el.text)
        if did_latex:
            stats["latex_shards_cleaned"] += 1
            el.add_flag("cleaned_latex")
        el.text = normalize_ocr_spacing(cleaned)

        # Flag stylized cover art titles on pages 1..3 for TextIn / OCR engines
        if el.engine == "textin-json" and el.page <= 3 and el.type == "title":
            el.add_flag("cover_art_font")
        final.append(el)

    cover_pages = sorted({e.page for e in final if "cover_art_font" in e.flags})
    stats["cover_art_pages_flagged"] = len(cover_pages)
    ir.elements = final
    ir.audit["hygiene"] = stats
    return stats


def _crop_pdf_png(doc: Any, page_num: int, bbox: list[float] | None, dpi: int = 200) -> bytes:
    import pymupdf

    page = doc[page_num - 1]
    rect = page.rect
    if bbox and len(bbox) == 4:
        pad = 0.015
        x0 = max(0.0, bbox[0] - pad) * rect.width
        y0 = max(0.0, bbox[1] - pad) * rect.height
        x1 = min(1.0, bbox[2] + pad) * rect.width
        y1 = min(1.0, bbox[3] + pad) * rect.height
        clip = pymupdf.Rect(x0, y0, x1, y1)
        if clip.width > 30 and clip.height > 30:
            return page.get_pixmap(dpi=dpi, clip=clip).tobytes("png")
    return page.get_pixmap(dpi=dpi).tobytes("png")


def _call_vlm_image(
    client: Any,
    endpoint: str,
    headers: dict[str, str],
    limiter: _RateLimiter,
    model: str,
    png_bytes: bytes,
    prompt: str,
    max_retries: int = 5,
) -> tuple[str, int, int]:
    b64 = base64.b64encode(png_bytes).decode("ascii")
    payload = {
        "model": model,
        "temperature": 0.0,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                    {"type": "text", "text": prompt},
                ],
            }
        ],
    }
    last_err = ""
    for attempt in range(1, max_retries + 1):
        limiter.acquire()
        try:
            resp = client.post(endpoint, headers=headers, json=payload)
            if resp.status_code == 200:
                data = resp.json()
                txt = (data["choices"][0]["message"].get("content") or "").strip()
                usage = data.get("usage") or {}
                return txt, int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
            if resp.status_code in (401, 403):
                raise FacilityError(
                    f"VLM auth error HTTP {resp.status_code}: {resp.text[:300]}",
                    exit_code=EXIT_RUNTIME,
                    code=f"VLM_HTTP_{resp.status_code}",
                )
            if resp.status_code == 429:
                delay = _retry_delay_for_429(resp, attempt)
                limiter.push_back(delay)
                time.sleep(delay)
                continue
            last_err = f"HTTP {resp.status_code}: {resp.text[:250]}"
        except FacilityError:
            raise
        except Exception as exc:
            last_err = str(exc)
        time.sleep(min(2.0 * attempt, 8.0))
    raise FacilityError(f"Targeted VLM call failed after {max_retries} attempts: {last_err}", code="VLM_ENRICH_FAILED")


def run_targeted_vlm_enrichment(
    root: Path,
    ir: DocumentIR,
    pdf_path: Path | None,
    cache_dir: Path,
    *,
    mode: str = "auto",
    model: str = DEFAULT_VLM_MODEL,
    dpi: int = 200,
    rpm: float = 18.0,
) -> dict[str, Any]:
    """Stage 2b: Targeted VLM enrichment ONLY on logic diagrams and flagged anomalies (skips UI screenshots by default)."""
    summary: dict[str, Any] = {
        "mode": mode,
        "model": model,
        "vlm_calls": 0,
        "cache_hits": 0,
        "logic_diagrams_enriched": 0,
        "cover_pages_repaired": 0,
        "anomalies_repaired": 0,
        "ui_screenshots_enriched": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "skipped_reason": None,
    }
    if mode == "off":
        ir.audit["enrichment"] = summary
        return summary
    if pdf_path is None or not pdf_path.exists():
        summary["skipped_reason"] = "no_source_pdf"
        ir.audit["enrichment"] = summary
        return summary

    # Determine which elements/pages need VLM attention
    do_flowcharts = mode in ("auto", "flowcharts", "all-figures")
    do_repair = mode in ("auto", "repair", "all-figures")
    do_ui = mode == "all-figures"

    logic_targets = [e for e in ir.elements if do_flowcharts and "logic_diagram" in e.flags]
    ui_targets = [e for e in ir.elements if do_ui and "ui_screenshot" in e.flags]
    broken_table_targets = [e for e in ir.elements if do_repair and "broken_table" in e.flags]
    cover_pages = sorted({e.page for e in ir.elements if do_repair and "cover_art_font" in e.flags})

    total_work = len(logic_targets) + len(ui_targets) + len(broken_table_targets) + len(cover_pages)
    if total_work == 0:
        ir.audit["enrichment"] = summary
        return summary

    import httpx
    import pymupdf

    api_key = get_mineru_api_key(root)
    endpoint = f"{get_vlm_base_url(root)}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    limiter = _RateLimiter(rpm)
    cache_dir.mkdir(parents=True, exist_ok=True)

    print(
        f"[enrich:{mode}] targeted VLM ({model}): "
        f"flowcharts={len(logic_targets)} cover_pages={len(cover_pages)} "
        f"broken_tables={len(broken_table_targets)} ui={len(ui_targets)}",
        file=sys.stderr,
        flush=True,
    )

    doc = pymupdf.open(pdf_path)
    try:
        with httpx.Client(timeout=120.0) as client:
            # 1. Logic flowcharts (cropped bbox!)
            for el in logic_targets:
                ck = cache_dir / f"flowchart_{el.page:04d}_{el.id[:12]}.json"
                if ck.exists():
                    cached = json.loads(ck.read_text(encoding="utf-8"))
                    txt = cached["text"]
                    summary["cache_hits"] += 1
                else:
                    png = _crop_pdf_png(doc, el.page, el.bbox, dpi=dpi)
                    txt, pt, ct = _call_vlm_image(client, endpoint, headers, limiter, model, png, FLOWCHART_PROMPT)
                    summary["vlm_calls"] += 1
                    summary["prompt_tokens"] += pt
                    summary["completion_tokens"] += ct
                    ck.write_text(json.dumps({"page": el.page, "text": txt}, ensure_ascii=False), encoding="utf-8")
                label = el.caption or f"流程图 p.{el.page}"
                el.text = f"> **[流程图 · {label}]**\n\n{txt}"
                el.engine = f"vlm:{model}"
                el.add_flag("vlm_enriched")
                summary["logic_diagrams_enriched"] += 1

            # 2. Stylized cover-art pages (page-level clean replacement)
            for p_num in cover_pages:
                ck = cache_dir / f"cover_p{p_num:04d}.json"
                if ck.exists():
                    txt = json.loads(ck.read_text(encoding="utf-8"))["text"]
                    summary["cache_hits"] += 1
                else:
                    png = _crop_pdf_png(doc, p_num, None, dpi=180)
                    txt, pt, ct = _call_vlm_image(client, endpoint, headers, limiter, model, png, COVER_REPAIR_PROMPT)
                    summary["vlm_calls"] += 1
                    summary["prompt_tokens"] += pt
                    summary["completion_tokens"] += ct
                    ck.write_text(json.dumps({"page": p_num, "text": txt}, ensure_ascii=False), encoding="utf-8")
                # Replace all elements on that cover page with one clean repaired block
                kept_other = [e for e in ir.elements if e.page != p_num]
                insert_idx = next((idx for idx, e in enumerate(kept_other) if e.page > p_num), len(kept_other))
                kept_other.insert(
                    insert_idx,
                    Element(
                        id=f"vlm-cover-p{p_num:04d}",
                        page=p_num,
                        type="text",
                        text=txt,
                        engine=f"vlm:{model}",
                        flags=["cover_repaired", "vlm_enriched"],
                    ),
                )
                ir.elements = kept_other
                summary["cover_pages_repaired"] += 1

            # 3. Broken HTML tables (dual-engine OCR + VLM repair)
            for el in broken_table_targets:
                ck = cache_dir / f"table_{el.page:04d}_{el.id[:12]}.json"
                if ck.exists():
                    txt = json.loads(ck.read_text(encoding="utf-8"))["text"]
                    summary["cache_hits"] += 1
                else:
                    png = _crop_pdf_png(doc, el.page, el.bbox, dpi=dpi)
                    txt, pt, ct = _call_vlm_image(
                        client, endpoint, headers, limiter, model, png, TABLE_REPAIR_PROMPT + el.text
                    )
                    summary["vlm_calls"] += 1
                    summary["prompt_tokens"] += pt
                    summary["completion_tokens"] += ct
                    ck.write_text(json.dumps({"page": el.page, "text": txt}, ensure_ascii=False), encoding="utf-8")
                el.text = txt
                el.engine = f"vlm:{model}"
                el.add_flag("vlm_repaired")
                summary["anomalies_repaired"] += 1

            # 4. Optional UI screenshots (only if user explicitly passed --enrich all-figures)
            for el in ui_targets:
                ck = cache_dir / f"ui_{el.page:04d}_{el.id[:12]}.json"
                if ck.exists():
                    txt = json.loads(ck.read_text(encoding="utf-8"))["text"]
                    summary["cache_hits"] += 1
                else:
                    png = _crop_pdf_png(doc, el.page, el.bbox, dpi=180)
                    txt, pt, ct = _call_vlm_image(client, endpoint, headers, limiter, model, png, UI_SCREENSHOT_PROMPT)
                    summary["vlm_calls"] += 1
                    summary["prompt_tokens"] += pt
                    summary["completion_tokens"] += ct
                    ck.write_text(json.dumps({"page": el.page, "text": txt}, ensure_ascii=False), encoding="utf-8")
                label = el.caption or f"p.{el.page}"
                el.text = f"> [图示 {label}：{txt}]"
                el.engine = f"vlm:{model}"
                el.add_flag("vlm_enriched")
                summary["ui_screenshots_enriched"] += 1
    finally:
        doc.close()

    ir.audit["enrichment"] = summary
    return summary

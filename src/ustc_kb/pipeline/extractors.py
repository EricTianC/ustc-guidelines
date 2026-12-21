"""Stage-1 pluggable base extractors emitting Canonical DocumentIR (all heavy deps lazy-imported)."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any

from ustc_kb import MissingDependencyError, ValidationError
from ustc_kb.pipeline.ir import DocumentIR, Element
from ustc_kb.store import PAGE_ANCHOR_RE

TEXTIN_TYPE_MAP = {
    "Header": "header",
    "Footer": "footer",
    "Title": "title",
    "NarrativeText": "text",
    "ListItem": "text",
    "Table": "table",
    "Image": "figure",
    "FigureCaption": "caption",
    "TableCaption": "caption",
}


def _polygon_to_bbox(coords: Any) -> list[float] | None:
    if not isinstance(coords, list) or len(coords) < 4:
        return None
    if len(coords) >= 8:
        xs = [float(coords[i]) for i in range(0, len(coords), 2)]
        ys = [float(coords[i]) for i in range(1, len(coords), 2)]
    else:
        xs = [float(coords[0]), float(coords[2])]
        ys = [float(coords[1]), float(coords[3])]
    return [
        round(max(0.0, min(xs)), 4),
        round(max(0.0, min(ys)), 4),
        round(min(1.0, max(xs)), 4),
        round(min(1.0, max(ys)), 4),
    ]


def _rows_to_html_table(rows: list[list[Any]]) -> str:
    trs: list[str] = []
    for row in rows:
        tds = [f"<td>{html.escape(str(cell if cell is not None else '').strip())}</td>" for cell in row]
        trs.append("<tr>" + "".join(tds) + "</tr>")
    return "<table>\n" + "\n".join(trs) + "\n</table>"


def extract_textin_json(
    json_path: Path,
    *,
    source_id: str,
    selected_pages: set[int] | None = None,
    preflight: dict[str, Any] | None = None,
) -> DocumentIR:
    """Parse TextIn xParse JSON export into canonical DocumentIR."""
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or "elements" not in raw:
        raise ValidationError(f"Unsupported TextIn JSON schema in {json_path}: missing 'elements'.", code="INVALID_TEXTIN_JSON")

    meta_block = raw.get("metadata") or {}
    total_pages = int(meta_block.get("page_count") or len(raw.get("pages") or []) or 1)
    elements: list[Element] = []

    for idx, item in enumerate(raw.get("elements") or [], start=1):
        p_num = int(item.get("page_number") or 1)
        if selected_pages and p_num not in selected_pages:
            continue
        raw_type = str(item.get("type") or "NarrativeText")
        el_type = TEXTIN_TYPE_MAP.get(raw_type, "text")
        imeta = item.get("metadata") or {}
        el = Element(
            id=str(item.get("element_id") or f"ti-{idx:05d}"),
            page=p_num,
            type=el_type,
            text=str(item.get("text") or "").strip(),
            depth=int(imeta.get("category_depth", -1)),
            bbox=_polygon_to_bbox(item.get("coordinates")),
            engine="textin-json",
            meta={
                "raw_type": raw_type,
                "width": imeta.get("width"),
                "height": imeta.get("height"),
                "parent_id": imeta.get("parent_id"),
                "ref_element_id": imeta.get("ref_element_id"),
            },
        )
        elements.append(el)

    return DocumentIR(
        source_id=source_id,
        format="pdf",
        pages=total_pages,
        engine="textin-json",
        elements=elements,
        preflight=preflight or {"pages": total_pages},
        audit={"textin_version": raw.get("version"), "duration_ms": (raw.get("summary") or {}).get("duration_ms")},
    )


_PDF_HEADER_FOOTER_RE = re.compile(
    r"^(?:"
    r"UNDERGRADUATE\s+HANDBOOK.*|"
    r".*本科学习指南\s*\d*|"
    r"[-－—–]\s*\d{1,4}\s*[-－—–]|"
    r"第\s*\d{1,4}\s*页(?:\s*共\s*\d{1,4}\s*页)?|"
    r"\d{1,4}"
    r")$",
    re.IGNORECASE,
)

_PDF_ITEM_START_RE = re.compile(
    r"^(?:"
    r"第[一二三四五六七八九十百千\d]+[章节条款]|"
    r"[一二三四五六七八九十]+、|"
    r"[（(][一二三四五六七八九十\d]+[）)]|"
    r"\d{1,2}[\.、\s]\s*\S|"
    r"[①②③④⑤⑥⑦⑧⑨⑩]|"
    r"[a-zA-Z]\.\s*\S|"
    r"[-•●◆▪]\s*|"
    r"附件\s*[\d一二三四五六七八九十]|"
    r"注[：:]"
    r")"
)

_PDF_HEADING_RE = re.compile(
    r"^(?:"
    r"第[一二三四五六七八九十百]+[章节](?:\s*[^。；，！？]{0,30})?|"
    r"[一二三四五六七八九十]+、\s*[^。；，！？]+|"
    r"（[一二三四五六七八九十]+）\s*[^。；，！？]{1,22}|"
    r"\d{1,2}[\.、]\s*[^。；，！？\d][^。；，！？]{0,24}|"
    r"附件\s*[\d一二三四五六七八九十]*(?:[：:\s][^。；，！？]+)?"
    r")$"
)


def _clean_pdf_block_text(raw: str) -> str:
    """Clean intra-block wrapped CJK newlines while preserving explicit clause/list breaks."""
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if not lines:
        return ""
    out: list[str] = [lines[0]]
    for ln in lines[1:]:
        prev = out[-1]
        if _PDF_ITEM_START_RE.match(ln) or prev.endswith(("。", "；", "：", "？", "！")):
            out.append(ln)
        elif re.search(r"[\u4e00-\u9fff，、（）《》“”]$", prev) and re.match(r"^[\u4e00-\u9fff（《“\dA-Za-z]", ln):
            out[-1] = prev + ln
        else:
            out[-1] = prev + " " + ln
    return "\n".join(out).strip()


def extract_pdf_text(
    pdf_path: Path,
    *,
    source_id: str,
    selected_pages: list[int],
    preflight: dict[str, Any] | None = None,
) -> DocumentIR:
    """Deterministic local extractor for native digital PDFs with clean selectable text."""
    try:
        import pymupdf
    except ImportError as exc:
        raise MissingDependencyError("PyMuPDF required (`uv sync --extra ingest`).", code="MISSING_PYMUPDF") from exc

    doc = pymupdf.open(pdf_path)
    elements: list[Element] = []
    seq = 0
    try:
        total_pages = len(doc)
        for p_num in selected_pages:
            if p_num < 1 or p_num > total_pages:
                continue
            page = doc[p_num - 1]
            rect = page.rect
            pw, ph = max(rect.width, 1.0), max(rect.height, 1.0)
            page_elems: list[Element] = []

            # Detect structured tables first, verifying >=90% char coverage so partial grids never drop text
            table_rects = []
            try:
                tf = page.find_tables()
                for tab in tf.tables:
                    rows = tab.extract()
                    if not rows or len(rows) < 2:
                        continue
                    tb = tab.bbox
                    tr = pymupdf.Rect(tb)
                    clip_chars = len("".join(page.get_text("text", clip=tr).split()))
                    tab_chars = sum(len("".join(str(c or "").split())) for r in rows for c in r)
                    if clip_chars > 20 and tab_chars < clip_chars * 0.90:
                        continue
                    table_rects.append(tr)
                    seq += 1
                    page_elems.append(
                        Element(
                            id=f"pdf-{seq:05d}",
                            page=p_num,
                            type="table",
                            text=_rows_to_html_table(rows),
                            bbox=[round(tb[0] / pw, 4), round(tb[1] / ph, 4), round(tb[2] / pw, 4), round(tb[3] / ph, 4)],
                            engine="pdf-text",
                        )
                    )
            except Exception:
                pass

            raw_blocks: list[tuple[float, float, float, float, str]] = []
            for blk in page.get_text("blocks"):
                if len(blk) < 5 or blk[6] != 0:
                    continue
                brect = pymupdf.Rect(blk[:4])
                if any(brect.intersects(tr) for tr in table_rects):
                    continue
                txt = _clean_pdf_block_text(str(blk[4]))
                if not txt:
                    continue
                x0, y0, x1, y1 = blk[0] / pw, blk[1] / ph, blk[2] / pw, blk[3] / ph
                # Classify running headers/footers near top/bottom margins so Stage 2a drops them cleanly
                flat = re.sub(r"\s+", " ", txt).strip()
                if y0 < 0.085 and _PDF_HEADER_FOOTER_RE.match(flat):
                    seq += 1
                    page_elems.append(
                        Element(
                            id=f"pdf-{seq:05d}",
                            page=p_num,
                            type="header",
                            text=flat,
                            bbox=[round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)],
                            engine="pdf-text",
                        )
                    )
                    continue
                if y1 > 0.875 and _PDF_HEADER_FOOTER_RE.match(flat):
                    seq += 1
                    page_elems.append(
                        Element(
                            id=f"pdf-{seq:05d}",
                            page=p_num,
                            type="footer",
                            text=flat,
                            bbox=[round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)],
                            engine="pdf-text",
                        )
                    )
                    continue
                raw_blocks.append((x0, y0, x1, y1, txt))

            # Sort text blocks top-to-bottom (grouping same visual baseline within 0.009 page height), then left-to-right
            raw_blocks.sort(key=lambda b: (round(b[1] / 0.009), b[0]))

            # 1) Merge blocks sitting on the exact same baseline (e.g. `第一条` + clause body, `●` + bullet text)
            line_merged: list[list[Any]] = []
            for x0, y0, x1, y1, txt in raw_blocks:
                if line_merged and abs(y0 - line_merged[-1][1]) <= 0.009 and x0 >= line_merged[-1][2] - 0.02:
                    prev_txt = str(line_merged[-1][4])
                    if prev_txt in ("●", "•", "▪", "◆"):
                        joined = f"- {txt}"
                    else:
                        sep = " " if not prev_txt.endswith((" ", "　")) else ""
                        joined = f"{prev_txt}{sep}{txt}"
                    line_merged[-1][2] = max(line_merged[-1][2], x1)
                    line_merged[-1][3] = max(line_merged[-1][3], y1)
                    line_merged[-1][4] = joined
                else:
                    line_merged.append([x0, y0, x1, y1, txt])

            # 2) Join consecutive wrapped single-line paragraph blocks separated only by normal line height
            para_merged: list[list[Any]] = []
            for blk in line_merged:
                x0, y0, x1, y1, txt = blk
                if para_merged:
                    px0, py0, px1, py1, ptxt = para_merged[-1]
                    gap = y0 - py1
                    prev_is_heading = len(ptxt) <= 45 and "\n" not in ptxt and bool(_PDF_HEADING_RE.match(ptxt))
                    next_starts_new = bool(_PDF_ITEM_START_RE.match(txt)) or (len(txt) <= 45 and bool(_PDF_HEADING_RE.match(txt)))
                    # Wrapped continuation: tight vertical gap, not indented further right than paragraph start, previous not sentence/heading end
                    if (
                        not prev_is_heading
                        and not next_starts_new
                        and -0.005 <= gap <= 0.019
                        and not ptxt.endswith(("。", "；", "：", "？", "！"))
                        and x0 <= px0 + 0.015
                    ):
                        sep = "" if (re.search(r"[\u4e00-\u9fff，、（）《》“”]$", ptxt) and re.match(r"^[\u4e00-\u9fff（《“\dA-Za-z]", txt)) else " "
                        para_merged[-1][2] = max(px1, x1)
                        para_merged[-1][3] = max(py1, y1)
                        para_merged[-1][4] = ptxt + sep + txt
                        continue
                para_merged.append([x0, y0, x1, y1, txt])

            for x0, y0, x1, y1, txt in para_merged:
                seq += 1
                is_heading = len(txt) <= 45 and "\n" not in txt and bool(_PDF_HEADING_RE.match(txt))
                page_elems.append(
                    Element(
                        id=f"pdf-{seq:05d}",
                        page=p_num,
                        type="title" if is_heading else "text",
                        depth=2 if is_heading else -1,
                        text=txt,
                        bbox=[round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)],
                        engine="pdf-text",
                    )
                )

            # Keep top-to-bottom spatial order within each page
            page_elems.sort(key=lambda e: ((e.bbox[1] if e.bbox else 0.0), (e.bbox[0] if e.bbox else 0.0)))
            elements.extend(page_elems)

        return DocumentIR(
            source_id=source_id,
            format="pdf",
            pages=total_pages,
            engine="pdf-text",
            elements=elements,
            preflight=preflight or {"pages": total_pages},
        )
    finally:
        doc.close()


def extract_html(html_path: Path, *, source_id: str) -> DocumentIR:
    """Deterministic HTML / campus web notice extractor (e.g. 财务处/校医院/教务处/公众号导出)."""
    try:
        from bs4 import BeautifulSoup
    except ImportError as exc:
        raise MissingDependencyError("beautifulsoup4 required (`uv sync --extra ingest`).", code="MISSING_BS4") from exc

    soup = BeautifulSoup(html_path.read_text(encoding="utf-8", errors="replace"), "html.parser")
    page_title = soup.title.get_text(" ", strip=True) if soup.title else ""
    for tag in soup(["script", "style", "noscript", "nav", "header", "footer", "aside"]):
        tag.decompose()
    root_el = soup.find("article") or soup.find("main") or soup.body or soup

    elements: list[Element] = []
    seq = 0

    def _walk(node: Any) -> None:
        nonlocal seq
        if not getattr(node, "name", None):
            return
        name = node.name.lower()
        if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            txt = node.get_text(" ", strip=True)
            if txt:
                seq += 1
                elements.append(
                    Element(id=f"html-{seq:05d}", page=1, type="title", depth=int(name[1]) - 1, text=txt, engine="html")
                )
            return
        if name == "table":
            # Keep minimal clean HTML table (preserving rowspan/colspan)
            rows_html: list[str] = []
            for tr in node.find_all("tr"):
                cells = []
                for cell in tr.find_all(["th", "td"], recursive=False):
                    attrs = []
                    for a in ("rowspan", "colspan"):
                        if cell.get(a) and str(cell.get(a)) != "1":
                            attrs.append(f'{a}="{cell.get(a)}"')
                    attr_s = (" " + " ".join(attrs)) if attrs else ""
                    cells.append(f"<td{attr_s}>{html.escape(cell.get_text(' ', strip=True))}</td>")
                if cells:
                    rows_html.append("<tr>" + "".join(cells) + "</tr>")
            if rows_html:
                seq += 1
                elements.append(
                    Element(
                        id=f"html-{seq:05d}",
                        page=1,
                        type="table",
                        text="<table>\n" + "\n".join(rows_html) + "\n</table>",
                        engine="html",
                    )
                )
            return
        if name in ("p", "li", "blockquote", "pre"):
            txt = node.get_text(" ", strip=True)
            if txt:
                seq += 1
                prefix = "- " if name == "li" else ""
                elements.append(Element(id=f"html-{seq:05d}", page=1, type="text", text=prefix + txt, engine="html"))
            return
        for child in node.children:
            _walk(child)

    _walk(root_el)
    return DocumentIR(
        source_id=source_id,
        format="html",
        pages=1,
        engine="html",
        elements=elements,
        preflight={"pages": 1, "html_title": page_title},
    )


def extract_office(office_path: Path, *, source_id: str) -> DocumentIR:
    """Deterministic lossless extractor for .docx and .xlsx campus policy & fee tables."""
    ext = office_path.suffix.lower()
    elements: list[Element] = []
    seq = 0

    if ext == ".docx":
        try:
            import docx
            from docx.oxml.table import CT_Tbl
            from docx.oxml.text.paragraph import CT_P
            from docx.table import Table as DocxTable
            from docx.text.paragraph import Paragraph as DocxParagraph
        except ImportError as exc:
            raise MissingDependencyError("python-docx required (`uv sync --extra ingest`).", code="MISSING_DOCX") from exc

        doc = docx.Document(str(office_path))
        for child in doc.element.body.iterchildren():
            if isinstance(child, CT_P):
                p = DocxParagraph(child, doc)
                txt = p.text.strip()
                if not txt:
                    continue
                style_name = (p.style.name or "").lower() if p.style else ""
                seq += 1
                if "heading" in style_name or style_name.startswith("标题"):
                    m = re.search(r"(\d+)", style_name)
                    depth = int(m.group(1)) - 1 if m else 1
                    elements.append(Element(id=f"docx-{seq:05d}", page=1, type="title", depth=depth, text=txt, engine="office"))
                else:
                    elements.append(Element(id=f"docx-{seq:05d}", page=1, type="text", text=txt, engine="office"))
            elif isinstance(child, CT_Tbl):
                tbl = DocxTable(child, doc)
                rows = [[cell.text.strip() for cell in row.cells] for row in tbl.rows]
                if rows:
                    seq += 1
                    elements.append(
                        Element(id=f"docx-{seq:05d}", page=1, type="table", text=_rows_to_html_table(rows), engine="office")
                    )
        return DocumentIR(source_id=source_id, format="docx", pages=1, engine="office", elements=elements, preflight={"pages": 1})

    if ext == ".xlsx":
        try:
            import openpyxl
        except ImportError as exc:
            raise MissingDependencyError("openpyxl required (`uv sync --extra ingest`).", code="MISSING_OPENPYXL") from exc

        wb = openpyxl.load_workbook(str(office_path), data_only=True, read_only=True)
        try:
            sheet_names = list(wb.sheetnames)
            for s_idx, sname in enumerate(sheet_names, start=1):
                ws = wb[sname]
                seq += 1
                elements.append(
                    Element(id=f"xlsx-{seq:05d}", page=s_idx, type="title", depth=1, text=sname, engine="office")
                )
                rows = []
                for r in ws.iter_rows(values_only=True):
                    vals = ["" if v is None else str(v).strip() for v in r]
                    if any(vals):
                        rows.append(vals)
                if rows:
                    seq += 1
                    elements.append(
                        Element(
                            id=f"xlsx-{seq:05d}",
                            page=s_idx,
                            type="table",
                            text=_rows_to_html_table(rows),
                            engine="office",
                            meta={"sheet": sname},
                        )
                    )
            return DocumentIR(
                source_id=source_id,
                format="xlsx",
                pages=max(1, len(sheet_names)),
                engine="office",
                elements=elements,
                preflight={"pages": max(1, len(sheet_names)), "sheets": sheet_names},
            )
        finally:
            wb.close()

    raise ValidationError(f"Unsupported Office extension '{ext}'. Supported: .docx, .xlsx.", code="UNSUPPORTED_FORMAT")


def markdown_pages_to_ir(
    page_texts: dict[int, str],
    *,
    source_id: str,
    fmt: str,
    total_pages: int,
    engine: str,
    preflight: dict[str, Any] | None = None,
) -> DocumentIR:
    """Parse per-page Markdown strings (from markdown/openai-vlm/ustc-mineru) into canonical DocumentIR."""
    elements: list[Element] = []
    seq = 0
    for p_num in sorted(page_texts):
        raw = page_texts[p_num].strip()
        if not raw:
            continue
        # Split into blank-line separated blocks while keeping multi-line tables intact
        blocks = re.split(r"\n\s*\n+", raw)
        for blk in blocks:
            blk = blk.strip()
            if not blk:
                continue
            seq += 1
            first_line = blk.splitlines()[0].strip()
            if first_line.startswith("#") and len(blk.splitlines()) == 1:
                hashes = len(first_line) - len(first_line.lstrip("#"))
                elements.append(
                    Element(
                        id=f"md-{seq:05d}",
                        page=p_num,
                        type="title",
                        depth=max(0, hashes - 1),
                        text=first_line.lstrip("#").strip(),
                        engine=engine,
                    )
                )
            elif "<table" in blk.lower() or (first_line.startswith("|") and "|" in first_line[1:]):
                elements.append(Element(id=f"md-{seq:05d}", page=p_num, type="table", text=blk, engine=engine))
            elif first_line.startswith("![") or first_line.startswith("> [图示"):
                elements.append(Element(id=f"md-{seq:05d}", page=p_num, type="figure", text=blk, engine=engine))
            else:
                elements.append(Element(id=f"md-{seq:05d}", page=p_num, type="text", text=blk, engine=engine))

    return DocumentIR(
        source_id=source_id,
        format=fmt,
        pages=total_pages,
        engine=engine,
        elements=elements,
        preflight=preflight or {"pages": total_pages},
    )


def extract_markdown(md_path: Path, *, source_id: str) -> DocumentIR:
    raw = md_path.read_text(encoding="utf-8")
    matches = list(PAGE_ANCHOR_RE.finditer(raw))
    if not matches:
        return markdown_pages_to_ir({1: raw}, source_id=source_id, fmt="md", total_pages=1, engine="markdown")
    page_texts: dict[int, str] = {}
    for i, m in enumerate(matches):
        p = int(m.group(1))
        end = matches[i + 1].start() if i + 1 < len(matches) else len(raw)
        page_texts[p] = raw[m.end() : end].strip()
    total = max(page_texts) if page_texts else 1
    return markdown_pages_to_ir(page_texts, source_id=source_id, fmt="md", total_pages=total, engine="markdown")

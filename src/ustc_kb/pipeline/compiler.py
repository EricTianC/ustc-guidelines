"""Stage-3 structure-aware element compiler: clean Markdown/HTML tables and element-level section splitting."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Any

from ustc_kb.pipeline.ir import DocumentIR, Element

# True Chinese institutional section boundaries (works even mid-page!)
MAJOR_SECTION_RE = re.compile(
    r"^(?:"
    r"第[一二三四五六七八九十百]+[章节]\s*.*|"
    r"（[一二三四五六七八九十]+）\s*\S+|"
    r"\([一二三四五六七八九十]+\)\s*\S+|"
    r"[一二三四五六七八九十]+、\s*\S+|"
    r"附件[一二三四五六七八九十\d]+[：:]\s*\S*"
    r")$"
)


class _SimpleTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._in_tr = False
        self._in_cell = False
        self._cur_row: list[str] = []
        self._cur_cell: list[str] = []
        self.has_merge = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._in_tr = True
            self._cur_row = []
        elif t in ("td", "th") and self._in_tr:
            self._in_cell = True
            self._cur_cell = []
            for k, v in attrs:
                if k.lower() in ("rowspan", "colspan") and v and v.isdigit() and int(v) > 1:
                    self.has_merge = True
        elif t == "br" and self._in_cell:
            self._cur_cell.append(" ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            raw = "".join(self._cur_cell)
            cleaned = re.sub(r"\s+", " ", raw).strip()
            self._cur_row.append(cleaned)
            self._in_cell = False
        elif t == "tr" and self._in_tr:
            if any(c for c in self._cur_row) or self._cur_row:
                self.rows.append(self._cur_row)
            self._in_tr = False

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cur_cell.append(data)


def render_table_markdown_or_html(raw: str) -> str:
    """Convert simple rectangular HTML tables to compact Markdown; preserve clean HTML when merged cells exist."""
    s = raw.strip()
    if "<table" not in s.lower():
        return s
    parser = _SimpleTableParser()
    try:
        parser.feed(s)
        parser.close()
    except Exception:
        return s

    if parser.has_merge or not parser.rows:
        # Clean noisy border attributes while keeping rowspan/colspan intact
        cleaned = re.sub(r'<table\b[^>]*>', "<table>", s, flags=re.IGNORECASE)
        return cleaned

    col_count = max(len(r) for r in parser.rows)
    if col_count == 0:
        return s

    def _fmt_row(cells: list[str]) -> str:
        padded = (cells + [""] * col_count)[:col_count]
        escaped = [c.replace("|", "\\|") for c in padded]
        return "| " + " | ".join(escaped) + " |"

    header = parser.rows[0]
    body = parser.rows[1:]
    lines = [_fmt_row(header), "| " + " | ".join(["---"] * col_count) + " |"]
    for row in body:
        lines.append(_fmt_row(row))
    return "\n".join(lines)


def render_element_markdown(el: Element) -> str:
    txt = el.text.strip()
    if not txt:
        return ""
    if el.type == "title":
        # Strip surrounding bold stars on headings
        clean_title = re.sub(r"^\*\*(.+)\*\*$", r"\1", txt).strip()
        # Map depth 0..5 -> ##..#### (H1 reserved for document title if needed, or # for depth <= 1)
        if el.depth <= 1:
            lvl = 1
        elif el.depth == 2:
            lvl = 2
        elif el.depth == 3:
            lvl = 3
        else:
            lvl = 2 if MAJOR_SECTION_RE.match(clean_title) else 3
        return f"{'#' * lvl} {clean_title}"
    if el.type == "table":
        return render_table_markdown_or_html(txt)
    if el.type == "caption":
        if el.meta.get("raw_type") == "TableCaption":
            clean_cap = re.sub(r"^\*\*(.+)\*\*$", r"\1", txt).strip()
            return f"### {clean_cap}"
        return txt
    return txt


CHAPTER_OR_APPENDIX_RE = re.compile(
    r"^(?:"
    r"第[一二三四五六七八九十百]+章(?:\s*[^。；，！？]{0,35})?|"
    r"附件\s*[一二三四五六七八九十\d]*(?:[：:\s].*)?"
    r")$"
)


def _is_major_section_break(el: Element, *, chapter_only: bool = False) -> tuple[bool, str]:
    if el.type not in ("title", "caption", "text"):
        return False, ""
    raw = re.sub(r"^\*\*(.+)\*\*$", r"\1", el.text.strip()).strip()
    if len(raw) > 60 or "\n" in raw:
        return False, ""
    # Filter out narrative clauses / enumerated sub-items (ending in 。；，,) or figure refs
    if raw.endswith(("。", "；", "，", ",")) or "（图" in raw or "(图" in raw:
        return False, ""
    if chapter_only:
        if CHAPTER_OR_APPENDIX_RE.match(raw):
            return True, raw
        return False, ""
    if MAJOR_SECTION_RE.match(raw):
        return True, raw
    if el.type == "title" and re.match(r"^(?:0[1-9]|[1-2]\d)\s+[\u4e00-\u9fff][^\n]{1,30}$", raw):
        return True, raw
    return False, ""


def compile_elements_to_sections(
    ir: DocumentIR,
    p_lo: int,
    p_hi: int,
    doc_title: str,
) -> list[dict[str, Any]]:
    """Compile IR elements within [p_lo, p_hi] into accurately bounded sections with <!-- page:N --> anchors."""
    scoped = [e for e in ir.elements if p_lo <= e.page <= p_hi]
    if not scoped:
        return [{"title": doc_title, "pages": [p_lo], "content": f"<!-- page:{p_lo} -->\n"}]

    span_pages = p_hi - p_lo + 1
    # Short docs (<= 4 pages): keep cohesive in 1 section unless explicit 附件 splits exist
    split_enabled = span_pages >= 5
    # When a regulation is organized by explicit 第X章 chapters, split only at chapter/appendix boundaries
    chapter_count = sum(
        1
        for e in scoped
        if e.type in ("title", "caption", "text")
        and len(e.text.strip()) <= 45
        and "\n" not in e.text.strip()
        and bool(re.match(r"^第[一二三四五六七八九十百]+章(?:\s*[^。；，！？]{0,35})?$", re.sub(r"^\*\*(.+)\*\*$", r"\1", e.text.strip()).strip()))
    )
    chapter_only = chapter_count >= 2

    raw_sections: list[dict[str, Any]] = []
    cur_title = doc_title
    cur_elems: list[Element] = []
    cur_chars = 0

    for el in scoped:
        rendered = render_element_markdown(el)
        if not rendered:
            continue
        is_break, heading_txt = _is_major_section_break(el, chapter_only=chapter_only)
        if split_enabled and is_break and cur_elems:
            # Split cleanly on major headings (always split on （一）/第X章/附件; avoid tiny 1-line orphan stubs)
            is_top_cn = bool(re.match(r"^(（[一二三四五六七八九十]+）|第[一二三四五六七八九十百]+章|附件)", heading_txt))
            if is_top_cn or cur_chars >= 900:
                raw_sections.append({"title": cur_title, "elements": cur_elems})
                cur_title = heading_txt
                cur_elems = [el]
                cur_chars = len(rendered)
                continue
        if not cur_elems and is_break:
            cur_title = heading_txt
        cur_elems.append(el)
        cur_chars += len(rendered)

    if cur_elems:
        raw_sections.append({"title": cur_title, "elements": cur_elems})

    compiled: list[dict[str, Any]] = []
    for sec in raw_sections:
        parts: list[str] = []
        pages_seen: list[int] = []
        last_page: int | None = None
        for el in sec["elements"]:
            md = render_element_markdown(el)
            if not md:
                continue
            if el.page != last_page:
                parts.append(f"<!-- page:{el.page} -->")
                if el.page not in pages_seen:
                    pages_seen.append(el.page)
                last_page = el.page
            parts.append(md)
        if not pages_seen:
            pages_seen = [p_lo]
        content = "\n\n".join(parts).strip() + "\n"
        compiled.append({"title": sec["title"], "pages": pages_seen, "content": content})

    return compiled


def compile_ir_to_page_markdowns(ir: DocumentIR) -> dict[int, str]:
    """Render each page of DocumentIR to Markdown (useful for staging inspection and split_plan generation)."""
    by_page: dict[int, list[str]] = {}
    for el in ir.elements:
        md = render_element_markdown(el)
        if md:
            by_page.setdefault(el.page, []).append(md)
    return {p: "\n\n".join(parts).strip() for p, parts in sorted(by_page.items())}

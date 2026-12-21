"""Unified 3-stage ingestion entrypoint: Base Extractors -> Hygiene/Targeted VLM -> Element Compiler & Promote."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import shutil
import sys
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

from ustc_kb import MissingDependencyError, ValidationError
from ustc_kb.pipeline.compiler import compile_elements_to_sections, compile_ir_to_page_markdowns
from ustc_kb.pipeline.enrich import run_deterministic_hygiene, run_targeted_vlm_enrichment
from ustc_kb.pipeline.extractors import (
    extract_html,
    extract_markdown,
    extract_office,
    extract_pdf_text,
    extract_textin_json,
    markdown_pages_to_ir,
)
from ustc_kb.pipeline.ir import DocumentIR
from ustc_kb.search import rebuild_index
from ustc_kb.store import (
    blob_path_for,
    dump_yaml,
    load_documents,
    load_domains,
    load_yaml,
    parse_page_spec,
    sha256_file,
)
from ustc_kb.verify import verify_repository

WATERMARK_REPEAT_THRESHOLD = 5


def _import_pymupdf() -> Any:
    try:
        import pymupdf
        return pymupdf
    except ImportError as exc:
        raise MissingDependencyError(
            "PyMuPDF is required for PDF preflight/chunking. Install optional extra: `uv sync --extra ingest`.",
            code="MISSING_PYMUPDF",
        ) from exc


def preflight_pdf(pdf_path: Path) -> dict[str, Any]:
    pymupdf = _import_pymupdf()
    doc = pymupdf.open(pdf_path)
    try:
        total_pages = len(doc)
        text_pages = 0
        vector_heavy_pages = 0
        blank_pages: list[int] = []
        double_spread_pages: list[int] = []
        img_hashes: Counter[str] = Counter()
        total_imgs = 0
        widths = [page.rect.width for page in doc]
        median_w = sorted(widths)[len(widths) // 2] if widths else 0.0

        for idx, page in enumerate(doc, start=1):
            txt = page.get_text("text").strip()
            imgs = page.get_images(full=True)
            drawings = page.get_drawings()
            path_items = sum(len(d.get("items", [])) for d in drawings)
            if txt:
                text_pages += 1
            elif path_items > 200:
                vector_heavy_pages += 1
            if not txt and not imgs and path_items == 0:
                blank_pages.append(idx)
            if median_w and page.rect.width > median_w * 1.45:
                double_spread_pages.append(idx)
            total_imgs += len(imgs)
            for im in imgs:
                xref = im[0]
                try:
                    raw = doc.extract_image(xref).get("image", b"")
                    if raw:
                        img_hashes[hashlib.sha256(raw).hexdigest()] += 1
                except Exception:
                    pass

        toc_raw = doc.get_toc()
        toc_entries = [{"level": int(lvl), "title": str(title).strip(), "page": int(pg)} for lvl, title, pg in toc_raw]
        repeated_img_hashes = [h for h, cnt in img_hashes.items() if cnt >= WATERMARK_REPEAT_THRESHOLD]

        return {
            "pages": total_pages,
            "selectable_text_pages": text_pages,
            "vector_outlined_suspected": (total_pages > 0 and text_pages / total_pages < 0.2 and vector_heavy_pages > 0),
            "blank_pages": blank_pages,
            "double_spread_pages": double_spread_pages,
            "embedded_images_total": total_imgs,
            "repeated_decorative_image_hashes": repeated_img_hashes,
            "toc_bookmarks_count": len(toc_entries),
            "toc_bookmarks": toc_entries,
        }
    finally:
        doc.close()


def _slugify(text: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "-", text.strip()).strip("-")
    if not cleaned:
        return fallback
    return cleaned[:48]


def _extract_pages_from_mineru_zip(
    zip_path: Path,
    page_start: int,
    page_end: int,
    assets_dir: Path,
    img_counter: Counter[str],
) -> tuple[dict[int, str], dict[str, Any]]:
    assets_dir.mkdir(parents=True, exist_ok=True)
    meta_info: dict[str, Any] = {"zip_entries": [], "source_mode": "markdown_fallback"}
    page_texts: dict[int, list[str]] = {p: [] for p in range(page_start, page_end + 1)}

    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        meta_info["zip_entries"] = names

        img_rel_to_hash: dict[str, str] = {}
        for name in names:
            low = name.lower()
            if low.endswith((".png", ".jpg", ".jpeg", ".webp")):
                raw = zf.read(name)
                if not raw:
                    continue
                ih = hashlib.sha256(raw).hexdigest()[:16]
                ext = Path(name).suffix.lower() or ".png"
                img_counter[ih] += 1
                img_rel_to_hash[name] = f"{ih}{ext}"
                img_rel_to_hash[Path(name).name] = f"{ih}{ext}"
                target = assets_dir / f"{ih}{ext}"
                if not target.exists():
                    target.write_bytes(raw)

        cl_name = next((n for n in names if "content_list" in n.lower() and n.lower().endswith(".json")), None)
        if cl_name:
            try:
                blocks = json.loads(zf.read(cl_name).decode("utf-8", errors="replace"))
            except Exception:
                blocks = None
            if isinstance(blocks, list) and blocks and all(isinstance(b, dict) for b in blocks):
                meta_info["source_mode"] = f"content_list:{cl_name}"
                for blk in blocks:
                    p_idx = blk.get("page_idx")
                    if p_idx is None:
                        continue
                    orig_p = page_start + int(p_idx)
                    if orig_p < page_start or orig_p > page_end:
                        continue
                    btype = str(blk.get("type", "text")).lower()
                    if btype in ("header", "footer", "page_number", "page_footnote_discarded"):
                        continue
                    if btype == "table":
                        caption = " ".join(blk.get("table_caption") or []) if isinstance(blk.get("table_caption"), list) else str(blk.get("table_caption") or "")
                        body = str(blk.get("table_body") or blk.get("text") or "").strip()
                        piece = f"{caption}\n\n{body}".strip() if caption else body
                    elif btype == "image":
                        caption = " ".join(blk.get("img_caption") or []) if isinstance(blk.get("img_caption"), list) else str(blk.get("img_caption") or "")
                        piece = f"<!-- figure: {caption or f'p{orig_p}'} (p{orig_p}) -->"
                    else:
                        text = str(blk.get("text") or "").strip()
                        lvl = blk.get("text_level")
                        piece = f"{'#' * lvl} {text}" if (text and isinstance(lvl, int) and 1 <= lvl <= 6) else text
                    if piece:
                        page_texts.setdefault(orig_p, []).append(piece)

                compiled = {p: "\n\n".join(parts).strip() for p, parts in sorted(page_texts.items())}
                return compiled, meta_info

        md_text = zf.read("markdown.md").decode("utf-8", errors="replace").strip()
        return {page_start: md_text}, meta_info


def _build_default_split_plan(
    source_id: str,
    domain: str,
    title: str,
    total_pages: int,
    page_texts: dict[int, str],
    preflight: dict[str, Any],
) -> dict[str, Any]:
    headings: list[tuple[int, str]] = []
    for p in sorted(page_texts):
        for line in page_texts[p].splitlines():
            s = line.strip()
            if s.startswith("# ") and len(s) > 3:
                headings.append((p, s[2:].strip()))

    toc_top = [b["title"] for b in (preflight.get("toc_bookmarks") or []) if b.get("level") == 1]
    non_empty_pages = [p for p, t in sorted(page_texts.items()) if t.strip()]
    p_first = non_empty_pages[0] if non_empty_pages else 1
    p_last = non_empty_pages[-1] if non_empty_pages else total_pages

    default_doc_id = source_id.removeprefix("src-")
    return {
        "source_id": source_id,
        "domain": domain,
        "collection": default_doc_id if len(toc_top) > 3 else None,
        "detected_toc_top_titles": toc_top,
        "detected_h1_headings": [{"page": p, "title": h} for p, h in headings[:80]],
        "documents": [
            {
                "doc_id": default_doc_id,
                "domain": domain,
                "title": title,
                "authority_level": "dept_notice",
                "version": str(dt.date.today().year),
                "effective_from": dt.date.today().isoformat(),
                "status": "active",
                "audience": ["all"],
                "scope_notes": "",
                "page_range": [p_first, p_last],
            }
        ],
    }


def _resolve_adapter(adapter: str, input_path: Path, preflight: dict[str, Any]) -> str:
    if adapter != "auto":
        return adapter
    ext = input_path.suffix.lower()
    if ext == ".json":
        return "textin-json"
    if ext in (".html", ".htm"):
        return "html"
    if ext in (".docx", ".xlsx"):
        return "office"
    if ext in (".md", ".txt"):
        return "markdown"
    if ext == ".pdf":
        if preflight.get("vector_outlined_suspected") or preflight.get("selectable_text_pages", 0) == 0:
            return "openai-vlm"
        return "pdf-text"
    return "ustc-mineru"


def run_ingest(
    root: Path,
    input_path: Path,
    *,
    source_id: str,
    domain: str,
    title: str | None = None,
    issuer: str = "",
    published_at: str = "",
    origin_url: str = "",
    source_pdf: Path | None = None,
    adapter: str = "auto",
    enrich: str = "auto",
    ocr_mode: str = "auto",
    tier: str | None = None,
    chunk_pages: int = 20,
    pages_spec: str | None = None,
    resume_job_id: str | None = None,
    vlm_model: str = "qwen3.8-flash-next",
    vlm_dpi: int = 200,
    workers: int = 4,
    rpm: float = 18.0,
) -> dict[str, Any]:
    domains_cfg = load_domains(root)
    if domain not in (domains_cfg.get("domains") or {}):
        raise ValidationError(f"Unknown domain '{domain}'.", code="INVALID_DOMAIN")
    if not input_path.exists() or not input_path.is_file():
        raise ValidationError(f"Input file does not exist: {input_path}", code="FILE_NOT_FOUND")
    if source_pdf is not None and (not source_pdf.exists() or not source_pdf.is_file()):
        raise ValidationError(f"Paired --source-pdf does not exist: {source_pdf}", code="FILE_NOT_FOUND")

    # Canonical immutable primary source file (paired PDF when ingesting TextIn JSON, else input_path)
    primary_file = source_pdf if source_pdf is not None else input_path
    fmt = primary_file.suffix.lstrip(".").lower() or "bin"
    sha256 = sha256_file(primary_file)
    doc_title = title or primary_file.stem

    blob_dest = blob_path_for(root, sha256, fmt)
    blob_dest.parent.mkdir(parents=True, exist_ok=True)
    if not blob_dest.exists():
        shutil.copy2(primary_file, blob_dest)

    job_id = resume_job_id or f"{source_id}-{sha256[:8]}"
    stage_dir = root / ".staging" / job_id
    stage_dir.mkdir(parents=True, exist_ok=True)
    state_path = stage_dir / "job_state.json"
    job_state: dict[str, Any] = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}

    pdf_for_visual = primary_file if fmt == "pdf" else None
    preflight: dict[str, Any] = {}
    if pdf_for_visual is not None:
        preflight = job_state.get("preflight") or preflight_pdf(pdf_for_visual)
        total_pages = int(preflight["pages"])
    else:
        total_pages = 1
        preflight = {"pages": 1, "selectable_text_pages": 1, "vector_outlined_suspected": False}

    chosen_adapter = _resolve_adapter(adapter, input_path, preflight)
    chosen_ocr = ocr_mode
    if chosen_adapter == "ustc-mineru" and chosen_ocr == "auto" and preflight.get("vector_outlined_suspected"):
        chosen_ocr = "ocr"

    selected_pages = parse_page_spec(pages_spec) if pages_spec else list(range(1, total_pages + 1))
    selected_set = set(selected_pages)
    actual_tier: str | None = tier
    extra_chunk_meta: list[dict[str, Any]] = []

    job_state.update(
        {
            "job_id": job_id,
            "source_id": source_id,
            "domain": domain,
            "title": doc_title,
            "issuer": issuer,
            "published_at": published_at,
            "origin_url": origin_url,
            "format": fmt,
            "sha256": sha256,
            "bytes": primary_file.stat().st_size,
            "pages": total_pages,
            "adapter": chosen_adapter,
            "enrich": enrich,
            "ocr_mode": chosen_ocr,
            "preflight": preflight,
        }
    )
    job_state.setdefault("chunks", {})
    state_path.write_text(json.dumps(job_state, ensure_ascii=False, indent=2), encoding="utf-8")

    # Stage 1: Base Extraction into Canonical DocumentIR
    if chosen_adapter == "textin-json":
        ir = extract_textin_json(
            input_path,
            source_id=source_id,
            selected_pages=selected_set if pages_spec else None,
            preflight=preflight,
        )
        total_pages = max(total_pages, ir.pages)
        job_state["pages"] = total_pages
        actual_tier = f"textin-v{ir.audit.get('textin_version') or 'xparse'}"
    elif chosen_adapter == "pdf-text":
        ir = extract_pdf_text(primary_file, source_id=source_id, selected_pages=selected_pages, preflight=preflight)
    elif chosen_adapter == "html":
        ir = extract_html(input_path, source_id=source_id)
    elif chosen_adapter == "office":
        ir = extract_office(input_path, source_id=source_id)
        total_pages = ir.pages
        job_state["pages"] = total_pages
    elif chosen_adapter == "markdown":
        ir = extract_markdown(input_path, source_id=source_id)
        total_pages = ir.pages
        job_state["pages"] = total_pages
    elif chosen_adapter == "openai-vlm":
        from ustc_kb.vlm import transcribe_pdf_pages_vlm

        pages_dir = stage_dir / "vlm_raw_pages"
        vlm_res = transcribe_pdf_pages_vlm(
            root,
            primary_file,
            selected_pages,
            pages_dir,
            blank_pages=set(preflight.get("blank_pages") or []),
            model=vlm_model,
            dpi=vlm_dpi,
            workers=workers,
            rpm=rpm,
        )
        actual_tier = vlm_res["model"]
        extra_chunk_meta.append(
            {
                "mode": "openai-vlm",
                "model": vlm_res["model"],
                "dpi": vlm_res["dpi"],
                "cached_pages": vlm_res["cached_pages"],
                "processed_pages": vlm_res["processed_pages"],
                "failed_pages": vlm_res["failed_pages"],
                "prompt_tokens": vlm_res["prompt_tokens"],
                "completion_tokens": vlm_res["completion_tokens"],
            }
        )
        ir = markdown_pages_to_ir(
            vlm_res["page_texts"],
            source_id=source_id,
            fmt=fmt,
            total_pages=total_pages,
            engine="openai-vlm",
            preflight=preflight,
        )
    elif chosen_adapter == "ustc-mineru":
        from ustc_kb.mineru import submit_and_wait_single

        chunks_dir = stage_dir / "chunks"
        chunks_dir.mkdir(parents=True, exist_ok=True)
        assets_dir = root / ".blobs" / "assets" / source_id
        img_counter: Counter[str] = Counter()
        page_texts: dict[int, str] = {}

        if fmt == "pdf":
            pymupdf = _import_pymupdf()
            ranges: list[tuple[int, int]] = []
            i = 0
            while i < len(selected_pages):
                start_p = selected_pages[i]
                end_p = start_p
                j = i + 1
                while j < len(selected_pages) and selected_pages[j] == end_p + 1 and (selected_pages[j] - start_p + 1) <= chunk_pages:
                    end_p = selected_pages[j]
                    j += 1
                ranges.append((start_p, end_p))
                i = j

            src_pdf = pymupdf.open(primary_file)
            try:
                for idx, (p_lo, p_hi) in enumerate(ranges, start=1):
                    ck_key = f"p{p_lo:03d}-p{p_hi:03d}"
                    ck_pdf = chunks_dir / f"{ck_key}.pdf"
                    ck_zip = chunks_dir / f"{ck_key}.zip"
                    ck_state = job_state["chunks"].get(ck_key) or {}
                    if not ck_pdf.exists():
                        sub = pymupdf.open()
                        sub.insert_pdf(src_pdf, from_page=p_lo - 1, to_page=p_hi - 1)
                        sub.save(ck_pdf)
                        sub.close()
                    if not ck_zip.exists():
                        print(f"[ingest] chunk {idx}/{len(ranges)} ({ck_key}): submitting to USTC MinerU...", file=sys.stderr, flush=True)

                        def _save_ids(tid: str, fid: str, _k: str = ck_key) -> None:
                            job_state["chunks"][_k] = {"task_id": tid, "file_id": fid, "status": "submitted"}
                            state_path.write_text(json.dumps(job_state, ensure_ascii=False, indent=2), encoding="utf-8")

                        res = submit_and_wait_single(
                            root,
                            ck_pdf,
                            ck_zip,
                            ocr_mode=chosen_ocr,
                            tier=tier,
                            resume_task_id=ck_state.get("task_id"),
                            resume_file_id=ck_state.get("file_id"),
                            on_task_created=_save_ids,
                        )
                        actual_tier = (res.get("parse") or {}).get("tier") or actual_tier
                        job_state["chunks"][ck_key] = {
                            "task_id": res["task_id"],
                            "file_id": res["file_id"],
                            "status": "completed",
                            "parse": res.get("parse") or {},
                            "zip": str(ck_zip),
                        }
                        state_path.write_text(json.dumps(job_state, ensure_ascii=False, indent=2), encoding="utf-8")
                    extracted, zmeta = _extract_pages_from_mineru_zip(ck_zip, p_lo, p_hi, assets_dir, img_counter)
                    page_texts.update(extracted)
                    extra_chunk_meta.append({"chunk": ck_key, "pages": [p_lo, p_hi], **zmeta})
            finally:
                src_pdf.close()
        else:
            out_zip = chunks_dir / f"{primary_file.stem}.zip"
            if not out_zip.exists():
                res = submit_and_wait_single(root, primary_file, out_zip, ocr_mode=chosen_ocr, tier=tier)
                actual_tier = (res.get("parse") or {}).get("tier") or actual_tier
            extracted, zmeta = _extract_pages_from_mineru_zip(out_zip, 1, 1, assets_dir, img_counter)
            page_texts.update(extracted)
            extra_chunk_meta.append({"chunk": "full", "pages": [1, 1], **zmeta})

        ir = markdown_pages_to_ir(
            page_texts,
            source_id=source_id,
            fmt=fmt,
            total_pages=total_pages,
            engine="ustc-mineru",
            preflight=preflight,
        )
    else:
        raise ValidationError(f"Unsupported adapter '{chosen_adapter}'.", code="INVALID_ADAPTER")

    # Stage 2a: Deterministic Hygiene (always runs, zero LLM)
    hygiene_stats = run_deterministic_hygiene(ir)

    # Stage 2b: Targeted VLM Enrichment (logic diagrams + anomalies only; skips UI screenshots by default)
    effective_enrich = enrich
    if chosen_adapter in ("markdown", "html", "office", "openai-vlm") and enrich == "auto":
        effective_enrich = "off"
    enrich_stats = run_targeted_vlm_enrichment(
        root,
        ir,
        pdf_for_visual,
        stage_dir / "enrich_cache",
        mode=effective_enrich,
        model=vlm_model,
        dpi=vlm_dpi,
        rpm=rpm,
    )

    # Persist canonical IR + compiled per-page Markdown previews
    ir_path = stage_dir / "elements.json"
    ir.save(ir_path)

    page_texts_compiled = compile_ir_to_page_markdowns(ir)
    pages_dir = stage_dir / "pages"
    if pages_dir.exists():
        shutil.rmtree(pages_dir)
    pages_dir.mkdir(parents=True, exist_ok=True)
    for p in range(1, total_pages + 1):
        if p in selected_set or not pages_spec:
            (pages_dir / f"p{p:04d}.md").write_text(page_texts_compiled.get(p, ""), encoding="utf-8")

    blank_set = set(preflight.get("blank_pages") or [])
    check_pages = selected_pages if pages_spec else list(range(1, total_pages + 1))
    empty_non_blank = [p for p in check_pages if p not in blank_set and not page_texts_compiled.get(p, "").strip()]

    quality_report = {
        "job_id": job_id,
        "source_id": source_id,
        "adapter": chosen_adapter,
        "tier": actual_tier,
        "elements_count": len(ir.elements),
        "selected_pages_count": len(check_pages),
        "non_empty_pages_count": sum(1 for p in check_pages if page_texts_compiled.get(p, "").strip()),
        "declared_blank_pages": sorted(blank_set),
        "empty_non_blank_pages": empty_non_blank,
        "hygiene": hygiene_stats,
        "enrichment": enrich_stats,
        "chunks": extra_chunk_meta,
    }
    (stage_dir / "quality_report.json").write_text(json.dumps(quality_report, ensure_ascii=False, indent=2), encoding="utf-8")

    split_plan_path = stage_dir / "split_plan.yaml"
    if not split_plan_path.exists():
        split_plan = _build_default_split_plan(source_id, domain, doc_title, total_pages, page_texts_compiled, preflight)
        split_plan_path.write_text(dump_yaml(split_plan), encoding="utf-8")

    job_state["tier"] = actual_tier
    job_state["quality_report"] = quality_report
    state_path.write_text(json.dumps(job_state, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "ok": True,
        "job_id": job_id,
        "stage_dir": str(stage_dir),
        "elements_ir": str(ir_path),
        "blob_path": str(blob_dest),
        "split_plan": str(split_plan_path),
        "quality_report": quality_report,
    }


def stage_inspect(root: Path, job_id: str) -> dict[str, Any]:
    stage_dir = root / ".staging" / job_id
    state_path = stage_dir / "job_state.json"
    if not state_path.exists():
        raise ValidationError(f"Staging job '{job_id}' not found under .staging/.", code="UNKNOWN_JOB")
    job_state = json.loads(state_path.read_text(encoding="utf-8"))
    split_plan_path = stage_dir / "split_plan.yaml"
    split_plan = load_yaml(split_plan_path) if split_plan_path.exists() else None
    return {
        "ok": True,
        "job_id": job_id,
        "source_id": job_state.get("source_id"),
        "domain": job_state.get("domain"),
        "adapter": job_state.get("adapter"),
        "enrich": job_state.get("enrich"),
        "tier": job_state.get("tier"),
        "quality_report": job_state.get("quality_report"),
        "split_plan_path": str(split_plan_path),
        "documents_planned": len((split_plan or {}).get("documents") or []),
        "split_plan": split_plan,
    }


def _fallback_split_pages_into_sections(page_texts: dict[int, str], p_lo: int, p_hi: int, doc_title: str) -> list[dict[str, Any]]:
    sections: list[dict[str, Any]] = []
    cur_title = doc_title
    cur_blocks: list[tuple[int, str]] = []
    for p in range(p_lo, p_hi + 1):
        txt = page_texts.get(p, "").strip()
        if not txt:
            continue
        first_heading = None
        for ln in txt.splitlines()[:4]:
            s = ln.strip()
            if s.startswith("# ") or s.startswith("## "):
                first_heading = s.lstrip("#").strip()
                break
        if first_heading and cur_blocks and (len(cur_blocks) >= 3 or sum(len(t) for _, t in cur_blocks) > 3500):
            sections.append({"title": cur_title, "blocks": cur_blocks})
            cur_title = first_heading
            cur_blocks = [(p, txt)]
        else:
            if not cur_blocks and first_heading:
                cur_title = first_heading
            cur_blocks.append((p, txt))
    if cur_blocks:
        sections.append({"title": cur_title, "blocks": cur_blocks})
    if not sections:
        sections.append({"title": doc_title, "blocks": [(p_lo, "")]})

    out: list[dict[str, Any]] = []
    for sec in sections:
        parts = [f"<!-- page:{p_num} -->\n{p_body}".rstrip() for p_num, p_body in sec["blocks"]]
        out.append({"title": sec["title"], "pages": [p for p, _ in sec["blocks"]], "content": "\n\n".join(parts).strip() + "\n"})
    return out


def promote_staging(
    root: Path,
    job_id: str,
    *,
    split_plan_path: Path | None = None,
    dry_run: bool = False,
) -> tuple[dict[str, Any], int]:
    stage_dir = root / ".staging" / job_id
    state_path = stage_dir / "job_state.json"
    if not state_path.exists():
        raise ValidationError(f"Staging job '{job_id}' not found.", code="UNKNOWN_JOB")
    job_state = json.loads(state_path.read_text(encoding="utf-8"))

    plan_file = split_plan_path or (stage_dir / "split_plan.yaml")
    plan = load_yaml(plan_file)
    if not isinstance(plan, dict) or not plan.get("documents"):
        raise ValidationError(f"Invalid or empty split_plan: {plan_file}", code="INVALID_SPLIT_PLAN")

    ir_path = stage_dir / "elements.json"
    ir = DocumentIR.load(ir_path) if ir_path.exists() else None
    page_texts: dict[int, str] = {}
    if ir is None:
        pages_dir = stage_dir / "pages"
        for pfile in sorted(pages_dir.glob("p*.md")):
            m = re.match(r"p(\d+)\.md$", pfile.name)
            if m:
                page_texts[int(m.group(1))] = pfile.read_text(encoding="utf-8")

    domains_cfg = load_domains(root)
    valid_domains = set((domains_cfg.get("domains") or {}).keys())
    source_id = str(job_state["source_id"])
    total_pages = int(job_state["pages"])
    planned_docs: list[dict[str, Any]] = []

    for idx, d in enumerate(plan["documents"]):
        doc_id = str(d.get("doc_id") or "").strip()
        dom = str(d.get("domain") or plan.get("domain") or "").strip()
        pr = d.get("page_range") or [1, total_pages]
        if not doc_id or dom not in valid_domains:
            raise ValidationError(f"split_plan documents[{idx}] has invalid doc_id or domain.", code="INVALID_SPLIT_PLAN")
        p_lo, p_hi = int(pr[0]), int(pr[1])
        if p_lo < 1 or p_hi > total_pages or p_lo > p_hi:
            raise ValidationError(
                f"split_plan documents[{idx}] ({doc_id}) page_range [{p_lo}, {p_hi}] out of [1, {total_pages}].",
                code="INVALID_SPLIT_PLAN",
            )
        planned_docs.append({**d, "doc_id": doc_id, "domain": dom, "page_range": [p_lo, p_hi]})

    if dry_run:
        return (
            {
                "ok": True,
                "dry_run": True,
                "job_id": job_id,
                "source_id": source_id,
                "compiler": "element-ir" if ir is not None else "page-markdown",
                "would_write_source": f"sources/{source_id}.yaml",
                "would_write_documents": [
                    {
                        "doc_id": d["doc_id"],
                        "domain": d["domain"],
                        "title": d.get("title", d["doc_id"]),
                        "page_range": d["page_range"],
                        "path": f"corpus/{d['domain']}/{d['doc_id']}/",
                    }
                    for d in planned_docs
                ],
            },
            0,
        )

    sources_dir = root / "sources"
    sources_dir.mkdir(parents=True, exist_ok=True)
    pf = dict(job_state.get("preflight") or {})
    pf.pop("toc_bookmarks", None)
    pf.pop("repeated_decorative_image_hashes", None)
    source_manifest = {
        "source_id": source_id,
        "title": job_state.get("title", source_id),
        "format": job_state.get("format", "pdf"),
        "sha256": job_state["sha256"],
        "bytes": int(job_state.get("bytes", 0)),
        "pages": total_pages,
        "issuer": job_state.get("issuer", ""),
        "published_at": job_state.get("published_at", ""),
        "origin_url": job_state.get("origin_url", ""),
        "preflight": pf,
    }
    (sources_dir / f"{source_id}.yaml").write_text(dump_yaml(source_manifest), encoding="utf-8")

    written_docs: list[str] = []
    now_iso = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    for d in planned_docs:
        doc_id = d["doc_id"]
        dom = d["domain"]
        p_lo, p_hi = d["page_range"]
        doc_dir = root / "corpus" / dom / doc_id
        sec_dir = doc_dir / "sections"
        if sec_dir.exists():
            shutil.rmtree(sec_dir)
        sec_dir.mkdir(parents=True, exist_ok=True)

        if ir is not None:
            sections = compile_elements_to_sections(ir, p_lo, p_hi, str(d.get("title", doc_id)))
        else:
            sections = _fallback_split_pages_into_sections(page_texts, p_lo, p_hi, str(d.get("title", doc_id)))

        toc_entries: list[dict[str, Any]] = []
        page_map: dict[str, dict[str, Any]] = {}

        for s_idx, sec in enumerate(sections, start=1):
            sec_id = f"{s_idx:03d}-{_slugify(sec['title'], f'sec-{s_idx:03d}')}"
            rel_file = f"sections/{sec_id}.md"
            content = sec["content"]
            (doc_dir / rel_file).write_text(content, encoding="utf-8")
            for p_num in sec["pages"]:
                page_map.setdefault(str(p_num), {"section_id": sec_id, "file": rel_file})
            toc_entries.append(
                {
                    "section_id": sec_id,
                    "title": sec["title"],
                    "file": rel_file,
                    "pages": sec["pages"],
                    "chars": len(content),
                }
            )

        meta = {
            "doc_id": doc_id,
            "domain": dom,
            "collection": d.get("collection") or plan.get("collection"),
            "title": d.get("title", doc_id),
            "authority_level": d.get("authority_level", "dept_notice"),
            "issuer": d.get("issuer") or job_state.get("issuer", ""),
            "version": str(d.get("version", dt.date.today().year)),
            "effective_from": (
                None
                if ("effective_from" in d and d["effective_from"] is None)
                else str(d.get("effective_from") or job_state.get("published_at") or dt.date.today().isoformat())
            ),
            "review_by": d.get("review_by"),
            "status": d.get("status", "active"),
            "superseded_by": d.get("superseded_by"),
            "amends": d.get("amends") or [],
            "audience": d.get("audience") or ["all"],
            "scope_notes": d.get("scope_notes", ""),
            "source": {
                "source_id": source_id,
                "source_sha256": job_state["sha256"],
                "page_range": [p_lo, p_hi],
            },
            "provenance": {
                "adapter": job_state.get("adapter"),
                "enrich": job_state.get("enrich"),
                "tier": job_state.get("tier"),
                "ocr_mode": job_state.get("ocr_mode"),
                "parsed_at": now_iso,
                "verification_level": "auto_checked",
            },
        }
        (doc_dir / "meta.yaml").write_text(dump_yaml(meta), encoding="utf-8")
        (doc_dir / "toc.json").write_text(json.dumps(toc_entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (doc_dir / "page_map.json").write_text(json.dumps(page_map, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written_docs.append(doc_id)

    from ustc_kb.catalog import write_catalog

    if (root / "INDEX.md").exists():
        write_catalog(root)
    index_info = rebuild_index(root)
    verify_report, exit_code = verify_repository(root)
    return (
        {
            "ok": exit_code == 0,
            "dry_run": False,
            "job_id": job_id,
            "source_id": source_id,
            "compiler": "element-ir" if ir is not None else "page-markdown",
            "promoted_documents": written_docs,
            "index": index_info,
            "verify": verify_report["summary"],
            "verify_errors": verify_report["errors"],
        },
        exit_code,
    )


def supersede_document(
    root: Path,
    old_doc_id: str,
    new_doc_id: str,
    *,
    dry_run: bool = False,
) -> tuple[dict[str, Any], int]:
    docs = load_documents(root)
    if old_doc_id not in docs:
        raise ValidationError(f"Unknown old_doc_id '{old_doc_id}'.", code="UNKNOWN_DOC")
    if new_doc_id not in docs:
        raise ValidationError(f"Unknown new_doc_id '{new_doc_id}'.", code="UNKNOWN_DOC")
    if old_doc_id == new_doc_id:
        raise ValidationError("A document cannot supersede itself.", code="SELF_SUPERSEDE")

    old_doc = docs[old_doc_id]
    cur: str | None = new_doc_id
    while cur and cur in docs:
        if cur == old_doc_id:
            raise ValidationError(f"Superseding {old_doc_id} by {new_doc_id} would create a cycle.", code="SUPERSEDE_CYCLE")
        cur = docs[cur].meta.get("superseded_by")

    if dry_run:
        return (
            {
                "ok": True,
                "dry_run": True,
                "old_doc_id": old_doc_id,
                "new_doc_id": new_doc_id,
                "previous_status": old_doc.status,
                "new_status": "superseded",
            },
            0,
        )

    new_meta = dict(old_doc.meta)
    new_meta["status"] = "superseded"
    new_meta["superseded_by"] = new_doc_id
    (old_doc.path / "meta.yaml").write_text(dump_yaml(new_meta), encoding="utf-8")

    from ustc_kb.catalog import write_catalog

    if (root / "INDEX.md").exists():
        write_catalog(root)
    index_info = rebuild_index(root)
    verify_report, exit_code = verify_repository(root)
    return (
        {
            "ok": exit_code == 0,
            "dry_run": False,
            "old_doc_id": old_doc_id,
            "new_doc_id": new_doc_id,
            "index": index_info,
            "stale_guides": verify_report["stale_guides"],
            "verify": verify_report["summary"],
        },
        exit_code,
    )

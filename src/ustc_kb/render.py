"""On-demand visual verification renderer (lazily imports PyMuPDF)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ustc_kb import MissingDependencyError, ValidationError
from ustc_kb.store import blob_path_for, load_documents, load_sources, parse_page_spec


def render_doc_pages(
    root: Path,
    doc_id: str,
    pages_spec: str,
    out_path: Path,
    *,
    dpi: int = 200,
    allow_outside_range: bool = False,
) -> dict[str, Any]:
    if dpi < 72 or dpi > 400:
        raise ValidationError("dpi must be between 72 and 400.", code="INVALID_DPI")

    docs = load_documents(root)
    doc = docs.get(doc_id)
    if not doc:
        raise ValidationError(f"Unknown doc_id '{doc_id}'.", code="UNKNOWN_DOC")

    pages = parse_page_spec(pages_spec)
    lo, hi = doc.page_range
    if not allow_outside_range:
        out_of_bounds = [p for p in pages if p < lo or p > hi]
        if out_of_bounds:
            raise ValidationError(
                f"Requested page(s) {out_of_bounds} outside {doc_id} page_range [{lo}, {hi}]. "
                "Pass --full-source to render any page of the underlying PDF.",
                code="PAGE_OUT_OF_RANGE",
            )

    src_ref = doc.meta.get("source") or {}
    source_id = str(src_ref.get("source_id", ""))
    sources = load_sources(root)
    src = sources.get(source_id) or {}
    sha256 = str(src_ref.get("source_sha256") or src.get("sha256") or "").lower()
    fmt = str(src.get("format") or "pdf")
    if fmt.lower() != "pdf":
        raise ValidationError(f"Source '{source_id}' is format '{fmt}', not PDF.", code="UNSUPPORTED_FORMAT")

    pdf_blob = blob_path_for(root, sha256, fmt)
    if not pdf_blob.exists():
        raise MissingDependencyError(
            f"Local source PDF blob missing for '{source_id}' (expected sha256={sha256}). "
            f"Attach it with: ustc-kb blob attach {source_id} <local_pdf_path>",
            code="MISSING_BLOB",
            details={"source_id": source_id, "expected_sha256": sha256, "expected_path": str(pdf_blob)},
        )

    try:
        import pymupdf  # Lazy import so read/search CLI stays sub-150ms
    except ImportError as exc:
        raise MissingDependencyError(
            "PyMuPDF is required for `ustc-kb render`. Install optional extra: `uv sync --extra ingest`.",
            code="MISSING_PYMUPDF",
        ) from exc

    rendered: list[dict[str, Any]] = []
    single_file_target = len(pages) == 1 and out_path.suffix.lower() == ".png"
    if single_file_target:
        out_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        out_path.mkdir(parents=True, exist_ok=True)

    pdf = pymupdf.open(pdf_blob)
    try:
        total = len(pdf)
        for p in pages:
            if p < 1 or p > total:
                raise ValidationError(f"Page {p} out of source PDF page count {total}.", code="PAGE_OUT_OF_RANGE")
            page = pdf[p - 1]
            pix = page.get_pixmap(dpi=dpi)
            target = out_path if single_file_target else (out_path / f"{doc_id}_p{p:03d}.png")
            pix.save(str(target))
            rendered.append(
                {
                    "page": p,
                    "path": str(target.resolve()),
                    "width": pix.width,
                    "height": pix.height,
                    "bytes": target.stat().st_size,
                }
            )
    finally:
        pdf.close()

    return {
        "ok": True,
        "doc_id": doc_id,
        "source_id": source_id,
        "source_sha256": sha256,
        "dpi": dpi,
        "files": rendered,
    }

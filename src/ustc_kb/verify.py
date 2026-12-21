"""Deterministic 7-gate integrity verification for the USTC Guidelines facility."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from ustc_kb import EXIT_MISSING_DEP, EXIT_OK, EXIT_POLICY_REDLINE, EXIT_VALIDATION
from ustc_kb.catalog import render_catalog_markdown
from ustc_kb.store import (
    PAGE_ANCHOR_RE,
    blob_path_for,
    compute_corpus_hash,
    guide_staleness,
    load_contacts,
    load_doc_toc,
    load_documents,
    load_domains,
    load_guides,
    load_sources,
    sha256_file,
)

MAX_TRACKED_IMAGE_BYTES = 150 * 1024
DISALLOWED_TRACKED_EXTS = {".pdf", ".docx", ".pptx", ".xlsx", ".zip"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff"}


def verify_repository(
    root: Path,
    *,
    strict_blobs: bool = False,
    fail_on_stale: bool = False,
) -> tuple[dict[str, Any], int]:
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    missing_blobs: list[dict[str, Any]] = []

    def err(check: str, target: str, message: str) -> None:
        errors.append({"check": check, "target": target, "message": message})

    def warn(check: str, target: str, message: str) -> None:
        warnings.append({"check": check, "target": target, "message": message})

    # 1. Registry schema
    domains_cfg = load_domains(root)
    valid_domains = set((domains_cfg.get("domains") or {}).keys())
    valid_levels = set(domains_cfg.get("authority_levels") or [])
    valid_statuses = set(domains_cfg.get("document_statuses") or [])
    contacts = load_contacts(root)
    for idx, c in enumerate(contacts):
        if not isinstance(c, dict) or not c.get("name") or not c.get("domain"):
            err("schema", f"registry/contacts.yaml[{idx}]", "Contact entry must include 'name' and 'domain'.")

    # 2. Sources & optional strict blob verification
    sources = load_sources(root)
    for sid, src in sources.items():
        for req in ("source_id", "title", "format", "sha256", "pages"):
            if not src.get(req):
                err("schema", f"sources/{sid}.yaml", f"Missing required field '{req}'.")
        sha = str(src.get("sha256", "")).lower()
        if strict_blobs and sha:
            bp = blob_path_for(root, sha, str(src.get("format", "pdf")))
            if not bp.exists():
                missing_blobs.append(
                    {
                        "source_id": sid,
                        "expected_sha256": sha,
                        "expected_path": str(bp),
                        "hint": f"ustc-kb blob attach {sid} <local_file>",
                    }
                )
            else:
                actual = sha256_file(bp)
                if actual != sha:
                    err("blob_hash", str(bp), f"Blob SHA-256 mismatch: expected {sha}, got {actual}.")

    # 3. Documents: schema, provenance, page anchors, review_by
    docs = load_documents(root)
    today = dt.date.today()
    for doc_id, doc in docs.items():
        m = doc.meta
        for req in ("doc_id", "domain", "title", "status", "authority_level", "source"):
            if not m.get(req):
                err("schema", f"corpus/{doc.domain}/{doc_id}/meta.yaml", f"Missing required field '{req}'.")
        if doc.domain not in valid_domains:
            err("schema", doc_id, f"Unknown domain '{doc.domain}'.")
        if valid_statuses and doc.status not in valid_statuses:
            err("schema", doc_id, f"Invalid status '{doc.status}'.")
        if valid_levels and str(m.get("authority_level")) not in valid_levels:
            err("schema", doc_id, f"Invalid authority_level '{m.get('authority_level')}'.")

        src_ref = m.get("source") or {}
        sid = str(src_ref.get("source_id", ""))
        src = sources.get(sid)
        if not src:
            err("provenance", doc_id, f"Referenced source_id '{sid}' does not exist in sources/.")
        else:
            if src_ref.get("source_sha256") != src.get("sha256"):
                err("provenance", doc_id, f"source_sha256 does not match sources/{sid}.yaml.")
            p_lo, p_hi = doc.page_range
            total_pages = int(src.get("pages") or 0)
            if total_pages and (p_lo < 1 or p_hi > total_pages or p_lo > p_hi):
                err("page_range", doc_id, f"page_range [{p_lo}, {p_hi}] out of source bounds [1, {total_pages}].")

        # Page anchors & sections check
        toc = load_doc_toc(doc)
        if not toc:
            err("sections", doc_id, "Document has no sections.")
        found_pages: set[int] = set()
        for sec in toc:
            sec_path = doc.path / sec.get("file", "")
            if not sec_path.exists():
                err("sections", doc_id, f"TOC references missing file '{sec.get('file')}'.")
                continue
            text = sec_path.read_text(encoding="utf-8")
            anchors = [int(match.group(1)) for match in PAGE_ANCHOR_RE.finditer(text)]
            if not anchors:
                err("page_anchors", f"{doc_id}/{sec.get('file')}", "Section file is missing <!-- page:N --> anchors.")
            found_pages.update(anchors)

        pm_path = doc.path / "page_map.json"
        if pm_path.exists():
            try:
                pm = json.loads(pm_path.read_text(encoding="utf-8"))
                if not isinstance(pm, dict):
                    err("page_map", doc_id, "page_map.json must be a JSON object.")
            except json.JSONDecodeError as exc:
                err("page_map", doc_id, f"Invalid JSON in page_map.json: {exc}")

        if doc.status == "active" and m.get("review_by"):
            try:
                rev_date = dt.date.fromisoformat(str(m["review_by"]))
                if rev_date < today:
                    warn("review_due", doc_id, f"Active document passed review_by date ({rev_date}).")
            except ValueError:
                err("schema", doc_id, f"Invalid ISO review_by date: {m['review_by']}")

    # 4. Supersede & amends graph integrity (no dangling refs, no cycles)
    for doc_id, doc in docs.items():
        sup = doc.meta.get("superseded_by")
        if doc.status == "superseded" and sup:
            if sup not in docs:
                err("supersede_graph", doc_id, f"superseded_by '{sup}' does not exist.")
            else:
                seen = {doc_id}
                cur = sup
                while cur and cur in docs:
                    if cur in seen:
                        err("supersede_graph", doc_id, f"Cycle detected in superseded_by chain involving '{cur}'.")
                        break
                    seen.add(cur)
                    cur = docs[cur].meta.get("superseded_by")
        for target in doc.meta.get("amends") or []:
            if target not in docs:
                err("supersede_graph", doc_id, f"amends references missing doc_id '{target}'.")

    # 5. Derived guides citation & staleness check
    guides = load_guides(root)
    stale_guides: list[dict[str, Any]] = []
    for gid, guide in guides.items():
        if not guide.citations and not guide.meta.get("depends_on"):
            warn("guide_citations", gid, "Derived guide has neither depends_on nor [cite:...] anchors.")
        for cited_id, p1, p2 in guide.citations:
            target_doc = docs.get(cited_id)
            if not target_doc:
                err("broken_citation", gid, f"Citation [cite:{cited_id}#p{p1}] references unknown doc_id.")
                continue
            lo, hi = target_doc.page_range
            if p1 < lo or p2 > hi:
                err(
                    "broken_citation",
                    gid,
                    f"Citation [cite:{cited_id}#p{p1}] outside document page_range [{lo}, {hi}].",
                )
        reasons = guide_staleness(root, guide, docs)
        if reasons:
            stale_guides.append({"guide_id": gid, "reasons": reasons})
            warn("stale_guide", gid, "; ".join(reasons))

    # 6. Git-lightweight guard (no PDFs or heavy images in tracked text directories)
    for rel_dir in ("sources", "corpus", "guides", "registry"):
        base = root / rel_dir
        if not base.exists():
            continue
        for fp in base.rglob("*"):
            if not fp.is_file():
                continue
            ext = fp.suffix.lower()
            rel = fp.relative_to(root).as_posix()
            if ext in DISALLOWED_TRACKED_EXTS:
                err("repo_hygiene", rel, f"Binary source '{ext}' must be stored in .blobs/, not tracked in Git.")
            elif ext in IMAGE_EXTS and fp.stat().st_size > MAX_TRACKED_IMAGE_BYTES:
                err(
                    "repo_hygiene",
                    rel,
                    f"Tracked image exceeds {MAX_TRACKED_IMAGE_BYTES // 1024} KB limit ({fp.stat().st_size} bytes).",
                )

    # 7. Root INDEX.md zero-dependency catalog drift check (when present)
    catalog_path = root / "INDEX.md"
    if catalog_path.exists():
        expected_catalog = render_catalog_markdown(root)
        actual_catalog = catalog_path.read_text(encoding="utf-8")
        if actual_catalog != expected_catalog:
            err(
                "catalog_drift",
                "INDEX.md",
                "INDEX.md is out of sync with corpus/guides/registry. Run `ustc-kb catalog build`.",
            )

    corpus_hash = compute_corpus_hash(root)
    if errors:
        exit_code = EXIT_VALIDATION
    elif missing_blobs:
        exit_code = EXIT_MISSING_DEP
    elif fail_on_stale and stale_guides:
        exit_code = EXIT_POLICY_REDLINE
    else:
        exit_code = EXIT_OK

    report = {
        "ok": exit_code == EXIT_OK,
        "corpus_hash": corpus_hash,
        "summary": {
            "sources": len(sources),
            "documents": len(docs),
            "guides": len(guides),
            "contacts": len(contacts),
            "errors": len(errors),
            "warnings": len(warnings),
            "stale_guides": len(stale_guides),
            "missing_blobs": len(missing_blobs),
        },
        "errors": errors,
        "warnings": warnings,
        "stale_guides": stale_guides,
        "missing_blobs": missing_blobs,
    }
    return report, exit_code

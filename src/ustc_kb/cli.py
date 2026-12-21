"""Thin, sub-150ms CLI entrypoint for `ustc-kb` (no heavy top-level imports)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

from ustc_kb import (
    EXIT_OK,
    EXIT_POLICY_REDLINE,
    EXIT_RUNTIME,
    FacilityError,
    ValidationError,
    __version__,
)
from ustc_kb.search import rebuild_index, search_corpus
from ustc_kb.store import (
    attach_blob,
    blob_path_for,
    compute_corpus_hash,
    guide_staleness,
    load_contacts,
    load_doc_toc,
    load_documents,
    load_domains,
    load_guides,
    load_secret_env,
    load_sources,
    parse_cite_ref,
    parse_page_spec,
    read_doc_pages,
    resolve_root,
)
from ustc_kb.verify import verify_repository


def _emit(payload: dict[str, Any], as_json: bool, text_formatter: Any) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(text_formatter(payload))


def _cmd_doctor(root: Path, args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    env = load_secret_env(root)
    has_key = any(env.get(k) for k in ("MINERU_API_KEY", "USTC_MINERU_API_KEY", "USTC_LLM_API_KEY"))
    sources = load_sources(root)
    blobs_present = 0
    for src in sources.values():
        sha = str(src.get("sha256", "")).lower()
        if sha and blob_path_for(root, sha, str(src.get("format", "pdf"))).exists():
            blobs_present += 1

    payload: dict[str, Any] = {
        "ok": True,
        "version": __version__,
        "root": str(root),
        "python": sys.version.split()[0],
        "optional_deps": {
            "pymupdf": importlib.util.find_spec("pymupdf") is not None,
            "httpx": importlib.util.find_spec("httpx") is not None,
        },
        "mineru_api_key_configured": has_key,
        "sources_total": len(sources),
        "local_blobs_present": blobs_present,
    }
    if args.check_mineru:
        from ustc_kb.mineru import check_mineru_health

        health = check_mineru_health(root)
        payload["mineru_health"] = health
        if not health.get("authorized"):
            payload["ok"] = False
            return payload, EXIT_RUNTIME
    return payload, EXIT_OK


def _cmd_digest(root: Path, args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    domains_cfg = load_domains(root)
    docs = load_documents(root)
    guides = load_guides(root)
    sources = load_sources(root)
    contacts = load_contacts(root)

    all_docs = docs
    if args.domain:
        docs = {k: v for k, v in docs.items() if v.domain == args.domain}
        guides = {k: v for k, v in guides.items() if v.domain == args.domain}

    by_domain: dict[str, dict[str, Any]] = {}
    for d_key, d_meta in (domains_cfg.get("domains") or {}).items():
        if args.domain and d_key != args.domain:
            continue
        d_docs = [doc for doc in docs.values() if doc.domain == d_key]
        by_domain[d_key] = {
            "name": d_meta.get("name", d_key),
            "active": sum(1 for d in d_docs if d.status == "active"),
            "superseded": sum(1 for d in d_docs if d.status == "superseded"),
            "other": sum(1 for d in d_docs if d.status not in ("active", "superseded")),
            "guides": sum(1 for g in guides.values() if g.domain == d_key),
        }

    stale = []
    for g in guides.values():
        reasons = guide_staleness(root, g, all_docs)
        if reasons:
            stale.append({"guide_id": g.guide_id, "domain": g.domain, "reasons": reasons})

    return (
        {
            "ok": True,
            "root": str(root),
            "corpus_hash": compute_corpus_hash(root),
            "counts": {
                "sources": len(sources),
                "documents": len(docs),
                "guides": len(guides),
                "contacts": len(contacts),
            },
            "domains": by_domain,
            "stale_guides": stale,
        },
        EXIT_OK,
    )


def _cmd_list(root: Path, args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    docs = load_documents(root)
    items: list[dict[str, Any]] = []
    for doc in docs.values():
        if args.domain and doc.domain != args.domain:
            continue
        if args.status != "all" and doc.status != args.status:
            continue
        if args.audience and args.audience not in doc.audience and "all" not in doc.audience:
            continue
        items.append(
            {
                "doc_id": doc.doc_id,
                "domain": doc.domain,
                "title": doc.title,
                "status": doc.status,
                "authority_level": doc.meta.get("authority_level"),
                **doc.evidence,
                "effective_from": doc.meta.get("effective_from"),
                "audience": doc.audience,
                "page_range": list(doc.page_range),
                "superseded_by": doc.meta.get("superseded_by"),
            }
        )
    return {"ok": True, "count": len(items), "documents": items}, EXIT_OK


def _cmd_toc(root: Path, args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    docs = load_documents(root)
    doc = docs.get(args.doc_id)
    if not doc:
        raise ValidationError(f"Unknown doc_id '{args.doc_id}'.", code="UNKNOWN_DOC")
    toc = load_doc_toc(doc)
    return {
        "ok": True,
        "doc_id": doc.doc_id,
        "title": doc.title,
        "status": doc.status,
        **doc.evidence,
        "page_range": list(doc.page_range),
        "sections": toc,
    }, EXIT_OK


def _cmd_show(root: Path, args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    docs = load_documents(root)
    doc = docs.get(args.doc_id)
    if not doc:
        raise ValidationError(f"Unknown doc_id '{args.doc_id}'.", code="UNKNOWN_DOC")

    payload: dict[str, Any] = {
        "ok": True,
        "doc_id": doc.doc_id,
        "title": doc.title,
        "domain": doc.domain,
        "status": doc.status,
        "authority_level": doc.meta.get("authority_level"),
        **doc.evidence,
        "effective_from": doc.meta.get("effective_from"),
        "audience": doc.audience,
        "page_range": list(doc.page_range),
    }
    if args.with_meta:
        payload["meta"] = doc.meta

    if args.section:
        toc = load_doc_toc(doc)
        match = next((s for s in toc if s["section_id"] == args.section), None)
        if not match:
            raise ValidationError(
                f"Unknown section '{args.section}' in {doc.doc_id}. Run `ustc-kb toc {doc.doc_id}`.",
                code="UNKNOWN_SECTION",
            )
        text = (doc.path / match["file"]).read_text(encoding="utf-8")
        if args.max_chars and len(text) > args.max_chars:
            text = text[: args.max_chars] + "\n...[truncated; pass --max-chars 0 for full text]"
        payload["section"] = match
        payload["content"] = text
    elif args.pages:
        pages = parse_page_spec(args.pages)
        page_blocks = read_doc_pages(doc, pages)
        if not page_blocks:
            raise ValidationError(f"No content found for pages {args.pages} in {doc.doc_id}.", code="PAGES_NOT_FOUND")
        payload["pages"] = page_blocks
    else:
        toc = load_doc_toc(doc)
        chunks = []
        for s in toc:
            fp = doc.path / s["file"]
            if fp.exists():
                chunks.append(fp.read_text(encoding="utf-8"))
        text = "\n\n".join(chunks)
        if args.max_chars and len(text) > args.max_chars:
            text = text[: args.max_chars] + "\n...[truncated; use --section or --pages to drill down]"
        payload["content"] = text

    return payload, EXIT_OK


def _cmd_cite(root: Path, args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    doc_id, p1, p2 = parse_cite_ref(args.ref)
    docs = load_documents(root)
    doc = docs.get(doc_id)
    if not doc:
        raise ValidationError(f"Citation references unknown doc_id '{doc_id}'.", code="UNKNOWN_DOC")
    lo, hi = doc.page_range
    if p1 < lo or p2 > hi:
        raise ValidationError(f"Citation pages {p1}-{p2} outside {doc_id} page_range [{lo}, {hi}].", code="PAGE_OUT_OF_RANGE")
    blocks = read_doc_pages(doc, list(range(p1, p2 + 1)))
    redline = doc.status != "active"
    return (
        {
            "ok": not redline,
            "cite": args.ref,
            "doc_id": doc.doc_id,
            "title": doc.title,
            "status": doc.status,
            "authority_level": doc.meta.get("authority_level"),
            **doc.evidence,
            "superseded_by": doc.meta.get("superseded_by"),
            "effective_from": doc.meta.get("effective_from"),
            "audience": doc.audience,
            "pages": blocks,
        },
        EXIT_POLICY_REDLINE if redline else EXIT_OK,
    )


def _cmd_contacts(root: Path, args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    contacts = load_contacts(root)
    filtered = []
    kw = (args.keyword or "").strip().lower()
    for c in contacts:
        if args.domain and c.get("domain") != args.domain:
            continue
        if kw:
            hay = json.dumps(c, ensure_ascii=False).lower()
            if kw not in hay:
                continue
        filtered.append(c)
    return {"ok": True, "count": len(filtered), "contacts": filtered}, EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ustc-kb", description="Deterministic USTC policy & guidelines facility CLI.")
    p.add_argument("--root", default=None, help="Path to ustc-guidelines repository root.")
    p.add_argument("--json", action="store_true", help="Emit machine-readable JSON on stdout.")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("doctor", help="Check environment, blobs, and optional USTC MinerU API authorization.")
    sp.add_argument("--check-mineru", action="store_true", help="Verify MINERU_API_KEY against the USTC gateway.")

    sp = sub.add_parser("digest", help="Compact corpus overview, domain counts, and stale-guide warnings.")
    sp.add_argument("--domain", default=None)

    sp = sub.add_parser("list", help="List policy documents with version, status, and audience filters.")
    sp.add_argument("--domain", default=None)
    sp.add_argument("--status", default="active", choices=["active", "superseded", "amended", "draft", "all"])
    sp.add_argument("--audience", default=None)

    sp = sub.add_parser("search", help="Deterministic Chinese-friendly FTS5 / literal / regex policy search.")
    sp.add_argument("query")
    sp.add_argument("--domain", default=None)
    sp.add_argument("--audience", default=None)
    sp.add_argument("--doc", dest="doc_id", default=None)
    sp.add_argument("--mode", default="fts", choices=["fts", "literal", "regex"])
    sp.add_argument("--include-superseded", action="store_true")
    sp.add_argument("--limit", type=int, default=10)

    sp = sub.add_parser("toc", help="Show section outline, page numbers, and char budgets for a document.")
    sp.add_argument("doc_id")

    sp = sub.add_parser("show", help="Read primary Markdown for a document, section, or page range.")
    sp.add_argument("doc_id")
    sp.add_argument("--section", default=None)
    sp.add_argument("--pages", default=None, help="Page numbers/ranges, e.g. 51 or 50-53.")
    sp.add_argument("--with-meta", action="store_true")
    sp.add_argument("--max-chars", type=int, default=16000)

    sp = sub.add_parser("cite", help="Resolve a citation anchor like '<doc_id>#p51'.")
    sp.add_argument("ref")

    sp = sub.add_parser("render", help="Render original PDF page(s) to PNG for visual verification.")
    sp.add_argument("doc_id")
    sp.add_argument("--pages", required=True, help="1-based page spec, e.g. 51 or 50-52.")
    sp.add_argument("--out", required=True, help="Output directory or .png file path.")
    sp.add_argument("--dpi", type=int, default=200)
    sp.add_argument("--full-source", action="store_true", help="Allow rendering pages outside doc page_range.")

    sp = sub.add_parser("contacts", help="Look up official USTC department and college consultation contacts.")
    sp.add_argument("--domain", default=None)
    sp.add_argument("--keyword", default=None)

    sp_blob = sub.add_parser("blob", help="Manage local immutable source blobs (.blobs/).")
    sub_blob = sp_blob.add_subparsers(dest="blob_cmd", required=True)
    sp_ba = sub_blob.add_parser("attach", help="Verify SHA-256 and attach a local source file to .blobs/.")
    sp_ba.add_argument("source_id")
    sp_ba.add_argument("file")

    sp = sub.add_parser("ingest", help="Parse a source file into unified IR under .staging/ via hybrid pipeline.")
    sp.add_argument("file", help="Source PDF, TextIn JSON, HTML, DOCX, XLSX, or Markdown file.")
    sp.add_argument("--source-id", required=True)
    sp.add_argument("--domain", required=True)
    sp.add_argument("--title", default=None)
    sp.add_argument("--issuer", default="")
    sp.add_argument("--published-at", default="")
    sp.add_argument("--origin-url", default="")
    sp.add_argument("--source-pdf", default=None, help="Original immutable PDF paired with a TextIn JSON export.")
    sp.add_argument(
        "--adapter",
        default="auto",
        choices=["auto", "textin-json", "pdf-text", "html", "office", "markdown", "openai-vlm", "ustc-mineru"],
    )
    sp.add_argument(
        "--enrich",
        default="auto",
        choices=["auto", "flowcharts", "repair", "all-figures", "off"],
        help="Targeted VLM enrichment policy (default auto: logic flowcharts + anomalies only, skipping UI screenshots).",
    )
    sp.add_argument("--ocr-mode", default="auto", choices=["auto", "ocr", "txt"])
    sp.add_argument("--tier", default=None)
    sp.add_argument("--model", dest="vlm_model", default="qwen3.8-flash-next", help="VLM model ID for targeted enrichment or openai-vlm.")
    sp.add_argument("--dpi", dest="vlm_dpi", type=int, default=200, help="Render DPI for VLM image cropping.")
    sp.add_argument("--workers", type=int, default=4, help="Concurrent page workers for --adapter openai-vlm.")
    sp.add_argument("--rpm", type=float, default=18.0, help="Max VLM requests per minute.")
    sp.add_argument("--chunk-pages", type=int, default=20)
    sp.add_argument("--pages", default=None, help="Optional page subset for pilot runs, e.g. 1-10.")
    sp.add_argument("--resume", default=None, help="Existing job_id to resume.")

    sp_st = sub.add_parser("stage", help="Inspect staging jobs before promotion.")
    sub_st = sp_st.add_subparsers(dest="stage_cmd", required=True)
    sp_si = sub_st.add_parser("inspect", help="Show parse quality report and split_plan.yaml.")
    sp_si.add_argument("job_id")

    sp = sub.add_parser("promote", help="Promote a staging job into corpus/ and run verify + index rebuild.")
    sp.add_argument("job_id")
    sp.add_argument("--split-plan", default=None)
    sp.add_argument("--dry-run", action="store_true")

    sp = sub.add_parser("supersede", help="Mark an older document superseded by a newer doc_id.")
    sp.add_argument("old_doc_id")
    sp.add_argument("--by", dest="new_doc_id", required=True)
    sp.add_argument("--dry-run", action="store_true")

    sp = sub.add_parser("verify", help="Run 7 deterministic repository integrity checks.")
    sp.add_argument("--strict-blobs", action="store_true", help="Require and SHA-256 check all local PDF blobs.")
    sp.add_argument("--fail-on-stale", action="store_true", help="Exit 3 if any derived guide is stale.")

    sp_idx = sub.add_parser("index", help="Manage deterministic SQLite FTS5 search cache.")
    sub_idx = sp_idx.add_subparsers(dest="index_cmd", required=True)
    sub_idx.add_parser("rebuild", help="Rebuild .cache/index.sqlite from corpus/ and guides/.")

    sp_cat = sub.add_parser("catalog", help="Manage zero-dependency pure-Markdown catalog (INDEX.md).")
    sub_cat = sp_cat.add_subparsers(dest="catalog_cmd", required=True)
    sp_cb = sub_cat.add_parser("build", help="Generate or refresh root INDEX.md from corpus/, guides/, and registry/.")
    sp_cb.add_argument("--out", default=None, help="Optional custom output path (defaults to <repo>/INDEX.md).")

    sp_exp = sub.add_parser("export-md", help="Export zero-dependency self-contained Markdown bundles per domain.")
    sp_exp.add_argument("--out", required=True, help="Output directory for exported Markdown bundles.")
    sp_exp.add_argument("--domain", default=None, help="Export only a single domain.")
    sp_exp.add_argument("--single-file", action="store_true", help="Merge all exported domains into one Markdown file.")
    sp_exp.add_argument("--include-superseded", action="store_true", help="Include superseded historical documents.")
    sp_exp.add_argument("--no-community", action="store_true", help="Exclude unofficial community_guide documents.")
    sp_exp.add_argument("--no-guides", action="store_true", help="Exclude derived guides/ quick-ref summaries.")
    sp_exp.add_argument("--no-contacts", action="store_true", help="Exclude official contacts tables.")

    sp = sub.add_parser("check-qa", help="Run deterministic golden QA retrieval regression suites.")
    sp.add_argument("--suite", default=None)
    sp.add_argument("--top-k", type=int, default=5)
    sp.add_argument("--min-recall", type=float, default=0.8)

    return p


def _evidence_label(item: dict[str, Any]) -> str:
    label = f" [{item['version']}]" if item.get("version") else ""
    if item.get("authority_level") == "community_guide":
        label += " [非官方社区]"
    if item.get("stale"):
        label += " [STALE 待复核]"
    return label


def _default_text(payload: dict[str, Any]) -> str:
    if "content" in payload:
        hdr = f"[{payload.get('doc_id')}] {payload.get('title')} (status={payload.get('status')})"
        return f"{hdr}{_evidence_label(payload)}\n\n{payload['content']}"
    if "documents" in payload and isinstance(payload["documents"], list):
        lines = [f"Documents: {payload.get('count', len(payload['documents']))}"]
        for d in payload["documents"]:
            pr = d.get("page_range") or []
            p_str = f"p.{pr[0]}-{pr[1]}" if len(pr) == 2 else ""
            aud = ",".join(d.get("audience") or [])
            lines.append(f"- {d['doc_id']} [{d['domain']}|{d['status']}|{p_str}|{aud}] {d['title']}{_evidence_label(d)}")
        return "\n".join(lines)
    if "sections" in payload and isinstance(payload["sections"], list):
        lines = [f"[{payload.get('doc_id')}] {payload.get('title')} ({payload.get('status')}){_evidence_label(payload)}"]
        for s in payload["sections"]:
            ps = s.get("pages") or []
            p_str = f"p.{ps[0]}-{ps[-1]}" if len(ps) > 1 else (f"p.{ps[0]}" if ps else "")
            lines.append(f"- {s['section_id']} ({p_str}, {s.get('chars', 0)}c): {s.get('title', '')}")
        return "\n".join(lines)
    if "contacts" in payload and isinstance(payload["contacts"], list):
        lines = [f"Contacts: {payload.get('count', len(payload['contacts']))}"]
        for c in payload["contacts"]:
            phone = c.get("phone") or "暂无"
            email = c.get("email") or ""
            lines.append(f"- [{c.get('domain')}] {c.get('org', '')} {c.get('name', '')} | {phone} | {email} ({c.get('source', '')})")
        return "\n".join(lines)
    if "hits" in payload:
        lines = [f"Query: {payload['query']} | active={payload['active_hits']} superseded={payload['superseded_hits']}"]
        for w in payload.get("warnings") or []:
            lines.append(f"WARNING: {w}")
        for i, h in enumerate(payload["hits"], start=1):
            effective = f", {h['effective_from']}" if h["effective_from"] else ""
            tbl_tag = " [COMPLEX_TABLE]" if h.get("has_complex_table") else ""
            lines.append(
                f"{i}. [{h['cite']}] {h['title']} ({h['status']}{effective}){_evidence_label(h)}{tbl_tag}\n"
                f"   {h['snippet']}"
            )
        return "\n".join(lines)
    if "pages" in payload and isinstance(payload["pages"], list) and payload["pages"] and isinstance(payload["pages"][0], dict):
        parts = [f"[{payload.get('doc_id')}] {payload.get('title')} (status={payload.get('status')}){_evidence_label(payload)}"]
        for blk in payload["pages"]:
            parts.append(f"--- Page {blk['page']} ---\n{blk['content']}")
        return "\n\n".join(parts)
    return json.dumps(payload, ensure_ascii=False, indent=2)


def main(argv: list[str] | None = None) -> int:
    # Allow `--json` and `--root` to appear either before or after the subcommand
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    hoisted: list[str] = []
    rest: list[str] = []
    i = 0
    while i < len(raw_argv):
        tok = raw_argv[i]
        if tok == "--json":
            hoisted.append(tok)
            i += 1
        elif tok == "--root" and i + 1 < len(raw_argv):
            hoisted.extend([tok, raw_argv[i + 1]])
            i += 2
        elif tok.startswith("--root="):
            hoisted.append(tok)
            i += 1
        else:
            rest.append(tok)
            i += 1

    parser = build_parser()
    args = parser.parse_args(hoisted + rest)
    as_json = bool(args.json)

    try:
        root = resolve_root(args.root)
        cmd = args.command
        if cmd == "doctor":
            payload, code = _cmd_doctor(root, args)
        elif cmd == "digest":
            payload, code = _cmd_digest(root, args)
        elif cmd == "list":
            payload, code = _cmd_list(root, args)
        elif cmd == "search":
            payload = search_corpus(
                root,
                args.query,
                domain=args.domain,
                audience=args.audience,
                doc_id=args.doc_id,
                mode=args.mode,
                include_superseded=args.include_superseded,
                limit=args.limit,
            )
            code = EXIT_POLICY_REDLINE if payload.get("redline") else EXIT_OK
        elif cmd == "toc":
            payload, code = _cmd_toc(root, args)
        elif cmd == "show":
            payload, code = _cmd_show(root, args)
        elif cmd == "cite":
            payload, code = _cmd_cite(root, args)
        elif cmd == "render":
            from ustc_kb.render import render_doc_pages

            payload = render_doc_pages(
                root,
                args.doc_id,
                args.pages,
                Path(args.out),
                dpi=args.dpi,
                allow_outside_range=args.full_source,
            )
            code = EXIT_OK
        elif cmd == "contacts":
            payload, code = _cmd_contacts(root, args)
        elif cmd == "blob" and args.blob_cmd == "attach":
            payload = {"ok": True, **attach_blob(root, args.source_id, Path(args.file))}
            code = EXIT_OK
        elif cmd == "ingest":
            from ustc_kb.ingest import run_ingest

            payload = run_ingest(
                root,
                Path(args.file),
                source_id=args.source_id,
                domain=args.domain,
                title=args.title,
                issuer=args.issuer,
                published_at=args.published_at,
                origin_url=args.origin_url,
                source_pdf=Path(args.source_pdf) if args.source_pdf else None,
                adapter=args.adapter,
                enrich=args.enrich,
                ocr_mode=args.ocr_mode,
                tier=args.tier,
                chunk_pages=args.chunk_pages,
                pages_spec=args.pages,
                resume_job_id=args.resume,
                vlm_model=args.vlm_model,
                vlm_dpi=args.vlm_dpi,
                workers=args.workers,
                rpm=args.rpm,
            )
            code = EXIT_OK
        elif cmd == "stage" and args.stage_cmd == "inspect":
            from ustc_kb.ingest import stage_inspect

            payload = stage_inspect(root, args.job_id)
            code = EXIT_OK
        elif cmd == "promote":
            from ustc_kb.ingest import promote_staging

            payload, code = promote_staging(
                root,
                args.job_id,
                split_plan_path=Path(args.split_plan) if args.split_plan else None,
                dry_run=args.dry_run,
            )
        elif cmd == "supersede":
            from ustc_kb.ingest import supersede_document

            payload, code = supersede_document(root, args.old_doc_id, args.new_doc_id, dry_run=args.dry_run)
        elif cmd == "verify":
            payload, code = verify_repository(root, strict_blobs=args.strict_blobs, fail_on_stale=args.fail_on_stale)
        elif cmd == "index" and args.index_cmd == "rebuild":
            payload = {"ok": True, **rebuild_index(root)}
            code = EXIT_OK
        elif cmd == "catalog" and args.catalog_cmd == "build":
            from ustc_kb.catalog import write_catalog

            payload = write_catalog(root, output=Path(args.out) if args.out else None)
            code = EXIT_OK
        elif cmd == "export-md":
            from ustc_kb.catalog import export_markdown_bundles

            payload = export_markdown_bundles(
                root,
                Path(args.out),
                domain=args.domain,
                include_superseded=args.include_superseded,
                include_community=not args.no_community,
                include_guides=not args.no_guides,
                include_contacts=not args.no_contacts,
                single_file=args.single_file,
            )
            code = EXIT_OK
        elif cmd == "check-qa":
            from ustc_kb.qa_check import run_qa_check

            payload, code = run_qa_check(root, suite=args.suite, top_k=args.top_k, min_recall=args.min_recall)
        else:
            raise ValidationError(f"Unhandled command: {cmd}", code="UNKNOWN_COMMAND")

        _emit(payload, as_json, _default_text)
        return code
    except FacilityError as exc:
        err_payload = {"ok": False, "code": exc.code, "message": exc.message, "details": exc.details}
        if as_json:
            print(json.dumps(err_payload, ensure_ascii=False, indent=2))
        else:
            print(f"[{exc.code}] {exc.message}", file=sys.stderr)
        return exc.exit_code
    except Exception as exc:
        err_payload = {"ok": False, "code": "UNEXPECTED_ERROR", "message": str(exc)}
        if as_json:
            print(json.dumps(err_payload, ensure_ascii=False, indent=2))
        else:
            print(f"[UNEXPECTED_ERROR] {exc}", file=sys.stderr)
        return EXIT_RUNTIME


if __name__ == "__main__":
    raise SystemExit(main())

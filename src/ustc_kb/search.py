"""Deterministic Chinese-friendly SQLite FTS5 index and dual-mode search."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

from ustc_kb import ValidationError
from ustc_kb.store import (
    compute_corpus_hash,
    guide_staleness,
    load_doc_toc,
    load_documents,
    load_guides,
    split_markdown_by_page,
)

INDEX_SCHEMA_VERSION = "3"
CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
ASCII_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*")
COMPLEX_TABLE_RE = re.compile(r"<table\b|rowspan=|colspan=", re.IGNORECASE)


def _has_complex_table(text: str) -> bool:
    if COMPLEX_TABLE_RE.search(text):
        return True
    md_rows = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("|") and ln.strip().endswith("|")]
    if len(md_rows) >= 8:
        return True
    for row in md_rows[:5]:
        if row.count("|") >= 6:  # >= 5 columns (e.g. dense college evaluation or directory tables)
            return True
    return False


def tokenize_cjk(text: str) -> str:
    """Deterministic tokenizer emitting CJK unigrams+bigrams and lowercased ASCII words."""
    tokens: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        m_cjk = CJK_RUN_RE.match(text, pos)
        if m_cjk:
            run = m_cjk.group(0)
            n = len(run)
            for i in range(n):
                tokens.append(run[i])
                if i + 1 < n:
                    tokens.append(run[i : i + 2])
            pos = m_cjk.end()
            continue
        m_asc = ASCII_TOKEN_RE.match(text, pos)
        if m_asc:
            tokens.append(m_asc.group(0).lower())
            pos = m_asc.end()
            continue
        pos += 1
    return " ".join(tokens)


def build_fts_query(query: str) -> str:
    """Build an FTS5 MATCH expression favoring bigrams for CJK terms >=2 chars and exact ASCII words."""
    terms: list[str] = []
    for chunk in query.strip().split():
        pos = 0
        while pos < len(chunk):
            m_cjk = CJK_RUN_RE.match(chunk, pos)
            if m_cjk:
                run = m_cjk.group(0)
                if len(run) == 1:
                    terms.append(f'"{run}"')
                else:
                    bigrams = [f'"{run[i : i + 2]}"' for i in range(len(run) - 1)]
                    terms.append("(" + " AND ".join(bigrams) + ")")
                pos = m_cjk.end()
                continue
            m_asc = ASCII_TOKEN_RE.match(chunk, pos)
            if m_asc:
                tok = m_asc.group(0).lower().replace('"', "")
                if tok:
                    terms.append(f'"{tok}"')
                pos = m_asc.end()
                continue
            pos += 1
    return " AND ".join(terms)


def index_db_path(root: Path) -> Path:
    return root / ".cache" / "index.sqlite"


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def rebuild_index(root: Path) -> dict[str, Any]:
    db_path = index_db_path(root)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = db_path.with_suffix(".sqlite.tmp")
    if tmp_path.exists():
        tmp_path.unlink()

    corpus_hash = compute_corpus_hash(root)
    docs = load_documents(root)
    guides = load_guides(root)
    # Cached stale flags change the day after a deadline, even with no file edits.
    today = date.today().isoformat()
    valid_through = date.max.isoformat()

    conn = _connect(tmp_path)
    try:
        conn.executescript(
            """
            CREATE TABLE meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                layer TEXT NOT NULL,
                doc_id TEXT NOT NULL,
                title TEXT NOT NULL,
                domain TEXT NOT NULL,
                status TEXT NOT NULL,
                authority_level TEXT NOT NULL,
                effective_from TEXT NOT NULL,
                audience_json TEXT NOT NULL,
                section_id TEXT NOT NULL,
                section_title TEXT NOT NULL,
                page INTEGER NOT NULL,
                has_complex_table INTEGER NOT NULL,
                evidence_json TEXT NOT NULL,
                raw_text TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE chunks_fts USING fts5(
                title_tok,
                section_tok,
                body_tok,
                content='',
                tokenize='unicode61 remove_diacritics 0'
            );
            """
        )

        chunk_count = 0
        for doc in docs.values():
            toc = load_doc_toc(doc)
            aud_json = json.dumps(doc.audience, ensure_ascii=False)
            auth_level = str(doc.meta.get("authority_level", "dept_notice"))
            eff = str(doc.meta.get("effective_from") or "")
            evidence = doc.evidence
            deadline = evidence["review_by"]
            if deadline and today <= deadline < valid_through:
                valid_through = deadline
            evidence_json = json.dumps(evidence, ensure_ascii=False)
            for sec in toc:
                sec_path = doc.path / sec["file"]
                if not sec_path.exists():
                    continue
                sec_text = sec_path.read_text(encoding="utf-8")
                default_p = (sec.get("pages") or [doc.page_range[0]])[0]
                for page_num, page_text in split_markdown_by_page(sec_text, default_page=default_p):
                    if not page_text.strip():
                        continue
                    has_complex = 1 if _has_complex_table(page_text) else 0
                    cur = conn.execute(
                        """
                        INSERT INTO chunks (
                            layer, doc_id, title, domain, status, authority_level,
                            effective_from, audience_json, section_id, section_title,
                            page, has_complex_table, evidence_json, raw_text
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            "corpus",
                            doc.doc_id,
                            doc.title,
                            doc.domain,
                            doc.status,
                            auth_level,
                            eff,
                            aud_json,
                            str(sec["section_id"]),
                            str(sec.get("title", sec["section_id"])),
                            int(page_num),
                            has_complex,
                            evidence_json,
                            page_text,
                        ),
                    )
                    row_id = cur.lastrowid
                    conn.execute(
                        "INSERT INTO chunks_fts(rowid, title_tok, section_tok, body_tok) VALUES (?, ?, ?, ?)",
                        (
                            row_id,
                            tokenize_cjk(doc.title),
                            tokenize_cjk(str(sec.get("title", ""))),
                            tokenize_cjk(page_text),
                        ),
                    )
                    chunk_count += 1

        for guide in guides.values():
            stale_reasons = guide_staleness(root, guide, docs)
            aud = guide.meta.get("audience") or ["all"]
            if not isinstance(aud, list):
                aud = [str(aud)]
            title = str(guide.meta.get("title", guide.guide_id))
            cur = conn.execute(
                """
                INSERT INTO chunks (
                    layer, doc_id, title, domain, status, authority_level,
                    effective_from, audience_json, section_id, section_title,
                    page, has_complex_table, evidence_json, raw_text
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "guide",
                    guide.guide_id,
                    title,
                    guide.domain,
                    str(guide.meta.get("status", "active")),
                    "guide",
                    str(guide.meta.get("updated_at", "")),
                    json.dumps([str(x) for x in aud], ensure_ascii=False),
                    "guide",
                    title,
                    1,
                    0,
                    json.dumps({"stale": bool(stale_reasons)}),
                    guide.body,
                ),
            )
            row_id = cur.lastrowid
            conn.execute(
                "INSERT INTO chunks_fts(rowid, title_tok, section_tok, body_tok) VALUES (?, ?, ?, ?)",
                (row_id, tokenize_cjk(title), tokenize_cjk(title), tokenize_cjk(guide.body)),
            )
            chunk_count += 1

        conn.execute("INSERT INTO meta(key, value) VALUES ('corpus_hash', ?)", (corpus_hash,))
        conn.execute("INSERT INTO meta(key, value) VALUES ('schema_version', ?)", (INDEX_SCHEMA_VERSION,))
        conn.executemany("INSERT INTO meta(key, value) VALUES (?, ?)", [("built_on", today), ("valid_through", valid_through)])
        conn.commit()
    finally:
        conn.close()

    tmp_path.replace(db_path)
    return {
        "index_path": str(db_path),
        "corpus_hash": corpus_hash,
        "documents": len(docs),
        "guides": len(guides),
        "chunks": chunk_count,
    }


def ensure_fresh_index(root: Path) -> tuple[Path, str]:
    db_path = index_db_path(root)
    cur_hash = compute_corpus_hash(root)
    if db_path.exists():
        try:
            conn = _connect(db_path)
            try:
                rows = dict(conn.execute("SELECT key, value FROM meta").fetchall())
                if (
                    rows.get("corpus_hash") == cur_hash
                    and rows.get("schema_version") == INDEX_SCHEMA_VERSION
                    and rows["built_on"] <= date.today().isoformat() <= rows["valid_through"]
                ):
                    return db_path, cur_hash
            finally:
                conn.close()
        except sqlite3.Error:
            pass
    rebuild_index(root)
    return db_path, cur_hash


def _make_snippet(text: str, query: str, max_len: int = 240) -> str:
    clean = re.sub(r"\s+", " ", text).strip()
    if len(clean) <= max_len:
        return clean
    parts = [p for p in re.split(r"\s+", query.strip()) if p]
    idx = -1
    lower_clean = clean.lower()
    for p in parts:
        pos = lower_clean.find(p.lower())
        if pos != -1:
            idx = pos
            break
    if idx == -1:
        # Relaxed FTS can match scattered parts of a question. Prefer the
        # passage covering the most distinct query bigrams, not the first noun.
        terms = {run[i:i + 2] for run in CJK_RUN_RE.findall(query) for i in range(len(run) - 1)}
        start = 0
        best = 0
        if terms:
            for offset in range(0, len(clean), max_len // 2):
                window = clean[offset:offset + max_len]
                score = sum(term in window for term in terms)
                if score > best:
                    start, best = offset, score
                    if best == len(terms):
                        break
    else:
        start = max(0, idx - 60)
    end = min(len(clean), start + max_len)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(clean) else ""
    return f"{prefix}{clean[start:end]}{suffix}"


def _format_hit(row: sqlite3.Row, query: str, score: float) -> dict[str, Any]:
    layer = row["layer"]
    doc_id = row["doc_id"]
    page = int(row["page"])
    cite = f"{doc_id}#p{page}" if layer == "corpus" else f"guide:{doc_id}"
    return {
        "layer": layer,
        "doc_id": doc_id,
        "title": row["title"],
        "domain": row["domain"],
        "status": row["status"],
        "authority_level": row["authority_level"],
        "effective_from": row["effective_from"],
        "audience": json.loads(row["audience_json"]),
        "section_id": row["section_id"],
        "section_title": row["section_title"],
        "pages": [page],
        "cite": cite,
        "has_complex_table": bool(row["has_complex_table"]),
        **json.loads(row["evidence_json"]),
        "snippet": _make_snippet(row["raw_text"], query),
        "score": round(float(score), 4),
    }


def search_corpus(
    root: Path,
    query: str,
    *,
    domain: str | None = None,
    audience: str | None = None,
    doc_id: str | None = None,
    mode: str = "fts",
    include_superseded: bool = False,
    limit: int = 10,
) -> dict[str, Any]:
    if not query.strip():
        raise ValidationError("Search query cannot be empty.", code="EMPTY_QUERY")
    if mode not in ("fts", "literal", "regex"):
        raise ValidationError(f"Unsupported search mode '{mode}'. Use fts, literal, or regex.", code="INVALID_MODE")
    if limit < 1 or limit > 200:
        raise ValidationError("limit must be between 1 and 200.", code="INVALID_LIMIT")

    db_path, corpus_hash = ensure_fresh_index(root)
    conn = _connect(db_path)
    try:
        where_clauses: list[str] = []
        params: list[Any] = []
        if domain:
            where_clauses.append("c.domain = ?")
            params.append(domain)
        if doc_id:
            where_clauses.append("c.doc_id = ?")
            params.append(doc_id)

        def audience_ok(aud_json: str) -> bool:
            if not audience:
                return True
            auds = json.loads(aud_json)
            return audience in auds or "all" in auds

        raw_candidates: list[tuple[sqlite3.Row, float]] = []
        if mode == "fts":
            fts_q = build_fts_query(query)
            if not fts_q:
                raise ValidationError("Query contains no searchable tokens.", code="EMPTY_QUERY")
            where_sql = (" AND " + " AND ".join(where_clauses)) if where_clauses else ""
            # Strict AND first; if fewer than `limit` hits and multi-term query, blend with OR candidates
            sql = f"""
                SELECT c.*, -bm25(chunks_fts, 4.0, 2.5, 1.0) AS rank_score
                FROM chunks_fts
                JOIN chunks c ON c.id = chunks_fts.rowid
                WHERE chunks_fts MATCH ? {where_sql}
                ORDER BY rank_score DESC
                LIMIT ?
            """
            authority_weight = {
                "school_policy": 1.25,
                "dept_notice": 1.15,
                "national": 1.1,
                "user_manual": 1.0,
                "directory": 1.0,
                "guide": 0.8,
                "exam_bank": 0.7,
                "community_guide": 0.65,
            }
            strict_rows = conn.execute(sql, [fts_q, *params, limit * 6]).fetchall()
            seen_ids: set[int] = set()
            merged_rows: list[tuple[sqlite3.Row, float]] = []
            for r in strict_rows:
                seen_ids.add(int(r["id"]))
                merged_rows.append((r, float(r["rank_score"]) * 2.0))
            if len(merged_rows) < limit and " AND " in fts_q:
                relaxed = fts_q.replace(" AND ", " OR ")
                or_rows = conn.execute(sql, [relaxed, *params, limit * 6]).fetchall()
                for r in or_rows:
                    if int(r["id"]) not in seen_ids:
                        seen_ids.add(int(r["id"]))
                        merged_rows.append((r, float(r["rank_score"])))
            for r, base_score in merged_rows:
                if audience_ok(r["audience_json"]):
                    boost = authority_weight.get(str(r["authority_level"]), 1.0)
                    if r["layer"] != "corpus":
                        boost = min(boost, 0.8)
                    if r["status"] != "active":
                        boost *= 0.6
                    raw_candidates.append((r, base_score * boost))
            raw_candidates.sort(key=lambda pair: pair[1], reverse=True)
        else:
            where_sql = (" WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
            rows = conn.execute(f"SELECT c.* FROM chunks c{where_sql}", params).fetchall()
            rx: re.Pattern[str] | None = None
            if mode == "regex":
                try:
                    rx = re.compile(query, re.IGNORECASE)
                except re.error as exc:
                    raise ValidationError(f"Invalid regex '{query}': {exc}", code="INVALID_REGEX") from exc
            needle = query.lower()
            for r in rows:
                if not audience_ok(r["audience_json"]):
                    continue
                hay = f"{r['title']}\n{r['section_title']}\n{r['raw_text']}"
                if rx is not None:
                    matches = list(rx.finditer(hay))
                    if matches:
                        raw_candidates.append((r, float(len(matches))))
                else:
                    cnt = hay.lower().count(needle)
                    if cnt > 0:
                        raw_candidates.append((r, float(cnt)))
            raw_candidates.sort(key=lambda pair: pair[1], reverse=True)

        active_count = sum(row["status"] == "active" for row, _ in raw_candidates)
        superseded_count = len(raw_candidates) - active_count
        warnings: list[str] = []
        combined = []
        for row, score in raw_candidates:
            if not include_superseded and active_count and row["status"] != "active":
                continue
            combined.append(_format_hit(row, query, score))
            if len(combined) == limit:
                break

        redline = not include_superseded and not active_count and bool(superseded_count)
        if not include_superseded and active_count and superseded_count:
            warnings.append(
                f"{superseded_count} additional hit(s) in superseded/non-active docs omitted; "
                "pass --include-superseded to inspect."
            )
        if redline:
            warnings.append(
                "POLICY_REDLINE: Only superseded/non-active documents matched this query. "
                "Do NOT present as current policy without checking official USTC notices or contacts."
            )
        if any(h.get("stale") for h in combined):
            warnings.append("部分来源或指南待复核，不能据此确认现行规则。请查阅最新版或咨询主管部门。")

        return {
            "ok": not redline,
            "redline": redline,
            "corpus_hash": corpus_hash,
            "query": query,
            "mode": mode,
            "active_hits": active_count,
            "superseded_hits": superseded_count,
            "warnings": warnings,
            "hits": combined,
        }
    finally:
        conn.close()

"""Deterministic golden QA retrieval regression check (`ustc-kb check-qa`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ustc_kb import EXIT_OK, EXIT_VALIDATION, ValidationError
from ustc_kb.search import search_corpus
from ustc_kb.store import load_yaml


def run_qa_check(
    root: Path,
    *,
    suite: str | None = None,
    top_k: int = 5,
    min_recall: float = 0.8,
) -> tuple[dict[str, Any], int]:
    qa_dir = root / "tests" / "fixtures" / "golden_qa"
    if not qa_dir.exists():
        return (
            {
                "ok": True,
                "suites": [],
                "total": 0,
                "passed": 0,
                "recall": None,
                "message": "No golden QA suites found under tests/fixtures/golden_qa/.",
            },
            EXIT_OK,
        )

    files = sorted(qa_dir.glob("*.yaml"))
    if suite:
        files = [f for f in files if f.stem == suite]
        if not files:
            raise ValidationError(f"Golden QA suite '{suite}' not found under {qa_dir}.", code="UNKNOWN_SUITE")

    total = 0
    passed = 0
    top1 = 0
    missed: list[dict[str, Any]] = []
    suite_names: list[str] = []

    for f in files:
        data = load_yaml(f) or {}
        cases = data.get("cases") or []
        suite_names.append(f.stem)
        domain = data.get("domain")
        for idx, case in enumerate(cases, start=1):
            total += 1
            query = str(case["query"])
            expected_docs = set(case.get("expected_doc_ids") or [])
            expected_terms = [str(t) for t in (case.get("expected_terms") or [])]
            res = search_corpus(
                root,
                query,
                domain=case.get("domain") or domain,
                limit=top_k,
            )
            hits = res.get("hits") or []
            matched_rank: int | None = None
            for rank, h in enumerate(hits, start=1):
                doc_ok = (not expected_docs) or (h["doc_id"] in expected_docs)
                hay = f"{h['title']} {h['section_title']} {h['snippet']}"
                term_ok = (not expected_terms) or any(t in hay for t in expected_terms)
                if doc_ok and term_ok:
                    matched_rank = rank
                    break
            if matched_rank is not None:
                passed += 1
                if matched_rank == 1:
                    top1 += 1
            else:
                missed.append(
                    {
                        "suite": f.stem,
                        "case_id": case.get("id", idx),
                        "query": query,
                        "expected_doc_ids": sorted(expected_docs),
                        "expected_terms": expected_terms,
                        "top_hits": [h["cite"] for h in hits[:3]],
                    }
                )

    recall = round(passed / total, 4) if total else 1.0
    recall_at_1 = round(top1 / total, 4) if total else 1.0
    ok = (total == 0) or (recall >= min_recall)
    return (
        {
            "ok": ok,
            "suites": suite_names,
            "top_k": top_k,
            "min_recall": min_recall,
            "total": total,
            "passed": passed,
            "recall": recall,
            "recall_at_1": recall_at_1,
            "missed": missed[:25],
        },
        EXIT_OK if ok else EXIT_VALIDATION,
    )

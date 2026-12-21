# AGENTS.md — USTC Guidelines Facility (`ustc-kb`)

This release includes the **2025 Second Classroom guide** transcription,
including the published work directory and exam bank. The handbook was revised
in 2026. Never present exam answers, old UI instructions or stale summaries as
verified current policy. Keep originals in ignored `.blobs/`. Exclude personal
details from example screenshots; preserve only figure and page references.

## Quick Setup & Health Check

```bash
uv run ustc-kb doctor --json
```

From the checkout, use `uv run --locked ustc-kb`. From elsewhere, use
`uv run --directory "$USTC_KB_ROOT" --locked ustc-kb` after setting
`USTC_KB_ROOT` to the checkout's absolute path.

## Read / Consultation Commands (Sub-second, Read-Only)

- `ustc-kb digest [--domain <d>] [--json]` — Corpus overview, warnings, stale guides
- `ustc-kb list [--domain <d>] [--status active|superseded|all] [--audience <a>] [--json]`
- `ustc-kb search "<query>" [--domain <d>] [--audience <a>] [--mode fts|literal|regex] [--json]`
- `ustc-kb toc <doc_id> [--json]` — Section outline with pages & char budgets
- `ustc-kb show <doc_id> [--section <sec_id> | --pages <a-b>] [--with-meta] [--json]`
- `ustc-kb cite "<doc_id>#p<page>" [--json]` — Resolve exact citation anchor
- `ustc-kb render <doc_id> --pages <N> --out <dir> [--json]` — Render original PDF page PNG
- `ustc-kb contacts [--domain <d>] [--keyword <q>] [--json]` — Official USTC contacts
- `ustc-kb catalog build [--out INDEX.md] [--json]` — Regenerate deterministic zero-dep `INDEX.md` catalog (checked by `verify`)
- `ustc-kb export-md --out <dir> [--domain <d>] [--single-file] [--json]` — Export self-contained pure-Markdown bundles for NotebookLM / Obsidian / web AI

## Maintenance / Ingestion Workflow

The unified 3-stage pipeline (`src/ustc_kb/pipeline/`) extracts any format into a canonical
Element IR (`.staging/<job_id>/elements.json`), runs zero-LLM hygiene + targeted VLM enrichment
(logic flowcharts & OCR anomalies only — skipping ephemeral UI screenshots by default), and
compiles element-level sections into `corpus/`:

1. For authorized remote processing only, configure `MINERU_API_KEY` (or `USTC_LLM_API_KEY`) in gitignored `.env` (mode `0600`, never commit). For local work use a native adapter and `--enrich off`; do not send restricted material to a service.
2. Ingest into `.staging/` (never touches active `corpus/`):
   - TextIn JSON + original PDF (recommended for complex/scanned PDFs):
     `uv run --extra ingest ustc-kb ingest <doc.json> --source-pdf <orig.pdf> --source-id <id> --domain <d> --enrich auto --json`
   - Native HTML / DOCX / XLSX / digital PDF / Markdown (local, zero API cost):
     `uv run --extra ingest ustc-kb ingest <file> --source-id <id> --domain <d> --json`
   - Free campus VLM fallback (`qwen3.8-flash-next`, 18 RPM):
     `uv run --extra ingest ustc-kb ingest <orig.pdf> --source-id <id> --domain <d> --adapter openai-vlm --rpm 18 --json`
3. Inspect staging quality & `split_plan.yaml`:
   `uv run ustc-kb stage inspect <job_id> --json`
4. Preview then promote into `corpus/` (auto-runs `verify` + index rebuild):
   `uv run ustc-kb promote <job_id> --dry-run --json`
   `uv run ustc-kb promote <job_id> --json`
5. Supersede an older policy when a new revision enters:
   `uv run ustc-kb supersede <old_doc_id> --by <new_doc_id> [--dry-run] --json`
6. Gate check before committing to Git:
   `uv run ustc-kb verify [--strict-blobs] [--fail-on-stale] --json`
   `uv run ustc-kb check-qa --json`

## Hard Invariants

- **Never commit** `.env`, raw `.pdf` files, `.blobs/`, `.staging/`, `.cache/`, or images > 150 KB under `corpus/` / `guides/`.
- **Primary vs. derived (`corpus/` ⊥ `guides/`)**: Every rule claim in `guides/` must cite `[cite:<doc_id>#p<page>]` and declare `depends_on` in frontmatter.
- **Lazy CLI startup**: Never import `pymupdf` or `httpx` at top level of `ustc_kb/cli.py`.
- **Exit codes**: `0` OK | `1` runtime/network/API | `2` validation/schema/broken-cite | `3` superseded-only or stale policy redline | `4` missing local blob or API key.

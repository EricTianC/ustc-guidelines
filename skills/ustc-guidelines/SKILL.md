---
name: ustc-guidelines
description: >-
  Query and verify University of Science and Technology of China (USTC) campus
  policies, handbooks, and directories — currently covering Second Classroom
  (第二课堂, 2025/2026), Undergraduate & Graduate Academic Affairs (本研教务、学籍、
  培养与学位, 2026), Hospital & Medicare (校医院与医保, 2026), and Campus Services
  (校园综合事务, 2025/2026 IT/network, new campus card, dorms, dining, shuttle
  buses, traffic, security/hukou, sports venues, library, student loans/aid, and
  graduation checkout), plus clearly labeled community guides. Check version,
  authority_level, and evidence before answering.
---

# USTC Guidelines (`ustc-kb`)

Use the `ustc-kb` CLI to look up primary USTC policy documents. **Never answer
USTC policy questions from memory alone** when this facility can verify them.

Run `uv run --locked ustc-kb` in the checkout. From another directory, set
`USTC_KB_ROOT` to the checkout and run `uv run --directory "$USTC_KB_ROOT" --locked ustc-kb`.

## Lookup Workflow

1. **Orient first**: `ustc-kb digest --json` (check covered domains, doc counts, and staleness warnings).
   - Browse docs in a domain: `ustc-kb list --domain <domain> [--audience <a>]`
2. **Search with scope filters**:
   `ustc-kb search "<keywords>" --domain <second-class|finance|medicare|academic|campus> [--audience undergrad|grad|club|leader|admin] [--doc <doc_id>] [--limit 5] --json`
   - Always pass `--domain` when the topic domain is known to avoid cross-domain noise.
   - Prefer concise Chinese terms. A missing keyword is not evidence that a rule does not exist.
3. **Check evidence (never rely on search snippets alone)**:
   - Outline long docs first: `ustc-kb toc <doc_id>`
   - Read exact section or pages: `ustc-kb show <doc_id> --section <sec_id>` or `--pages <a-b>`
   - Resolve a citation directly: `ustc-kb cite "<doc_id>#p<page>"`
4. **Visual verification when needed**:
   - If a hit has `has_complex_table: true`, involves a flowchart/UI screenshot, or shows suspicious OCR digits/formulas, render the original PDF page to PNG and inspect it:
     `uv run --locked --extra ingest ustc-kb render <doc_id> --pages <N> --out .cache/render --json`
   - If exit code is `4` (local PDF blob absent), explicitly inform the user that visual verification of the original scan was unavailable.

## Evidence & Escalation Rules

- **Mandatory citations**: Every policy claim MUST cite `《文档标题》(doc_id, 版本/生效日期, p.<页码>)`.
- **Evidence limits**: `corpus/` contains transcriptions; cite governing clauses (`school_policy` / `national` / `dept_notice`), not exam answers, `guides/` summaries, or `community_guide` entries. Documents tagged `authority_level: community_guide` are unofficial student/open-source references — always state they are non-official and never use them to override school policy. `active` does not mean current; check `stale`, `review_by`, and the latest official notice. Use directory details only for relevant campus inquiries.
- **Audience & scope**: Always check `audience` and `scope_notes` (e.g., 本科生 vs 研究生、普通学生 vs 负责人); ask the user if their role or cohort is unclear.
- **Missing or superseded policy (0 active hits / Exit Code `3`)**:
  - `active_hits == 0` (exit `0`, domain empty or no match) or Exit Code `3` (only superseded policies matched) means no current rule is verified in this facility.
  - **Do NOT extrapolate or fabricate.** Explicitly state the gap/staleness and look up official contacts via:
    `ustc-kb contacts --domain <domain> [--keyword <college_or_dept>]`

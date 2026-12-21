"""Unit and contract tests for ustc-kb (Exit codes 0..4, CJK search, verify, render, MinerU security)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import pytest

from ustc_kb import (
    EXIT_MISSING_DEP,
    EXIT_OK,
    EXIT_POLICY_REDLINE,
    EXIT_VALIDATION,
)
from ustc_kb.cli import main
from ustc_kb.mineru import transfer_target
from ustc_kb.store import dump_yaml, sha256_file

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_cli(root: Path, *args: str) -> tuple[int, dict]:
    """Run ustc-kb in-process capturing stdout JSON."""
    from io import StringIO
    from contextlib import redirect_stdout

    buf = StringIO()
    with redirect_stdout(buf):
        code = main(["--root", str(root), "--json", *args])
    raw = buf.getvalue().strip()
    return code, json.loads(raw) if raw else {}


@pytest.fixture()
def tmp_kb(tmp_path: Path) -> Path:
    (tmp_path / "registry").mkdir()
    shutil.copy2(REPO_ROOT / "registry" / "domains.yaml", tmp_path / "registry" / "domains.yaml")
    (tmp_path / "registry" / "contacts.yaml").write_text(
        dump_yaml(
            {
                "contacts": [
                    {
                        "id": "sc-office",
                        "domain": "second-class",
                        "name": "校团委第二课堂领导小组办公室",
                        "location": "东区师生活动中心",
                        "phone": "0551-63600000",
                    },
                    {
                        "id": "medicare-office",
                        "domain": "medicare",
                        "name": "校医院医保办",
                        "location": "东区校医院二楼",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    return tmp_path


def _seed_doc(
    root: Path,
    *,
    source_id: str,
    sha256: str,
    total_pages: int,
    doc_id: str,
    domain: str,
    title: str,
    page_range: list[int],
    sections: list[tuple[str, str, str]],
    status: str = "active",
    audience: list[str] | None = None,
    superseded_by: str | None = None,
) -> None:
    (root / "sources").mkdir(exist_ok=True)
    src_path = root / "sources" / f"{source_id}.yaml"
    if not src_path.exists():
        src_path.write_text(
            dump_yaml(
                {
                    "source_id": source_id,
                    "title": title,
                    "format": "pdf",
                    "sha256": sha256,
                    "bytes": 1024,
                    "pages": total_pages,
                    "issuer": "中国科学技术大学",
                }
            ),
            encoding="utf-8",
        )

    doc_dir = root / "corpus" / domain / doc_id
    sec_dir = doc_dir / "sections"
    sec_dir.mkdir(parents=True, exist_ok=True)
    toc = []
    page_map = {}
    for sec_id, sec_title, content in sections:
        rel = f"sections/{sec_id}.md"
        (doc_dir / rel).write_text(content, encoding="utf-8")
        toc.append({"section_id": sec_id, "title": sec_title, "file": rel, "pages": [page_range[0]], "chars": len(content)})
        page_map[str(page_range[0])] = {"section_id": sec_id, "file": rel}

    (doc_dir / "meta.yaml").write_text(
        dump_yaml(
            {
                "doc_id": doc_id,
                "domain": domain,
                "title": title,
                "authority_level": "school_policy",
                "issuer": "中国科学技术大学",
                "version": "2025",
                "effective_from": "2025-09-01",
                "status": status,
                "superseded_by": superseded_by,
                "amends": [],
                "audience": audience or ["undergrad"],
                "scope_notes": "测试范围说明",
                "source": {"source_id": source_id, "source_sha256": sha256, "page_range": page_range},
            }
        ),
        encoding="utf-8",
    )
    (doc_dir / "toc.json").write_text(json.dumps(toc, ensure_ascii=False, indent=2), encoding="utf-8")
    (doc_dir / "page_map.json").write_text(json.dumps(page_map, ensure_ascii=False, indent=2), encoding="utf-8")


def test_cjk_search_show_cite_and_contacts(tmp_kb: Path) -> None:
    _seed_doc(
        tmp_kb,
        source_id="src-sc-2025",
        sha256="a" * 64,
        total_pages=100,
        doc_id="sc-volunteer-2025",
        domain="second-class",
        title="志愿服务时长转化为第二课堂劳育学时细则（试行）",
        page_range=[62, 65],
        sections=[
            (
                "001-conversion",
                "折算标准",
                "<!-- page:62 -->\n本科生参与志愿汇认定志愿服务，每满 4 小时可折算 1 个劳育学时，上限 20 学时。\n\n"
                "<!-- page:63 -->\n<table><tr><td colspan='2'>复杂表格示例</td></tr></table>\n申诉需在项目结束后 15 日内提交。\n",
            )
        ],
    )
    _seed_doc(
        tmp_kb,
        source_id="src-med-2025",
        sha256="b" * 64,
        total_pages=10,
        doc_id="med-reimburse-2025",
        domain="medicare",
        title="大学生医保门诊与住院报销标准",
        page_range=[1, 3],
        sections=[
            (
                "001-rates",
                "报销比例",
                "<!-- page:1 -->\n校外转诊需先在校医院开具转诊单，住院起付线以上按 85% 报销。\n",
            )
        ],
        audience=["undergrad", "grad"],
    )

    # 2-char Chinese term + multi-char Chinese term
    code, res = _run_cli(tmp_kb, "search", "医保 报销", "--domain", "medicare")
    assert code == EXIT_OK
    assert res["active_hits"] == 1
    assert res["hits"][0]["doc_id"] == "med-reimburse-2025"

    code, res = _run_cli(tmp_kb, "search", "志愿服务 劳育学时", "--domain", "second-class")
    assert code == EXIT_OK
    assert res["hits"][0]["cite"] == "sc-volunteer-2025#p62"

    # Complex table flag on page 63
    code, res = _run_cli(tmp_kb, "search", "申诉", "--mode", "literal")
    assert code == EXIT_OK
    assert res["hits"][0]["pages"] == [63]
    assert res["hits"][0]["has_complex_table"] is True

    # Show pages + cite resolution
    code, shown = _run_cli(tmp_kb, "show", "sc-volunteer-2025", "--pages", "62")
    assert code == EXIT_OK
    assert "每满 4 小时" in shown["pages"][0]["content"]

    code, cited = _run_cli(tmp_kb, "cite", "sc-volunteer-2025#p63")
    assert code == EXIT_OK
    assert "15 日内" in cited["pages"][0]["content"]

    # Contacts lookup
    code, contacts = _run_cli(tmp_kb, "contacts", "--domain", "medicare")
    assert code == EXIT_OK
    assert contacts["count"] == 1
    assert "校医院医保办" in contacts["contacts"][0]["name"]


def test_superseded_redline_exit_3_and_guide_staleness(tmp_kb: Path) -> None:
    _seed_doc(
        tmp_kb,
        source_id="src-old",
        sha256="c" * 64,
        total_pages=5,
        doc_id="fin-travel-2022",
        domain="finance",
        title="2022版差旅费报销旧办法",
        page_range=[1, 2],
        sections=[("001-old", "住宿标准", "<!-- page:1 -->\n特殊津贴老条款：出差补贴每日 80 元。\n")],
        status="superseded",
    )

    # Searching a term present ONLY in a superseded doc triggers Exit Code 3!
    code, res = _run_cli(tmp_kb, "search", "特殊津贴老条款")
    assert code == EXIT_POLICY_REDLINE
    assert res["redline"] is True
    assert res["active_hits"] == 0
    assert res["superseded_hits"] == 1

    # Derived guide citing the superseded doc is flagged stale under verify
    (tmp_kb / "guides" / "finance").mkdir(parents=True)
    (tmp_kb / "guides" / "finance" / "travel-faq.md").write_text(
        "---\nguide_id: travel-faq\ndomain: finance\ntitle: 差旅速查\n"
        "depends_on:\n  - doc_id: fin-travel-2022\n---\n补贴标准见 [cite:fin-travel-2022#p1]。\n",
        encoding="utf-8",
    )

    code, vrep = _run_cli(tmp_kb, "verify")
    assert code == EXIT_OK
    assert vrep["summary"]["stale_guides"] == 1

    code, vrep_strict = _run_cli(tmp_kb, "verify", "--fail-on-stale")
    assert code == EXIT_POLICY_REDLINE

    # Broken citation in guide triggers Exit Code 2
    (tmp_kb / "guides" / "finance" / "broken.md").write_text(
        "---\nguide_id: broken\ndomain: finance\ntitle: 断链\n---\n见 [cite:fin-travel-2022#p99]。\n",
        encoding="utf-8",
    )
    code, vrep_err = _run_cli(tmp_kb, "verify")
    assert code == EXIT_VALIDATION
    assert any(e["check"] == "broken_citation" for e in vrep_err["errors"])


def test_review_deadline_expires_cached_hits_and_guide(tmp_kb: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Clock(date):
        current = date(2026, 9, 1)

        @classmethod
        def today(cls) -> date:
            return cls.current

    monkeypatch.setattr("ustc_kb.store.date", Clock)
    monkeypatch.setattr("ustc_kb.search.date", Clock)
    _seed_doc(
        tmp_kb, source_id="manual", sha256="b" * 64, total_pages=1,
        doc_id="hours", domain="second-class", title="公示", page_range=[1, 1],
        sections=[("hours", "公示", "<!-- page:1 -->\n学时公示")],
    )
    meta = tmp_kb / "corpus/second-class/hours/meta.yaml"
    with meta.open("a", encoding="utf-8") as f:
        f.write("review_by: '2026-09-01'\n")
    guide = tmp_kb / "guides/second-class/appeal.md"
    guide.parent.mkdir(parents=True)
    guide.write_text("---\ndomain: second-class\ndepends_on: [hours]\n---\n公示 [cite:hours#p1]", encoding="utf-8")

    _, current = _run_cli(tmp_kb, "search", "公示")
    assert {h["layer"]: h["stale"] for h in current["hits"]} == {"corpus": False, "guide": False}
    Clock.current = date(2026, 9, 2)
    _, expired = _run_cli(tmp_kb, "search", "公示")
    assert {h["layer"]: h["stale"] for h in expired["hits"]} == {"corpus": True, "guide": True}
    assert expired["warnings"]
    for args in [("show", "hours"), ("cite", "hours#p1")]:
        _, item = _run_cli(tmp_kb, *args)
        assert item["stale"] and item["review_by"] == "2026-09-01"
    assert _run_cli(tmp_kb, "verify", "--fail-on-stale")[0] == EXIT_POLICY_REDLINE


def test_repo_hygiene_blocks_pdf_in_corpus(tmp_kb: Path) -> None:
    bad_pdf = tmp_kb / "corpus" / "finance" / "leaked.pdf"
    bad_pdf.parent.mkdir(parents=True)
    bad_pdf.write_bytes(b"%PDF-1.7 fake")
    code, vrep = _run_cli(tmp_kb, "verify")
    assert code == EXIT_VALIDATION
    assert any(e["check"] == "repo_hygiene" for e in vrep["errors"])


def test_render_missing_blob_exit_4_then_attach_and_render(tmp_kb: Path, tmp_path: Path) -> None:
    pymupdf = pytest.importorskip("pymupdf")

    sample_pdf = tmp_path / "tiny.pdf"
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "USTC Test Policy Page 1")
    pdf.save(sample_pdf)
    pdf.close()
    sha = sha256_file(sample_pdf)

    _seed_doc(
        tmp_kb,
        source_id="src-tiny",
        sha256=sha,
        total_pages=1,
        doc_id="tiny-policy-2025",
        domain="campus",
        title="测试校园制度",
        page_range=[1, 1],
        sections=[("001-main", "正文", "<!-- page:1 -->\n测试正文。\n")],
    )

    out_dir = tmp_path / "rendered"
    # Before attaching blob -> Exit Code 4
    code, err = _run_cli(tmp_kb, "render", "tiny-policy-2025", "--pages", "1", "--out", str(out_dir))
    assert code == EXIT_MISSING_DEP
    assert err["code"] == "MISSING_BLOB"

    # Strict verify without blob -> Exit Code 4
    code, vrep = _run_cli(tmp_kb, "verify", "--strict-blobs")
    assert code == EXIT_MISSING_DEP
    assert len(vrep["missing_blobs"]) == 1

    # Attach blob -> render succeeds and writes PNG
    code, att = _run_cli(tmp_kb, "blob", "attach", "src-tiny", str(sample_pdf))
    assert code == EXIT_OK
    assert att["sha256"] == sha

    code, ren = _run_cli(tmp_kb, "render", "tiny-policy-2025", "--pages", "1", "--out", str(out_dir))
    assert code == EXIT_OK
    assert Path(ren["files"][0]["path"]).exists()

    code, vrep = _run_cli(tmp_kb, "verify", "--strict-blobs")
    assert code == EXIT_OK


def test_ingest_promote_supersede_and_qa_check(tmp_kb: Path, tmp_path: Path) -> None:
    md1 = tmp_path / "policy_v1.md"
    md1.write_text("# 报销细则（2024版）\n\n学生社团单次活动餐费上限为 500 元。\n", encoding="utf-8")
    md2 = tmp_path / "policy_v2.md"
    md2.write_text("# 报销细则（2025版）\n\n学生社团单次活动餐费上限调整为 800 元。\n", encoding="utf-8")

    code, ing1 = _run_cli(tmp_kb, "ingest", str(md1), "--source-id", "src-club-2024", "--domain", "finance", "--title", "社团报销2024")
    assert code == EXIT_OK
    code, dry = _run_cli(tmp_kb, "promote", ing1["job_id"], "--dry-run")
    assert code == EXIT_OK and dry["dry_run"] is True
    assert not (tmp_kb / "corpus" / "finance" / "club-2024").exists()

    code, prom1 = _run_cli(tmp_kb, "promote", ing1["job_id"])
    assert code == EXIT_OK
    assert prom1["promoted_documents"] == ["club-2024"]

    code, ing2 = _run_cli(tmp_kb, "ingest", str(md2), "--source-id", "src-club-2025", "--domain", "finance", "--title", "社团报销2025")
    assert code == EXIT_OK
    code, _ = _run_cli(tmp_kb, "promote", ing2["job_id"])
    assert code == EXIT_OK

    code, sup = _run_cli(tmp_kb, "supersede", "club-2024", "--by", "club-2025")
    assert code == EXIT_OK

    # Golden QA suite checks retrieval hits active 2025 policy
    qa_dir = tmp_kb / "tests" / "fixtures" / "golden_qa"
    qa_dir.mkdir(parents=True)
    (qa_dir / "finance.yaml").write_text(
        dump_yaml(
            {
                "domain": "finance",
                "cases": [
                    {
                        "id": "q1",
                        "query": "社团 餐费 上限",
                        "expected_doc_ids": ["club-2025"],
                        "expected_terms": ["800 元"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    code, qa_res = _run_cli(tmp_kb, "check-qa")
    assert code == EXIT_OK
    assert qa_res["recall"] == 1.0


def test_mineru_transfer_target_never_leaks_auth_to_object_storage() -> None:
    base = "https://api.llm.ustc.edu.cn/mineru"
    auth = {"Authorization": "Bearer secret-token"}

    # Platform relative path keeps auth
    url, hdrs = transfer_target(base, "v1/tasks/t1/uploads/f1", "/v1/tasks/t1/uploads/f1", auth)
    assert url == "https://api.llm.ustc.edu.cn/mineru/v1/tasks/t1/uploads/f1"
    assert hdrs == auth

    # Independent HTTPS presigned object-storage URL strips platform auth!
    oss_url = "https://oss.example.edu.cn/bucket/obj?X-Amz-Signature=abc"
    url2, hdrs2 = transfer_target(base, oss_url, "/v1/tasks/t1/uploads/f1", auth)
    assert url2 == oss_url
    assert hdrs2 == {}


def test_cli_lazy_startup_no_heavy_imports() -> None:
    """Running `ustc-kb digest --json` in a fresh interpreter must not import pymupdf or httpx."""
    code = (
        "import sys, time; t0=time.perf_counter(); "
        "from ustc_kb.cli import main; "
        "rc = main(['--root', %r, 'digest', '--json']); "
        "dt = (time.perf_counter()-t0)*1000; "
        "assert 'pymupdf' not in sys.modules and 'fitz' not in sys.modules and 'httpx' not in sys.modules; "
        "assert rc == 0; "
        "sys.stderr.write(f'startup_ms={dt:.1f}\\n')"
    ) % str(REPO_ROOT)
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "startup_ms=" in proc.stderr


def test_unified_pipeline_textin_json_hygiene_and_element_compiler(tmp_kb: Path, tmp_path: Path) -> None:
    """TextIn JSON drops headers/footers/noise, skips UI screenshot OCR, cleans LaTeX, converts tables, and splits mid-page headings."""
    ti_json = tmp_path / "sample_textin.json"
    ti_payload = {
        "version": "3.30.6.1",
        "metadata": {"page_count": 6},
        "summary": {"duration_ms": 120},
        "elements": [
            {"element_id": "h1", "page_number": 1, "type": "Header", "text": "『第二课堂』用户指南", "metadata": {}},
            {"element_id": "t1", "page_number": 1, "type": "Title", "text": "（一）项目申请", "metadata": {"category_depth": 2}},
            {"element_id": "n1", "page_number": 1, "type": "NarrativeText", "text": "进入系统点击【项目申请】（图1.1）。", "metadata": {}},
            {"element_id": "i1", "page_number": 1, "type": "Image", "text": "乱码测试账号5812欢迎您", "metadata": {"width": 900, "height": 500}},
            {"element_id": "c1", "page_number": 1, "type": "FigureCaption", "text": "图1.1", "metadata": {}},
            {"element_id": "w1", "page_number": 1, "type": "NarrativeText", "text": "म मय য", "metadata": {}},
            {"element_id": "f1", "page_number": 1, "type": "Footer", "text": "DIERKETANG -001-", "metadata": {}},
            # Mid-page heading on page 3 + simple HTML table with inline Chinese LaTeX shard
            {"element_id": "t2", "page_number": 3, "type": "Title", "text": "（二）综测与审批流程", "metadata": {"category_depth": 2}},
            {
                "element_id": "tb1",
                "page_number": 3,
                "type": "Table",
                "text": "<table border='1'><tr><td>学院</td><td>公式</td></tr><tr><td>核学院</td><td>$\\mathrm {GPA}^{\\star}0.95+\\text {二课}\\times 0 . 05$</td></tr></table>",
                "metadata": {},
            },
            # Logic flowchart on page 5 must be flagged logic_diagram (not ui_screenshot)
            {"element_id": "fc2", "page_number": 5, "type": "FigureCaption", "text": "附件一：报销审批流程图", "metadata": {}},
            {"element_id": "i2", "page_number": 5, "type": "Image", "text": "审批流程图开始提交", "metadata": {"width": 880, "height": 600}},
            # Merged cell table on page 6 preserved as HTML
            {
                "element_id": "tb2",
                "page_number": 6,
                "type": "Table",
                "text": "<table><tr><td colspan='2'>合并表头</td></tr><tr><td>A</td><td>B</td></tr></table>",
                "metadata": {},
            },
        ],
    }
    ti_json.write_text(json.dumps(ti_payload, ensure_ascii=False), encoding="utf-8")

    code, ing = _run_cli(
        tmp_kb,
        "ingest",
        str(ti_json),
        "--source-id",
        "src-ti-sample",
        "--domain",
        "second-class",
        "--title",
        "测试汇编手册",
        "--adapter",
        "textin-json",
        "--enrich",
        "off",
    )
    assert code == EXIT_OK
    hyg = ing["quality_report"]["hygiene"]
    assert hyg["headers_dropped"] == 1
    assert hyg["footers_dropped"] == 1
    assert hyg["weird_noise_dropped"] == 1
    assert hyg["ui_screenshots_anchored"] == 1
    assert hyg["logic_diagrams_flagged"] == 1
    assert hyg["latex_shards_cleaned"] == 1
    assert hyg["merged_tables_flagged"] == 1

    code, prom = _run_cli(tmp_kb, "promote", ing["job_id"])
    assert code == EXIT_OK

    code, toc = _run_cli(tmp_kb, "toc", "ti-sample")
    assert code == EXIT_OK
    # Element-level splitter cleanly separated （一）项目申请 and （二）综测与审批流程!
    titles = [s["title"] for s in toc["sections"]]
    assert any("项目申请" in t for t in titles)
    assert any("综测与审批流程" in t for t in titles)

    # Verify UI screenshot gibberish & Devanagari noise dropped, simple table became Markdown, merged table stayed HTML
    code, shown = _run_cli(tmp_kb, "show", "ti-sample", "--max-chars", "0")
    assert code == EXIT_OK
    content = shown["content"]
    assert "乱码测试账号5812" not in content
    assert "म मय" not in content
    assert "DIERKETANG" not in content
    assert "<!-- figure: 图1.1 (p1) -->" in content
    assert "| 核学院 | GPA*0.95+二课×0.05 |" in content
    assert "<td colspan='2'>合并表头</td>" in content


def test_html_and_office_extractors(tmp_kb: Path, tmp_path: Path) -> None:
    pytest.importorskip("bs4")
    docx = pytest.importorskip("docx")
    openpyxl = pytest.importorskip("openpyxl")

    # 1. HTML notice
    hfile = tmp_path / "medicare_notice.html"
    hfile.write_text(
        "<html><head><title>2026医保通知</title></head><body>"
        "<nav>导航忽略</nav><article><h1>大学生医保住院报销通知</h1>"
        "<p>三级医院起付线为 600 元。</p>"
        "<table><tr><th>医院级别</th><th>比例</th></tr><tr><td>三级</td><td>85%</td></tr></table>"
        "</article></body></html>",
        encoding="utf-8",
    )
    code, ing_h = _run_cli(tmp_kb, "ingest", str(hfile), "--source-id", "src-med-html", "--domain", "medicare")
    assert code == EXIT_OK
    code, _ = _run_cli(tmp_kb, "promote", ing_h["job_id"])
    assert code == EXIT_OK
    code, srch = _run_cli(tmp_kb, "search", "起付线 600", "--domain", "medicare")
    assert code == EXIT_OK and srch["active_hits"] == 1

    # 2. DOCX policy
    dfile = tmp_path / "travel.docx"
    d = docx.Document()
    d.add_heading("差旅报销标准", level=1)
    d.add_paragraph("合宿标准按城市分类执行。")
    tbl = d.add_table(rows=2, cols=2)
    tbl.rows[0].cells[0].text = "城市"
    tbl.rows[0].cells[1].text = "上限"
    tbl.rows[1].cells[0].text = "北京"
    tbl.rows[1].cells[1].text = "500元"
    d.save(dfile)
    code, ing_d = _run_cli(tmp_kb, "ingest", str(dfile), "--source-id", "src-fin-docx", "--domain", "finance")
    assert code == EXIT_OK
    code, _ = _run_cli(tmp_kb, "promote", ing_d["job_id"])
    assert code == EXIT_OK

    # 3. XLSX fee table
    xfile = tmp_path / "rates.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "差旅标准"
    ws.append(["地区", "伙食补助"])
    ws.append(["一般地区", "100元/天"])
    wb.save(xfile)
    code, ing_x = _run_cli(tmp_kb, "ingest", str(xfile), "--source-id", "src-fin-xlsx", "--domain", "finance")
    assert code == EXIT_OK
    code, _ = _run_cli(tmp_kb, "promote", ing_x["job_id"])
    assert code == EXIT_OK
    code, srch_x = _run_cli(tmp_kb, "search", "伙食补助 100", "--domain", "finance")
    assert code == EXIT_OK and srch_x["active_hits"] == 1


def test_community_guide_ranks_below_school_policy(tmp_kb: Path) -> None:
    _seed_doc(
        tmp_kb,
        source_id="src-acad-official",
        sha256="d" * 64,
        total_pages=1,
        doc_id="acad-official-drop",
        domain="academic",
        title="本科生课程修读管理办法",
        page_range=[1, 1],
        sections=[("001-drop", "放弃课程修读", "<!-- page:1 -->\n本科生在校期间最多可以申请放弃两门次选修课修读。\n")],
    )
    _seed_doc(
        tmp_kb,
        source_id="src-acad-community",
        sha256="e" * 64,
        total_pages=1,
        doc_id="acad-community-drop",
        domain="academic",
        title="本科生课程修读经验（非官方）",
        page_range=[1, 1],
        sections=[("001-drop", "放弃课程修读", "<!-- page:1 -->\n本科生在校期间最多可以申请放弃两门次选修课修读。\n")],
    )
    comm_meta = tmp_kb / "corpus" / "academic" / "acad-community-drop" / "meta.yaml"
    comm_meta.write_text(
        comm_meta.read_text(encoding="utf-8").replace("authority_level: school_policy", "authority_level: community_guide"),
        encoding="utf-8",
    )

    code, vrep = _run_cli(tmp_kb, "verify")
    assert code == EXIT_OK and vrep["summary"]["errors"] == 0

    code, res = _run_cli(tmp_kb, "search", "放弃 两门次 选修课", "--domain", "academic")
    assert code == EXIT_OK
    assert len(res["hits"]) == 2
    assert res["hits"][0]["doc_id"] == "acad-official-drop"
    assert res["hits"][0]["authority_level"] == "school_policy"
    assert res["hits"][1]["doc_id"] == "acad-community-drop"
    assert res["hits"][1]["authority_level"] == "community_guide"

    code, shown = _run_cli(tmp_kb, "show", "acad-community-drop")
    assert code == EXIT_OK
    assert shown["authority_level"] == "community_guide"


def test_pdf_text_extractor_merges_same_line_clauses_and_drops_headers(tmp_path: Path) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    from ustc_kb.pipeline.enrich import run_deterministic_hygiene
    from ustc_kb.pipeline.extractors import extract_pdf_text

    pdf_file = tmp_path / "clauses.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 35), "UNDERGRADUATE HANDBOOK 2026", fontsize=9)
    page.insert_text((72, 120), "Article 1", fontsize=11)
    page.insert_text((160, 120), "Students must register online.", fontsize=11)
    page.insert_text((280, 815), "- 1 -", fontsize=9)
    doc.save(pdf_file)
    doc.close()

    ir = extract_pdf_text(pdf_file, source_id="src-clauses", selected_pages=[1])
    hyg = run_deterministic_hygiene(ir)
    assert hyg["headers_dropped"] == 1
    assert hyg["footers_dropped"] == 1
    texts = [e.text for e in ir.elements]
    assert any("Article 1" in t and "Students must register online." in t for t in texts)


def test_compiler_keeps_chapter_level_toc_for_chinese_regulations() -> None:
    from ustc_kb.pipeline.compiler import compile_elements_to_sections
    from ustc_kb.pipeline.ir import DocumentIR, Element

    ir = DocumentIR(
        source_id="src-reg",
        format="pdf",
        pages=6,
        engine="pdf-text",
        elements=[
            Element(id="e1", page=1, type="title", depth=2, text="第一章 总则"),
            Element(id="e2", page=1, type="text", text="第一条 制定目的。"),
            Element(id="e3", page=2, type="text", text="（一）学生享有的权利；"),
            Element(id="e4", page=2, type="text", text="（二）学生应履行的义务；"),
            Element(id="e5", page=4, type="title", depth=2, text="第二章 学籍管理"),
            Element(id="e6", page=5, type="text", text="（一）转专业要求"),
            Element(id="e7", page=6, type="title", depth=2, text="附件1：审批流程图"),
        ],
    )
    sections = compile_elements_to_sections(ir, 1, 6, "测试管理规定")
    titles = [s["title"] for s in sections]
    assert titles == ["第一章 总则", "第二章 学籍管理", "附件1：审批流程图"]


def test_catalog_build_verify_drift_and_auto_refresh(tmp_kb: Path, tmp_path: Path) -> None:
    md1 = tmp_path / "rule_v1.md"
    md1.write_text("# 住宿规定（2025版）\n\n<!-- page:1 -->\n2025旧条款。\n", encoding="utf-8")
    md2 = tmp_path / "rule_v2.md"
    md2.write_text("# 住宿规定（2026版）\n\n<!-- page:1 -->\n2026新条款。\n", encoding="utf-8")

    code, ing1 = _run_cli(tmp_kb, "ingest", str(md1), "--source-id", "src-dorm-2025", "--domain", "campus", "--title", "住宿规定2025")
    assert code == EXIT_OK
    code, _ = _run_cli(tmp_kb, "promote", ing1["job_id"])
    assert code == EXIT_OK

    # Build root INDEX.md and verify passes cleanly
    code, cat = _run_cli(tmp_kb, "catalog", "build")
    assert code == EXIT_OK
    assert cat["active_documents"] == 1
    index_path = tmp_kb / "INDEX.md"
    assert index_path.exists()
    text = index_path.read_text(encoding="utf-8")
    assert "`dorm-2025`" in text
    assert "corpus/campus/dorm-2025/" in text

    code, vrep = _run_cli(tmp_kb, "verify")
    assert code == EXIT_OK

    # Tampering with INDEX.md causes catalog_drift validation failure (Exit Code 2)
    index_path.write_text(text + "\nmanual drift\n", encoding="utf-8")
    code, vrep_drift = _run_cli(tmp_kb, "verify")
    assert code == EXIT_VALIDATION
    assert any(e["check"] == "catalog_drift" for e in vrep_drift["errors"])

    # Promoting and superseding auto-refreshes INDEX.md and clears drift
    code, ing2 = _run_cli(tmp_kb, "ingest", str(md2), "--source-id", "src-dorm-2026", "--domain", "campus", "--title", "住宿规定2026")
    assert code == EXIT_OK
    code, _ = _run_cli(tmp_kb, "promote", ing2["job_id"])
    assert code == EXIT_OK
    code, _ = _run_cli(tmp_kb, "supersede", "dorm-2025", "--by", "dorm-2026")
    assert code == EXIT_OK

    code, vrep_after = _run_cli(tmp_kb, "verify")
    assert code == EXIT_OK
    updated = index_path.read_text(encoding="utf-8")
    assert "## 已替代旧版清单" in updated
    assert "`dorm-2025`" in updated.split("## 已替代旧版清单")[1]
    assert "`dorm-2026`" in updated.split("## 现行文档目录")[1].split("## 已替代旧版清单")[0]


def test_export_md_bundles_and_single_file_safety(tmp_kb: Path, tmp_path: Path) -> None:
    _seed_doc(
        tmp_kb,
        source_id="src-med-off",
        sha256="1" * 64,
        total_pages=2,
        doc_id="med-official-2026",
        domain="medicare",
        title="校医院报销办法",
        page_range=[1, 2],
        sections=[("001-body", "正文", "<!-- page:1 -->\n# 报销细则\n起付线 200 元。\n\n<!-- page:2 -->\n报销比例 90%。\n")],
    )
    _seed_doc(
        tmp_kb,
        source_id="src-med-comm",
        sha256="2" * 64,
        total_pages=1,
        doc_id="med-comm-tips",
        domain="medicare",
        title="就医攻略（社区）",
        page_range=[1, 1],
        sections=[("001-tips", "攻略", "<!-- page:1 -->\n社区就医路线参考。\n")],
    )
    comm_meta = tmp_kb / "corpus" / "medicare" / "med-comm-tips" / "meta.yaml"
    comm_meta.write_text(
        comm_meta.read_text(encoding="utf-8").replace("authority_level: school_policy", "authority_level: community_guide"),
        encoding="utf-8",
    )
    _seed_doc(
        tmp_kb,
        source_id="src-med-old",
        sha256="3" * 64,
        total_pages=1,
        doc_id="med-old-2022",
        domain="medicare",
        title="已废止旧医保办法",
        page_range=[1, 1],
        sections=[("001-old", "旧版", "<!-- page:1 -->\n旧版废止条款。\n")],
        status="superseded",
        superseded_by="med-official-2026",
    )
    (tmp_kb / "guides" / "medicare").mkdir(parents=True)
    (tmp_kb / "guides" / "medicare" / "med-quick.md").write_text(
        "---\nguide_id: med-quick\ndomain: medicare\ntitle: 医保速查\ndepends_on: [med-official-2026]\n---\n# 速查\n见 [cite:med-official-2026#p1]。\n",
        encoding="utf-8",
    )

    # Guardrail: refuse exporting into tracked corpus/ directory
    code, err = _run_cli(tmp_kb, "export-md", "--out", str(tmp_kb / "corpus" / "leak"))
    assert code == EXIT_VALIDATION
    assert err["code"] == "INVALID_EXPORT_DIR"

    # Per-domain export: excludes superseded by default, shows visible [p.N], separates community_guide, includes guide & contacts
    out_dir = tmp_path / "md_bundles"
    code, exp = _run_cli(tmp_kb, "export-md", "--out", str(out_dir))
    assert code == EXIT_OK
    names = {f["name"] for f in exp["files"]}
    assert "INDEX.md" in names
    assert "ustc-medicare.md" in names
    bundle_text = (out_dir / "ustc-medicare.md").read_text(encoding="utf-8")
    assert "**[p.1]**" in bundle_text and "**[p.2]**" in bundle_text
    assert "<!-- page:" not in bundle_text
    assert "#### 报销细则" in bundle_text
    assert "校医院医保办" in bundle_text
    assert "医保速查" in bundle_text
    assert "非官方社区参考" in bundle_text and "med-comm-tips" in bundle_text
    assert "旧版废止条款" not in bundle_text

    # Single-file export with --no-community
    single_dir = tmp_path / "single_out"
    code, sexp = _run_cli(tmp_kb, "export-md", "--out", str(single_dir), "--single-file", "--no-community")
    assert code == EXIT_OK
    assert sexp["files_count"] == 1
    single_text = (single_dir / "ustc-guidelines-all.md").read_text(encoding="utf-8")
    assert "med-official-2026" in single_text
    assert "med-comm-tips" not in single_text
    assert "旧版废止条款" not in single_text





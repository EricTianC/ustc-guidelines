"""OpenAI-compatible multimodal VLM page-to-Markdown adapter (e.g. USTC qwen3.8-flash-next)."""

from __future__ import annotations

import base64
import datetime as dt
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from ustc_kb import EXIT_RUNTIME, FacilityError, MissingDependencyError
from ustc_kb.store import get_mineru_api_key, load_secret_env

DEFAULT_VLM_BASE_URL = "https://api.llm.ustc.edu.cn/v1"
DEFAULT_VLM_MODEL = "qwen3.8-flash-next"

TRANSCRIBE_PROMPT = (
    "请将这张PDF页面完整、逐字准确地转为干净的 Markdown。\n"
    "严格要求：\n"
    "1) 完整保留所有标题层级、条款编号、数字、比例、电话、邮箱、名单与标点，绝不删减、改写或总结原文；\n"
    "2) 绝不要用 LaTeX array 或代码块包裹普通中文正文；\n"
    "3) 表格转为标准 Markdown 表格（若存在跨行/跨列复杂合并单元格，使用简洁 HTML <table>）；\n"
    "4) 忽略页眉书名、页脚页码与纯装饰水印；若整页为空白页，仅输出空字符串；\n"
    "5) 若页面包含系统界面截图、二维码或流程图，在对应位置用 `> [图示：简述界面菜单路径、红圈标注按钮或流程要点]` 简要标注。"
)


def _import_httpx() -> Any:
    try:
        import httpx
        return httpx
    except ImportError as exc:
        raise MissingDependencyError(
            "httpx is required for VLM ingestion. Run with `uv sync --extra ingest`.",
            code="MISSING_HTTPX",
        ) from exc


def _import_pymupdf() -> Any:
    try:
        import pymupdf
        return pymupdf
    except ImportError as exc:
        raise MissingDependencyError(
            "PyMuPDF is required for VLM PDF rendering. Run with `uv sync --extra ingest`.",
            code="MISSING_PYMUPDF",
        ) from exc


def get_vlm_base_url(root: Path) -> str:
    env = load_secret_env(root)
    return env.get("USTC_LLM_BASE_URL", DEFAULT_VLM_BASE_URL).rstrip("/")


def _clean_vlm_markdown(text: str) -> str:
    s = text.strip()
    if s.startswith("```markdown"):
        s = s[len("```markdown") :].strip()
        if s.endswith("```"):
            s = s[:-3].strip()
    elif s.startswith("```") and s.endswith("```") and s.count("```") == 2:
        s = s[3:-3].strip()
    if "该 PDF 页面为空白页" in s or "空白页，无可见" in s:
        return ""
    return s


RESET_AT_RE = re.compile(r"Limit resets at:\s*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s*UTC")


class _RateLimiter:
    """Thread-safe minimum-interval pacer (RPM cap) + shared 429 pause gate."""

    def __init__(self, rpm: float) -> None:
        self._interval = 60.0 / rpm if rpm > 0 else 0.0
        self._lock = threading.Lock()
        self._next_at = 0.0

    def acquire(self) -> None:
        if self._interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            wait = self._next_at - now
            if wait > 0:
                self._next_at += self._interval
            else:
                self._next_at = now + self._interval
                wait = 0.0
        if wait > 0:
            time.sleep(wait)

    def push_back(self, delay_seconds: float) -> None:
        if delay_seconds <= 0:
            return
        with self._lock:
            target = time.monotonic() + delay_seconds
            if target > self._next_at:
                self._next_at = target


def _retry_delay_for_429(resp: Any, attempt: int) -> float:
    ra = resp.headers.get("retry-after")
    if ra:
        try:
            return max(1.0, min(float(ra) + 1.0, 75.0))
        except ValueError:
            pass
    m = RESET_AT_RE.search(resp.text)
    if m:
        try:
            reset_utc = dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc)
            delta = (reset_utc - dt.datetime.now(dt.timezone.utc)).total_seconds()
            if delta > 0:
                return min(delta + 1.5, 75.0)
        except Exception:
            pass
    return min(15.0 * attempt, 65.0)


def transcribe_pdf_pages_vlm(
    root: Path,
    pdf_path: Path,
    pages: list[int],
    pages_dir: Path,
    *,
    blank_pages: set[int] | None = None,
    model: str = DEFAULT_VLM_MODEL,
    dpi: int = 200,
    workers: int = 4,
    rpm: float = 18.0,
    max_retries: int = 6,
) -> dict[str, Any]:
    """Render each PDF page to lossless PNG and transcribe via OpenAI-compatible VLM with per-page checkpointing."""
    httpx = _import_httpx()
    pymupdf = _import_pymupdf()
    api_key = get_mineru_api_key(root)
    base_url = get_vlm_base_url(root)
    endpoint = f"{base_url}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    pages_dir.mkdir(parents=True, exist_ok=True)
    progress_path = pages_dir.parent / "vlm_done.json"
    done_set: set[int] = set(json.loads(progress_path.read_text(encoding="utf-8"))) if progress_path.exists() else set()
    blank_set = blank_pages or set()
    page_texts: dict[int, str] = {}
    todo: list[int] = []
    cached = 0

    for p in pages:
        pfile = pages_dir / f"p{p:04d}.md"
        if p in blank_set:
            pfile.write_text("", encoding="utf-8")
            page_texts[p] = ""
            done_set.add(p)
            continue
        if pfile.exists() and (pfile.stat().st_size > 0 or p in done_set):
            page_texts[p] = pfile.read_text(encoding="utf-8")
            cached += 1
        else:
            todo.append(p)

    render_lock = threading.Lock()
    limiter = _RateLimiter(rpm)
    doc = pymupdf.open(pdf_path) if todo else None

    total_prompt_tokens = 0
    total_completion_tokens = 0
    failed_pages: list[dict[str, Any]] = []

    def _call_one(p_num: int) -> tuple[int, str, int, int]:
        assert doc is not None
        with render_lock:
            pix = doc[p_num - 1].get_pixmap(dpi=dpi)
            img_bytes = pix.tobytes("png")
        b64 = base64.b64encode(img_bytes).decode("ascii")
        payload = {
            "model": model,
            "temperature": 0.0,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                        {"type": "text", "text": TRANSCRIBE_PROMPT},
                    ],
                }
            ],
        }
        last_err = ""
        with httpx.Client(timeout=120.0) as client:
            for attempt in range(1, max_retries + 1):
                limiter.acquire()
                try:
                    resp = client.post(endpoint, headers=headers, json=payload)
                    if resp.status_code == 200:
                        data = resp.json()
                        msg = data["choices"][0]["message"].get("content") or ""
                        usage = data.get("usage") or {}
                        cleaned = _clean_vlm_markdown(msg)
                        return (
                            p_num,
                            cleaned,
                            int(usage.get("prompt_tokens") or 0),
                            int(usage.get("completion_tokens") or 0),
                        )
                    if resp.status_code in (401, 403):
                        raise FacilityError(
                            f"VLM auth error HTTP {resp.status_code}: {resp.text[:300]}",
                            exit_code=EXIT_RUNTIME,
                            code=f"VLM_HTTP_{resp.status_code}",
                        )
                    if resp.status_code == 429:
                        delay = _retry_delay_for_429(resp, attempt)
                        limiter.push_back(delay)
                        last_err = f"HTTP 429 (slept {delay:.1f}s)"
                        time.sleep(delay)
                        continue
                    last_err = f"HTTP {resp.status_code}: {resp.text[:250]}"
                except FacilityError:
                    raise
                except Exception as exc:
                    last_err = str(exc)
                time.sleep(min(2.0 * attempt, 10.0))
        raise FacilityError(f"Page {p_num} failed after {max_retries} attempts: {last_err}", code="VLM_PAGE_FAILED")

    try:
        if todo:
            print(
                f"[ingest:openai-vlm] model={model} dpi={dpi} workers={workers} rpm={rpm} "
                f"todo={len(todo)} cached={cached} blank={len(blank_set & set(pages))}",
                file=sys.stderr,
                flush=True,
            )
            done = 0
            t0 = time.perf_counter()
            with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
                futs = {pool.submit(_call_one, p): p for p in todo}
                for fut in as_completed(futs):
                    p_num = futs[fut]
                    try:
                        p_res, text, pt, ct = fut.result()
                        (pages_dir / f"p{p_res:04d}.md").write_text(text, encoding="utf-8")
                        page_texts[p_res] = text
                        done_set.add(p_res)
                        total_prompt_tokens += pt
                        total_completion_tokens += ct
                        done += 1
                        if done % 10 == 0 or done == len(todo):
                            progress_path.write_text(json.dumps(sorted(done_set)), encoding="utf-8")
                            elapsed = time.perf_counter() - t0
                            print(
                                f"[ingest:openai-vlm] {done}/{len(todo)} pages done in {elapsed:.1f}s "
                                f"(last=p{p_res}, chars={len(text)}, tokens={total_prompt_tokens + total_completion_tokens})",
                                file=sys.stderr,
                                flush=True,
                            )
                    except FacilityError as exc:
                        if exc.code in ("VLM_HTTP_401", "VLM_HTTP_403"):
                            raise
                        failed_pages.append({"page": p_num, "error": exc.message})
                        print(f"[ingest:openai-vlm] ERROR p{p_num}: {exc.message}", file=sys.stderr, flush=True)
            progress_path.write_text(json.dumps(sorted(done_set)), encoding="utf-8")
    finally:
        if doc is not None:
            doc.close()

    return {
        "page_texts": page_texts,
        "model": model,
        "base_url": base_url,
        "dpi": dpi,
        "cached_pages": cached,
        "processed_pages": len(todo) - len(failed_pages),
        "failed_pages": failed_pages,
        "prompt_tokens": total_prompt_tokens,
        "completion_tokens": total_completion_tokens,
    }

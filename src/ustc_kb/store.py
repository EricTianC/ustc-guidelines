"""Repository discovery, YAML/Markdown loading, blob storage, and citation helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from ustc_kb import MissingDependencyError, ValidationError

DEFAULT_MINERU_BASE_URL = "https://api.llm.ustc.edu.cn/mineru"
CITE_PATTERN = re.compile(r"\[cite:([A-Za-z0-9._-]+)#p(\d+)(?:-p?(\d+))?\]")
PAGE_ANCHOR_RE = re.compile(r"<!--\s*page:(\d+)\s*-->")


@dataclass(frozen=True)
class DocumentRecord:
    doc_id: str
    domain: str
    path: Path
    meta: dict[str, Any]

    @property
    def title(self) -> str:
        return str(self.meta.get("title", self.doc_id))

    @property
    def status(self) -> str:
        return str(self.meta.get("status", "active"))

    @property
    def audience(self) -> list[str]:
        val = self.meta.get("audience") or []
        return [str(x) for x in val] if isinstance(val, list) else [str(val)]

    @property
    def review_by(self) -> str | None:
        value = self.meta.get("review_by")
        if not value or self.status != "active":
            return None
        try:
            return date.fromisoformat(str(value)).isoformat()
        except ValueError:
            # verify reports malformed dates as schema errors.
            return None

    @property
    def evidence(self) -> dict[str, Any]:
        deadline = self.review_by
        return {
            "version": self.meta.get("version"),
            "review_by": deadline,
            "stale": bool(deadline and deadline < date.today().isoformat()),
        }

    @property
    def page_range(self) -> tuple[int, int]:
        pr = (self.meta.get("source") or {}).get("page_range") or [1, 1]
        return int(pr[0]), int(pr[1])


@dataclass(frozen=True)
class GuideRecord:
    guide_id: str
    domain: str
    path: Path
    meta: dict[str, Any]
    body: str
    citations: list[tuple[str, int, int]]


def resolve_root(explicit: str | Path | None = None) -> Path:
    """Resolve repository root: --root > USTC_KB_ROOT > upward search > ~/.config/ustc-kb/config.toml."""
    candidates: list[Path] = []
    if explicit:
        p = Path(explicit).expanduser().resolve()
        if not (p / "registry" / "domains.yaml").exists():
            raise ValidationError(f"Repository root missing registry/domains.yaml: {p}", code="INVALID_ROOT")
        return p

    env_root = os.environ.get("USTC_KB_ROOT", "").strip()
    if env_root:
        candidates.append(Path(env_root).expanduser().resolve())

    cwd = Path.cwd().resolve()
    for parent in (cwd, *cwd.parents):
        if (parent / "registry" / "domains.yaml").exists():
            return parent

    cfg_path = Path.home() / ".config" / "ustc-kb" / "config.toml"
    if cfg_path.exists():
        try:
            cfg = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
            cfg_root = cfg.get("root")
            if isinstance(cfg_root, str) and cfg_root.strip():
                candidates.append(Path(cfg_root).expanduser().resolve())
        except Exception:
            pass

    pkg_repo = Path(__file__).resolve().parents[2]
    if (pkg_repo / "registry" / "domains.yaml").exists():
        candidates.append(pkg_repo)

    for cand in candidates:
        if (cand / "registry" / "domains.yaml").exists():
            return cand

    raise ValidationError(
        "Could not locate ustc-guidelines repository root. "
        "Pass --root <path>, set USTC_KB_ROOT, or configure ~/.config/ustc-kb/config.toml.",
        code="ROOT_NOT_FOUND",
    )


def load_yaml(path: Path) -> Any:
    if not path.exists():
        return None
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValidationError(f"Invalid YAML in {path}: {exc}", code="INVALID_YAML") from exc


def dump_yaml(data: Any) -> str:
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=100)


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---\n") and not text.startswith("---\r\n"):
        return {}, text
    lines = text.splitlines(keepends=True)
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, text
    raw_fm = "".join(lines[1:end_idx])
    body = "".join(lines[end_idx + 1 :])
    meta = yaml.safe_load(raw_fm) or {}
    if not isinstance(meta, dict):
        raise ValidationError("Markdown frontmatter must be a YAML mapping.", code="INVALID_FRONTMATTER")
    return meta, body


def extract_citations(text: str) -> list[tuple[str, int, int]]:
    out: list[tuple[str, int, int]] = []
    for match in CITE_PATTERN.finditer(text):
        doc_id = match.group(1)
        p_start = int(match.group(2))
        p_end = int(match.group(3)) if match.group(3) else p_start
        out.append((doc_id, p_start, p_end))
    return out


def parse_page_spec(spec: str) -> list[int]:
    """Parse '51' or '50-52,55' into sorted unique 1-based page numbers."""
    pages: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo_s, hi_s = part.split("-", 1)
            if not (lo_s.strip().isdigit() and hi_s.strip().isdigit()):
                raise ValidationError(f"Invalid page range: {spec}", code="INVALID_PAGE_SPEC")
            lo, hi = int(lo_s), int(hi_s)
            if lo < 1 or hi < lo:
                raise ValidationError(f"Invalid page range bounds: {spec}", code="INVALID_PAGE_SPEC")
            pages.update(range(lo, hi + 1))
        else:
            if not part.isdigit() or int(part) < 1:
                raise ValidationError(f"Invalid page number: {spec}", code="INVALID_PAGE_SPEC")
            pages.add(int(part))
    if not pages:
        raise ValidationError(f"Empty page specification: {spec}", code="INVALID_PAGE_SPEC")
    return sorted(pages)


def parse_cite_ref(ref: str) -> tuple[str, int, int]:
    """Parse '<doc_id>#p<page>' or '<doc_id>#p<start>-p<end>'."""
    m = re.fullmatch(r"([A-Za-z0-9._-]+)#p(\d+)(?:-p?(\d+))?", ref.strip())
    if not m:
        raise ValidationError(
            f"Invalid citation reference '{ref}'. Expected '<doc_id>#p<page>' (e.g. sc-plan-2025#p12).",
            code="INVALID_CITE_REF",
        )
    doc_id = m.group(1)
    p1 = int(m.group(2))
    p2 = int(m.group(3)) if m.group(3) else p1
    if p1 < 1 or p2 < p1:
        raise ValidationError(f"Invalid page numbers in citation: {ref}", code="INVALID_CITE_REF")
    return doc_id, p1, p2


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_secret_env(root: Path) -> dict[str, str]:
    """Load non-empty env vars from ~/.config/ustc-kb/env, <root>/.env, and os.environ (highest priority)."""
    values: dict[str, str] = {}
    for env_file in (Path.home() / ".config" / "ustc-kb" / "env", root / ".env"):
        if not env_file.exists():
            continue
        for raw_line in env_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip().removeprefix("export ").strip()
            val = val.strip().strip('"').strip("'")
            if key and val:
                values[key] = val
    for key in ("MINERU_API_KEY", "USTC_MINERU_API_KEY", "USTC_LLM_API_KEY", "USTC_MINERU_BASE_URL"):
        v = os.environ.get(key, "").strip()
        if v:
            values[key] = v
    return values


def get_mineru_api_key(root: Path) -> str:
    env = load_secret_env(root)
    for name in ("MINERU_API_KEY", "USTC_MINERU_API_KEY", "USTC_LLM_API_KEY"):
        if env.get(name):
            return env[name]
    raise MissingDependencyError(
        "MINERU_API_KEY is not configured. Set MINERU_API_KEY in environment, <repo>/.env, or ~/.config/ustc-kb/env.",
        code="MISSING_API_KEY",
    )


def get_mineru_base_url(root: Path) -> str:
    env = load_secret_env(root)
    return env.get("USTC_MINERU_BASE_URL", DEFAULT_MINERU_BASE_URL).rstrip("/")


def blob_path_for(root: Path, sha256: str, fmt: str = "pdf") -> Path:
    ext = fmt.lstrip(".").lower() or "bin"
    return root / ".blobs" / "sources" / sha256[:2] / f"{sha256}.{ext}"


def load_domains(root: Path) -> dict[str, Any]:
    data = load_yaml(root / "registry" / "domains.yaml")
    if not isinstance(data, dict) or "domains" not in data:
        raise ValidationError("registry/domains.yaml is missing top-level 'domains'.", code="INVALID_REGISTRY")
    return data


def load_contacts(root: Path) -> list[dict[str, Any]]:
    data = load_yaml(root / "registry" / "contacts.yaml") or {}
    contacts = data.get("contacts") or []
    return contacts if isinstance(contacts, list) else []


def load_sources(root: Path) -> dict[str, dict[str, Any]]:
    src_dir = root / "sources"
    out: dict[str, dict[str, Any]] = {}
    if not src_dir.exists():
        return out
    for p in sorted(src_dir.glob("*.yaml")):
        data = load_yaml(p)
        if isinstance(data, dict):
            sid = str(data.get("source_id") or p.stem)
            data["_path"] = str(p)
            out[sid] = data
    return out


def load_documents(root: Path) -> dict[str, DocumentRecord]:
    corpus_dir = root / "corpus"
    docs: dict[str, DocumentRecord] = {}
    if not corpus_dir.exists():
        return docs
    for meta_path in sorted(corpus_dir.glob("*/*/meta.yaml")):
        meta = load_yaml(meta_path)
        if not isinstance(meta, dict):
            continue
        doc_dir = meta_path.parent
        domain = str(meta.get("domain") or doc_dir.parent.name)
        doc_id = str(meta.get("doc_id") or doc_dir.name)
        docs[doc_id] = DocumentRecord(doc_id=doc_id, domain=domain, path=doc_dir, meta=meta)
    return docs


def load_guides(root: Path) -> dict[str, GuideRecord]:
    guides_dir = root / "guides"
    guides: dict[str, GuideRecord] = {}
    if not guides_dir.exists():
        return guides
    for md_path in sorted(guides_dir.glob("*/*.md")):
        raw = md_path.read_text(encoding="utf-8")
        meta, body = parse_frontmatter(raw)
        guide_id = str(meta.get("guide_id") or md_path.stem)
        domain = str(meta.get("domain") or md_path.parent.name)
        guides[guide_id] = GuideRecord(
            guide_id=guide_id,
            domain=domain,
            path=md_path,
            meta=meta,
            body=body,
            citations=extract_citations(body),
        )
    return guides


def load_doc_toc(doc: DocumentRecord) -> list[dict[str, Any]]:
    toc_path = doc.path / "toc.json"
    if toc_path.exists():
        data = json.loads(toc_path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get("sections"), list):
            return data["sections"]
    sections_dir = doc.path / "sections"
    entries: list[dict[str, Any]] = []
    if sections_dir.exists():
        for sec_file in sorted(sections_dir.glob("*.md")):
            text = sec_file.read_text(encoding="utf-8")
            pages = sorted({int(m.group(1)) for m in PAGE_ANCHOR_RE.finditer(text)})
            title = sec_file.stem
            for line in text.splitlines():
                if line.startswith("#"):
                    title = line.lstrip("#").strip()
                    break
            entries.append(
                {
                    "section_id": sec_file.stem,
                    "title": title,
                    "file": f"sections/{sec_file.name}",
                    "pages": pages,
                    "chars": len(text),
                }
            )
    return entries


def split_markdown_by_page(text: str, default_page: int = 1) -> list[tuple[int, str]]:
    """Split a section Markdown file into (page_num, page_text) pairs using <!-- page:N --> anchors."""
    matches = list(PAGE_ANCHOR_RE.finditer(text))
    if not matches:
        return [(default_page, text.strip())]
    blocks: list[tuple[int, str]] = []
    prefix = text[: matches[0].start()].strip()
    for i, m in enumerate(matches):
        page_num = int(m.group(1))
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        chunk = text[start:end].strip()
        if i == 0 and prefix:
            chunk = f"{prefix}\n\n{chunk}" if chunk else prefix
        blocks.append((page_num, chunk))
    return blocks


def read_doc_pages(doc: DocumentRecord, pages: list[int]) -> list[dict[str, Any]]:
    wanted = set(pages)
    results: dict[int, list[str]] = {}
    section_map: dict[int, list[str]] = {}
    toc = load_doc_toc(doc)
    for sec in toc:
        sec_path = doc.path / sec["file"]
        if not sec_path.exists():
            continue
        text = sec_path.read_text(encoding="utf-8")
        default_p = (sec.get("pages") or [doc.page_range[0]])[0]
        for p_num, p_text in split_markdown_by_page(text, default_page=default_p):
            if p_num in wanted:
                results.setdefault(p_num, []).append(p_text)
                section_map.setdefault(p_num, []).append(sec["section_id"])
    return [
        {
            "page": p,
            "sections": section_map.get(p, []),
            "content": "\n\n".join(results.get(p, [])).strip(),
        }
        for p in sorted(wanted)
        if p in results
    ]


def compute_corpus_hash(root: Path) -> str:
    """Deterministic SHA-256 over tracked registry, sources, corpus, and guides files."""
    h = hashlib.sha256()
    for rel_dir in ("registry", "sources", "corpus", "guides"):
        base = root / rel_dir
        if not base.exists():
            continue
        for file_path in sorted(p for p in base.rglob("*") if p.is_file()):
            rel = file_path.relative_to(root).as_posix()
            h.update(rel.encode("utf-8"))
            h.update(b"\0")
            h.update(file_path.read_bytes())
            h.update(b"\0")
    return f"sha256:{h.hexdigest()}"


def attach_blob(root: Path, source_id: str, local_file: Path) -> dict[str, Any]:
    sources = load_sources(root)
    if source_id not in sources:
        raise ValidationError(f"Unknown source_id '{source_id}'. No sources/{source_id}.yaml found.", code="UNKNOWN_SOURCE")
    if not local_file.exists() or not local_file.is_file():
        raise ValidationError(f"Local file does not exist: {local_file}", code="FILE_NOT_FOUND")
    src = sources[source_id]
    expected_sha = str(src.get("sha256", "")).strip().lower()
    actual_sha = sha256_file(local_file)
    if expected_sha and expected_sha != actual_sha:
        raise ValidationError(
            f"SHA-256 mismatch for {source_id}: expected {expected_sha}, got {actual_sha}.",
            code="SHA256_MISMATCH",
            details={"expected_sha256": expected_sha, "actual_sha256": actual_sha},
        )
    fmt = str(src.get("format") or local_file.suffix.lstrip(".") or "pdf")
    dest = blob_path_for(root, actual_sha, fmt)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        shutil.copy2(local_file, dest)
    return {
        "source_id": source_id,
        "sha256": actual_sha,
        "blob_path": str(dest),
        "bytes": dest.stat().st_size,
    }


def guide_staleness(root: Path, guide: GuideRecord, docs: dict[str, DocumentRecord] | None = None) -> list[str]:
    """Return list of human-readable staleness reasons for a guide (empty if fresh)."""
    docs = docs if docs is not None else load_documents(root)
    reasons: list[str] = []
    seen_docs: set[str] = set()
    depends = guide.meta.get("depends_on") or []
    for dep in depends:
        if isinstance(dep, str):
            dep_id, dep_sha = dep, None
        elif isinstance(dep, dict):
            dep_id = str(dep.get("doc_id", ""))
            dep_sha = dep.get("source_sha256")
        else:
            continue
        if not dep_id:
            continue
        seen_docs.add(dep_id)
        doc = docs.get(dep_id)
        if not doc:
            reasons.append(f"depends_on missing doc_id '{dep_id}'")
            continue
        if doc.status == "superseded":
            reasons.append(f"depends_on '{dep_id}' is superseded by '{doc.meta.get('superseded_by')}'")
        cur_sha = (doc.meta.get("source") or {}).get("source_sha256")
        if dep_sha and cur_sha and str(dep_sha) != str(cur_sha):
            reasons.append(f"depends_on '{dep_id}' source_sha256 changed")
    for doc_id, _, _ in guide.citations:
        if doc_id in seen_docs:
            continue
        seen_docs.add(doc_id)
        doc = docs.get(doc_id)
        if doc and doc.status == "superseded":
            reasons.append(f"cites superseded doc '{doc_id}' (superseded_by '{doc.meta.get('superseded_by')}')")
    today = date.today().isoformat()
    for doc_id in sorted(seen_docs):
        doc = docs.get(doc_id)
        deadline = doc.review_by if doc else None
        if deadline and deadline < today:
            reasons.append(f"'{doc_id}' passed review_by ({deadline})")
    return reasons

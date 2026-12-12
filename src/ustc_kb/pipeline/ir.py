"""Canonical Page-Element Intermediate Representation (`.staging/<job_id>/elements.json`)."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

VALID_ELEMENT_TYPES = frozenset({"title", "text", "table", "figure", "caption", "header", "footer"})


@dataclass
class Element:
    id: str
    page: int
    type: str
    text: str = ""
    depth: int = -1
    bbox: list[float] | None = None  # Normalized [x0, y0, x1, y1] in [0.0, 1.0]
    caption: str = ""
    engine: str = ""
    flags: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    def add_flag(self, flag: str) -> None:
        if flag not in self.flags:
            self.flags.append(flag)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Element:
        return cls(
            id=str(data["id"]),
            page=int(data["page"]),
            type=str(data["type"]),
            text=str(data.get("text") or ""),
            depth=int(data.get("depth", -1)),
            bbox=list(data["bbox"]) if data.get("bbox") else None,
            caption=str(data.get("caption") or ""),
            engine=str(data.get("engine") or ""),
            flags=list(data.get("flags") or []),
            meta=dict(data.get("meta") or {}),
        )


@dataclass
class DocumentIR:
    source_id: str
    format: str
    pages: int
    engine: str
    elements: list[Element] = field(default_factory=list)
    preflight: dict[str, Any] = field(default_factory=dict)
    audit: dict[str, Any] = field(default_factory=dict)

    def save(self, path: Path) -> None:
        payload = {
            "schema_version": "1.0",
            "source_id": self.source_id,
            "format": self.format,
            "pages": self.pages,
            "engine": self.engine,
            "preflight": self.preflight,
            "audit": self.audit,
            "elements": [e.to_dict() for e in self.elements],
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> DocumentIR:
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            source_id=str(data["source_id"]),
            format=str(data.get("format", "pdf")),
            pages=int(data.get("pages", 1)),
            engine=str(data.get("engine", "")),
            elements=[Element.from_dict(e) for e in (data.get("elements") or [])],
            preflight=dict(data.get("preflight") or {}),
            audit=dict(data.get("audit") or {}),
        )

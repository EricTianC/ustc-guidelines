"""Unified 3-stage hybrid extraction pipeline: Base Extractors -> Hygiene & Selective VLM -> Element Compiler."""

from ustc_kb.pipeline.ir import DocumentIR, Element

__all__ = ["DocumentIR", "Element"]

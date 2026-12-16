"""dict <-> dataclass helpers for checkpoints and the diff job."""
from __future__ import annotations

from dataclasses import asdict

from .types import BomRow, Callout, Field


def _t(v):
    return tuple(v) if v is not None else None


def field_to_dict(f: Field) -> dict:
    return asdict(f)


def field_from_dict(d: dict) -> Field:
    return Field(**{**d, "bbox": _t(d.get("bbox"))})


def bom_to_dict(r: BomRow) -> dict:
    return asdict(r)


def bom_from_dict(d: dict) -> BomRow:
    return BomRow(**{**d, "bbox": _t(d["bbox"]), "cells": {k: _t(v) for k, v in d.get("cells", {}).items()}})


def callout_to_dict(c: Callout) -> dict:
    return asdict(c)


def callout_from_dict(d: dict) -> Callout:
    return Callout(**{**d, "bbox": _t(d["bbox"]), "anchor": _t(d.get("anchor"))})

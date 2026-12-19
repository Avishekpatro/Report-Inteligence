"""Shared fixtures for Release Intelligence offline tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture
def fixtures_dir() -> Path:
    return FIXTURES


@pytest.fixture
def minimal_internal_bundle(fixtures_dir: Path) -> dict:
    path = fixtures_dir / "bundle_at_internal_min.json"
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)

from __future__ import annotations

import json
from typing import Any

import pytest

from docflow.config import PROJECT_ROOT, Settings


@pytest.fixture(scope="session")
def dataset() -> list[dict[str, Any]]:
    path = PROJECT_ROOT / "datasets" / "workflows_v1.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture(scope="session")
def gold_by_doc(dataset: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {w["document"]: w["gold"] for w in dataset}


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, docflow_db_path=":memory:")

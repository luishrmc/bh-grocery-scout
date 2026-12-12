"""Shared Pytest fixtures with isolated tmp_path SQLite database."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Ensure every test uses an isolated temporary SQLite database."""
    db_file = tmp_path / "test_grocery.db"
    monkeypatch.setenv("DB_PATH", str(db_file))
    return db_file

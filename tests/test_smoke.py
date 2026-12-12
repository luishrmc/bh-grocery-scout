"""Initial smoke test ensuring pytest and package imports work cleanly."""

from __future__ import annotations

import importlib


def test_package_imports() -> None:
    """Verify core backend packages are importable."""
    assert importlib.import_module("backend") is not None
    assert importlib.import_module("backend.scrapers") is not None

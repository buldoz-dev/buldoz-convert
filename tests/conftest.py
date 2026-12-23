"""Shared fixtures: the fake bundle and the recorded schema of the fake's
plain twin, read from the engine checkout next to this repository (the
pinned BULDOZ_REV in CI; README § Development). The converter's tests use
the fake alone, never a provider package."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def engine_repo() -> Path:
    path = Path(os.environ.get("BULDOZ_REPO", REPO.parent / "buldoz"))
    if not (path / "docs" / "specs" / "m0" / "fake-registry" / "manifest.json").is_file():
        pytest.fail(f"the engine repository is not checked out at {path} (set BULDOZ_REPO)")
    return path


@pytest.fixture(scope="session")
def fake_registry() -> Path:
    return engine_repo() / "docs" / "specs" / "m0" / "fake-registry"


@pytest.fixture(scope="session")
def fake_recording() -> Path:
    return engine_repo() / "docs" / "specs" / "m0" / "fake-plain" / "recording.json"

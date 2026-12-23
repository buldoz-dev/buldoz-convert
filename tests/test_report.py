"""The report snapshot on the fake (C2's test row): ``bdz convert --dry-run``
on tests/cases/fake, classified through the fake bundle's tfmap and checked
against the fake's plain-twin recording. The JSON and the text are both
snapshots; regenerate them with ``BULDOZ_UPDATE_SNAPSHOTS=1 uv run pytest
tests/test_report.py`` and review the diff (a BULDOZ_REV bump that changes
the fake bundle changes the tfmaps hash)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from buldoz_convert.classify import Classifier
from buldoz_convert.config import load
from buldoz_convert.registries import ProviderSchema, Registries, RegistryInput
from buldoz_convert.report import build_report, render_text, to_json

CASE = Path(__file__).parent / "cases" / "fake"
UPDATE = os.environ.get("BULDOZ_UPDATE_SNAPSHOTS") == "1"


@pytest.fixture(scope="module")
def report(fake_registry, fake_recording):
    registries = Registries.open([RegistryInput("fake", fake_registry)])
    assert registries.errors == []
    schemas = {"buldoz/fake": ProviderSchema.from_recording(fake_recording)}
    c = Classifier(load(CASE), registries, schemas)
    c.run()
    return build_report(c, "tests/cases/fake")


def check(name: str, text: str) -> None:
    path = CASE / name
    if UPDATE:
        path.write_text(text)
    assert path.is_file(), f"{path} is missing: run with BULDOZ_UPDATE_SNAPSHOTS=1"
    assert text == path.read_text()


def test_json_snapshot(report):
    check("report.json", to_json(report))


def test_text_snapshot(report):
    check("report.txt", render_text(report))


def test_report_shape(report):
    assert report["convert_report"] == 1
    nonzero = {k: {r: n for r, n in v.items() if n} for k, v in report["summary"].items() if isinstance(v, dict)}
    assert nonzero == {"resources": {"native": 7, "plain": 1}, "data_sources": {"backend": 1},
                       "modules": {"local": 1, "registry": 1},
                       "functions": {"language": 5, "interp": 1, "catalog": 2}}
    assert len(report["needs_a_human"]) == 3
    assert list(report["tfmaps"]) == ["fake"]
    json.loads(to_json(report))

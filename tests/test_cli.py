"""``bdz convert`` (tf-convert § CLI): exit statuses, the JSON-lines events,
the report file, and the ``buldoz.commands`` entry point the engine finds."""

from __future__ import annotations

import json
from importlib.metadata import entry_points
from pathlib import Path

import pytest

from buldoz_convert import cli

CASE = Path(__file__).parent / "cases" / "fake"


@pytest.fixture
def fake_args(fake_registry, fake_recording):
    return [str(CASE), "--dry-run", "--registries", f"fake={fake_registry}",
            "--schema", f"buldoz/fake={fake_recording}"]


def events(out: str) -> list[dict]:
    return [json.loads(line) for line in out.splitlines()]


def test_dry_run_text(fake_args, capsys):
    assert cli.command(fake_args) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"bdz convert --dry-run: {CASE} (2 file(s), 2 module(s)); nothing written")
    assert "Needs a human (3)" in out


def test_json_events_and_report_file(fake_args, tmp_path, capsys):
    report = tmp_path / "report.json"
    assert cli.command([*fake_args, "--json", "--report", str(report)]) == 0
    first, last = events(capsys.readouterr().out)
    assert first["event"] == "convert.report" and first["convert_report"] == 1
    assert last == {"code": 0, "event": "exit"}
    written = json.loads(report.read_text())
    assert written["summary"] == first["summary"]


def test_fail_on_todo(fake_args, capsys):
    assert cli.command([*fake_args, "--fail-on-todo", "--json"]) == 3
    assert events(capsys.readouterr().out)[-1] == {"code": 3, "event": "exit"}


def test_writing_is_c3(capsys):
    assert cli.command([str(CASE), "--json"]) == 1
    error, last = events(capsys.readouterr().out)
    assert "build step C3" in error["message"] and last == {"code": 1, "event": "exit"}


def test_usage_errors(tmp_path, capsys):
    assert cli.command([str(CASE), "--dry-run", "--env", "noequals"]) == 1
    assert "expected <name>=<value>" in capsys.readouterr().err
    assert cli.command([str(CASE), "--dry-run", "--registries", f"x={tmp_path}"]) == 1
    assert cli.command(["--bogus"]) == 1


def test_unparsable_configuration(tmp_path, capsys):
    (tmp_path / "main.tf").write_text('resource "a" "b" {\n  x = \n}\n')
    assert cli.command([str(tmp_path), "--dry-run"]) == 1
    assert "cannot be loaded" in capsys.readouterr().err


def test_entry_point_is_registered():
    (ep,) = entry_points(group="buldoz.commands", name="convert")
    assert ep.value == "buldoz_convert.cli:command"
    assert ep.load() is cli.command

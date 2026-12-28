"""Writing the program (tf-convert § Output layout and code style):
``main.py``, ``modules/*.py``, ``_tf.py``, ``buldoz.toml``,
``tf-address-map.json`` and ``CONVERSION.md``.

The converter refuses to write into a non-empty directory unless it holds an
earlier conversion's ``tf-address-map.json``; a re-run overwrites only the
files it writes. The same input gives byte-identical files.
"""

from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path
from typing import Any

from .lower import TODO_TAG, Lowered
from .pyprint import print_file

__all__ = ["OutputNotEmpty", "render", "render_checklist", "render_toml", "write"]


class OutputNotEmpty(Exception):
    pass


def helpers_text() -> str:
    return resources.files("buldoz_convert").joinpath("templates/_tf.py").read_text("utf-8")


def render(lowered: Lowered, report: dict[str, Any], root_label: str) -> dict[str, str]:
    """Every file of the program, by path."""
    files = {f.path: print_file(f, lowered.local_modules) for f in lowered.program.files}
    files["_tf.py"] = helpers_text()
    files["buldoz.toml"] = render_toml(lowered.toml, root_label)
    files["tf-address-map.json"] = json.dumps(lowered.address_map, indent=2, sort_keys=True,
                                              ensure_ascii=False) + "\n"
    files["CONVERSION.md"] = render_checklist(report, root_label)
    return dict(sorted(files.items()))


def write(out: Path, files: dict[str, str]) -> None:
    if out.exists() and any(out.iterdir()) and not (out / "tf-address-map.json").is_file():
        raise OutputNotEmpty(f"{out} is not empty and holds no earlier conversion (tf-address-map.json): "
                             "choose another --out")
    for rel, text in files.items():
        path = out / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")


# ---------------------------------------------------------------- buldoz.toml

_BARE = re.compile(r"^[A-Za-z0-9_-]+$")


def _key(k: str) -> str:
    return k if _BARE.match(k) else json.dumps(k, ensure_ascii=False)


def _value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    if isinstance(v, dict):
        if not v:
            return "{}"
        return "{ " + ", ".join(f"{_key(k)} = {_value(x)}" for k, x in v.items()) + " }"
    if v is None:
        return '""'
    return json.dumps(str(v))


def render_toml(toml: dict[str, Any], root_label: str) -> str:
    lines = [f"# Converted from Terraform by bdz convert (source: {root_label}). Credentials live here, never in "
             "the program (10).", ""]
    lines.append("[project]")
    for k, v in toml["project"].items():
        lines.append(f"{k} = {_value(v)}")
    config: dict[str, Any] = toml.get("config", {})
    comments: dict[str, str] = toml.get("config_comments", {})
    if config or comments:
        lines += ["", "[config]"]
        for k, v in sorted(config.items()):
            note = comments.get(k)
            lines.append(f"{_key(k)} = {_value(v)}" + (f"  # {note}" if note else ""))
        for k, note in sorted(comments.items()):
            if k not in config:
                lines.append(f"# {note}")
    registries: dict[str, str | dict[str, str] | None] = toml.get("registries", {})
    if registries:
        lines += ["", "[registries]"]
        for k, pin in registries.items():
            if isinstance(pin, dict):
                lines.append(f"{_key(k)} = {{ path = {_value(pin['path'])} }}")
            elif pin:  # a version: the installed package's bundle, or the registry cache (13)
                lines.append(f"{_key(k)} = {_value(pin)}")
            else:
                lines.append(f"# {_key(k)} = {{ path = \"…\" }}  # {TODO_TAG}: the {k} bundle (the plain bundle "
                             "generated from the provider's schema)")
    providers: dict[str, tuple[dict[str, Any], str | None]] = toml.get("providers", {})
    if providers:
        lines += ["", "[providers]"]
        for k, (entry, note) in providers.items():
            lines.append(f"{_key(k)} = {_value(entry)}" + (f"  # {note}" if note else ""))
    for backend, (entry, notes) in sorted(toml.get("credentials", {}).items()):
        lines += ["", f"[credentials.{json.dumps(backend)}.default]"]
        lines += [f"# {n}" for n in notes]
        for k, v in entry.items():
            lines.append(f"{_key(k)} = {_value(v)}")
    backend = toml.get("backend")
    if backend is not None:
        kind = backend.labels[0] if backend.labels else backend.type
        attrs = {k: a.expr for k, a in backend.body.attributes.items()}
        lines += ["", f"# The Terraform state is in backend \"{kind}\" (bdz import terraform reads it there)."]
        bucket, region = _literal(attrs.get("bucket")), _literal(attrs.get("region"))
        if kind == "s3" and bucket:
            stack = toml["project"]["stack"]
            lines += ["# A store next to it, for instance:", "# [store]",
                      f"# url = \"s3://{bucket}/buldoz/{stack}" + (f"?region={region}\"" if region else "\"")]
    for env, values in sorted(toml.get("envs", {}).items()):
        lines += ["", f"[env.{_key(env)}.config]"]
        for k, v in sorted(values.items()):
            lines.append(f"{_key(k)} = {_value(v)}")
    return "\n".join(lines) + "\n"


def _literal(e: Any) -> str | None:
    from .hcl import ast as A

    if isinstance(e, A.TemplateExpr) and e.is_string_literal():
        return e.parts[0].value  # type: ignore[attr-defined,no-any-return]
    return None


# ---------------------------------------------------------------- CONVERSION.md


def render_checklist(report: dict[str, Any], root_label: str) -> str:
    s = report["summary"]
    lines = ["# Conversion checklist", "",
             f"Converted from Terraform by `bdz convert` (source: `{root_label}`). Tick the items as you handle "
             "them, then delete this file. `TODO(bdz convert)` marks each place in the code.", ""]
    resources_ = ", ".join(f"{n} {k}" for k, n in s["resources"].items() if n) or "none"
    data = ", ".join(f"{n} {k}" for k, n in s["data_sources"].items() if n) or "none"
    lines += [f"- Resources: {resources_} (classification; every resource is written on its plain type until "
              "build step C4)", f"- Data sources: {data}", ""]
    human = report["needs_a_human"]
    lines.append(f"## Needs a human ({len(human)})")
    lines.append("")
    for h in human:
        where = f"`{h['origin']}` " if h.get("origin") else ""
        who = f"{h['address']}: " if h.get("address") and not h["message"].startswith(h["address"]) else ""
        lines.append(f"- [ ] {where}{who}{h['message']}")
    diffs = report["behaviour_differences"]
    if diffs:
        lines += ["", "## Behaviour differences", ""]
        for d in diffs:
            lines.append(f"- {d['message']} ({', '.join(d['resources'])})")
    return "\n".join(lines) + "\n"

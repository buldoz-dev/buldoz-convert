"""Names (tf-convert § Addresses and the address map): Buldoz addresses and
keys from Terraform names, Python identifiers, export names.

- **Address names** follow 01's grammar ``[A-Za-z0-9][A-Za-z0-9_.-]*``: the
  Terraform name, a leading ``_`` dropped.
- **Keys** fit 01's key charset ``[A-Za-z0-9_.@+=-]``; other characters
  become ``-``, plus ``-<8 hex of sha256 of the key>`` when two keys of one
  collection give the same slug (the address map's ``key: slug`` rule; the
  generated ``_tf.key`` does the same at synth).
- **Identifiers** are snake_case, unique per scope, never a Python keyword,
  nor a name the generated code itself uses (``config``, ``json``…).
"""

from __future__ import annotations

import builtins
import hashlib
import keyword
import re

__all__ = ["KEY_CHARS", "Scope", "address_name", "camel", "export_name", "identifier", "key_valid", "slug",
           "slug_keys"]

_ADDRESS = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
KEY_CHARS = re.compile(r"^[A-Za-z0-9_.@+=-]+$")
_KEY_OTHER = re.compile(r"[^A-Za-z0-9_.@+=-]")
_EXPORT = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

# Names the generated code binds itself (imports, helpers) or calls: a
# Terraform name equal to one of them gets a trailing underscore.
RESERVED = frozenset({
    "buldoz", "config", "json", "os", "re", "math", "Path", "dataclass", "Any", "export", "Config", "Output",
    "ResourceOptions", "ComponentResource", "CustomTimeouts", "Adopt", "cel", "self", "resource_name", "opts",
    "key", "value", "index", "list", "dict", "str", "int", "float", "bool", "len", "sorted", "range", "zip",
    "enumerate", "min", "max", "sum", "any", "all", "set", "type", "print", "abs", "isinstance", "super", "id",
    "l", "O", "I",  # ambiguous names (E741)
}) | frozenset(n for n in dir(builtins) if not n.startswith("_"))


def address_name(tf_name: str) -> str:
    """A Terraform name as an address segment (01): a leading ``_`` dropped,
    other characters outside the grammar replaced with ``-``."""
    name = tf_name.lstrip("_") or "x"
    name = re.sub(r"[^A-Za-z0-9_.-]", "-", name)
    if not _ADDRESS.match(name):
        name = "x" + name
    return name


def key_valid(key: str) -> bool:
    return bool(KEY_CHARS.match(key))


def slug(key: str) -> str:
    """A for_each key in 01's key charset (collisions not considered)."""
    return _KEY_OTHER.sub("-", key) or "-"


def slug_keys(keys: list[str]) -> dict[str, str]:
    """Each key's address key: itself when it fits, else its slug, with an
    8-hex digest of the original key when two slugs collide."""
    slugs = {k: (k if key_valid(k) else slug(k)) for k in keys}
    counts: dict[str, int] = {}
    for s in slugs.values():
        counts[s] = counts.get(s, 0) + 1
    out = {}
    for k, s in slugs.items():
        if counts[s] > 1 and s != k:
            s = f"{s}-{hashlib.sha256(k.encode('utf-8')).hexdigest()[:8]}"
        out[k] = s
    return out


def _snake(name: str) -> str:
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    name = re.sub(r"[^A-Za-z0-9_]", "_", name).lower()
    return re.sub(r"_+", "_", name)


def identifier(name: str) -> str:
    """A Python identifier for a Terraform name (snake case, a leading ``_``
    dropped, a keyword or reserved name suffixed with ``_``); empty when
    nothing is left."""
    ident = _snake(name).strip("_")
    if not ident:
        return ""
    if ident[0].isdigit():
        ident = "n" + ident
    if keyword.iskeyword(ident) or keyword.issoftkeyword(ident) or ident in RESERVED:
        ident += "_"
    return ident


def camel(name: str) -> str:
    """``queue_alarms`` → ``QueueAlarms`` (a component class name)."""
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", name) if p]
    out = "".join(p[:1].upper() + p[1:] for p in parts) or "Module"
    return "M" + out if out[0].isdigit() else out


def export_name(name: str) -> str:
    """An output name as an export name (01: ``[a-z][a-z0-9_]{0,63}``)."""
    out = _snake(name).strip("_")
    if not out or not out[0].isalpha():
        out = "out_" + out
    out = out[:64]
    return out if _EXPORT.match(out) else "out"


class Scope:
    """Unique Python identifiers in one scope (a module file, a class body)."""

    def __init__(self, taken: set[str] | frozenset[str] = frozenset()):
        self.taken: set[str] = set(taken)

    def add(self, name: str, fallback: str = "x") -> str:
        base = identifier(name) or identifier(fallback) or "x"
        ident = base
        if ident in self.taken:
            ident = base if base.endswith("_") else base + "_"
            n = 2
            while ident in self.taken:
                ident = f"{base}_{n}"
                n += 1
        self.taken.add(ident)
        return ident

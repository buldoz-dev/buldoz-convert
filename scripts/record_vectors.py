"""Record the evaluator's function vectors from Terraform itself.

    uv run python scripts/record_vectors.py [--terraform terraform]

Reads tests/vectors/functions.txt (one expression per line, ``#`` comments)
and writes tests/vectors/functions.json: for each expression, the
``jsonencode()`` of its value as ``terraform console`` prints it, or the
error's summary. Each expression runs in its own console (a non-interactive
console prints only its last result), from tests/vectors/files (the file
functions' fixtures). tf-convert § Partial evaluation names ``tofu console``;
the recording works with either binary, and records which one ran.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "tests" / "vectors"
_SUMMARY = re.compile(r"Error: (.+)")


def record(binary: str, expr: str) -> dict:
    env = {**os.environ, "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1", "NO_COLOR": "1"}
    proc = subprocess.run([binary, "console", "-no-color"], input=f"jsonencode({expr})\n", text=True,
                          capture_output=True, cwd=HERE / "files", env=env, timeout=60)
    out = proc.stdout.strip()
    if proc.returncode == 0 and out.startswith('"'):
        return {"expr": expr, "json": json.loads(out)}
    m = _SUMMARY.search(proc.stderr + proc.stdout)
    return {"expr": expr, "error": m.group(1).strip() if m else (proc.stderr or out).strip()[:200]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--terraform", default="terraform", help="terraform or tofu binary")
    args = parser.parse_args()
    exprs = [line.strip() for line in (HERE / "functions.txt").read_text().splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    version = subprocess.run([args.terraform, "version"], capture_output=True, text=True, check=True).stdout
    with ThreadPoolExecutor(max_workers=8) as pool:
        vectors = list(pool.map(lambda e: record(args.terraform, e), exprs))
    doc = {"recorded_with": version.splitlines()[0], "vectors": vectors}
    (HERE / "functions.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    errors = sum("error" in v for v in vectors)
    print(f"{len(vectors)} vectors ({errors} errors) recorded with {doc['recorded_with']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

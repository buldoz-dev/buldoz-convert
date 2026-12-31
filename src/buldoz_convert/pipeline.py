"""The whole conversion (tf-convert § Pipeline) over a loaded configuration:
classify → lower → print, plus the report. ``bdz convert`` and the tests
call it; writing the files is the caller's (``writer.write``)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .classify import Classifier
from .config import Config
from .lower import Lowered, lower
from .registries import ProviderSchema, Registries
from .report import build_report
from .shapes import Shapes
from .writer import render

__all__ = ["Conversion", "convert"]


@dataclass
class Conversion:
    report: dict[str, Any]
    files: dict[str, str]  # path in the program → text
    lowered: Lowered


def convert(config: Config, registries: Registries, schemas: dict[str, ProviderSchema], kinds: dict[str, str], *,
            root_label: str, stack: str, project: str, map_root: str = "..",
            plain_paths: dict[str, Path] | None = None, plain_sources: set[str] | None = None) -> Conversion:
    """Convert ``config``. ``plain_paths``: the paths of the plain bundles
    given (namespace → directory), for the shapes of plain types and the
    program's ``[registries]``; ``map_root``: the root module seen from the
    program's directory (the address map's ``source.root``);
    ``plain_sources``: providers kept on the plain path (``--plain``)."""
    classifier = Classifier(config, registries, schemas, kinds, plain_sources or set())
    classifier.run()
    plain = {ns: p for ns, p in (plain_paths or {}).items() if ns in registries.bundles}
    shapes = Shapes({ns: registries.bundles[ns] for ns in plain}, dict(schemas))
    lowered = lower(config, classifier, shapes, kinds, stack=stack, project=project, root_label=root_label,
                    plain_bundles=plain, map_root=map_root)
    report = build_report(classifier, root_label)
    return Conversion(report, render(lowered, report, root_label), lowered)

"""Module calls on the SDK's public component API (12 § B5, decided 12-28):
a keyed instance is ``ComponentResource(..., key=)``, a module in
``depends_on`` is the component itself (it stands for its resources), and
the provider a module's resources inherit is ``component.provider_for(ns)``."""

from __future__ import annotations

from pathlib import Path

from buldoz_convert.config import load
from buldoz_convert.pipeline import convert
from buldoz_convert.registries import Registries


def files(tmp_path: Path, root: str, module: str) -> dict[str, str]:
    (tmp_path / "modules" / "m").mkdir(parents=True)
    (tmp_path / "main.tf").write_text(root)
    (tmp_path / "modules" / "m" / "main.tf").write_text(module)
    return convert(load(tmp_path), Registries(), {}, {}, root_label=".", stack="t", project="t").files


MODULE = 'resource "demo_thing" "a" {\n  name = "a"\n}\n'


def test_counted_module_in_depends_on(tmp_path):
    out = files(tmp_path, '''
module "m" {
  source = "./modules/m"
  count  = 2
}
module "one" {
  source = "./modules/m"
}
resource "demo_thing" "after" {
  name       = "after"
  depends_on = [module.m, module.one]
}
''', MODULE)
    main = out["main.py"]
    assert 'M("m", key=str(index)' in main
    assert "depends_on=[*m, one]" in main
    assert "_tf" not in main
    assert 'super().__init__("modules:M", resource_name, None, opts, key=key)' in out["modules/m.py"]


def test_nested_module_inherits_the_components_provider(tmp_path):
    (tmp_path / "modules" / "n").mkdir(parents=True)
    (tmp_path / "modules" / "n" / "main.tf").write_text(MODULE)
    out = files(tmp_path, 'module "m" {\n  source = "./modules/m"\n}\n', MODULE + '''
module "n" {
  source = "../n"
  providers = {
    demo = demo
  }
}
''')
    assert 'opts=ResourceOptions(parent=self, providers=[self.provider_for("tfdemo")])' in out["modules/m.py"]
    assert "_tf" not in out["modules/m.py"]

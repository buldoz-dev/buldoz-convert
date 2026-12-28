"""Converted from Terraform by bdz convert (source: tests/cases/blocks; see tf-address-map.json)."""

from buldoz import Adopt, Config, CustomTimeouts, ResourceOptions, cel
from buldoz.providers import tfdemo

import _tf

config = Config()

# main.tf:18 variable "ports"
ports = config.get_object("ports", [80, 443])

# main.tf:23 variable "extra"
extra = _tf.toset(config.get_object("extra", ["a", "b"]))

# the account of provider demo, filled by bdz import terraform
default_account = config.require("default_account")

# main.tf:14 provider "demo"
demo = tfdemo.Provider("default", region="eu-west-3", account=default_account)

# main.tf:28 demo_thing.web
# TODO(bdz convert): not_in_schema = "dropped": not an argument of demo_thing (recording example/demo 1.0.0)
web = tfdemo.demo_thing(
    "web",
    name="web",
    size=3,
    tags={"Team": "web"},
    rule=[
        {"port": 22, "cidr": "10.0.0.0/8"},
        *[{"port": p_value} for p_key, p_value in _tf.items(ports)],
    ],
    settings={"enabled": True},
    opts=ResourceOptions(
        ignore_changes=["tags"],
        delete_before_replace=True,
        custom_timeouts=CustomTimeouts(create="30m"),
        import_=Adopt("web-1"),
    ),
)

# main.tf:62 demo_thing.copy
copy = {
    key: tfdemo.demo_thing(
        "copy",
        key=_tf.key(key, extra),
        name=f"{web.name}-{key}",
        size=cel("size(rule)", rule=web.rule),
        opts=ResourceOptions(depends_on=[web]),
    )
    for key in extra
}

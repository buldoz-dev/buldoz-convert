"""Terraform module modules/conventions, converted by bdz convert."""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Conventions:
    """The outputs of Terraform module modules/conventions."""

    region: Any
    stack: Any
    tags: Any


def conventions(*, project, stage, owner="dev") -> Conventions:
    """Terraform module modules/conventions (locals and outputs only): its outputs."""
    # modules/conventions/main.tf:15 locals
    region = "eu-west-3"
    stack = f"{project}-{stage}"

    return Conventions(
        region=region,
        stack=stack,
        tags={
            "Project": project,
            "Stage": stage,
            "Owner": f"{owner}+{project}" if owner == "dev" else owner,
        },
    )

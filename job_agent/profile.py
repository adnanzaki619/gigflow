"""Profile and standing answers (YAML). Values of "ask" mean: pause and ask the person."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ASK = "ask"
REQUIRED_SECTIONS = (
    "contact",
    "location",
    "work_authorization",
    "availability",
    "work_preferences",
    "reason_for_leaving",
    "experience",
    "skills",
    "salary",
    "references",
    "how_did_you_hear",
    "voluntary_self_identification",
)
REQUIRED_CONTACT = ("full_name", "first_name", "last_name", "email", "phone")


class ProfileError(Exception):
    pass


class NeedsHuman(Exception):
    """The standing answer is "ask": the agent must pause and ask."""


def load_profile(path: Path) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    validate_profile(data)
    return data


def validate_profile(data: Any) -> None:
    if not isinstance(data, dict):
        raise ProfileError("Profile must be a mapping")
    missing = [s for s in REQUIRED_SECTIONS if s not in data]
    if missing:
        raise ProfileError(f"Profile is missing sections: {', '.join(missing)}")
    contact = data["contact"] or {}
    missing = [k for k in REQUIRED_CONTACT if not contact.get(k)]
    if missing:
        raise ProfileError(f"Profile contact is missing: {', '.join(missing)}")


def get(profile: dict[str, Any], dotted: str) -> Any:
    """Look up `a.b.c`. Raises NeedsHuman for the value "ask", KeyError if absent."""
    node: Any = profile
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            raise KeyError(dotted)
        node = node[part]
    if isinstance(node, str) and node.strip().lower() == ASK:
        raise NeedsHuman(dotted)
    return node


def contact_terms(profile: dict[str, Any]) -> dict[str, str]:
    """Contact values that must never be committed to the public repo."""
    contact = profile.get("contact") or {}
    return {k: str(contact[k]) for k in ("email", "phone", "linkedin") if contact.get(k)}

"""The keyword review comes from the fit analysis, even if no edits survive."""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

PRIORITIES = ("required", "preferred", "unspecified")
STATUS = {
    "D": "Needs confirmation",
    "C": "Supported, missing from resume",
    "B": "Covered in different words",
    "A": "Already covered",
}


class Keyword(NamedTuple):
    item: str
    cls: str
    where: str
    priority: str = "unspecified"


def from_notes(notes: str) -> list[Keyword]:
    """Accept older three-column and handwritten fit tables without guessing priority."""
    match = re.search(r"(?ms)^## Analysis[ \t]*\n.*?(?=^## |\Z)", notes.replace("\r\n", "\n"))
    if not match:
        return []
    rows = []
    cls_col, priority_col = 1, None
    for line in match.group().splitlines():
        if not line.lstrip().startswith("|"):
            continue
        cells = [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        labels = [c.lower() for c in cells]
        if "class" in labels and labels[0].startswith("item"):
            cls_col = labels.index("class")
            priority_col = labels.index("priority") if "priority" in labels else None
            continue
        if len(cells) < 3 or cls_col >= len(cells) or not cells[0]:
            continue
        cls = re.match(r"[ABCD]\b", cells[cls_col].upper())
        if cls:
            priority = labels[priority_col] if priority_col is not None and priority_col < len(cells) else ""
            rows.append(Keyword(cells[0], cls.group(), cells[-1],
                                priority if priority in PRIORITIES else "unspecified"))
    return rows


def coverage(rows: Iterable[Keyword]) -> list[dict[str, str]]:
    """Keep evidence details private. Show unconfirmed items first in each group."""
    return [
        {"item": row.item, "priority": row.priority, "class": row.cls, "status": STATUS[row.cls]}
        for row in sorted(rows, key=lambda r: (PRIORITIES.index(r.priority), tuple(STATUS).index(r.cls)))
    ]


def for_package(package: dict, folder: Path) -> list[dict[str, str]]:
    """Older review packages can still show the fit table without rewriting saved data."""
    if "keywords" in package:
        return package["keywords"]
    try:
        return coverage(from_notes((folder / "notes.md").read_text(encoding="utf-8-sig")))
    except (OSError, UnicodeError):
        return []


def render(rows: list[dict[str, str]]) -> list[str]:
    if not rows:
        return ["Keyword coverage unavailable. Refresh the fit analysis before approval."]
    lines = ["Keyword coverage in the base resume"]
    for priority in PRIORITIES:
        group = [r for r in rows if r["priority"] == priority]
        if group:
            lines += ["", priority.capitalize(), ""]
            lines.extend(f"- {r['item']} ({r['status']})" for r in group)
    if any(row["class"] == "D" for row in rows):
        lines += ["", "Have you used any unconfirmed skills? Share a specific example before approval or leave them out."]
    else:
        lines += ["", "No keywords marked for confirmation."]
    return lines

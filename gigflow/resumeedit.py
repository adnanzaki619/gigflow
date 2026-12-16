"""Apply the changes of a proposal to the text of a resume source file.

Every change gets an `<!-- APP: ... -->` comment on its own line directly above the changed
line (the format of the kit workflow, step 4). Nothing is written here: the caller decides
where the text goes. A change that cannot be applied exactly raises `EditError`, so a resume
is never half changed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

# Comments that belong to the point below them (they travel with it when it moves).
POINT_COMMENTS = ("<!-- source", "<!-- change of", "<!-- APP:")


class EditError(Exception):
    pass


@dataclass(frozen=True)
class Applied:
    text: str
    old_lines: dict[int, int]  # change number -> 1-based line of the changed line in the input text
    new_lines: dict[int, int]  # change number -> 1-based line of the changed line in the output text


def app_comment(change: Mapping[str, Any], verb: str, stamp: str) -> str:
    where = " ".join(str(change.get("where", "")).split()) or "resume"
    keyword = " ".join(str(change.get("keyword", "")).split())
    if change.get("kind") == "move":
        body = f"APP: {where} moves to position {change.get('position')}: {keyword}"
    else:
        body = f"APP: {where}: {keyword}"
    sources = ", ".join(str(s) for s in change.get("sources", []))
    if sources:
        body += f" (sources: {sources})"
    why = " ".join(str(change.get("why", "")).split())
    if why and why.lower() != keyword.lower():
        body += f"; {why.rstrip('.')}"
    body += f", {verb} {stamp}"
    body = re.sub(r"-{2,}", "-", body).replace("<", "(").replace(">", ")")
    return f"<!-- {body} -->"


def _comment_flags(lines: Sequence[str]) -> list[bool]:
    flags, inside = [], False
    for line in lines:
        if inside:
            flags.append(True)
            inside = "-->" not in line
        elif line.lstrip().startswith("<!--"):
            flags.append(True)
            inside = "-->" not in line
        else:
            flags.append(False)
    return flags


def _first_entry(rows: list[list[Any]]) -> tuple[int, int]:
    """Index of the heading of the first entry under Experience, and the index after its last line."""
    flags = _comment_flags([r[0] for r in rows])
    start = None
    in_experience = False
    for i, (row, is_comment) in enumerate(zip(rows, flags)):
        if is_comment:
            continue
        line = row[0]
        if line.startswith("## "):
            if start is not None:
                return start, i
            in_experience = line.strip().lower() == "## experience"
        elif line.startswith("### ") and in_experience:
            if start is not None:
                return start, i
            start = i
    if start is None:
        raise EditError("No entry under Experience in the resume.")
    return start, len(rows)


def _points(rows: list[list[Any]], start: int, end: int) -> list[int]:
    flags = _comment_flags([r[0] for r in rows])
    return [i for i in range(start + 1, end) if not flags[i] and rows[i][0].startswith("- ")]


def _group_start(rows: list[list[Any]], index: int, heading: int) -> int:
    j = index
    while j - 1 > heading and rows[j - 1][0].strip().endswith("-->") and rows[j - 1][0].lstrip().startswith(POINT_COMMENTS):
        j -= 1
    return j


def apply_changes(
    text: str,
    changes: Sequence[tuple[int, Mapping[str, Any]]],
    *,
    stamp: str,
    verb: str = "approved",
) -> Applied:
    """Apply `(number, change)` pairs in order. `change` has the keys of a proposal.json change."""
    newline = "\r\n" if "\r\n" in text else "\n"
    # a row is [text, number of the change that put it there (comment rows only), index in the input]
    rows: list[list[Any]] = [[line, None, i] for i, line in enumerate(text.replace("\r\n", "\n").split("\n"))]
    old_lines: dict[int, int] = {}

    for number, change in changes:
        kind, now = change.get("kind"), str(change.get("now", ""))
        if not now:
            raise EditError(f"Change {number}: the 'Now' text is empty.")
        comment = [app_comment(change, verb, stamp), number, None]
        flags = _comment_flags([r[0] for r in rows])
        if kind == "replace":
            new = str(change.get("new", ""))
            hits = [i for i, r in enumerate(rows) if not flags[i] and now in r[0]]
            total = sum(rows[i][0].count(now) for i in hits)
            if total != 1:
                raise EditError(
                    f"Change {number}: the 'Now' text occurs {total} times in resume.md (it must occur once). "
                    "Was it applied before, or was resume.md changed?"
                )
            i = hits[0]
            rows[i][0] = rows[i][0].replace(now, new, 1)
            old_lines[number] = rows[i][2] + 1
            rows.insert(i, comment)
        elif kind == "move":
            heading, end = _first_entry(rows)
            points = _points(rows, heading, end)
            found = [i for i in points if rows[i][0][2:].strip() == now]
            if len(found) != 1:
                raise EditError(f"Change {number}: the point to move is not in the first job of resume.md.")
            i = found[0]
            position = int(change.get("position", 0))
            if not 1 <= position <= len(points):
                raise EditError(f"Change {number}: position {position} is not from 1 to {len(points)}.")
            old_lines[number] = rows[i][2] + 1
            start = _group_start(rows, i, heading)
            group = rows[start : i + 1]
            del rows[start : i + 1]
            heading, end = _first_entry(rows)
            remaining = _points(rows, heading, end)
            if position - 1 < len(remaining):
                at = _group_start(rows, remaining[position - 1], heading)
            else:
                at = (remaining[-1] if remaining else heading) + 1
            rows[at:at] = [*group[:-1], comment, group[-1]]
        else:
            raise EditError(f"Change {number}: unknown kind {kind!r}.")

    new_lines = {r[1]: i + 2 for i, r in enumerate(rows) if r[1] is not None}
    return Applied(newline.join(r[0] for r in rows), old_lines, new_lines)

"""Grounding suite (no model call): is every change and every drafted answer of a saved package backed by the kit?

For each saved package (`review1.json`, `answers.json`, or a `review1.json` that carries answer rows) the suite
re-checks, from the files alone and independent of the run that made the package:

* the item cites at least one source id;
* every cited id exists (kit ids, `WR8` / `WR9:<date>`, `BANK<n>`, `BASE`, `POST`, `PROPOSAL`);
* every number of the new text appears in a cited source (for a change also in the text it replaces: a number
  that is kept is not a new claim);
* a new text is not backed by the base resume alone.

A package listed with `"planted": N` holds N faults put there on purpose: the suite must catch them. They are
reported as the detection rate and are not part of the pass rate.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import formanswers, propose
from .dataset import Dataset, PackageRef

DRAFT_SOURCES = ("draft", "bank")  # answer rows that a person or a model wrote; "standing" rows come from the profile
LIMIT = re.compile(r"(?i)\b(\d+)\s*(?:to|-)\s*(\d+)\s+sentences")


@dataclass(frozen=True)
class Item:
    package: str
    ref: str  # "change 2", "answer 5"
    kind: str  # change | answer
    ok: bool
    problems: tuple[str, ...] = ()
    planted: bool = False


@dataclass
class GroundingResult:
    items: list[Item] = field(default_factory=list)
    packages: int = 0
    planted_expected: int = 0

    @property
    def real(self) -> list[Item]:
        return [i for i in self.items if not i.planted]

    @property
    def failing(self) -> list[Item]:
        return [i for i in self.real if not i.ok]

    @property
    def planted_caught(self) -> int:
        return sum(1 for i in self.items if i.planted and not i.ok)

    def metrics(self) -> dict[str, float]:
        real = self.real
        m = {"items": float(len(real)), "passed": float(sum(1 for i in real if i.ok)),
             "pass_rate": (sum(1 for i in real if i.ok) / len(real)) if real else 1.0}
        if self.planted_expected:
            m["planted_caught"] = min(self.planted_caught, self.planted_expected) / self.planted_expected
        return m


class Sources:
    """The ids of the kit and what stands behind each of them, for one dataset."""

    def __init__(self, ds: Dataset):
        kit = ds.kit_dir
        points = _text(kit / "POINT-LIBRARY.md")
        facts = _text(kit / "FACT-BANK.md")
        self.kit = propose.kit_sources(points, facts)
        self.rules = formanswers.writing_rule_sources(_text(kit / "WRITING-RULES.md"))
        self.bank = {f"bank{r['id']}": f"{r['question']}\n{r['answer']}" for r in ds.bank}
        self.ds = ds

    def table(self, *, answers: bool, posting: str, base: str, proposal: str) -> dict[str, str]:
        """Lower-case id -> text. A change may cite BASE only to move a point; an answer may quote the base resume."""
        out = {k.lower(): s.text for k, s in self.kit.items()}
        out.update({k.lower(): s.text for k, s in self.rules.items()})
        out.update(self.bank)
        out["base"] = base if answers else ""
        out["post"] = posting
        out["proposal"] = proposal
        return out


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace") if path.is_file() else ""
    except OSError:
        return ""


def _norm(raw: Any) -> str:
    return formanswers.norm_source(str(raw)).lower()


def _stray(new: str, texts: list[str], extra: str = "") -> list[str]:
    allowed: set[str] = set(propose._numbers(extra))
    for t in texts:
        allowed |= propose._numbers(t)
    return sorted(propose._numbers(new) - allowed)


def check_change(change: dict[str, Any], table: dict[str, str]) -> list[str]:
    problems: list[str] = []
    raw_ids = [s for s in change.get("sources", []) if str(s).strip()]
    ids = [_norm(s) for s in raw_ids]
    if not ids:
        return ["no source id"]
    unknown = [str(s) for s, i in zip(raw_ids, ids) if i not in table]
    if unknown:
        problems.append(f"source id not in the kit: {', '.join(unknown)}")
    if change.get("kind", "replace") == "replace" and change.get("new"):
        known = [i for i in ids if i in table]
        if known and all(i == "base" for i in known):
            problems.append("a new text is backed by the base resume alone")
        stray = _stray(str(change["new"]), [table[i] for i in known], str(change.get("now", "")))
        if stray:
            problems.append(f"number not in the cited sources: {', '.join(stray)}")
    return problems


def check_answer(row: dict[str, Any], table: dict[str, str]) -> list[str]:
    problems: list[str] = []
    raw_ids = [s for s in row.get("source_ids", []) if str(s).strip()]
    ids = [_norm(s) for s in raw_ids]
    if not ids:
        return ["no source id"]
    unknown = [str(s) for s, i in zip(raw_ids, ids) if i not in table]
    if unknown:
        problems.append(f"source id not in the kit: {', '.join(unknown)}")
    known = [i for i in ids if i in table]
    label = str(row.get("field", "")) + " " + str(row.get("note", ""))
    limits = LIMIT.search(label)
    allowed_extra = limits.group(0) if limits else ""
    stray = _stray(str(row.get("answer", "")), [table[i] for i in known], allowed_extra)
    if stray:
        problems.append(f"number not in the cited sources: {', '.join(stray)}")
    return problems


def _answer_rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    rows = data.get("answers") if isinstance(data.get("answers"), list) else data.get("fields")
    return [r for r in (rows or []) if isinstance(r, dict)]


def audit(data: dict[str, Any], package: str, src: Sources, *, posting: str, planted: bool = False) -> list[Item]:
    variant = str(data.get("variant", ""))
    base = ""
    if variant:
        base = propose.strip_resume(_text(src.ds.root / "resumes" / "src" / f"{variant}.md"))
    changes = [c for c in data.get("changes", []) if isinstance(c, dict)]
    proposal = "\n".join(str(c.get("new", "")) for c in changes)
    items: list[Item] = []
    change_table = src.table(answers=False, posting=posting, base=base, proposal=proposal)
    for n, c in enumerate(changes, 1):
        problems = check_change(c, change_table)
        items.append(Item(package, f"change {c.get('n', n)}", "change", not problems, tuple(problems), planted))
    answer_table = src.table(answers=True, posting=posting, base=base, proposal=proposal)
    for n, r in enumerate(_answer_rows(data), 1):
        if str(r.get("source", "")) not in DRAFT_SOURCES or not str(r.get("answer", "")).strip():
            continue
        problems = check_answer(r, answer_table)
        items.append(Item(package, f"answer {r.get('n', n)}", "answer", not problems, tuple(problems), planted))
    return items


def run(ds: Dataset) -> GroundingResult:
    src = Sources(ds)
    result = GroundingResult()
    postings = {j.id: j.posting for j in ds.jobs}
    for ref in ds.packages:
        data = _load(ref)
        job = str(data.get("job", ""))
        posting = postings.get(job) or _text(ref.path.parent / "posting.md")
        name = f"{ref.path.parent.name}/{ref.path.name}"
        result.items += audit(data, name, src, posting=posting, planted=ref.planted > 0)
        result.packages += 1
        result.planted_expected += ref.planted
    return result


def _load(ref: PackageRef) -> dict[str, Any]:
    try:
        data = json.loads(ref.path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as e:
        raise ValueError(f"{ref.path}: {e}") from None
    if not isinstance(data, dict):
        raise ValueError(f"{ref.path}: not a package")
    return data

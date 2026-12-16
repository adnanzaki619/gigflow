"""Eval datasets: a folder with an `eval.json` (labels) next to or pointing at a workspace with a kit.

`eval.json` (paths are relative to the folder of the file, or absolute):

    {
      "name": "sample",
      "root": "workspace",                      # has applications/ (the kit) and resumes/src/
      "bank": [{"id": 1, "question": "...", "answer": "..."}],     # or "bank_db": path of the sqlite file
      "thresholds": {"grounding.pass_rate": 1.0},                   # CI gate: metric -> minimum
      "jobs": [{
        "id": "a-job", "posting": "postings/a-job.md",
        "notes": "path of a notes.md",          # or "targets": [...]: the analysis items that the proposal query adds
        "fit": "high", "variant": "android", "eligible": true,        # the human labels
        "relevant": [{"id": "R13"}, {"id": "PL1", "contains": "design reviews"}],   # kit entries he used
        "stub_reply": {...}                     # public sets only: what the stub brain answers to the fit prompt
      }],
      "packages": ["packages/a.json", {"file": "packages/bad.json", "planted": 2}],
      "package_globs": ["jobs/*/review1.json"]  # saved packages, found by pattern
    }

A private dataset points `root`, `posting` and `notes` at the private workspace: nothing is copied.
"""

from __future__ import annotations

import glob
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import propose


class DatasetError(Exception):
    pass


@dataclass(frozen=True)
class Spec:
    """A kit entry that a human used: an id, and optionally a text that the entry contains."""

    id: str
    contains: str = ""

    def label(self) -> str:
        return f"{self.id}~{self.contains}" if self.contains else self.id


@dataclass(frozen=True)
class Job:
    id: str
    posting: str
    targets: tuple[str, ...] = ()
    fit: str = ""
    variant: str = ""
    eligible: bool | None = None
    relevant: tuple[Spec, ...] = ()
    stub_reply: dict[str, Any] | None = None


@dataclass(frozen=True)
class PackageRef:
    path: Path
    planted: int = 0  # number of faults that were put into the file on purpose: the grounding suite must catch them


@dataclass(frozen=True)
class Dataset:
    name: str
    path: Path
    root: Path
    jobs: tuple[Job, ...]
    packages: tuple[PackageRef, ...]
    bank: tuple[dict[str, Any], ...] = ()
    thresholds: dict[str, float] = field(default_factory=dict)
    description: str = ""

    @property
    def kit_dir(self) -> Path:
        return self.root / "applications"


def _path(base: Path, raw: str) -> Path:
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (base / p).resolve()


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as e:
        raise DatasetError(f"Could not read {path}: {e}") from None


def _bank_from_db(path: Path) -> list[dict[str, Any]]:
    try:
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            return [{"id": r[0], "question": r[1], "answer": r[2]}
                    for r in conn.execute("SELECT id, question, answer FROM answers ORDER BY id")]
        finally:
            conn.close()
    except sqlite3.Error as e:
        raise DatasetError(f"Could not read the answer bank {path}: {e}") from None


def _spec(raw: Any) -> Spec:
    if isinstance(raw, str):
        return Spec(raw)
    if isinstance(raw, dict) and isinstance(raw.get("id"), str):
        return Spec(raw["id"], str(raw.get("contains", "")))
    raise DatasetError(f"A 'relevant' entry needs an id: {raw!r}")


def _job(base: Path, raw: dict[str, Any]) -> Job:
    if not isinstance(raw, dict) or not raw.get("id"):
        raise DatasetError(f"A job needs an id: {raw!r}")
    job_id = str(raw["id"])
    if "posting" not in raw:
        raise DatasetError(f"Job {job_id}: no 'posting'")
    posting = _read(_path(base, str(raw["posting"])))
    targets = [str(t) for t in raw.get("targets", [])]
    if not targets and raw.get("notes"):
        try:
            targets = [t[0] for t in propose.parse_analysis(_read(_path(base, str(raw["notes"])))).targets]
        except propose.ProposeError as e:
            raise DatasetError(f"Job {job_id}: {e}") from None
    eligible = raw.get("eligible")
    return Job(
        id=job_id, posting=posting, targets=tuple(targets),
        fit=str(raw.get("fit", "")).lower(), variant=str(raw.get("variant", "")).lower(),
        eligible=eligible if isinstance(eligible, bool) else None,
        relevant=tuple(_spec(r) for r in raw.get("relevant", [])),
        stub_reply=raw.get("stub_reply"),
    )


def load(path: Path | str) -> Dataset:
    path = Path(path)
    file = path / "eval.json" if path.is_dir() else path
    if not file.is_file():
        raise DatasetError(f"No eval.json at {path}")
    base = file.parent.resolve()
    try:
        raw = json.loads(_read(file))
    except json.JSONDecodeError as e:
        raise DatasetError(f"{file} is not valid JSON: {e}") from None
    if not isinstance(raw, dict):
        raise DatasetError(f"{file}: the top level must be an object")
    root = _path(base, str(raw.get("root", ".")))
    if not (root / "applications").is_dir():
        raise DatasetError(f"{file}: root {root} has no 'applications' folder (the kit)")
    bank = list(raw.get("bank", []))
    if raw.get("bank_db"):
        bank = _bank_from_db(_path(base, str(raw["bank_db"])))
    packages: list[PackageRef] = []
    for entry in raw.get("packages", []):
        item = {"file": entry} if isinstance(entry, str) else dict(entry)
        packages.append(PackageRef(_path(base, str(item["file"])), int(item.get("planted", 0))))
    for pattern in raw.get("package_globs", []):
        full = str(_path(base, pattern)) if not Path(pattern).is_absolute() else pattern
        packages.extend(PackageRef(Path(p)) for p in sorted(glob.glob(full)))
    missing = [p.path for p in packages if not p.path.is_file()]
    if missing:
        raise DatasetError(f"Package file not found: {missing[0]}")
    thresholds = {str(k): float(v) for k, v in dict(raw.get("thresholds", {})).items()}
    return Dataset(
        name=str(raw.get("name", base.name)), path=file, root=root,
        jobs=tuple(_job(base, j) for j in raw.get("jobs", [])), packages=tuple(packages),
        bank=tuple(bank), thresholds=thresholds, description=str(raw.get("description", "")),
    )

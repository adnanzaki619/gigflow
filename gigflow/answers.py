"""Answer bank: approved answers to application questions, reused first when drafting."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .db import add_event

# Labels that are profile fields, not questions for the answer bank.
PROFILE_LABELS = {
    "name",
    "full name",
    "email",
    "phone",
    "linkedin",
    "linkedin profile",
    "github",
    "form page",
    "resume",
    "resume (file)",
    "cover letter",
    "cover letter (file)",
    "cover letter (file, optional)",
}

_TRAILING_NOTE = re.compile(r"^(?P<answer>[^(]{1,20}?)\s+\((?P<note>.*)\)$")


@dataclass(frozen=True)
class Answer:
    question: str
    answer: str
    note: str = ""


def parse_answers_text(text: str) -> list[Answer]:
    """Parse an answers file: a header block, then blocks of `question line` + answer lines.

    Blocks are separated by blank lines. A line wholly in parentheses is a note. A one-line
    answer that ends in "(...)" keeps the parenthesis as its note. Profile fields and blocks
    without an answer are skipped.
    """
    blocks = [b for b in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()) if b.strip()]
    result: list[Answer] = []
    for block in blocks[1:]:  # the first block is the file header
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        if len(lines) < 2:
            continue
        question = lines[0][:-1].strip() if lines[0].endswith(":") else lines[0]
        if question.lower() in PROFILE_LABELS:
            continue
        notes, body = [], []
        for ln in lines[1:]:
            (notes if ln.startswith("(") and ln.endswith(")") else body).append(ln)
        notes = [n[1:-1] for n in notes]
        if not body:
            continue
        answer = "\n".join(body)
        if len(body) == 1:
            m = _TRAILING_NOTE.match(answer)
            if m:
                answer = m.group("answer")
                notes.append(m.group("note"))
        result.append(Answer(question, answer, "; ".join(notes)))
    return result


def add_answer(
    conn: sqlite3.Connection,
    answer: Answer,
    approved_on: str,
    source_application_id: str | None = None,
) -> bool:
    """Insert one approved answer. Returns False if it is already in the bank."""
    cur = conn.execute(
        """INSERT OR IGNORE INTO answers (question, answer, note, source_application_id, approved_on)
           VALUES (?, ?, ?, ?, ?)""",
        (answer.question, answer.answer, answer.note, source_application_id, approved_on),
    )
    return cur.rowcount == 1


def seed_from_file(
    conn: sqlite3.Connection, path: Path, approved_on: str, source_application_id: str | None = None
) -> int:
    answers = parse_answers_text(Path(path).read_text(encoding="utf-8"))
    added = 0
    with conn:
        for a in answers:
            added += add_answer(conn, a, approved_on, source_application_id)
        add_event(conn, source_application_id, "answers seeded", f"{added} of {len(answers)} from {Path(path).name}")
    return added


def find(conn: sqlite3.Connection, words: str, limit: int = 5) -> list[sqlite3.Row]:
    """Naive retrieval: answers whose question shares the most words with `words`."""
    terms = {w for w in re.findall(r"[a-z0-9]+", words.lower()) if len(w) > 2}
    rows = conn.execute("SELECT * FROM answers").fetchall()

    def score(row: sqlite3.Row) -> int:
        return len(terms & set(re.findall(r"[a-z0-9]+", row["question"].lower())))

    ranked = sorted((r for r in rows if score(r) > 0), key=score, reverse=True)
    return ranked[:limit]

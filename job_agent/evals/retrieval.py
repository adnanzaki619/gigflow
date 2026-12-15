"""Retrieval suite (no model call): recall of the kit entries that a human used, per job, retrieval against the whole kit.

The query is the one `propose` builds: the post plus the items of the analysis. A labelled entry is `{"id": "R13"}`
(any entry with this source id) or `{"id": "PL1", "contains": "design reviews"}` (an entry of this id whose text
contains the words). A label that matches no entry of the kit is reported as unresolved and left out of the
denominator, so a stale label cannot lower or raise a number silently.

Settings measured (k = entries):
  * `whole kit`: the baseline before retrieval, every entry is in the prompt;
  * `bm25`, `trigram`, `hybrid` at k = 40: what each ranker finds alone (search hits only);
  * `hybrid` at k = 10, 20, 40: how recall grows with k (search hits only);
  * `hybrid + always-on`: what the prompt really holds at k = 40 (hits plus the entries that are always shown).

With an embedder (`--embedder`), settings of the dense ranker are added: `dense` alone, and `all` (BM25 + 3-gram +
dense, one reciprocal rank fusion), at the same k, to compare with `hybrid` (BM25 + 3-gram) on the same labels.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .. import propose, rag
from .dataset import Dataset, Job, Spec

K = propose.PROPOSE_K
SETTINGS: tuple[tuple[str, str, int, bool], ...] = (
    # label, method, k, with the always-on entries
    ("bm25 k40", "bm25", K, False),
    ("trigram k40", "trigram", K, False),
    ("hybrid k10", "hybrid", 10, False),
    ("hybrid k20", "hybrid", 20, False),
    ("hybrid k40", "hybrid", K, False),
    ("hybrid k40 + always-on (the prompt)", "hybrid", K, True),
)
DENSE_SETTINGS: tuple[tuple[str, str, int, bool], ...] = (
    ("dense k40", "dense", K, False),
    ("all k10", "all", 10, False),
    ("all k20", "all", 20, False),
    ("all k40", "all", K, False),
    ("all k40 + always-on (the prompt)", "all", K, True),
)
PROMPT_SETTING = SETTINGS[-1][0]
PROMPT_DENSE_SETTING = DENSE_SETTINGS[-1][0]
WHOLE = "whole kit (baseline)"


def build_index(ds: Dataset, embedder: Any = None) -> rag.Index:
    kit = ds.kit_dir
    chunks = (rag.chunk_fact_bank(rag._read_kit(kit / rag.FACT_BANK))
              + rag.chunk_point_library(rag._read_kit(kit / rag.POINT_LIBRARY))
              + rag.chunk_bank(list(ds.bank)))
    return rag.Index.build(chunks, {}, embedder)


def query_for(job: Job) -> str:
    """The query of `propose`: the post, then the analysis items."""
    return job.posting + "\n" + "\n".join(job.targets)


def resolve(spec: Spec, chunks: list[rag.Chunk]) -> set[str]:
    """Keys of the kit entries that a label means."""
    want = propose.norm_id(spec.id)
    needle = spec.contains.lower()
    return {c.key for c in chunks if propose.norm_id(c.id) == want and needle in c.text.lower()}


@dataclass
class JobRecall:
    job: str
    resolved: int = 0
    unresolved: list[str] = field(default_factory=list)
    found: dict[str, int] = field(default_factory=dict)  # setting -> labelled entries found
    missed: dict[str, list[str]] = field(default_factory=dict)  # setting -> labels not found
    chars: dict[str, int] = field(default_factory=dict)  # setting -> characters of kit entries in the prompt


@dataclass
class RetrievalResult:
    kit_chars: int = 0
    kit_entries: int = 0
    jobs: list[JobRecall] = field(default_factory=list)
    embedder: str = ""  # name of the embedder of the dense settings; empty when they were not run

    def pooled(self, setting: str) -> float:
        total = sum(j.resolved for j in self.jobs)
        return sum(j.found.get(setting, 0) for j in self.jobs) / total if total else 0.0

    def share(self, setting: str) -> float:
        """Share of the whole kit (characters) that the setting puts into the prompt, mean over the jobs."""
        if not self.jobs or not self.kit_chars:
            return 0.0
        return sum(j.chars.get(setting, 0) for j in self.jobs) / len(self.jobs) / self.kit_chars

    def settings(self) -> list[str]:
        return [WHOLE] + [s[0] for s in SETTINGS] + ([s[0] for s in DENSE_SETTINGS] if self.embedder else [])

    def metrics(self) -> dict[str, float]:
        m = {"labels": float(sum(j.resolved for j in self.jobs)),
             "unresolved": float(sum(len(j.unresolved) for j in self.jobs)),
             "recall_whole": self.pooled(WHOLE),
             "recall_hybrid_k10": self.pooled("hybrid k10"), "recall_hybrid_k20": self.pooled("hybrid k20"),
             "recall_hybrid_k40": self.pooled("hybrid k40"), "recall_bm25_k40": self.pooled("bm25 k40"),
             "recall_trigram_k40": self.pooled("trigram k40"),
             "recall_shown": self.pooled(PROMPT_SETTING), "kit_share_shown": self.share(PROMPT_SETTING)}
        if self.embedder:
            m.update({"recall_dense_k40": self.pooled("dense k40"), "recall_all_k10": self.pooled("all k10"),
                      "recall_all_k20": self.pooled("all k20"), "recall_all_k40": self.pooled("all k40"),
                      "recall_all_shown": self.pooled(PROMPT_DENSE_SETTING),
                      "kit_share_all_shown": self.share(PROMPT_DENSE_SETTING)})
        return m


def _kit_chars(chunks: list[rag.Chunk]) -> int:
    return sum(len(c.shown()) for c in chunks if c.source != "answer-bank")


def run(ds: Dataset, embedder: Any = None) -> RetrievalResult:
    index = build_index(ds, embedder)
    chunks = index.chunks
    by_key = {c.key: c for c in chunks}
    always = [c for c in chunks if c.always]
    result = RetrievalResult(kit_chars=_kit_chars(chunks), kit_entries=sum(1 for c in chunks if c.source != "answer-bank"),
                             embedder=embedder.name if embedder is not None else "")
    settings = SETTINGS + (DENSE_SETTINGS if embedder is not None else ())
    for job in ds.jobs:
        if not job.relevant:
            continue
        rec = JobRecall(job.id)
        labels: list[tuple[Spec, set[str]]] = []
        for spec in job.relevant:
            keys = resolve(spec, chunks)
            if keys:
                labels.append((spec, keys))
            else:
                rec.unresolved.append(spec.label())
        rec.resolved = len(labels)

        def score(setting: str, shown: set[str], size: int) -> None:
            rec.found[setting] = sum(1 for _, keys in labels if keys & shown)
            rec.missed[setting] = [s.label() for s, keys in labels if not keys & shown]
            rec.chars[setting] = size

        everything = {c.key for c in chunks if c.source != "answer-bank"}
        score(WHOLE, everything, result.kit_chars)
        query = query_for(job)
        for label, method, k, with_always in settings:
            hits = [c for c, _ in index.search([(query, k)], k_total=k, method=method)]
            shown = {c.key: c for c in hits}
            if with_always:
                shown.update({c.key: c for c in always})
            kit_shown = [by_key[key] for key in shown if by_key[key].source != "answer-bank"]
            score(label, set(shown), _kit_chars(kit_shown))
        result.jobs.append(rec)
    return result

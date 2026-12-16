"""Retrieval over the kit: chunks with source ids, a BM25 index (plus a character n-gram ranker), top-k search.

The kit (fact bank, point library) and the answer bank are cut into entries. Every entry keeps the source id
that the checks of `propose` and `formanswers` already know (A1-05, R13, PL1, C:Kotlin, BANK12, ...), so a
claim that cites an entry can still be checked in Python against the whole kit.

Method, all local and without a network call:

* BM25 (Okapi, k1 = 1.5, b = 0.75) over lower-cased, lightly stemmed words.
* A second ranker over character 3-grams (TF-IDF cosine). It catches word forms that the stemmer does not
  ("refactoring" and "refactor", "Kotlin" and "Kotlin-based").
* The rankers are fused with reciprocal rank fusion. A query is a list of short queries (one per line of
  the post, one per question): the scores of the single queries are summed.
* Optional third ranker, dense: local sentence embeddings (`embed.py`, a light ONNX model, no torch). The query is cut
  into short pieces (one per line or sentence of the post); a chunk scores the best cosine over the pieces. It joins
  the other two in the same reciprocal rank fusion. Without the model (package or files missing) the index has no
  vectors and everything works as before with BM25 + 3-gram.

The index is a JSON file in the private data folder. It stores the hashes of the kit files and of the
answer bank; when one of them changes, the next use rebuilds it.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

INDEX_VERSION = 5  # change it when the chunker or the index format changes: old files are rebuilt
INDEX_NAME = "rag-index.json"
FACT_BANK = "FACT-BANK.md"
POINT_LIBRARY = "POINT-LIBRARY.md"
KIT_KINDS = frozenset({"fact", "example", "keyword", "claim", "reserve", "job", "skill", "gap"})  # not the answer bank

K1, B = 1.5, 0.75
RRF_K = 10  # reciprocal rank fusion constant: small, because the lists are short

STOP = frozenset(
    "a an and are as at be by for from has have in is it its of on or that the their this to was were will with "
    "you your we our us who what which when where how not but if than then them they he she his her i my me can "
    "may must should would could all any each other such some more most also into about over per".split()
)
_WORD = re.compile(r"[a-z0-9]+(?:[+#]+)?")


# --- chunks -------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Chunk:
    id: str  # the source id of the kit: "A1-05", "R13", "PL1", "FB-B", "C:Kotlin", "BANK12"
    kind: str  # fact | claim | reserve | job | skill | example | keyword | gap | bank | guide
    source: str  # fact-bank, point-library or answer-bank
    pos: int  # position in the source, for the order in a prompt
    text: str  # what the prompt shows
    title: str = ""  # heading the entry sits under: searched, not shown
    always: bool = False  # always handed to the model: the how-to-use text, the gaps of each track and the claims-and-limits table (short; a limit must not be missed)

    @property
    def key(self) -> str:
        return f"{self.id}#{self.pos}"

    @property
    def search_text(self) -> str:
        return f"{self.title} {self.text}" if self.title else self.text

    def shown(self) -> str:
        """The entry as the prompt shows it. A row of part A carries its id in its first cell; the others get it in front."""
        if self.kind in ("guide", "fact"):
            return self.text
        return f"[{self.id}] {self.text}"


def _lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _sections(text: str, level: str) -> list[tuple[str, list[str]]]:
    """Split on headings that start with `level` (for example "## "). The first part has the title ''."""
    parts: list[tuple[str, list[str]]] = [("", [])]
    for line in _lines(text):
        if line.startswith(level) and not line.startswith(level + "#"):
            parts.append((line[len(level):].strip(), [line]))
        else:
            parts[-1][1].append(line)
    return parts


def _table_rows(lines: Iterable[str]) -> list[list[str]]:
    rows = []
    for line in lines:
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells and not set("".join(cells)) <= set("-: "):
            rows.append(cells)
    return rows


def _bullets(lines: Iterable[str]) -> list[str]:
    """Text of each `- ` item, with its continuation lines."""
    items: list[list[str]] = []
    for line in lines:
        if line.startswith("- "):
            items.append([line[2:].strip()])
        elif items and line.strip() and not line.startswith(("#", "|")):
            items[-1].append(line.strip())
        elif not line.strip():
            continue
    return [" ".join(i) for i in items]


def chunk_fact_bank(text: str) -> list[Chunk]:
    """Rows of part A (id A1-05), items of part B (FB-B), rows of part C (C:keyword), items of part D (FB-D)."""
    chunks: list[Chunk] = []
    pos = 0

    def add(*a: Any, **kw: Any) -> None:
        nonlocal pos
        chunks.append(Chunk(*a, pos=pos, source="fact-bank", **kw))
        pos += 1

    for title, lines in _sections(text, "## "):
        head = title.lower()
        if not title:
            body = "\n".join(lines).strip()
            if body:
                add("FB-USE", "guide", text=body, always=False)
        elif head.startswith("how to use"):
            add("FB-USE", "guide", text="\n".join(lines).strip(), always=True)
        elif head.startswith("part a"):
            for topic, sub in _sections("\n".join(lines), "### "):
                for cells in _table_rows(sub):
                    if re.fullmatch(r"[A-Z]\d+-\d+", cells[0]):
                        row = "| " + " | ".join(cells) + " |"
                        add(cells[0], "fact", text=row, title=topic)
        elif head.startswith("part b"):
            for item in _bullets(lines):
                add("FB-B", "example", text=item, title="product work that he can name as an example")
        elif head.startswith("part c"):
            group = ""
            header: list[str] = []
            for line in lines:
                if line.startswith("#### "):
                    group = line[5:].strip()
                    continue
                if not line.startswith("|"):
                    continue
                cells = [c.strip() for c in line.strip().strip("|").split("|")]
                if set("".join(cells)) <= set("-: "):
                    continue
                if cells[0] == "Keyword":
                    header = cells
                    continue
                if header and len(cells) == len(header):
                    shown = "; ".join(f"{h}: {c}" for h, c in zip(header, cells) if c)
                    add(f"C:{cells[0]}", "keyword", text=shown, title=group)
        elif head.startswith("part d"):
            for track, sub in _sections("\n".join(lines), "### "):
                for item in _bullets(sub):
                    add("FB-D", "gap", text=f"({track} track) {item}", title="gaps to know", always=True)
    return chunks


def chunk_point_library(text: str) -> list[Chunk]:
    """Rows of part 1 (PL1), reserve texts (R13), earlier jobs (PL3) and Skills items (PL4)."""
    chunks: list[Chunk] = []
    pos = 0
    guide: list[str] = []

    def add(*a: Any, **kw: Any) -> None:
        nonlocal pos
        chunks.append(Chunk(*a, pos=pos, source="point-library", **kw))
        pos += 1

    for title, lines in _sections(text, "## "):
        head = title.lower()
        if not head.startswith("part 1") and not head.startswith("part 5"):
            # The text of the file and the introduction of each part: sentences, not entries.
            guide.append("\n".join(ln for ln in lines if ln.strip() and not ln.startswith(("-", "|", "#"))).strip())
        if head.startswith("part 1"):
            for cells in _table_rows(lines)[1:]:
                add("PL1", "claim", text="| " + " | ".join(cells) + " |", title="claims and limits", always=True)
        elif head.startswith("part 2"):
            for sub_title, sub in _sections("\n".join(lines), "### "):
                m = re.match(r"(R\d+)\.", sub_title)
                if m:
                    add(m.group(1), "reserve", text="\n".join(sub).strip())
        elif head.startswith("part 3"):
            for item in _bullets(lines):
                add("PL3", "job", text=item, title="earlier jobs and projects")
        elif head.startswith("part 4"):
            for item in _bullets(lines):
                add("PL4", "skill", text=item, title="items for the Skills lines")
    guide_text = "\n".join(g for g in guide if g)
    if guide_text:
        chunks.insert(0, Chunk("PL-USE", "guide", "point-library", -1, guide_text, always=True))
    return chunks


def chunk_bank(rows: Iterable[sqlite3.Row | tuple[Any, ...] | dict[str, Any]]) -> list[Chunk]:
    """Approved answers of the answer bank, id BANK<number>."""
    chunks = []
    for r in rows:
        get = (lambda k, r=r: r[k])
        chunks.append(Chunk(f"BANK{get('id')}", "bank", "answer-bank", int(get("id")),
                            f"Question: {get('question')}\nApproved answer: {get('answer')}"))
    return chunks


# --- words --------------------------------------------------------------------------------------

def stem(word: str) -> str:
    """A light suffix stripper: plural, -ing, -ed, -ion, a final e. Not a full stemmer: the 3-gram ranker covers the rest."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    for suffix, minimum in (("ing", 6), ("ed", 5), ("ion", 6), ("s", 4)):
        if word.endswith(suffix) and len(word) >= minimum and not word.endswith("ss"):
            word = word[: -len(suffix)]
            break
    return word[:-1] if len(word) > 4 and word.endswith("e") else word


def tokenize(text: str) -> list[str]:
    return [stem(w) for w in _WORD.findall(text.lower()) if w not in STOP and len(w) > 1]


def _grams(text: str) -> Counter[str]:
    grams: Counter[str] = Counter()
    for w in _WORD.findall(text.lower()):
        if w in STOP:
            continue
        padded = f"^{w}$"
        for i in range(len(padded) - 2):
            grams[padded[i : i + 3]] += 1
    return grams


# --- the index ----------------------------------------------------------------------------------

@dataclass
class Index:
    chunks: list[Chunk]
    hashes: dict[str, str]
    tf: list[dict[str, int]] = field(default_factory=list)  # term frequencies of each chunk
    df: dict[str, int] = field(default_factory=dict)
    lengths: list[int] = field(default_factory=list)
    _gram_vec: list[dict[str, float]] = field(default_factory=list, repr=False)
    _gram_idf: dict[str, float] = field(default_factory=dict, repr=False)
    _inverted: dict[str, list[int]] = field(default_factory=dict, repr=False)
    vectors: list[list[float]] | None = None  # one unit vector per chunk, from the embedder named below
    embedder_name: str = ""
    embedder: Any = field(default=None, repr=False)  # at run time: the embedder that makes the query vectors

    @property
    def has_dense(self) -> bool:
        return bool(self.vectors) and self.embedder is not None and self.embedder.name == self.embedder_name

    # --- building and storing ---------------------------------------------------------------

    @classmethod
    def build(cls, chunks: list[Chunk], hashes: dict[str, str], embedder: Any = None) -> "Index":
        idx = cls(chunks, hashes)
        for c in chunks:
            terms = Counter(tokenize(c.search_text))
            idx.tf.append(dict(terms))
            idx.lengths.append(sum(terms.values()))
        idx._derive()
        if embedder is not None and chunks:
            idx.vectors = embedder.embed_documents([c.search_text for c in chunks])
            idx.embedder_name, idx.embedder = embedder.name, embedder
        return idx

    def _derive(self) -> None:
        self.df = Counter(t for terms in self.tf for t in terms)
        self._inverted = {}
        for i, terms in enumerate(self.tf):
            for t in terms:
                self._inverted.setdefault(t, []).append(i)
        n = len(self.chunks)
        grams = [_grams(c.search_text) for c in self.chunks]
        gdf = Counter(g for gs in grams for g in gs)
        self._gram_idf = {g: math.log(1 + n / d) for g, d in gdf.items()}
        self._gram_vec = []
        for gs in grams:
            vec = {g: (1 + math.log(c)) * self._gram_idf[g] for g, c in gs.items()}
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            self._gram_vec.append({g: v / norm for g, v in vec.items()})

    def to_json(self) -> str:
        return json.dumps({
            "version": INDEX_VERSION,
            "hashes": self.hashes,
            "chunks": [[c.id, c.kind, c.source, c.pos, c.text, c.title, c.always] for c in self.chunks],
            "tf": self.tf,
            "lengths": self.lengths,
            "embedder": self.embedder_name,
            "vectors": [[round(x, 5) for x in v] for v in self.vectors] if self.vectors else None,
        }, ensure_ascii=True)

    @classmethod
    def from_json(cls, raw: str, embedder: Any = None) -> "Index | None":
        try:
            d = json.loads(raw)
            if d["version"] != INDEX_VERSION:
                return None
            chunks = [Chunk(i, k, s, p, t, ti, a) for i, k, s, p, t, ti, a in d["chunks"]]
            idx = cls(chunks, dict(d["hashes"]), [dict(t) for t in d["tf"]], {}, list(d["lengths"]))
            if len(idx.tf) != len(chunks) or len(idx.lengths) != len(chunks):
                return None
            vectors = d.get("vectors")
            if vectors and len(vectors) == len(chunks):
                idx.vectors, idx.embedder_name = [list(v) for v in vectors], str(d.get("embedder", ""))
                if embedder is not None and embedder.name == idx.embedder_name:
                    idx.embedder = embedder
            idx._derive()
            return idx
        except (ValueError, KeyError, TypeError):
            return None

    # --- searching --------------------------------------------------------------------------

    def bm25(self, query: str, *, allowed: set[int] | None = None) -> list[tuple[int, float]]:
        counts = Counter(tokenize(query))
        if not counts or not self.chunks:
            return []
        n = len(self.chunks)
        avg = (sum(self.lengths) / n) or 1.0
        scores: dict[int, float] = {}
        for term, qtf in counts.items():
            docs = self._inverted.get(term)
            if not docs:
                continue
            idf = math.log(1 + (n - self.df[term] + 0.5) / (self.df[term] + 0.5))
            weight = 1 + math.log(qtf)
            for i in docs:
                if allowed is not None and i not in allowed:
                    continue
                f = self.tf[i][term]
                scores[i] = scores.get(i, 0.0) + weight * idf * f * (K1 + 1) / (f + K1 * (1 - B + B * self.lengths[i] / avg))
        return sorted(scores.items(), key=lambda p: (-p[1], p[0]))

    def trigram(self, query: str, *, allowed: set[int] | None = None) -> list[tuple[int, float]]:
        grams = _grams(query)
        vec = {g: (1 + math.log(c)) * self._gram_idf[g] for g, c in grams.items() if g in self._gram_idf}
        norm = math.sqrt(sum(v * v for v in vec.values()))
        if not norm:
            return []
        scores = {}
        for i, doc in enumerate(self._gram_vec):
            if allowed is not None and i not in allowed:
                continue
            s = sum(w * doc.get(g, 0.0) for g, w in vec.items()) / norm
            if s > 0:
                scores[i] = s
        return sorted(scores.items(), key=lambda p: (-p[1], p[0]))

    def dense(self, query: str, *, allowed: set[int] | None = None) -> list[tuple[int, float]]:
        """Chunks ranked by the best cosine over the pieces of the query. Empty without vectors or embedder."""
        if not self.has_dense:
            return []
        pieces = query_pieces(query)
        if not pieces:
            return []
        qvecs = self.embedder.embed_queries(pieces)
        scores: dict[int, float] = {}
        try:
            import numpy as np

            sims = np.asarray(qvecs, dtype=float) @ np.asarray(self.vectors, dtype=float).T  # pieces x chunks
            best = sims.max(axis=0)
            scores = {i: float(best[i]) for i in range(len(self.chunks)) if allowed is None or i in allowed}
        except ImportError:
            for i, doc in enumerate(self.vectors or []):
                if allowed is None or i in allowed:
                    scores[i] = max(sum(a * b for a, b in zip(q, doc)) for q in qvecs)
        return sorted(scores.items(), key=lambda p: (-p[1], p[0]))

    def search(
        self,
        queries: list[str | tuple[str, int]] | str,
        *,
        k_each: int = 5,
        k_total: int = 30,
        method: str = "hybrid",
        kinds: set[str] | None = None,
    ) -> list[tuple[Chunk, float]]:
        """Top `k_total` entries for a list of queries. Each query gives its best `k_each` of each ranker (a query
        can come as `(text, k)` with its own k); the reciprocal-rank scores of all queries are summed.
        `method`: bm25, trigram, dense, hybrid (BM25 + 3-gram), all (hybrid + dense; plain hybrid when the index has
        no usable vectors) or auto (all when the dense ranker is available, else hybrid)."""
        if method == "auto":
            method = "all" if self.has_dense else "hybrid"
        if isinstance(queries, str):
            queries = [queries]
        allowed = {i for i, c in enumerate(self.chunks) if c.kind != "guide" and (kinds is None or c.kind in kinds)}
        total: dict[int, float] = {}
        for q in queries:
            q, k = (q, k_each) if isinstance(q, str) else q
            if not q.strip():
                continue
            rankers = []
            if method in ("bm25", "hybrid", "all"):
                rankers.append(self.bm25(q, allowed=allowed))
            if method in ("trigram", "hybrid", "all"):
                rankers.append(self.trigram(q, allowed=allowed))
            if method in ("dense", "all"):
                rankers.append(self.dense(q, allowed=allowed))
            for ranked in rankers:
                for rank, (i, _) in enumerate(ranked[:k], 1):
                    total[i] = total.get(i, 0.0) + 1.0 / (RRF_K + rank)
        top = sorted(total.items(), key=lambda p: (-p[1], p[0]))[:k_total]
        return [(self.chunks[i], s) for i, s in top]


# --- keeping the index fresh --------------------------------------------------------------------

def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def kit_hashes(kit_dir: Path, bank_rows: list[Any]) -> dict[str, str]:
    hashes = {}
    for name in (FACT_BANK, POINT_LIBRARY):
        path = Path(kit_dir) / name
        hashes[name] = _hash(path.read_bytes()) if path.is_file() else ""
    bank = json.dumps([[r["id"], r["question"], r["answer"]] for r in bank_rows], ensure_ascii=True)
    hashes["answer-bank"] = _hash(bank.encode("utf-8"))
    return hashes


def _bank_rows(conn: sqlite3.Connection | None) -> list[Any]:
    if conn is None:
        return []
    try:
        return conn.execute("SELECT id, question, answer FROM answers ORDER BY id").fetchall()
    except sqlite3.Error:
        return []


def _read_kit(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace") if path.is_file() else ""
    except OSError:
        return ""


def load_or_build(index_path: Path, kit_dir: Path, conn: sqlite3.Connection | None = None,
                  embedder: Any = None) -> tuple[Index, bool]:
    """The index of the kit, rebuilt if a kit file or the answer bank changed (or, with an embedder, if the stored
    vectors are from another embedder or missing). Returns (index, rebuilt)."""
    rows = _bank_rows(conn)
    hashes = kit_hashes(kit_dir, rows)
    index_path = Path(index_path)
    if index_path.is_file():
        try:
            old = Index.from_json(index_path.read_text(encoding="utf-8"), embedder)
        except OSError:
            old = None
        if old is not None and old.hashes == hashes and (embedder is None or old.has_dense):
            return old, False
    chunks = (chunk_fact_bank(_read_kit(Path(kit_dir) / FACT_BANK))
              + chunk_point_library(_read_kit(Path(kit_dir) / POINT_LIBRARY))
              + chunk_bank(rows))
    index = Index.build(chunks, hashes, embedder)
    try:
        index_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = index_path.with_name(index_path.name + ".tmp")
        tmp.write_text(index.to_json(), encoding="utf-8")
        os.replace(tmp, index_path)
    except OSError:
        pass  # a read-only data folder: the index lives in memory for this run
    return index, True


# --- what the prompts use ------------------------------------------------------------------------

@dataclass(frozen=True)
class Retrieved:
    chunks: tuple[Chunk, ...]  # always-shown guide entries first, then the hits in the order of the kit

    @property
    def ids(self) -> set[str]:
        return {c.id for c in self.chunks}

    def block(self, source: str, note: str = "") -> str:
        parts = [c.shown() for c in sorted(self.chunks, key=lambda c: (not c.always, c.pos)) if c.source == source]
        text = "\n".join(parts) if parts else "(no entry)"
        return f"{note}\n{text}" if note else text

    def size(self) -> int:
        return sum(len(c.shown()) for c in self.chunks)

    def summary(self, whole_kit: int = 0) -> str:
        text = f"retrieval: {len(self.chunks)} kit entries, {self.size():,} characters"
        return text + (f" (the whole kit: {whole_kit:,})" if whole_kit else "")


NOTE = ("(Retrieved for this job: only the entries that match the post are shown, not the whole file. "
        "Cite only an id that is shown here. If no entry here covers an item, treat the item as having no fact "
        "and name it as a gap or a question; do not guess an id.)")


@dataclass
class Retriever:
    """Uses the index of the kit. `index_path` is in the private data folder."""

    index_path: Path
    kit_dir: Path
    conn: sqlite3.Connection | None = None
    method: str = "auto"  # all (with the dense ranker) when the index has vectors and the embedder is there, else hybrid
    embedder: Any = None
    _index: Index | None = field(default=None, repr=False)
    rebuilt: bool = False

    def index(self) -> Index:
        if self._index is None:
            self._index, self.rebuilt = load_or_build(self.index_path, self.kit_dir, self.conn, self.embedder)
        return self._index

    def whole_kit_size(self) -> int:
        return sum(len(c.shown()) for c in self.index().chunks if c.source != "answer-bank")

    def retrieve(
        self,
        queries: list[str | tuple[str, int]] | str,
        *,
        k_each: int = 5,
        k_total: int = 30,
        kinds: set[str] | None = None,
    ) -> Retrieved:
        """The entries that are always shown (guide text, gaps) and the top hits."""
        idx = self.index()
        hits = [c for c, _ in idx.search(queries, k_each=k_each, k_total=k_total, method=self.method, kinds=kinds)]
        always = [c for c in idx.chunks if c.always]
        seen: set[str] = set()
        out = []
        for c in always + hits:
            if c.key not in seen:
                seen.add(c.key)
                out.append(c)
        return Retrieved(tuple(out))


# --- queries made from a post and from questions -------------------------------------------------

def posting_queries(posting: str, extra: Iterable[str] = (), max_lines: int = 60) -> list[str]:
    """One query per line of the post that is long enough to name something, and the extra lines first."""
    lines = [ln.strip(" \t-*#>|") for ln in _lines(posting)]
    lines = [ln for ln in lines if len(ln.split()) >= 3]
    extra = [e for e in extra if e.strip()]
    out = list(extra)
    # long lines are cut into sentences: one query names one thing
    for ln in lines:
        out.extend(s.strip() for s in re.split(r"(?<=[.;:])\s+", ln) if len(s.split()) >= 3)
    return out[: max_lines + len(extra)]


def query_pieces(text: str, limit: int = 120) -> list[str]:
    """Short pieces of a long query for the dense ranker: one per line, long lines cut into sentences. A model that
    reads 512 tokens at most would cut the end of a long post (and the analysis items appended to it)."""
    out: list[str] = []
    for ln in _lines(text):
        ln = ln.strip(" \t-*#>|")
        if len(ln.split()) < 2:
            continue
        out.extend(p.strip() for p in re.split(r"(?<=[.;:])\s+", ln) if len(p.split()) >= 2)
    if not out and text.strip():
        out = [" ".join(text.split())]  # a short query ("Kotlin") is one piece
    return out[:limit] if len(out) <= limit else out[: limit // 2] + out[-(limit - limit // 2):]

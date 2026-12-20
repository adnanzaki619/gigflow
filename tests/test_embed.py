"""The dense ranker: embedder interface, vectors in the index, fusion, the fallback, and the retrieval eval with it.

No test downloads or loads a model: `HashEmbedder` and a hand-made `MapEmbedder` stand in.
"""

import json
import math

import pytest

from gigflow import cli, embed, rag
from gigflow.config import REPO_ROOT
from gigflow.evals import retrieval, runner
from gigflow.evals.dataset import load
from test_rag import FACTS, POINTS, kit  # noqa: F401  (the fixture of the retrieval tests)


class MapEmbedder:
    """Makes the 'semantic' link by hand: a query about X is near the chunk about Y although they share no word."""

    name = "map-test"

    def __init__(self, links):
        self.links = links  # word in the text -> axis

    def _vec(self, text):
        vec = [0.0] * 4
        for word, axis in self.links.items():
            if word in text.lower():
                vec[axis] += 1.0
        norm = math.sqrt(sum(x * x for x in vec)) or 1.0
        return [x / norm for x in vec]

    def embed_documents(self, texts):
        return [self._vec(t) for t in texts]

    embed_queries = embed_documents


@pytest.fixture
def chunks():
    return rag.chunk_fact_bank(FACTS) + rag.chunk_point_library(POINTS)


# --- the embedder -----------------------------------------------------------------------------

def test_hash_embedder_is_deterministic_and_normalized():
    e = embed.HashEmbedder()
    a, b = e.embed_documents(["crash free sessions", "crash free sessions"])
    assert a == b and abs(sum(x * x for x in a) - 1) < 1e-9 and len(a) == 128
    assert e.embed_queries(["x"]) == e.embed_documents(["x"])
    near, far = e.embed_documents(["crash free sessions rose", "banana bread"])
    assert sum(x * y for x, y in zip(a, near)) > sum(x * y for x, y in zip(a, far))


def test_a_missing_model_means_no_embedder_and_no_download(tmp_path, monkeypatch):
    assert embed.load_embedder(None) is None
    assert not embed.model_cached(tmp_path)
    called = []
    monkeypatch.setattr(embed, "FastEmbedder", lambda *a, **k: called.append(1))
    assert embed.load_embedder(tmp_path) is None  # package or not: the model is not cached, nothing is fetched
    assert called == []


def test_a_cached_model_is_recognized(tmp_path):
    snap = tmp_path / embed.MODELS_DIR / "models--Qdrant--bge-small-en-v1.5-onnx-Q" / "snapshots" / "abc"
    snap.mkdir(parents=True)
    assert not embed.model_cached(tmp_path)
    (snap / "model_optimized.onnx").write_bytes(b"x")
    assert embed.model_cached(tmp_path)


def test_a_broken_cache_falls_back_instead_of_failing(tmp_path, monkeypatch):
    snap = tmp_path / embed.MODELS_DIR / "models--Qdrant--bge-small-en-v1.5-onnx-Q" / "snapshots" / "abc"
    snap.mkdir(parents=True)
    (snap / "model_optimized.onnx").write_bytes(b"not a model")

    def boom(*a, **k):
        raise RuntimeError("damaged")

    monkeypatch.setattr(embed, "FastEmbedder", boom)
    assert embed.load_embedder(tmp_path) is None


# --- vectors in the index ---------------------------------------------------------------------

def test_index_keeps_vectors_and_the_embedder_name(chunks):
    e = embed.HashEmbedder()
    idx = rag.Index.build(chunks, {"k": "1"}, e)
    assert idx.has_dense and len(idx.vectors) == len(chunks) and idx.embedder_name == "hash-128"
    again = rag.Index.from_json(idx.to_json(), e)
    assert again.has_dense and again.embedder_name == "hash-128"
    assert [i for i, _ in again.dense("code review")][:8] == [i for i, _ in idx.dense("code review")][:8]  # rounding does not change the order


def test_vectors_of_another_embedder_are_not_used(chunks):
    idx = rag.Index.build(chunks, {}, embed.HashEmbedder(128))
    other = rag.Index.from_json(idx.to_json(), embed.HashEmbedder(64))
    assert other is not None and not other.has_dense and other.dense("code review") == []
    assert not rag.Index.from_json(idx.to_json()).has_dense  # no embedder at all


def test_an_index_without_an_embedder_has_no_vectors(chunks):
    idx = rag.Index.build(chunks, {})
    assert idx.vectors is None and not idx.has_dense
    assert json.loads(idx.to_json())["vectors"] is None


# --- searching --------------------------------------------------------------------------------

def test_dense_finds_what_shares_no_word_with_the_query(chunks):
    # "outage" is in no entry; the map says an outage is about the reliability fact (A2-01 mentions thread-safety race)
    e = MapEmbedder({"outage": 0, "thread-safety": 0, "kotlin": 1})
    idx = rag.Index.build(chunks, {}, e)
    assert idx.bm25("outage") == []
    top = [c.id for c, _ in idx.search("outage", k_total=3, method="dense")]
    assert top[0] == "A2-01"
    fused = [c.id for c, _ in idx.search("outage", k_total=3, method="all")]
    assert "A2-01" in fused  # the lexical rankers add nothing here, the dense one still gets it in


def test_all_without_vectors_is_the_plain_hybrid(chunks):
    idx = rag.Index.build(chunks, {})
    plain = idx.search("kotlin code reviews", k_total=8, method="hybrid")
    assert idx.search("kotlin code reviews", k_total=8, method="all") == plain
    assert idx.search("kotlin code reviews", k_total=8, method="auto") == plain
    assert idx.search("kotlin code reviews", k_total=8, method="dense") == []


def test_auto_uses_the_dense_ranker_when_it_is_there(chunks):
    e = MapEmbedder({"outage": 0, "thread-safety": 0})
    idx = rag.Index.build(chunks, {}, e)
    assert idx.search("outage", k_total=3, method="auto") == idx.search("outage", k_total=3, method="all")


def test_dense_respects_the_kinds_filter(chunks):
    idx = rag.Index.build(chunks, {}, embed.HashEmbedder())
    hits = idx.search("kotlin", k_total=20, method="dense", kinds={"reserve"})
    assert hits and all(c.kind == "reserve" for c, _ in hits)


def test_query_pieces_cut_a_long_post_and_keep_its_end():
    text = "\n".join(f"Line number {i} of the post with words." for i in range(300)) + "\nTargets at the end here"
    pieces = rag.query_pieces(text, limit=40)
    assert len(pieces) == 40 and pieces[-1] == "Targets at the end here"
    assert rag.query_pieces("one\n\n- two words\n# heading words here") == ["two words", "heading words here"]
    assert rag.query_pieces("Kotlin") == ["Kotlin"] and rag.query_pieces("  ") == []


# --- the index file and the retriever ---------------------------------------------------------

def test_the_index_file_gets_vectors_only_for_an_embedder(tmp_path, kit):
    path = tmp_path / "idx.json"
    first, rebuilt = rag.load_or_build(path, kit)
    assert rebuilt and not first.has_dense
    e = embed.HashEmbedder()
    second, rebuilt = rag.load_or_build(path, kit, None, e)
    assert rebuilt and second.has_dense  # the old file had no vectors: rebuilt with them
    third, rebuilt = rag.load_or_build(path, kit, None, e)
    assert not rebuilt and third.has_dense
    fourth, rebuilt = rag.load_or_build(path, kit, None, None)  # no embedder asked: the file is used, dense stays off
    assert not rebuilt and not fourth.has_dense
    fifth, rebuilt = rag.load_or_build(path, kit, None, embed.HashEmbedder(64))
    assert rebuilt and fifth.embedder_name == "hash-64"


def test_retriever_uses_the_embedder_it_is_given(tmp_path, kit):
    plain = rag.Retriever(tmp_path / "a.json", kit)
    dense = rag.Retriever(tmp_path / "b.json", kit, embedder=embed.HashEmbedder())
    assert not plain.index().has_dense and dense.index().has_dense
    assert dense.retrieve("kotlin code reviews").ids  # runs end to end with the dense ranker in the fusion


# --- the retrieval eval -----------------------------------------------------------------------

def test_eval_adds_the_dense_settings_only_with_an_embedder():
    ds = load(REPO_ROOT / "examples" / "eval-sample")
    plain = retrieval.run(ds)
    assert "dense k40" not in plain.settings() and "recall_all_k40" not in plain.metrics()
    dense = retrieval.run(ds, embed.HashEmbedder())
    assert dense.embedder == "hash-128" and "all k40 + always-on (the prompt)" in dense.settings()
    m = dense.metrics()
    assert 0 <= m["recall_dense_k40"] <= 1 and m["recall_all_k10"] <= m["recall_all_k40"]
    assert plain.metrics()["recall_hybrid_k40"] == dense.metrics()["recall_hybrid_k40"]  # the lexical rows do not move
    md = "\n".join(runner._retrieval_md(dense))
    assert "| dense k40 |" in md and "Dense ranker: `hash-128`" in md


def test_cli_eval_with_the_stub_embedder(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["eval", "--suite", "retrieval", "--embedder", "stub", "--no-save", "--verbose"])
    assert e.value.code == 0
    assert "| all k20 |" in capsys.readouterr().out


def test_cli_eval_model_embedder_without_the_model_is_an_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GIGFLOW_DATA", str(tmp_path))
    with pytest.raises(SystemExit) as e:
        cli.main(["eval", "--suite", "retrieval", "--embedder", "model", "--no-save"])
    assert e.value.code == 2 and "not available" in capsys.readouterr().out

"""Local text embeddings for the retrieval layer: a light ONNX model, no torch, nothing in this repository.

* `FastEmbedder`: `fastembed` (pinned in the `embeddings` extra) with `BAAI/bge-small-en-v1.5` (384 dimensions; fastembed
  serves its quantized ONNX build, about 65 MB). The model is cached in `<private data folder>/models`.
* `load_embedder` never downloads unless it is told to (`download=True`, from `job-agent rag --download-model`). When
  the package or the model is missing it returns None, and the retrieval falls back to BM25 + 3-gram.
* `HashEmbedder`: a deterministic test double (hashed words and character 3-grams), for tests and CI. It needs no
  download and has no semantic knowledge: it only exercises the code paths.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
from pathlib import Path
from typing import Protocol, Sequence, runtime_checkable

MODEL = "BAAI/bge-small-en-v1.5"
FASTEMBED_PIN = "0.10.0"
MODELS_DIR = "models"
DIMENSIONS = 384


@runtime_checkable
class Embedder(Protocol):
    name: str  # stored in the index: vectors of another embedder are never mixed in

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_queries(self, texts: Sequence[str]) -> list[list[float]]: ...


def models_dir(data_dir: Path) -> Path:
    return Path(data_dir) / MODELS_DIR


def model_cached(data_dir: Path) -> bool:
    """True when the model files are in the cache folder (a snapshot with an ONNX file)."""
    root = models_dir(data_dir)
    return root.is_dir() and any(root.glob("models--*bge-small-en-v1.5*/snapshots/*/*.onnx"))


class FastEmbedder:
    def __init__(self, cache_dir: Path, *, local_only: bool = True):
        from fastembed import TextEmbedding  # imported here: the package is optional

        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        self._model = TextEmbedding(MODEL, cache_dir=str(cache_dir), local_files_only=local_only)
        try:
            from importlib.metadata import version

            tag = version("fastembed")
        except Exception:  # noqa: BLE001
            tag = FASTEMBED_PIN
        self.name = f"fastembed-{tag}:{MODEL}"

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [v.tolist() for v in self._model.embed(list(texts))]

    def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        return [v.tolist() for v in self._model.query_embed(list(texts))]


class HashEmbedder:
    """Deterministic stand-in: words and character 3-grams hashed into a small unit vector."""

    def __init__(self, dims: int = 128):
        self.dims, self.name = dims, f"hash-{dims}"

    def _one(self, text: str) -> list[float]:
        vec = [0.0] * self.dims
        for word in re.findall(r"[a-z0-9]+", text.lower()):
            for feature, weight in [(f"w:{word}", 1.0), *[(f"g:{word[i:i + 3]}", 0.5) for i in range(max(1, len(word) - 2))]]:
                h = int.from_bytes(hashlib.blake2b(feature.encode(), digest_size=4).digest(), "big")
                vec[h % self.dims] += weight if (h >> 31) & 1 else -weight
        norm = math.sqrt(sum(x * x for x in vec)) or 1.0
        return [x / norm for x in vec]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    embed_queries = embed_documents


def load_embedder(data_dir: Path | None, *, download: bool = False) -> Embedder | None:
    """The local embedder, or None when the package or the model is missing (the retrieval then stays lexical).

    Without `download` nothing is fetched from the network, even if a file of the cache is missing."""
    if data_dir is None:
        return None
    try:
        import fastembed  # noqa: F401
    except ImportError:
        return None
    if not download and not model_cached(data_dir):
        return None
    try:
        return FastEmbedder(models_dir(data_dir), local_only=not download)
    except Exception:  # noqa: BLE001  a damaged cache, an offline machine: fall back, do not fail a job
        return None

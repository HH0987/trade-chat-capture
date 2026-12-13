"""Turn text into vectors for document search.

An embedding is a list of numbers that places a piece of text in "meaning space": texts about
similar things end up close together, even when they share no words. Search embeds the
question the same way and returns the nearest chunks.

Two embedders:
- ``google_genai:gemini-embedding-001`` (default): Gemini's embedding model, asked for 768
  dimensions, with separate task types for documents and queries as Google recommends.
- ``hash``: an offline stand-in that hashes words and word pairs into 768 buckets. It matches
  shared words only, not meaning. Used by tests and CI, where there is no API key.

Every vector is scaled to length 1, so cosine similarity is a plain dot product.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import time
from collections.abc import Callable
from typing import Any, Protocol

from .settings import settings

EMBED_DIM = 768  # gemini-embedding-001 supports 768/1536/3072; 768 keeps the index small
EMBED_BATCH = 100  # texts per embedding API call (the Gemini batch limit)
HASH_MODEL = "hash"
EMBED_ATTEMPTS = 5  # tries per embedding call when the provider says "slow down"

log = logging.getLogger("tradechat.embeddings")

_WORD = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")


class Embedder(Protocol):
    """Anything that can embed documents and queries into EMBED_DIM-long unit vectors."""

    name: str

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed texts that will be searched."""
        ...

    def embed_query(self, text: str) -> list[float]:
        """Embed a search question."""
        ...


def normalise(v: list[float]) -> list[float]:
    """Scale a vector to length 1 (a zero vector is returned unchanged)."""
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v] if n else v


def tokens(text: str) -> list[str]:
    """Lower-case word tokens, keeping decimals like 1.25 whole."""
    return _WORD.findall(text.lower())


class HashEmbedder:
    """Offline embedder: signed feature hashing of words and adjacent word pairs."""

    name = HASH_MODEL

    def _embed(self, text: str) -> list[float]:
        words = tokens(text)
        v = [0.0] * EMBED_DIM
        for feat in words + [f"{a} {b}" for a, b in zip(words, words[1:])]:
            h = int.from_bytes(hashlib.blake2b(feat.encode(), digest_size=8).digest(), "big")
            v[h % EMBED_DIM] += 1.0 if (h >> 63) & 1 else -1.0
        return normalise(v)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed each text independently."""
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        """Embed a question the same way as a document."""
        return self._embed(text)


def with_backoff[R](call: Callable[[], R]) -> R:
    """Run a provider call, waiting and retrying when rate limited (not when the daily quota is gone)."""
    from .llm import _is_daily_quota, _is_rate_limit

    for attempt in range(EMBED_ATTEMPTS):
        try:
            return call()
        except Exception as e:
            if not _is_rate_limit(e) or _is_daily_quota(e) or attempt == EMBED_ATTEMPTS - 1:
                raise
            wait = settings().retry_wait * (attempt + 1)
            log.warning("embedding rate limited, retrying in %.0fs", wait)
            time.sleep(wait)
    raise AssertionError("unreachable")  # pragma: no cover


class GeminiEmbedder:
    """Gemini embeddings with retrieval task types, truncated to EMBED_DIM and re-normalised."""

    def __init__(self, model: str = "gemini-embedding-001"):
        import os

        from google import genai

        from .llm import check_model_config

        check_model_config("google_genai:" + model)  # clear error if no key; maps GEMINI_API_KEY
        self.name = "google_genai:" + model
        self._model = model
        self._client: Any = genai.Client(api_key=os.environ["GOOGLE_API_KEY"])

    def _embed(self, texts: list[str], task_type: str) -> list[list[float]]:
        from google.genai import types

        res = self._client.models.embed_content(
            model=self._model,
            contents=texts,
            config=types.EmbedContentConfig(task_type=task_type, output_dimensionality=EMBED_DIM),
        )
        return [list(e.values) for e in res.embeddings]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed chunks for storage (task type RETRIEVAL_DOCUMENT)."""
        out: list[list[float]] = []
        for i in range(0, len(texts), EMBED_BATCH):
            chunk = texts[i : i + EMBED_BATCH]
            batch = with_backoff(lambda chunk=chunk: self._embed(chunk, "RETRIEVAL_DOCUMENT"))  # type: ignore[misc]
            out.extend(normalise(list(v)) for v in batch)
        return out

    def embed_query(self, text: str) -> list[float]:
        """Embed a question (task type RETRIEVAL_QUERY)."""
        v = with_backoff(lambda: self._embed([text], "RETRIEVAL_QUERY")[0])
        return normalise(v)


def make_embedder(name: str | None = None) -> Embedder:
    """Build the embedder named in settings (TRADECHAT_EMBED_MODEL), or the one given."""
    name = name or settings().embed_model
    if name == HASH_MODEL:
        return HashEmbedder()
    provider, _, model = name.partition(":")
    if provider == "google_genai" and model:
        return GeminiEmbedder(model)
    raise ValueError(f"unsupported embedding model {name!r}; use 'hash' or 'google_genai:<model>'")

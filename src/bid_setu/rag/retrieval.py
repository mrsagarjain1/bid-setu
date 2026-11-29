"""Hybrid retrieval over tender chunks: Atlas vector search and MongoDB text search, fused by RRF.

The two searches run at the same time. Meaning-based search finds passages that say the same thing
in other words; keyword search finds exact terms, clause numbers and amounts. Reciprocal rank
fusion merges the two lists without having to compare their different scores.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass

from pymongo.errors import PyMongoError

from bid_setu.core.config import Settings
from bid_setu.core.exceptions import ServiceUnavailableError
from bid_setu.db.repositories import ChunkRepository
from bid_setu.domain.documents import ChunkHit

logger = logging.getLogger(__name__)

RRF_K = 60
"""The usual rank-fusion constant: a larger value flattens the difference between ranks."""

POOL_FACTOR = 3
"""Each search returns this many times the wanted number of passages before they are merged."""


@dataclass
class RetrievalResult:
    hits: list[ChunkHit]
    vector_used: bool
    text_used: bool
    vector_error: str | None = None
    text_error: str | None = None


def fuse_rankings(
    rankings: Sequence[Sequence[ChunkHit]],
    *,
    limit: int,
    k: int = RRF_K,
) -> list[ChunkHit]:
    """Merge ranked lists: each passage scores the sum of 1 / (k + rank) over the lists."""
    scores: dict[str, float] = {}
    first: dict[str, ChunkHit] = {}
    for ranking in rankings:
        for rank, hit in enumerate(ranking, start=1):
            scores[hit.id] = scores.get(hit.id, 0.0) + 1.0 / (k + rank)
            first.setdefault(hit.id, hit)
    ordered = sorted(scores, key=lambda chunk_id: (-scores[chunk_id], chunk_id))
    return [
        first[chunk_id].model_copy(update={"score": scores[chunk_id]})
        for chunk_id in ordered[:limit]
    ]


class Retriever:
    """Finds the passages of tender documents that best match a question."""

    def __init__(self, chunks: ChunkRepository, settings: Settings) -> None:
        self._chunks = chunks
        self._settings = settings

    async def search(
        self,
        query: str,
        tender_ids: list[str] | None,
        *,
        top_k: int | None = None,
    ) -> RetrievalResult:
        """The best passages for the query, within the given tenders (all tenders when None)."""
        limit = top_k or self._settings.retrieval_top_k
        pool = limit * POOL_FACTOR
        vector, text = await asyncio.gather(
            self._chunks.vector_search(
                query, tender_ids, pool, self._settings.retrieval_num_candidates
            ),
            self._chunks.text_search(query, tender_ids, pool),
            return_exceptions=True,
        )

        rankings: list[Sequence[ChunkHit]] = []
        result = RetrievalResult(hits=[], vector_used=False, text_used=False)
        if isinstance(vector, BaseException):
            if not isinstance(vector, PyMongoError):
                raise vector
            result.vector_error = f"{type(vector).__name__}: {vector}"[:300]
            logger.warning(
                "Vector search failed, using keyword search only: %s", result.vector_error
            )
        else:
            result.vector_used = True
            rankings.append(vector)
        if isinstance(text, BaseException):
            if not isinstance(text, PyMongoError):
                raise text
            result.text_error = f"{type(text).__name__}: {text}"[:300]
            logger.warning("Keyword search failed: %s", result.text_error)
        else:
            result.text_used = True
            rankings.append(text)

        if not result.vector_used and not result.text_used:
            raise ServiceUnavailableError("Search is not available right now. Try again shortly.")
        result.hits = fuse_rankings(rankings, limit=limit)
        return result

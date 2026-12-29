from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace

import psycopg
from psycopg.rows import dict_row

from .models import RetrievedSegment

_VECTOR_SQL = """
WITH query AS (
    SELECT %(embedding)s::vector AS vec
)
SELECT id, video_id, task_id, chunk_index, start_sec, end_sec, transcript,
       similarity
FROM (
    SELECT DISTINCT ON (s.start_sec, s.end_sec, s.transcript)
           s.id, s.video_id, s.task_id, s.chunk_index,
           s.start_sec, s.end_sec, s.transcript,
           1.0 - (s.embedding <=> q.vec) AS similarity
    FROM segments AS s
    CROSS JOIN query AS q
    WHERE s.video_id = %(video_id)s
      AND s.embedding IS NOT NULL
    ORDER BY s.start_sec, s.end_sec, s.transcript,
             s.embedding <=> q.vec, s.id
) AS deduped
ORDER BY similarity DESC, id
LIMIT %(limit)s
"""

# Natural-language questions are turned into an OR query over their
# English-normalized lexemes. websearch/plainto would otherwise AND every
# word, making ordinary questions match no segments.
_KEYWORD_SQL = """
WITH query AS (
    SELECT NULLIF(
        replace(plainto_tsquery('english', %(question)s)::text, ' & ', ' | '),
        ''
    )::tsquery AS ts_query
)
SELECT id, video_id, task_id, chunk_index, start_sec, end_sec, transcript,
       rank
FROM (
    SELECT DISTINCT ON (s.start_sec, s.end_sec, s.transcript)
           s.id, s.video_id, s.task_id, s.chunk_index,
           s.start_sec, s.end_sec, s.transcript,
           ts_rank_cd(s.search_vector, q.ts_query) AS rank
    FROM segments AS s
    CROSS JOIN query AS q
    WHERE s.video_id = %(video_id)s
      AND q.ts_query IS NOT NULL
      AND s.search_vector @@ q.ts_query
    ORDER BY s.start_sec, s.end_sec, s.transcript,
             ts_rank_cd(s.search_vector, q.ts_query) DESC, s.id
) AS deduped
ORDER BY rank DESC, id
LIMIT %(limit)s
"""


def format_embedding(embedding: Sequence[float]) -> str:
    """Render an embedding as a pgvector literal."""
    return "[" + ",".join(f"{float(value):.9g}" for value in embedding) + "]"


@dataclass(frozen=True, slots=True)
class HybridRetrievalResult:
    vector_hits: tuple[RetrievedSegment, ...]
    keyword_hits: tuple[RetrievedSegment, ...]
    fused: tuple[RetrievedSegment, ...]


def _row_to_segment(
    row: dict[str, object],
    *,
    is_vector: bool = False,
    is_keyword: bool = False,
) -> RetrievedSegment:
    return RetrievedSegment(
        id=int(row["id"]),
        video_id=str(row["video_id"]),
        task_id=str(row["task_id"]),
        chunk_index=int(row["chunk_index"]),
        start_sec=float(row["start_sec"]),
        end_sec=float(row["end_sec"]),
        transcript=str(row["transcript"]),
        vector_similarity=(
            float(row["similarity"]) if is_vector and row["similarity"] is not None else None
        ),
        keyword_score=(
            float(row["rank"]) if is_keyword and row["rank"] is not None else None
        ),
    )


def reciprocal_rank_fusion(
    vector_hits: Sequence[RetrievedSegment],
    keyword_hits: Sequence[RetrievedSegment],
    *,
    k: int = 60,
    limit: int = 10,
) -> list[RetrievedSegment]:
    """Fuse two ranked lists with reciprocal rank fusion.

    A candidate's score is sum(1 / (k + rank)) over the lists it appears in.
    Scores from the two retrievers are never added directly.
    """
    if k <= 0:
        raise ValueError("k must be positive")
    if limit <= 0:
        raise ValueError("limit must be positive")

    vector_by_key = {hit.content_key: hit for hit in vector_hits}
    keyword_by_key = {hit.content_key: hit for hit in keyword_hits}
    scores: dict[tuple[float, float, str], float] = defaultdict(float)
    vector_ranks: dict[tuple[float, float, str], int] = {}
    keyword_ranks: dict[tuple[float, float, str], int] = {}

    for rank, hit in enumerate(vector_hits, start=1):
        key = hit.content_key
        vector_ranks.setdefault(key, rank)
        scores[key] += 1.0 / (k + rank)
    for rank, hit in enumerate(keyword_hits, start=1):
        key = hit.content_key
        keyword_ranks.setdefault(key, rank)
        scores[key] += 1.0 / (k + rank)

    missing_rank = 10**9
    ordered_keys = sorted(
        scores,
        key=lambda key: (
            -scores[key],
            vector_ranks.get(key, missing_rank),
            keyword_ranks.get(key, missing_rank),
            key[0],
            key[1],
            key[2],
        ),
    )

    fused: list[RetrievedSegment] = []
    for key in ordered_keys[:limit]:
        representative = vector_by_key.get(key) or keyword_by_key[key]
        fused.append(
            replace(
                representative,
                vector_similarity=(
                    vector_by_key[key].vector_similarity
                    if key in vector_by_key
                    else None
                ),
                keyword_score=(
                    keyword_by_key[key].keyword_score if key in keyword_by_key else None
                ),
                vector_rank=vector_ranks.get(key),
                keyword_rank=keyword_ranks.get(key),
                rrf_score=scores[key],
            )
        )
    return fused


class HybridRetriever:
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _connect(self) -> psycopg.Connection:
        return psycopg.connect(self._database_url, row_factory=dict_row)

    def count_segments(self, video_id: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS count FROM segments WHERE video_id = %s",
                (video_id,),
            ).fetchone()
        return int(row["count"]) if row is not None else 0

    def missing_embeddings(self, video_id: str) -> list[tuple[int, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, transcript
                FROM segments
                WHERE video_id = %s AND embedding IS NULL
                ORDER BY id
                """,
                (video_id,),
            ).fetchall()
        return [(int(row["id"]), str(row["transcript"])) for row in rows]

    def store_embeddings(
        self, updates: Sequence[tuple[int, Sequence[float]]]
    ) -> None:
        if not updates:
            return
        rows = [(format_embedding(vector), segment_id) for segment_id, vector in updates]
        with self._connect() as conn, conn.transaction():
            with conn.cursor() as cursor:
                cursor.executemany(
                    "UPDATE segments SET embedding = %s::vector WHERE id = %s",
                    rows,
                )

    def retrieve(
        self,
        video_id: str,
        question: str,
        query_embedding: Sequence[float],
        *,
        candidate_k: int = 20,
        recall_k: int = 10,
        rrf_k: int = 60,
    ) -> HybridRetrievalResult:
        if candidate_k <= 0:
            raise ValueError("candidate_k must be positive")
        if recall_k <= 0:
            raise ValueError("recall_k must be positive")
        params = {
            "video_id": video_id,
            "question": question,
            "embedding": format_embedding(query_embedding),
            "limit": candidate_k,
        }
        with self._connect() as conn, conn.transaction():
            conn.execute("SET LOCAL hnsw.ef_search = 100")
            vector_rows = conn.execute(_VECTOR_SQL, params).fetchall()
            keyword_rows = conn.execute(_KEYWORD_SQL, params).fetchall()

        vector_hits = [_row_to_segment(row, is_vector=True) for row in vector_rows]
        keyword_hits = [
            _row_to_segment(row, is_keyword=True) for row in keyword_rows
        ]
        fused = reciprocal_rank_fusion(
            vector_hits,
            keyword_hits,
            k=rrf_k,
            limit=recall_k,
        )
        return HybridRetrievalResult(
            vector_hits=tuple(vector_hits),
            keyword_hits=tuple(keyword_hits),
            fused=tuple(fused),
        )

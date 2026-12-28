from __future__ import annotations

import logging

import psycopg

from .models import TranscriptResult

logger = logging.getLogger("worker.ai.repository")

_INSERT_SEGMENT_SQL = """
INSERT INTO segments (
    task_id,
    video_id,
    chunk_index,
    start_sec,
    end_sec,
    transcript,
    model_name,
    language
)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
"""


class SegmentRepository:
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _connect(self) -> psycopg.Connection:
        return psycopg.connect(self._database_url, connect_timeout=5)

    def ping(self) -> None:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()

    def has_segments(self, task_id: str) -> bool:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT EXISTS (SELECT 1 FROM segments WHERE task_id = %s)",
                    (task_id,),
                )
                row = cur.fetchone()
        return bool(row and row[0])

    def insert_segments(
        self,
        task_id: str,
        result: TranscriptResult,
    ) -> int:
        rows = [
            (
                task_id,
                result.video_id,
                segment.chunk_index,
                segment.start_sec,
                segment.end_sec,
                segment.transcript,
                result.model_name,
                result.language,
            )
            for segment in result.segments
        ]
        if not rows:
            return 0
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.executemany(_INSERT_SEGMENT_SQL, rows)
        return len(rows)

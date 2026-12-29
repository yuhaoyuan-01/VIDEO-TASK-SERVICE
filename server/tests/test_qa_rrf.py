import unittest

from qa.models import RetrievedSegment
from qa.retrieval import format_embedding, reciprocal_rank_fusion


def hit(
    segment_id: int,
    *,
    start: float = 0.0,
    end: float = 1.0,
    vector_similarity: float | None = None,
    keyword_score: float | None = None,
) -> RetrievedSegment:
    return RetrievedSegment(
        id=segment_id,
        video_id="video-1",
        task_id="task-1",
        chunk_index=0,
        start_sec=start,
        end_sec=end,
        transcript=f"transcript {segment_id}",
        vector_similarity=vector_similarity,
        keyword_score=keyword_score,
    )


class ReciprocalRankFusionTests(unittest.TestCase):
    def test_scores_are_summed_from_both_ranked_lists(self) -> None:
        vector_hits = [
            hit(1, start=0, end=1, vector_similarity=0.10),
            hit(2, start=1, end=2, vector_similarity=0.20),
        ]
        keyword_hits = [
            hit(2, start=1, end=2, keyword_score=0.90),
            hit(3, start=2, end=3, keyword_score=0.80),
        ]

        fused = reciprocal_rank_fusion(vector_hits, keyword_hits, k=60, limit=10)

        self.assertEqual([item.id for item in fused], [2, 1, 3])
        top = fused[0]
        self.assertEqual(top.vector_rank, 2)
        self.assertEqual(top.keyword_rank, 1)
        self.assertAlmostEqual(top.rrf_score, 1 / 62 + 1 / 61)
        self.assertAlmostEqual(top.vector_similarity, 0.20)
        self.assertAlmostEqual(top.keyword_score, 0.90)
        self.assertAlmostEqual(fused[1].rrf_score, 1 / 61)
        self.assertAlmostEqual(fused[2].rrf_score, 1 / 62)

    def test_ranking_uses_source_ranks_not_raw_scores(self) -> None:
        vector_hits = [
            hit(1, vector_similarity=0.01),
            hit(2, vector_similarity=0.99),
        ]

        fused = reciprocal_rank_fusion(vector_hits, [], k=60, limit=10)

        self.assertEqual([item.id for item in fused], [1, 2])
        self.assertEqual(fused[0].vector_rank, 1)
        self.assertEqual(fused[1].vector_rank, 2)

    def test_limit_truncates_fused_list(self) -> None:
        vector_hits = [hit(1), hit(2), hit(3)]

        fused = reciprocal_rank_fusion(vector_hits, [], k=60, limit=1)

        self.assertEqual([item.id for item in fused], [1])

    def test_invalid_parameters_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            reciprocal_rank_fusion([], [], k=0)
        with self.assertRaises(ValueError):
            reciprocal_rank_fusion([], [], limit=0)

    def test_embedding_literal_format(self) -> None:
        self.assertEqual(format_embedding([0.5, 1.0, -0.25]), "[0.5,1,-0.25]")


if __name__ == "__main__":
    unittest.main()

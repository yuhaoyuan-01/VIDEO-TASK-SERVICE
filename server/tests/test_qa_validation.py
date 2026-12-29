import unittest

from qa.models import QAAnswer, REFUSAL_ANSWER, RetrievedSegment
from qa.validation import ground_answer, validate_answer


def segment(start_sec: float, end_sec: float, segment_id: int = 1) -> RetrievedSegment:
    return RetrievedSegment(
        id=segment_id,
        video_id="video-1",
        task_id="task-1",
        chunk_index=0,
        start_sec=start_sec,
        end_sec=end_sec,
        transcript="test transcript",
    )


class ValidateAnswerTests(unittest.TestCase):
    def test_info_with_citation_and_marker_inside_recalled_range_is_valid(self) -> None:
        answer = QAAnswer(
            severity="INFO",
            answer="The archive began above a bakery [00:15].",
            citations=[{"start_sec": 15, "end_sec": 18}],
        )

        result = validate_answer(answer, [segment(15, 18)])

        self.assertTrue(result.valid, result.reasons)
        self.assertEqual(result.reasons, ())

    def test_fabricated_citation_is_rejected_and_downgraded_to_refusal(self) -> None:
        answer = QAAnswer(
            severity="INFO",
            answer="The archive began above a bakery [02:00].",
            citations=[{"start_sec": 120, "end_sec": 125}],
        )

        result = validate_answer(answer, [segment(15, 18)])
        grounded = ground_answer(answer, [segment(15, 18)])

        self.assertFalse(result.valid)
        self.assertTrue(
            any("citation[0]" in reason and "outside" in reason for reason in result.reasons)
        )
        self.assertEqual(grounded.severity, "REFUSAL")
        self.assertEqual(grounded.answer, REFUSAL_ANSWER)
        self.assertEqual(grounded.citations, [])

    def test_partially_overlapping_citation_is_rejected(self) -> None:
        answer = QAAnswer(
            severity="INFO",
            answer="The archive grew quickly [00:18].",
            citations=[{"start_sec": 18, "end_sec": 25}],
        )

        result = validate_answer(answer, [segment(15, 18)])

        self.assertFalse(result.valid)
        self.assertTrue(any("outside" in reason for reason in result.reasons))

    def test_union_of_touching_recalled_segments_supports_spanning_citation(self) -> None:
        answer = QAAnswer(
            severity="INFO",
            answer="The two adjacent parts belong together [00:05].",
            citations=[{"start_sec": 5, "end_sec": 15}],
        )

        result = validate_answer(
            answer, [segment(0, 10, 1), segment(10, 20, 2)]
        )

        self.assertTrue(result.valid, result.reasons)

    def test_gap_between_recalled_segments_is_not_part_of_the_union(self) -> None:
        answer = QAAnswer(
            severity="INFO",
            answer="The gap is unsupported [00:05].",
            citations=[{"start_sec": 5, "end_sec": 25}],
        )

        result = validate_answer(
            answer, [segment(0, 10, 1), segment(20, 30, 2)]
        )

        self.assertFalse(result.valid)
        self.assertTrue(any("outside" in reason for reason in result.reasons))

    def test_marker_rounded_to_whole_second_before_fractional_segment_is_valid(self) -> None:
        answer = QAAnswer(
            severity="INFO",
            answer="The keeper wrote it down [00:14].",
            citations=[{"start_sec": 14.28, "end_sec": 17.88}],
        )

        result = validate_answer(answer, [segment(14.28, 17.88)])

        self.assertTrue(result.valid, result.reasons)

    def test_marker_outside_recalled_union_is_rejected(self) -> None:
        answer = QAAnswer(
            severity="INFO",
            answer="The archive began above a bakery [00:15], and later [01:00].",
            citations=[{"start_sec": 15, "end_sec": 18}],
        )

        result = validate_answer(answer, [segment(15, 18)])

        self.assertFalse(result.valid)
        self.assertTrue(any("marker [01:00]" in reason for reason in result.reasons))

    def test_info_without_inline_marker_is_rejected(self) -> None:
        answer = QAAnswer(
            severity="INFO",
            answer="The archive began above a bakery.",
            citations=[{"start_sec": 15, "end_sec": 18}],
        )

        result = validate_answer(answer, [segment(15, 18)])

        self.assertFalse(result.valid)
        self.assertIn("INFO answer has no [mm:ss] marker", result.reasons)

    def test_info_without_recalled_segments_is_rejected(self) -> None:
        answer = QAAnswer(
            severity="INFO",
            answer="The archive began above a bakery [00:15].",
            citations=[{"start_sec": 15, "end_sec": 18}],
        )

        result = validate_answer(answer, [])

        self.assertFalse(result.valid)
        self.assertEqual(
            result.reasons, ("no recalled segments to support citations",)
        )

    def test_refusal_is_valid(self) -> None:
        answer = QAAnswer(
            severity="REFUSAL",
            answer=REFUSAL_ANSWER,
            citations=[],
        )

        self.assertTrue(validate_answer(answer, [segment(15, 18)]).valid)


if __name__ == "__main__":
    unittest.main()

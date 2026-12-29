import unittest

from pydantic import ValidationError

from qa.models import QAAnswer, QARequest, REFUSAL_ANSWER


class QAAnswerContractTests(unittest.TestCase):
    def test_info_requires_at_least_one_citation(self) -> None:
        with self.assertRaises(ValidationError):
            QAAnswer(
                severity="INFO",
                answer="The archive began above a bakery [00:15].",
                citations=[],
            )

    def test_refusal_always_uses_fixed_template_and_clears_citations(self) -> None:
        answer = QAAnswer(
            severity="REFUSAL",
            answer="I cannot tell.",
            citations=[{"start_sec": 0, "end_sec": 1}],
        )

        self.assertEqual(answer.answer, REFUSAL_ANSWER)
        self.assertEqual(answer.citations, [])

    def test_citation_rejects_reversed_range(self) -> None:
        with self.assertRaises(ValidationError):
            QAAnswer(
                severity="INFO",
                answer="The archive began above a bakery [00:15].",
                citations=[{"start_sec": 18, "end_sec": 15}],
            )


class QARequestContractTests(unittest.TestCase):
    def test_blank_question_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            QARequest(video_id="video-1", question="   ")

    def test_request_is_trimmed(self) -> None:
        request = QARequest(video_id=" video-1 ", question=" Where was the archive? ")

        self.assertEqual(request.video_id, "video-1")
        self.assertEqual(request.question, "Where was the archive?")


if __name__ == "__main__":
    unittest.main()

import logging
import time

from .embeddings import EmbeddingService
from .errors import (
    QAConfigurationError,
    QAError,
    QAUnavailableError,
    SegmentsNotReadyError,
)
from .generation import DeepSeekAnswerGenerator
from .models import QAAnswer, refusal_answer
from .retrieval import HybridRetrievalResult, HybridRetriever
from .validation import validate_answer

logger = logging.getLogger("app.qa.service")


class QAService:
    def __init__(
        self,
        retriever: HybridRetriever,
        embedder: EmbeddingService,
        generator: DeepSeekAnswerGenerator,
        *,
        candidate_k: int = 20,
        recall_k: int = 10,
        rrf_k: int = 60,
    ) -> None:
        if candidate_k <= 0 or recall_k <= 0 or rrf_k <= 0:
            raise ValueError("candidate_k, recall_k and rrf_k must be positive")
        self._retriever = retriever
        self._embedder = embedder
        self._generator = generator
        self._candidate_k = candidate_k
        self._recall_k = recall_k
        self._rrf_k = rrf_k

    def ensure_embeddings(self, video_id: str) -> None:
        try:
            missing = self._retriever.missing_embeddings(video_id)
            if not missing:
                return
            unique_texts = sorted({transcript for _, transcript in missing})
            vectors = self._embedder.embed(unique_texts)
            vector_by_text = dict(zip(unique_texts, vectors))
            updates = [
                (segment_id, vector_by_text[transcript])
                for segment_id, transcript in missing
            ]
            self._retriever.store_embeddings(updates)
        except QAError:
            raise
        except Exception as exc:
            logger.exception("Failed to prepare embeddings for video_id=%s", video_id)
            raise QAUnavailableError("Embedding preparation failed") from exc
        logger.info(
            "Embedded missing segments: video_id=%s rows=%d unique_texts=%d",
            video_id,
            len(missing),
            len(unique_texts),
        )

    def retrieve_context(
        self, video_id: str, question: str
    ) -> HybridRetrievalResult:
        """Retrieve ranked context without calling the LLM (diagnostics)."""
        self._require_segments(video_id)
        try:
            self.ensure_embeddings(video_id)
            query_embedding = self._embedder.embed([question])[0]
            return self._retriever.retrieve(
                video_id,
                question,
                query_embedding,
                candidate_k=self._candidate_k,
                recall_k=self._recall_k,
                rrf_k=self._rrf_k,
            )
        except QAError:
            raise
        except Exception as exc:
            logger.exception("Retrieval failed for video_id=%s", video_id)
            raise QAUnavailableError("Question answering retrieval is unavailable") from exc

    def ask(self, video_id: str, question: str) -> QAAnswer:
        started = time.monotonic()
        self._require_segments(video_id)
        if not self._generator.is_configured:
            raise QAConfigurationError("Question answering is not configured")

        try:
            self.ensure_embeddings(video_id)
            query_embedding = self._embedder.embed([question])[0]
            retrieval = self._retriever.retrieve(
                video_id,
                question,
                query_embedding,
                candidate_k=self._candidate_k,
                recall_k=self._recall_k,
                rrf_k=self._rrf_k,
            )
        except QAError:
            raise
        except Exception as exc:
            logger.exception("Retrieval failed for video_id=%s", video_id)
            raise QAUnavailableError("Question answering retrieval is unavailable") from exc

        if not retrieval.fused:
            logger.info(
                "QA has no context: video_id=%s question_chars=%d",
                video_id,
                len(question),
            )
            return refusal_answer()

        try:
            answer = self._generator.generate(question, retrieval.fused)
        except QAError:
            raise
        except Exception as exc:
            logger.exception("Unexpected QA generation failure")
            raise QAUnavailableError("Question answering is unavailable") from exc

        validation = validate_answer(answer, retrieval.fused)
        if not validation.valid:
            logger.info(
                "QA answer downgraded to refusal: video_id=%s reasons=%s",
                video_id,
                "; ".join(validation.reasons),
            )
            return refusal_answer()

        logger.info(
            "QA answered: video_id=%s severity=%s vector_hits=%d "
            "keyword_hits=%d fused=%d elapsed=%.2fs",
            video_id,
            answer.severity,
            len(retrieval.vector_hits),
            len(retrieval.keyword_hits),
            len(retrieval.fused),
            time.monotonic() - started,
        )
        return answer

    def _require_segments(self, video_id: str) -> int:
        try:
            count = self._retriever.count_segments(video_id)
        except Exception as exc:
            logger.exception("Failed to count segments for video_id=%s", video_id)
            raise QAUnavailableError("Question answering storage is unavailable") from exc
        if count == 0:
            raise SegmentsNotReadyError("No indexed segments for this video yet")
        return count

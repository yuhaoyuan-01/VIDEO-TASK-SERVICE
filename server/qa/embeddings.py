import logging
import os
import threading
from collections.abc import Sequence

from .errors import QAUnavailableError

logger = logging.getLogger("app.qa.embeddings")


class EmbeddingService:
    def __init__(
        self,
        model_name: str,
        *,
        device: str = "cpu",
        cache_dir: str | None = None,
        batch_size: int = 32,
    ) -> None:
        self._model_name = model_name
        self._device = device
        self._cache_dir = cache_dir
        self._batch_size = batch_size
        self._model = None
        self._lock = threading.Lock()

    def _get_model_locked(self):
        if self._model is not None:
            return self._model
        try:
            from sentence_transformers import SentenceTransformer

            if self._cache_dir:
                os.makedirs(self._cache_dir, exist_ok=True)
            self._model = SentenceTransformer(
                self._model_name,
                device=self._device,
                cache_folder=self._cache_dir,
            )
        except Exception as exc:
            logger.exception(
                "Embedding model failed to load: model=%s device=%s",
                self._model_name,
                self._device,
            )
            raise QAUnavailableError("Embedding model is unavailable") from exc
        logger.info(
            "Embedding model loaded: model=%s device=%s",
            self._model_name,
            self._device,
        )
        return self._model

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        with self._lock:
            try:
                model = self._get_model_locked()
                encoded = model.encode(
                    list(texts),
                    batch_size=self._batch_size,
                    normalize_embeddings=True,
                    show_progress_bar=False,
                    convert_to_numpy=True,
                )
            except QAUnavailableError:
                raise
            except Exception as exc:
                logger.exception("Embedding inference failed")
                raise QAUnavailableError("Embedding inference is unavailable") from exc
        return [[float(value) for value in row] for row in encoded]

class QAError(Exception):
    """Base class for errors raised by the question-answering flow."""


class SegmentsNotReadyError(QAError):
    """No segments have been indexed for the requested video."""


class QAConfigurationError(QAError):
    """Required question-answering configuration is missing."""


class QAUnavailableError(QAError):
    """A dependency needed to answer questions is unavailable."""


class QAUpstreamError(QAUnavailableError):
    """The LLM upstream failed or returned an invalid protocol response."""

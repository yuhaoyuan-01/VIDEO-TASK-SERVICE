from collections.abc import Sequence
from dataclasses import dataclass

from .models import (
    QAAnswer,
    REFUSAL_ANSWER,
    RetrievedSegment,
    extract_timestamp_markers,
)

_EPSILON = 1e-6
# [mm:ss] markers have one-second resolution; allow a one-second rounding
# tolerance when checking them against fractional Segment boundaries.
_MARKER_TOLERANCE_SECONDS = 1.0


@dataclass(frozen=True, slots=True)
class ValidationResult:
    valid: bool
    reasons: tuple[str, ...] = ()


def _merged_ranges(
    segments: Sequence[RetrievedSegment],
) -> list[tuple[float, float]]:
    """Merge the recalled Segment intervals into a sorted union."""
    raw = sorted(
        (float(segment.start_sec), float(segment.end_sec))
        for segment in segments
        if segment.end_sec >= segment.start_sec
    )
    merged: list[tuple[float, float]] = []
    for start, end in raw:
        if not merged or start > merged[-1][1] + _EPSILON:
            merged.append((start, end))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
    return merged


def _is_interval_covered(
    start: float, end: float, ranges: Sequence[tuple[float, float]]
) -> bool:
    return any(
        start >= range_start - _EPSILON and end <= range_end + _EPSILON
        for range_start, range_end in ranges
    )


def _is_marker_covered(
    seconds: float, ranges: Sequence[tuple[float, float]]
) -> bool:
    return any(
        range_start - _MARKER_TOLERANCE_SECONDS - _EPSILON
        <= seconds
        <= range_end + _MARKER_TOLERANCE_SECONDS + _EPSILON
        for range_start, range_end in ranges
    )


def _format_marker(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 60:02d}:{total % 60:02d}"


def validate_answer(
    answer: QAAnswer, segments: Sequence[RetrievedSegment]
) -> ValidationResult:
    """Check citations and [mm:ss] markers against the recalled union.

    This function is pure: it does not call the LLM or any external service.
    A citation is valid only when its entire interval lies inside the union of
    the recalled Segment intervals. For INFO answers, at least one [mm:ss]
    marker is required, and each marker must point inside that union. Markers
    are accepted within one second of the union because [mm:ss] has only
    one-second resolution while Segment boundaries can be fractional.
    """
    if answer.severity == "REFUSAL":
        return ValidationResult(valid=True)

    reasons: list[str] = []
    ranges = _merged_ranges(segments)
    if not ranges:
        return ValidationResult(False, ("no recalled segments to support citations",))

    if not answer.citations:
        reasons.append("INFO answer has no citations")

    for index, citation in enumerate(answer.citations):
        if not _is_interval_covered(citation.start_sec, citation.end_sec, ranges):
            reasons.append(
                f"citation[{index}] [{citation.start_sec:.3f}, "
                f"{citation.end_sec:.3f}] is outside the recalled Segment union"
            )

    markers = extract_timestamp_markers(answer.answer)
    if not markers:
        reasons.append("INFO answer has no [mm:ss] marker")
    else:
        for marker in markers:
            if not _is_marker_covered(marker, ranges):
                reasons.append(
                    f"marker [{_format_marker(marker)}] is outside the recalled "
                    "Segment union"
                )

    return ValidationResult(not reasons, tuple(reasons))


def ground_answer(
    answer: QAAnswer, segments: Sequence[RetrievedSegment]
) -> QAAnswer:
    """Return the answer only if it passes domain validation, otherwise refuse."""
    if validate_answer(answer, segments).valid:
        return answer
    return QAAnswer(severity="REFUSAL", answer=REFUSAL_ANSWER, citations=[])

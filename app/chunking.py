"""Timeline chunking: fixed target windows snapped to cue gaps.

The whole timeline ``[0, timeline_ms]`` is tiled by contiguous chunks whose
lengths target ``window_ms``. A chunk boundary is *legal* iff it does not
fall strictly inside any coverage cluster — a maximal merged group of
overlapping or touching cue intervals. That guarantees no cue is ever split
across chunks, while silence between cues remains covered by some chunk (so
untranscribed speech can still be heard during verification).

All functions are pure (no I/O, no app state).
"""
from __future__ import annotations

from bisect import bisect_right
from typing import Sequence

from .config import TAIL_MIN_FRACTION

Span = tuple[int, int]  # half-open [start_ms, end_ms)


def merge_coverage(cue_spans: Sequence[Span]) -> list[Span]:
    """Merge cue ``[start, end)`` intervals into maximal clusters.

    Overlapping and zero-gap-adjacent intervals merge into one cluster;
    zero/negative-duration spans are widened to 1ms (coverage only — cue
    timings themselves are never altered).
    """
    spans = sorted((max(0, a), max(b, max(0, a) + 1)) for a, b in cue_spans)
    merged: list[Span] = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            prev_a, prev_b = merged[-1]
            merged[-1] = (prev_a, max(prev_b, b))
        else:
            merged.append((a, b))
    return merged


def _cluster_strictly_containing(t: int, clusters: Sequence[Span], starts: Sequence[int]) -> Span | None:
    """Return the cluster ``(a, b)`` with ``a < t < b``, if any.

    ``starts`` must be the sorted cluster start times (precomputed for bisect).
    """
    i = bisect_right(starts, t) - 1  # last cluster with start <= t
    if i >= 0:
        a, b = clusters[i]
        if a < t < b:
            return (a, b)
    return None


def compute_chunks(cue_spans: Sequence[Span], timeline_ms: int, window_ms: int) -> list[Span]:
    """Tile ``[0, timeline_ms]`` with chunks targeting ``window_ms`` length.

    Boundaries snap to the nearest legal point (cue-gap or exact cluster
    edge) when the ideal boundary would split a cluster. The final chunk
    absorbs the remainder; if it still ends up shorter than
    ``TAIL_MIN_FRACTION × window_ms`` it is merged into the previous chunk
    (single pass — removing an interior boundary can only enlarge a chunk,
    never create a split).
    """
    timeline_ms = max(int(timeline_ms), 1)
    window_ms = max(int(window_ms), 1)
    clusters = merge_coverage(cue_spans)
    starts = [a for a, _ in clusters]

    boundaries = [0]
    s = 0
    while True:
        t = s + window_ms
        if t >= timeline_ms:
            break
        cluster = _cluster_strictly_containing(t, clusters, starts)
        if cluster is None:
            b = t  # t is in a gap (or exactly on a cluster edge): legal as-is
        else:
            a, end = cluster
            if a > s and (t - a) <= (end - t):
                b = a  # snap back to the cluster's start
            else:
                b = end  # snap forward to the cluster's end (also the only
                # legal move when the cluster began at/before s, e.g. a cue
                # longer than the window — yielding one oversized chunk)
        if b >= timeline_ms:
            break  # final chunk absorbs the remainder
        assert b > s, "boundary walk must strictly advance"
        boundaries.append(b)
        s = b
    boundaries.append(timeline_ms)

    chunks: list[Span] = list(zip(boundaries, boundaries[1:]))
    if len(chunks) > 1 and (chunks[-1][1] - chunks[-1][0]) < TAIL_MIN_FRACTION * window_ms:
        (merged_start, _), (_, merged_end) = chunks[-2], chunks[-1]
        chunks[-2:] = [(merged_start, merged_end)]

    _assert_invariants(chunks, clusters, starts, timeline_ms)
    return chunks


def assign_cues_to_chunks(cue_spans: Sequence[Span], chunks: Sequence[Span]) -> list[int]:
    """Map each cue (by its start time) to the chunk that contains it whole.

    By construction no boundary lies strictly inside a cue, so the chunk
    containing the cue's start contains the entire cue.
    """
    chunk_starts = [a for a, _ in chunks]
    assignment: list[int] = []
    for start, _end in cue_spans:
        i = bisect_right(chunk_starts, max(start, 0)) - 1
        i = min(max(i, 0), len(chunks) - 1)
        assignment.append(i)
    return assignment


def _assert_invariants(
    chunks: Sequence[Span], clusters: Sequence[Span], starts: Sequence[int], timeline_ms: int
) -> None:
    assert chunks, "at least one chunk must exist"
    assert chunks[0][0] == 0, "first chunk must start at 0"
    assert chunks[-1][1] == timeline_ms, "last chunk must end at the timeline end"
    for a, b in chunks:
        assert a < b, "chunks must be non-empty"
    for (_, end_prev), (start_next, _) in zip(chunks, chunks[1:]):
        assert end_prev == start_next, "chunks must tile contiguously"
    for _, boundary in chunks[:-1]:
        assert (
            _cluster_strictly_containing(boundary, clusters, starts) is None
        ), "an internal boundary must never split a cue cluster"

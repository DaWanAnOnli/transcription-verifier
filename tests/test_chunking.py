import random

import pytest

from app.chunking import (
    _cluster_strictly_containing,
    assign_cues_to_chunks,
    compute_chunks,
    merge_coverage,
)
from app.config import TAIL_MIN_FRACTION


def assert_invariants(chunks, cue_spans, timeline_ms, window_ms):
    """The binding guarantees: full tiling, monotonic, no cue split."""
    assert chunks[0][0] == 0
    assert chunks[-1][1] == timeline_ms
    for a, b in chunks:
        assert a < b
    for (_, e1), (s2, _) in zip(chunks, chunks[1:]):
        assert e1 == s2
    clusters = merge_coverage(cue_spans)
    starts = [a for a, _ in clusters]
    for _, boundary in chunks[:-1]:
        assert _cluster_strictly_containing(boundary, clusters, starts) is None

    # every cue wholly inside its assigned chunk
    assignment = assign_cues_to_chunks(cue_spans, chunks)
    assert len(assignment) == len(cue_spans)
    for (cue_start, cue_end), idx in zip(cue_spans, assignment):
        chunk_start, chunk_end = chunks[idx]
        if cue_end > cue_start:
            assert chunk_start <= cue_start and cue_end <= chunk_end, (
                f"cue ({cue_start},{cue_end}) not contained in chunk {chunks[idx]}"
            )
        else:  # zero-duration cue: its position must lie in the chunk
            assert chunk_start <= cue_start <= chunk_end


# ---------- coverage merging ----------

def test_merge_overlapping():
    assert merge_coverage([(0, 5_000), (4_000, 9_000)]) == [(0, 9_000)]


def test_merge_touching():
    assert merge_coverage([(0, 5_000), (5_000, 9_000)]) == [(0, 9_000)]


def test_merge_disjoint_kept():
    assert merge_coverage([(0, 1_000), (2_000, 3_000)]) == [(0, 1_000), (2_000, 3_000)]


def test_merge_zero_duration_widened():
    assert merge_coverage([(7_000, 7_000)]) == [(7_000, 7_001)]


def test_merge_unsorted_input():
    assert merge_coverage([(2_000, 3_000), (0, 1_000)]) == [(0, 1_000), (2_000, 3_000)]


# ---------- compute_chunks: deterministic cases ----------

def test_no_cues_plain_windows_with_tail_merge():
    # 100s timeline, 30s windows -> 0,30,60,90,100; tail 10s < 0.35*30s=10.5s -> merged
    chunks = compute_chunks([], 100_000, 30_000)
    assert chunks == [(0, 30_000), (30_000, 60_000), (60_000, 100_000)]
    assert_invariants(chunks, [], 100_000, 30_000)


def test_no_cues_exact_multiple():
    chunks = compute_chunks([], 90_000, 30_000)
    assert chunks == [(0, 30_000), (30_000, 60_000), (60_000, 90_000)]


def test_boundary_in_gap_used_exactly():
    spans = [(0, 10_000), (40_000, 50_000)]
    chunks = compute_chunks(spans, 60_000, 30_000)
    # t=30000 falls in the gap (10000, 40000) -> boundary exactly 30000
    assert (0, 30_000) == chunks[0]
    assert_invariants(chunks, spans, 60_000, 30_000)


def test_boundary_snaps_to_nearer_cluster_end():
    spans = [(25_000, 33_000)]
    # t=30000 inside (25000,33000): t-a=5000 > b-t=3000 -> snap to end 33000
    chunks = compute_chunks(spans, 60_000, 30_000)
    assert chunks[0] == (0, 33_000)
    assert_invariants(chunks, spans, 60_000, 30_000)


def test_boundary_snaps_to_nearer_cluster_start():
    spans = [(28_000, 40_000)]
    # t=30000 inside (28000,40000): t-a=2000 <= b-t=10000 -> snap to start 28000
    chunks = compute_chunks(spans, 60_000, 30_000)
    assert chunks[0] == (0, 28_000)
    # next walk: s=28000, t=58000 in gap -> boundary 58000; tail 2000 < 10500 -> merged
    assert chunks[-1] == (28_000, 60_000)
    assert_invariants(chunks, spans, 60_000, 30_000)


def test_cue_longer_than_window_yields_oversized_chunk():
    spans = [(10_000, 100_000)]
    chunks = compute_chunks(spans, 120_000, 30_000)
    assert (10_000, 100_000) in chunks  # the giant cue sits whole in one chunk
    assert_invariants(chunks, spans, 120_000, 30_000)


def test_trailing_silence_covered_by_cueless_chunks():
    spans = [(0, 20_000)]
    chunks = compute_chunks(spans, 100_000, 30_000)
    assert chunks[-1][1] == 100_000
    assignment = assign_cues_to_chunks(spans, chunks)
    # the cue lives in an early chunk; at least one later chunk has no cues
    cue_chunks = set(assignment)
    assert len(cue_chunks) < len(chunks)
    assert_invariants(chunks, spans, 100_000, 30_000)


def test_timeline_extends_past_media_when_cues_do():
    # caller passes timeline = max(duration, last cue end); chunks must reach it
    spans = [(0, 10_000), (70_000, 80_000)]
    chunks = compute_chunks(spans, 80_000, 30_000)
    assert chunks[-1][1] == 80_000
    assert_invariants(chunks, spans, 80_000, 30_000)


def test_single_cluster_covering_everything():
    spans = [(0, 50_000)]
    chunks = compute_chunks(spans, 50_000, 30_000)
    assert chunks == [(0, 50_000)]


def test_zero_duration_cue_assigned_once():
    spans = [(7_000, 7_000)]
    chunks = compute_chunks(spans, 60_000, 30_000)
    assignment = assign_cues_to_chunks(spans, chunks)
    assert len(assignment) == 1
    assert_invariants(chunks, spans, 60_000, 30_000)


def test_zero_duration_cue_at_timeline_end():
    spans = [(10_000, 10_000)]
    chunks = compute_chunks(spans, 10_000, 30_000)
    assert chunks[-1][1] == 10_000
    assignment = assign_cues_to_chunks(spans, chunks)
    assert assignment == [len(chunks) - 1]


def test_tiny_timeline_guard():
    chunks = compute_chunks([], 0, 30_000)
    assert chunks == [(0, 1)]


def test_window_bounds_5s_and_600s():
    spans = [(i * 4_000, i * 4_000 + 2_000) for i in range(50)]
    timeline = 220_000
    for window in (5_000, 600_000):
        chunks = compute_chunks(spans, timeline, window)
        assert_invariants(chunks, spans, timeline, window)


def test_tail_merge_applies():
    # exactly one window + a sliver -> sliver merges back
    chunks = compute_chunks([], 31_000, 30_000)
    assert chunks == [(0, 31_000)]


def test_tail_kept_when_large_enough():
    # remainder 15s >= 0.35*30s -> kept as its own chunk
    chunks = compute_chunks([], 75_000, 30_000)
    assert chunks == [(0, 30_000), (30_000, 60_000), (60_000, 75_000)]
    assert (chunks[-1][1] - chunks[-1][0]) >= TAIL_MIN_FRACTION * 30_000


def test_inputs_not_mutated():
    spans = [(5_000, 1_000_000), (0, 2_000)]
    snapshot = list(spans)
    compute_chunks(spans, 1_000_000, 30_000)
    assert spans == snapshot


# ---------- randomized property test ----------

def test_randomized_invariants():
    rng = random.Random(20260607)
    for _ in range(300):
        n_cues = rng.randint(0, 40)
        spans = []
        for _ in range(n_cues):
            start = rng.randint(0, 600_000)
            duration = rng.choice([0, rng.randint(1, 45_000)])
            spans.append((start, start + duration))
        last_end = max((b for _, b in spans), default=0)
        timeline = max(last_end, rng.randint(0, 700_000), 1)
        window = rng.choice([5_000, 12_000, 30_000, 90_000, 600_000])
        chunks = compute_chunks(spans, timeline, window)
        assert_invariants(chunks, spans, timeline, window)

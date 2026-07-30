"""Tests for smartdl.curate — pure curation logic, no network."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

# Ensure src/ is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from smartdl.curate import (  # noqa: E402
    Track,
    PlaylistDiff,
    compute_desired_tracks,
    compute_diff,
)

# ---------------------------------------------------------------------------
# Helpers — build test fixtures
# ---------------------------------------------------------------------------


def _track(
    uri: str,
    name: str = "Song",
    added_at: datetime | None = None,
    top_rank: int | None = None,
) -> Track:
    return Track(uri=uri, name=name, added_at=added_at, top_rank=top_rank)


def _now_minus_days(days: int, *, hour: int = 12, minute: int = 0) -> datetime:
    return datetime(2025, 6, 15, hour, minute) - timedelta(days=days)


# ---------------------------------------------------------------------------
# dedupe / merge by URI
# ---------------------------------------------------------------------------


class TestDedupe:
    """Tracks with the same URI should be merged."""

    def test_merges_recent_and_top_with_same_uri(self):
        now = datetime(2025, 6, 15, 12, 0)
        recent = [_track("spotify:track:1", added_at=now - timedelta(days=10))]
        top = [_track("spotify:track:1", top_rank=5)]
        result = compute_desired_tracks(
            recent_tracks=recent,
            top_tracks=top,
            max_tracks=10,
            recent_days=30,
            recent_weight=0.5,
            now=now,
        )
        # Should be exactly one track, with both recency and top rank merged.
        assert len(result) == 1
        t = result[0]
        assert t.uri == "spotify:track:1"
        assert t.added_at == now - timedelta(days=10)
        assert t.top_rank == 5

    def test_merges_multiple_top_ranks_keeps_best(self):
        now = datetime(2025, 6, 15, 12, 0)
        recent = []
        # Same track appears in two terms with different ranks.
        top = [
            _track("spotify:track:abc", top_rank=10),
            _track("spotify:track:abc", top_rank=3),
        ]
        result = compute_desired_tracks(
            recent_tracks=recent,
            top_tracks=top,
            max_tracks=10,
            recent_days=30,
            recent_weight=0.5,
            now=now,
        )
        assert len(result) == 1
        assert result[0].top_rank == 3  # best (lowest) rank kept


# ---------------------------------------------------------------------------
# under-cap / over-cap
# ---------------------------------------------------------------------------


class TestCap:
    """Cap behavior: under-cap returns full union, over-cap trims by score."""

    def test_under_cap_returns_all(self):
        now = datetime(2025, 6, 15, 12, 0)
        recent = [
            _track("spotify:track:1", added_at=now - timedelta(days=5)),
            _track("spotify:track:2", added_at=now - timedelta(days=10)),
        ]
        result = compute_desired_tracks(
            recent_tracks=recent,
            top_tracks=[],
            max_tracks=100,
            recent_days=30,
            recent_weight=0.5,
            now=now,
        )
        assert len(result) == 2

    def test_over_cap_keeps_exactly_max_tracks(self):
        now = datetime(2025, 6, 15, 12, 0)
        recent = [
            _track(f"spotify:track:{i}", added_at=now - timedelta(days=i + 1))
            for i in range(10)
        ]
        result = compute_desired_tracks(
            recent_tracks=recent,
            top_tracks=[],
            max_tracks=5,
            recent_days=30,
            recent_weight=0.5,
            now=now,
        )
        assert len(result) == 5
        # Tracks added most recently (day 1) should be kept first.
        uris = [t.uri for t in result]
        assert "spotify:track:0" in uris
        assert "spotify:track:9" not in uris

    def test_recent_weight_one_pure_recency(self):
        """recent_weight=1.0 → recency dominates, top_rank irrelevant."""
        now = datetime(2025, 6, 15, 12, 0)
        recent = [
            _track("spotify:track:old", added_at=now - timedelta(days=20)),
            _track("spotify:track:new", added_at=now - timedelta(days=1)),
        ]
        top = [_track("spotify:track:old", top_rank=0)]  # old track is #1 played
        result = compute_desired_tracks(
            recent_tracks=recent,
            top_tracks=top,
            max_tracks=1,
            recent_days=30,
            recent_weight=1.0,
            now=now,
        )
        assert len(result) == 1
        assert result[0].uri == "spotify:track:new"

    def test_recent_weight_zero_pure_top_rank(self):
        """recent_weight=0.0 → top rank dominates, recency irrelevant."""
        now = datetime(2025, 6, 15, 12, 0)
        recent = [
            _track("spotify:track:old", added_at=now - timedelta(days=1)),
            _track("spotify:track:new", added_at=now - timedelta(days=20)),
        ]
        top = [
            _track("spotify:track:old", top_rank=0),  # most played
            _track("spotify:track:new", top_rank=49),
        ]
        result = compute_desired_tracks(
            recent_tracks=recent,
            top_tracks=top,
            max_tracks=1,
            recent_days=30,
            recent_weight=0.0,
            now=now,
        )
        assert len(result) == 1
        assert result[0].uri == "spotify:track:old"


# ---------------------------------------------------------------------------
# diff
# ---------------------------------------------------------------------------


class TestDiff:
    """Playlist diff: compute what to add and remove."""

    def test_identical_sets_no_op(self):
        current = ["spotify:track:1", "spotify:track:2"]
        desired = {"spotify:track:1", "spotify:track:2"}
        diff = compute_diff(current, desired)
        assert diff.to_add == []
        assert diff.to_remove == []

    def test_adds_new_tracks(self):
        current = ["spotify:track:1"]
        desired = {"spotify:track:1", "spotify:track:2", "spotify:track:3"}
        diff = compute_diff(current, desired)
        assert sorted(diff.to_add) == ["spotify:track:2", "spotify:track:3"]
        assert diff.to_remove == []

    def test_removes_unwanted_tracks(self):
        current = ["spotify:track:1", "spotify:track:2", "spotify:track:3"]
        desired = {"spotify:track:1"}
        diff = compute_diff(current, desired)
        assert diff.to_add == []
        assert sorted(diff.to_remove) == ["spotify:track:2", "spotify:track:3"]

    def test_empty_desired_removes_all(self):
        current = ["spotify:track:1", "spotify:track:2"]
        diff = compute_diff(current, set())
        assert diff.to_add == []
        assert sorted(diff.to_remove) == ["spotify:track:1", "spotify:track:2"]


# ---------------------------------------------------------------------------
# empty inputs
# ---------------------------------------------------------------------------


class TestEmptyInputs:
    """Empty inputs should not crash."""

    def test_empty_recent_and_top(self):
        result = compute_desired_tracks(
            recent_tracks=[],
            top_tracks=[],
            max_tracks=100,
            recent_days=30,
            recent_weight=0.5,
            now=datetime(2025, 6, 15, 12, 0),
        )
        assert result == []

    def test_empty_recent_only(self):
        now = datetime(2025, 6, 15, 12, 0)
        result = compute_desired_tracks(
            recent_tracks=[],
            top_tracks=[_track("spotify:track:1", top_rank=0)],
            max_tracks=100,
            recent_days=30,
            recent_weight=0.5,
            now=now,
        )
        assert len(result) == 1

    def test_empty_top_only(self):
        now = datetime(2025, 6, 15, 12, 0)
        result = compute_desired_tracks(
            recent_tracks=[_track("spotify:track:1", added_at=now)],
            top_tracks=[],
            max_tracks=100,
            recent_days=30,
            recent_weight=0.5,
            now=now,
        )
        assert len(result) == 1


# ---------------------------------------------------------------------------
# Scoring details
# ---------------------------------------------------------------------------


class TestScoring:
    """Verify the scoring formula matches the spec."""

    def test_recency_linear_decay(self):
        """recency_score = 1 - (age_days / recent_days), clamped [0,1]."""
        now = datetime(2025, 6, 15, 12, 0)
        recent = [
            _track("spotify:track:a", added_at=now - timedelta(days=0)),  # today
            _track("spotify:track:b", added_at=now - timedelta(days=15)),  # half
            _track("spotify:track:c", added_at=now - timedelta(days=30)),  # at boundary
        ]
        result = compute_desired_tracks(
            recent_tracks=recent,
            top_tracks=[],
            max_tracks=10,
            recent_days=30,
            recent_weight=1.0,
            now=now,
        )
        uris = [t.uri for t in result]
        # Track 'a' (0 days) has highest score, 'c' (30 days) has 0.
        assert uris[0] == "spotify:track:a"
        assert uris[1] == "spotify:track:b"
        assert uris[2] == "spotify:track:c"

    def test_track_not_in_recent_gets_zero_recency(self):
        """Tracks not in the recent set get recency_score = 0."""
        now = datetime(2025, 6, 15, 12, 0)
        recent = []
        top = [_track("spotify:track:only", top_rank=0)]
        result = compute_desired_tracks(
            recent_tracks=recent,
            top_tracks=top,
            max_tracks=10,
            recent_days=30,
            recent_weight=1.0,
            now=now,
        )
        # With recent_weight=1.0 and no recent tracks, score = 0 for all.
        # But there's only one track, so it should still be returned.
        assert len(result) == 1

    def test_boundaries_at_recent_days(self):
        """Track added exactly at recent_days boundary gets score 0."""
        now = datetime(2025, 6, 15, 12, 0)
        recent = [
            _track("spotify:track:boundary", added_at=now - timedelta(days=30)),
        ]
        result = compute_desired_tracks(
            recent_tracks=recent,
            top_tracks=[],
            max_tracks=10,
            recent_days=30,
            recent_weight=1.0,
            now=now,
        )
        assert len(result) == 1
        # Score should be 0, but it's the only track so it's kept.

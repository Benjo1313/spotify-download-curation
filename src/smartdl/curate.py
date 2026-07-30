"""Pure curation logic — union, dedupe, score, trim, diff.

This module is the functional core. It is **pure**: plain data in, plain data
out, no `import spotipy`, no clock/network/env access.  Callers pass ``now`` in
explicitly so recency tests are deterministic.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Immutable value types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Track:
    """A single Spotify track with optional recency + popularity signals.

    Attributes:
        uri: Spotify track URI (the dedupe key).
        name: Display name (informational, not used in scoring).
        added_at: When the track was liked, or ``None`` if not in recent set.
        top_rank: Best (lowest) rank across all ``top_terms``, or ``None``.
    """

    uri: str
    name: str
    added_at: datetime | None
    top_rank: int | None
    artists: tuple[str, ...] = ()
    isrc: str | None = None


@dataclass(frozen=True)
class PlaylistDiff:
    """The delta between two playlist URI sets.

    Attributes:
        to_add: URIs to add to the playlist.
        to_remove: URIs to remove from the playlist.
    """

    to_add: list[str] = field(default_factory=list)
    to_remove: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Pure scoring helpers
# ---------------------------------------------------------------------------


def _recency_score(added_at: datetime | None, now: datetime, recent_days: int) -> float:
    """Linear-decay recency score in [0, 1].

    ``recency_score = 1 - (age_days / recent_days)``, clamped to [0, 1].

    Returns 0 if the track has no ``added_at`` timestamp (not in recent set).
    """
    if added_at is None:
        return 0.0
    age = (now - added_at).total_seconds() / 86400.0
    if age >= recent_days:
        return 0.0
    score = 1.0 - (age / recent_days)
    return max(0.0, min(1.0, score))


def _top_score(top_rank: int | None) -> float:
    """Inverse top-rank score in [0, 1].

    Rank 0 → 1.0 (most played).  Tracks not in any top set get 0.
    """
    if top_rank is None:
        return 0.0
    # Spotify returns up to 50 per term.  Invert so lower rank → higher score.
    # We use a generous denominator (100) so even rank-49 scores well.
    return max(0.0, 1.0 - (top_rank / 100.0))


def _combined_score(
    recency: float, top: float, recent_weight: float
) -> float:
    """Blend recency and top scores by the configured weight."""
    return recent_weight * recency + (1.0 - recent_weight) * top


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def compute_desired_tracks(
    *,
    recent_tracks: list[Track],
    top_tracks: list[Track],
    max_tracks: int,
    recent_days: int,
    recent_weight: float,
    now: datetime,
) -> list[Track]:
    """Produce the final ordered list of tracks for the Smart Downloads playlist.

    Algorithm (idempotent):
    1. **Union + dedupe** by URI.  A track may appear in both sets — merge its
       recency and best top-rank.
    2. **Cap** at ``max_tracks`` by scoring each track and keeping the highest.

    Args:
        recent_tracks: Tracks from ``current_user_saved_tracks()`` filtered to
            ``added_at >= now - recent_days``.
        top_tracks: Tracks from all ``current_user_top_tracks()`` calls.
        max_tracks: Storage budget — cap the result size.
        recent_days: Window for "recently added" (used in scoring).
        recent_weight: Blend weight for recency vs top-rank (0..1).
        now: Reference time — passed in so tests are deterministic.

    Returns:
        Deduplicated, scored, capped list of tracks ordered by score (highest first).
    """
    # --- 1. Union + dedupe by URI -------------------------------------------
    by_uri: dict[str, Track] = {}
    for t in recent_tracks + top_tracks:
        existing = by_uri.get(t.uri)
        if existing is None:
            by_uri[t.uri] = t
        else:
            # Merge: keep newer added_at, keep best (lowest) top_rank.
            merged_added = existing.added_at
            if t.added_at is not None:
                if merged_added is None or t.added_at > merged_added:
                    merged_added = t.added_at
            merged_rank = existing.top_rank
            if t.top_rank is not None:
                if merged_rank is None or t.top_rank < merged_rank:
                    merged_rank = t.top_rank
            by_uri[t.uri] = Track(
                uri=t.uri,
                name=t.name,
                added_at=merged_added,
                top_rank=merged_rank,
                artists=t.artists or existing.artists,
                isrc=t.isrc or existing.isrc,
            )

    tracks = list(by_uri.values())

    # --- 2. Score + sort + cap ----------------------------------------------
    scored: list[tuple[float, Track]] = []
    for t in tracks:
        rec = _recency_score(t.added_at, now, recent_days)
        tp = _top_score(t.top_rank)
        score = _combined_score(rec, tp, recent_weight)
        scored.append((score, t))

    scored.sort(key=lambda x: x[0], reverse=True)

    # Return tracks sorted by score descending (highest first).
    return [t for _score, t in scored[:max_tracks]]


def compute_diff(current_uris: list[str], desired_uris: set[str]) -> PlaylistDiff:
    """Compute the delta between the current playlist and the desired state.

    Args:
        current_uris: URIs currently in the playlist.
        desired_uris: URIs we want in the playlist.

    Returns:
        A :class:`PlaylistDiff` with ``to_add`` and ``to_remove`` lists.

    Preserves existing entries — only touches the delta.
    """
    current_set = set(current_uris)
    to_add = [uri for uri in desired_uris if uri not in current_set]
    to_remove = [uri for uri in current_uris if uri not in desired_uris]
    return PlaylistDiff(to_add=to_add, to_remove=to_remove)

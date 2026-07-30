"""Spotify API wrappers — thin service layer over a ``SpotifyClient`` Protocol.

This module is the **imperative shell**: it touches the outside world (network,
OAuth, pagination).  The pure curation logic lives in ``curate.py``.

Design:
- ``SpotifyClient`` is a ``Protocol`` describing only the methods we call.
- ``SpotifyService`` depends on the Protocol, not on spotipy directly.
- Tests supply a hand-written fake implementing the Protocol.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, Final, Protocol, runtime_checkable

from smartdl.curate import Track

logger = logging.getLogger(__name__)

# API limit for playlist mutations.
BATCH_SIZE: Final = 100


# ---------------------------------------------------------------------------
# Protocol: the Spotify client interface we depend on
# ---------------------------------------------------------------------------


@runtime_checkable
class SpotifyClient(Protocol):
    """Minimal Spotify Web API surface we actually call.

    This Protocol is intentionally small — it describes only the methods our
    service uses, so tests can supply a hand-written fake without mocking
    spotipy internals.
    """

    def current_user_saved_tracks(
        self, limit: int = 50, offset: int = 0
    ) -> dict[str, Any]: ...

    def current_user_top_tracks(
        self, time_range: str = "medium_term", limit: int = 50
    ) -> dict[str, Any]: ...

    def current_user_playlists(
        self, limit: int = 20, offset: int = 0
    ) -> dict[str, Any]: ...

    def current_user_playlist_create(
        self,
        name: str,
        public: bool = True,
        collaborative: bool = False,
        description: str = "",
    ) -> dict[str, Any]: ...

    def playlist_items(
        self, playlist_id: str, limit: int = 100, offset: int = 0
    ) -> dict[str, Any]: ...

    def playlist_add_items(
        self, playlist_id: str, uris: list[str], position: int | None = None
    ) -> dict[str, Any]: ...

    def playlist_remove_all_occurrences_of_items(
        self, playlist_id: str, uris: list[str], snapshot_id: str | None = None
    ) -> dict[str, Any]: ...

    def playlist_reorder_items(
        self,
        playlist_id: str,
        range_start: int,
        insert_before: int,
        range_length: int = 1,
        snapshot_id: str | None = None,
    ) -> dict[str, Any]: ...


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def chunked(items: list[str], size: int) -> list[list[str]]:
    """Split a list into chunks of at most ``size`` items."""
    return [items[i : i + size] for i in range(0, len(items), size)]


def _longest_increasing_subsequence(values: list[int]) -> set[int]:
    """Return indexes belonging to one longest increasing subsequence."""
    if not values:
        return set()
    lengths = [1] * len(values)
    previous = [-1] * len(values)
    best_index = 0
    for index, value in enumerate(values):
        for prior in range(index):
            if values[prior] < value and lengths[prior] + 1 > lengths[index]:
                lengths[index] = lengths[prior] + 1
                previous[index] = prior
        if lengths[index] > lengths[best_index]:
            best_index = index

    indexes: set[int] = set()
    while best_index >= 0:
        indexes.add(best_index)
        best_index = previous[best_index]
    return indexes


def _extract_track_obj(item: dict[str, Any]) -> dict[str, Any] | None:
    """Return the track object from a response item across Spotify's shapes.

    The Web API nests the track differently depending on the endpoint:

    - **Saved tracks** and classic **playlist items** nest it under ``track``.
    - **Newer playlist items** nest it under ``item``.
    - **Top tracks** return the track object *directly* in ``items`` (no wrapper).

    Returns ``None`` for local files / podcast episodes (no Spotify track URI).
    """
    for key in ("track", "item"):
        nested = item.get(key)
        if isinstance(nested, dict):
            return nested
    # Top-tracks: the item itself is the track object.
    if item.get("uri"):
        return item
    return None


def _parse_track(item: dict[str, Any]) -> Track | None:
    """Extract a Track from a saved-track or top-track API response item.

    Returns ``None`` for local files (no Spotify URI).
    """
    track = _extract_track_obj(item)
    if track is None:
        return None
    uri = track.get("uri")
    if not uri:
        return None
    return Track(
        uri=uri,
        name=track.get("name", ""),
        added_at=None,  # overwritten by caller for recent tracks
        top_rank=None,  # overwritten by caller for top tracks
        artists=tuple(
            artist.get("name", "")
            for artist in track.get("artists", [])
            if isinstance(artist, dict) and artist.get("name")
        ),
        isrc=(track.get("external_ids") or {}).get("isrc"),
    )


def _parse_saved_track_item(item: dict[str, Any], now: datetime, recent_days: int) -> Track | None:
    """Parse a saved-track item, filtering by recency."""
    track = _parse_track(item)
    if track is None:
        return None

    # added_at can be at item level or inside track dict.
    added_at_str = item.get("added_at") or item.get("track", {}).get("added_at")
    if added_at_str is None:
        return None

    try:
        added_at = datetime.fromisoformat(added_at_str.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        logger.warning("Could not parse added_at: %r", added_at_str)
        return None

    # Normalize to tz-aware UTC so downstream arithmetic never mixes
    # naive/aware datetimes (Spotify always sends UTC).
    if added_at.tzinfo is None:
        added_at = added_at.replace(tzinfo=timezone.utc)

    # Filter by recent_days.
    if (now - added_at).total_seconds() > recent_days * 86400:
        return None

    return Track(
        uri=track.uri,
        name=track.name,
        added_at=added_at,
        top_rank=None,
        artists=track.artists,
        isrc=track.isrc,
    )


def _parse_top_track_item(item: dict[str, Any], rank: int) -> Track | None:
    """Parse a top-track item with its rank position."""
    track = _parse_track(item)
    if track is None:
        return None
    return Track(
        uri=track.uri,
        name=track.name,
        added_at=None,
        top_rank=rank,
        artists=track.artists,
        isrc=track.isrc,
    )


def merge_top_tracks(top_tracks_by_term: Mapping[str, Sequence[Track]]) -> list[Track]:
    """Deduplicate top-track interval results, keeping each URI's best rank."""
    by_uri: dict[str, Track] = {}
    for tracks in top_tracks_by_term.values():
        for track in tracks:
            existing = by_uri.get(track.uri)
            if existing is None or (
                track.top_rank is not None
                and (existing.top_rank is None or track.top_rank < existing.top_rank)
            ):
                by_uri[track.uri] = track
    return list(by_uri.values())


# ---------------------------------------------------------------------------
# Service: higher-level operations
# ---------------------------------------------------------------------------


class SpotifyService:
    """Higher-level Spotify operations composing the raw API calls.

    Depends on the ``SpotifyClient`` Protocol, not on spotipy directly.
    """

    def __init__(self, client: SpotifyClient) -> None:
        self.client = client

    # -- Recently added ------------------------------------------------------

    def get_recent_tracks(
        self, *, now: datetime, recent_days: int
    ) -> list[Track]:
        """Fetch recently-liked tracks, paginating through all results.

        Filters by ``added_at >= now - recent_days``.
        """
        # Normalize to tz-aware UTC so comparisons never mix naive/aware.
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        tracks: list[Track] = []
        offset = 0
        limit = 50

        while True:
            response = self.client.current_user_saved_tracks(limit=limit, offset=offset)
            items = response.get("items", [])
            for item in items:
                track = _parse_saved_track_item(item, now, recent_days)
                if track is not None:
                    tracks.append(track)

            next_url = response.get("next")
            if next_url is None:
                break
            offset += limit

        return tracks

    # -- Most played ---------------------------------------------------------

    def get_top_tracks_by_term(self, *, terms: list[str]) -> dict[str, list[Track]]:
        """Fetch most-played tracks while preserving each source time range."""
        tracks_by_term: dict[str, list[Track]] = {}
        for term in terms:
            response = self.client.current_user_top_tracks(time_range=term, limit=50)
            tracks: list[Track] = []
            for rank, item in enumerate(response.get("items", [])):
                track = _parse_top_track_item(item, rank)
                if track is not None:
                    tracks.append(track)
            tracks_by_term[term] = tracks
        return tracks_by_term

    def get_top_tracks(self, *, terms: list[str]) -> list[Track]:
        """Fetch and deduplicate most-played tracks across time ranges."""
        return merge_top_tracks(self.get_top_tracks_by_term(terms=terms))

    # -- Playlist operations -------------------------------------------------

    def get_playlist_uris(self, playlist_id: str) -> list[str]:
        """Read all URIs from a playlist, paginating through all items."""
        uris: list[str] = []
        offset = 0
        limit = 100

        while True:
            response = self.client.playlist_items(
                playlist_id=playlist_id, limit=limit, offset=offset
            )
            items = response.get("items", [])
            for item in items:
                track = _extract_track_obj(item)
                if track and track.get("uri"):
                    uris.append(track["uri"])

            next_url = response.get("next")
            if next_url is None:
                break
            offset += limit

        return uris

    def find_or_create_playlist(
        self, name: str, *, make_public: bool
    ) -> dict[str, Any]:
        """Find a playlist by name, or create it if missing.

        Returns the playlist dict (with ``id`` and ``name``).
        """
        # Search existing playlists.
        offset = 0
        limit = 50
        while True:
            response = self.client.current_user_playlists(limit=limit, offset=offset)
            for playlist in response.get("items", []):
                if playlist.get("name") == name:
                    return playlist

            next_url = response.get("next")
            if next_url is None:
                break
            offset += limit

        # Not found — create it for the authenticated user.  spotipy's
        # current_user_playlist_create targets /me's playlists, so no user id
        # lookup is needed (user_playlist_create is deprecated upstream).
        return self.client.current_user_playlist_create(
            name=name,
            public=make_public,
            description="Auto-curated by Spotify Smart Downloads.",
        )

    def apply_delta(
        self,
        playlist_id: str,
        *,
        to_add: list[str],
        to_remove: list[str],
    ) -> None:
        """Apply a playlist delta in chunks of 100 (API limit)."""
        for batch in chunked(to_add, BATCH_SIZE):
            self.client.playlist_add_items(playlist_id, batch)

        for batch in chunked(to_remove, BATCH_SIZE):
            self.client.playlist_remove_all_occurrences_of_items(playlist_id, batch)

    def reorder_playlist(
        self,
        playlist_id: str,
        current_uris: list[str],
        desired_uris: list[str],
    ) -> int:
        """Move playlist items into the desired order with minimal changes.

        Spotify exposes item moves rather than a general sort operation. The
        local working list mirrors each successful move so later indexes are
        calculated against the state Spotify should now have.
        """
        if current_uris == desired_uris:
            return 0
        if len(current_uris) != len(desired_uris) or set(current_uris) != set(desired_uris):
            logger.warning(
                "Skipping playlist reorder because current and desired items differ"
            )
            return 0
        if len(current_uris) != len(set(current_uris)):
            logger.warning("Skipping playlist reorder because the playlist contains duplicates")
            return 0

        working = list(current_uris)
        desired_positions = {uri: index for index, uri in enumerate(desired_uris)}
        current_target_positions = [desired_positions[uri] for uri in current_uris]
        stable_indexes = _longest_increasing_subsequence(current_target_positions)
        stable_uris = {
            current_uris[index]
            for index in stable_indexes
        }
        moves = 0
        for target_index, uri in enumerate(desired_uris):
            if uri in stable_uris:
                continue
            if working[target_index] == uri:
                continue
            source_index = working.index(uri)
            self.client.playlist_reorder_items(
                playlist_id=playlist_id,
                range_start=source_index,
                insert_before=target_index,
                range_length=1,
            )
            moved = working.pop(source_index)
            working.insert(target_index, moved)
            moves += 1
        return moves

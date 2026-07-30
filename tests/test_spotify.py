"""Tests for smartdl.spotify — API wrappers with a Protocol-based fake client."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

# Ensure src/ is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from smartdl.spotify import (  # noqa: E402
    SpotifyClient,
    SpotifyService,
    _extract_track_obj,
    chunked,
)

# Re-export service methods for convenience in tests.
find_or_create_playlist = SpotifyService.find_or_create_playlist
get_current_playlist_uris = SpotifyService.get_playlist_uris
apply_playlist_delta = SpotifyService.apply_delta

# ---------------------------------------------------------------------------
# Fake Spotify client implementing the Protocol
# ---------------------------------------------------------------------------


class FakeSpotifyClient:
    """Hand-written fake implementing the SpotifyClient Protocol."""

    def __init__(self) -> None:
        self.saved_tracks_pages: list[dict[str, Any]] = []
        self.saved_tracks_call_count: int = 0
        self.top_tracks_calls: list[dict[str, Any]] = []
        self.playlists: dict[str, dict[str, Any]] = {}
        self.playlist_items_store: dict[str, list[str]] = {}
        self.added_items: list[set[str]] = []
        self.removed_items: list[set[str]] = []
        self.reordered_items: list[dict[str, int | str | None]] = []

    # -- API surface the Protocol requires ---------------------------------

    def current_user_saved_tracks(self, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        if not self.saved_tracks_pages:
            return {"items": [], "next": None}
        # Return the appropriate page based on offset.
        page_index = offset // limit
        if page_index < len(self.saved_tracks_pages):
            return self.saved_tracks_pages[page_index]
        return {"items": [], "next": None}

    def current_user_top_tracks(self, time_range: str = "medium_term", limit: int = 50) -> dict[str, Any]:
        self.top_tracks_calls.append({"time_range": time_range, "limit": limit})
        for call in self.top_tracks_calls:
            if call.get("_data"):
                return call["_data"]
        return {"items": []}

    def current_user_playlists(self, limit: int = 20, offset: int = 0) -> dict[str, Any]:
        playlists = list(self.playlists.values())
        return {"items": playlists[offset : offset + limit], "next": None}

    def current_user_playlist_create(
        self,
        name: str,
        public: bool = True,
        collaborative: bool = False,
        description: str = "",
    ) -> dict[str, Any]:
        playlist_id = f"fake-playlist-{len(self.playlists)}"
        playlist = {
            "id": playlist_id,
            "name": name,
            "public": public,
            "collaborative": collaborative,
        }
        self.playlists[playlist_id] = playlist
        return playlist

    def playlist_items(
        self, playlist_id: str, limit: int = 100, offset: int = 0
    ) -> dict[str, Any]:
        items = self.playlist_items_store.get(playlist_id, [])
        # Real playlist items nest the track under "item" (not "track").
        track_objects = [{"item": {"id": uri.split(":")[-1], "uri": uri}} for uri in items]
        # Simulate offset.
        if offset > 0:
            track_objects = track_objects[offset:]
        return {"items": track_objects[:limit], "next": None}

    def playlist_add_items(
        self, playlist_id: str, uris: list[str], position: int | None = None
    ) -> dict[str, Any]:
        self.added_items.append(set(uris))
        if playlist_id not in self.playlist_items_store:
            self.playlist_items_store[playlist_id] = []
        self.playlist_items_store[playlist_id].extend(uris)
        return {}

    def playlist_remove_all_occurrences_of_items(
        self, playlist_id: str, uris: list[str], snapshot_id: str | None = None
    ) -> dict[str, Any]:
        self.removed_items.append(set(uris))
        if playlist_id in self.playlist_items_store:
            for uri in uris:
                if uri in self.playlist_items_store[playlist_id]:
                    self.playlist_items_store[playlist_id].remove(uri)
        return {}

    def playlist_reorder_items(
        self,
        playlist_id: str,
        range_start: int,
        insert_before: int,
        range_length: int = 1,
        snapshot_id: str | None = None,
    ) -> dict[str, Any]:
        self.reordered_items.append(
            {
                "playlist_id": playlist_id,
                "range_start": range_start,
                "insert_before": insert_before,
                "range_length": range_length,
                "snapshot_id": snapshot_id,
            }
        )
        items = self.playlist_items_store[playlist_id]
        moved = items[range_start : range_start + range_length]
        del items[range_start : range_start + range_length]
        items[insert_before:insert_before] = moved
        return {}


# ---------------------------------------------------------------------------
# _extract_track_obj — handles every response shape Spotify actually returns
# ---------------------------------------------------------------------------


class TestExtractTrackObj:
    """Lock in the track-object shapes the live API returns per endpoint."""

    def test_saved_track_nested_under_track(self):
        """Saved tracks / classic playlist items nest under 'track'."""
        track = {"uri": "spotify:track:a", "name": "A"}
        assert _extract_track_obj({"track": track}) == track

    def test_playlist_item_nested_under_item(self):
        """Newer playlist items nest the track under 'item', not 'track'."""
        track = {"uri": "spotify:track:b", "name": "B"}
        assert _extract_track_obj({"item": track}) == track

    def test_top_track_is_the_item_itself(self):
        """Top tracks are returned as the track object directly (no wrapper)."""
        track = {"uri": "spotify:track:c", "name": "C"}
        assert _extract_track_obj(track) == track

    def test_local_file_returns_none(self):
        """Local files / episodes with no track URI yield None."""
        assert _extract_track_obj({"track": None}) is None
        assert _extract_track_obj({"item": None}) is None
        assert _extract_track_obj({}) is None


# ---------------------------------------------------------------------------
# chunked
# ---------------------------------------------------------------------------


class TestChunked:
    """Test the chunked() helper splits lists into ≤N batches."""

    def test_empty_list(self):
        assert list(chunked([], 100)) == []

    def test_single_chunk(self):
        items = [f"uri-{i}" for i in range(50)]
        result = list(chunked(items, 100))
        assert len(result) == 1
        assert result[0] == items

    def test_multiple_chunks(self):
        items = [f"uri-{i}" for i in range(250)]
        result = list(chunked(items, 100))
        assert len(result) == 3
        assert len(result[0]) == 100
        assert len(result[1]) == 100
        assert len(result[2]) == 50

    def test_chunk_size_larger_than_list(self):
        items = ["a", "b", "c"]
        result = list(chunked(items, 100))
        assert len(result) == 1
        assert result[0] == items

    def test_chunk_size_one(self):
        items = ["a", "b", "c"]
        result = list(chunked(items, 1))
        assert len(result) == 3
        assert all(len(c) == 1 for c in result)


# ---------------------------------------------------------------------------
# get_current_playlist_uris
# ---------------------------------------------------------------------------


class TestGetCurrentPlaylistUris:
    """Test paginated reading of playlist items."""

    def test_returns_all_uris(self):
        client = FakeSpotifyClient()
        client.playlist_items_store["pl1"] = ["spotify:track:a", "spotify:track:b", "spotify:track:c"]
        svc = SpotifyService(client)
        uris = get_current_playlist_uris(svc, "pl1")
        assert uris == ["spotify:track:a", "spotify:track:b", "spotify:track:c"]

    def test_empty_playlist(self):
        client = FakeSpotifyClient()
        svc = SpotifyService(client)
        uris = get_current_playlist_uris(svc, "pl1")
        assert uris == []


# ---------------------------------------------------------------------------
# find_or_create_playlist
# ---------------------------------------------------------------------------


class TestFindOrCreatePlaylist:
    """Test find-or-create logic — returns existing playlist by name."""

    def test_returns_existing_playlist(self):
        client = FakeSpotifyClient()
        client.playlists["pl1"] = {
            "id": "pl1",
            "name": "Smart Downloads",
            "public": False,
        }
        svc = SpotifyService(client)
        playlist = find_or_create_playlist(svc, "Smart Downloads", make_public=False)
        assert playlist["id"] == "pl1"

    def test_creates_if_not_found(self):
        client = FakeSpotifyClient()
        svc = SpotifyService(client)
        playlist = find_or_create_playlist(svc, "Smart Downloads", make_public=True)
        assert playlist["name"] == "Smart Downloads"
        assert playlist["public"] is True

    def test_returns_first_match(self):
        client = FakeSpotifyClient()
        client.playlists["pl1"] = {
            "id": "pl1",
            "name": "Smart Downloads",
            "public": False,
        }
        client.playlists["pl2"] = {
            "id": "pl2",
            "name": "Smart Downloads",
            "public": True,
        }
        svc = SpotifyService(client)
        playlist = find_or_create_playlist(svc, "Smart Downloads", make_public=False)
        assert playlist["id"] == "pl1"


# ---------------------------------------------------------------------------
# apply_playlist_delta
# ---------------------------------------------------------------------------


class TestApplyPlaylistDelta:
    """Test mutating the playlist via add/remove chunks."""

    def test_adds_items_in_chunks(self):
        client = FakeSpotifyClient()
        client.playlist_items_store["pl1"] = ["spotify:track:a"]
        svc = SpotifyService(client)

        # Simulate adding 250 tracks.
        to_add = [f"spotify:track:extra_{i}" for i in range(250)]
        apply_playlist_delta(svc, "pl1", to_add=to_add, to_remove=[])

        # Should have been chunked into 3 batches of 100, 100, 50.
        assert len(client.added_items) == 3
        assert len(client.added_items[0]) == 100
        assert len(client.added_items[1]) == 100
        assert len(client.added_items[2]) == 50

    def test_removes_items_in_chunks(self):
        client = FakeSpotifyClient()
        client.playlist_items_store["pl1"] = [f"spotify:track:old_{i}" for i in range(150)]
        svc = SpotifyService(client)

        to_remove = [f"spotify:track:old_{i}" for i in range(150)]
        apply_playlist_delta(svc, "pl1", to_add=[], to_remove=to_remove)

        # Should have been chunked into 2 batches.
        assert len(client.removed_items) == 2
        assert len(client.removed_items[0]) == 100
        assert len(client.removed_items[1]) == 50

    def test_no_mutations_for_empty_delta(self):
        client = FakeSpotifyClient()
        svc = SpotifyService(client)
        apply_playlist_delta(svc, "pl1", to_add=[], to_remove=[])
        assert client.added_items == []
        assert client.removed_items == []


class TestReorderPlaylist:
    """Test stable playlist reordering through Spotify's reorder endpoint."""

    def test_moves_items_only_when_order_differs(self):
        client = FakeSpotifyClient()
        client.playlist_items_store["pl1"] = [
            "spotify:track:a",
            "spotify:track:c",
            "spotify:track:b",
        ]
        svc = SpotifyService(client)

        moves = svc.reorder_playlist(
            "pl1",
            ["spotify:track:a", "spotify:track:c", "spotify:track:b"],
            ["spotify:track:a", "spotify:track:b", "spotify:track:c"],
        )

        assert moves == 1
        assert client.playlist_items_store["pl1"] == [
            "spotify:track:a",
            "spotify:track:b",
            "spotify:track:c",
        ]
        assert len(client.reordered_items) == 1

    def test_moves_an_item_to_the_end_using_spotify_indexes(self):
        client = FakeSpotifyClient()
        client.playlist_items_store["pl1"] = [
            "spotify:track:a",
            "spotify:track:b",
            "spotify:track:c",
        ]
        svc = SpotifyService(client)

        moves = svc.reorder_playlist(
            "pl1",
            ["spotify:track:a", "spotify:track:b", "spotify:track:c"],
            ["spotify:track:b", "spotify:track:c", "spotify:track:a"],
        )

        assert moves == 1
        assert client.playlist_items_store["pl1"] == [
            "spotify:track:b",
            "spotify:track:c",
            "spotify:track:a",
        ]

        assert svc.reorder_playlist(
            "pl1",
            client.playlist_items_store["pl1"],
            client.playlist_items_store["pl1"],
        ) == 0
        assert len(client.reordered_items) == 1


# ---------------------------------------------------------------------------
# get_recent_tracks
# ---------------------------------------------------------------------------


class TestGetRecentTracks:
    """Test fetching recently-added tracks with pagination."""

    def test_pages_through_all_results(self):
        """Verify pagination collects all pages."""
        client = FakeSpotifyClient()
        now = datetime(2025, 6, 15, 12, 0)

        # Simulate 2 pages of results.
        page1_items = [
            {
                "track": {
                    "id": "a",
                    "uri": "spotify:track:a",
                    "added_at": (now - timedelta(days=5)).isoformat(),
                }
            },
            {
                "track": {
                    "id": "b",
                    "uri": "spotify:track:b",
                    "added_at": (now - timedelta(days=10)).isoformat(),
                }
            },
        ]
        page2_items = [
            {
                "track": {
                    "id": "c",
                    "uri": "spotify:track:c",
                    "added_at": (now - timedelta(days=15)).isoformat(),
                }
            },
        ]

        client.saved_tracks_pages = [
            {"items": page1_items, "next": "https://example.com/page2"},
            {"items": page2_items, "next": None},
        ]

        svc = SpotifyService(client)
        now = datetime(2025, 6, 15, 12, 0)
        tracks = svc.get_recent_tracks(now=now, recent_days=30)

        # Should have collected all tracks across pages.
        uris = {t.uri for t in tracks}
        assert uris == {"spotify:track:a", "spotify:track:b", "spotify:track:c"}

    def test_filters_by_recent_days(self):
        """Tracks older than recent_days should be excluded."""
        from datetime import datetime, timedelta

        client = FakeSpotifyClient()
        old_date = datetime(2025, 1, 1, 12, 0)
        new_date = datetime(2025, 6, 14, 12, 0)

        client.saved_tracks_pages = [
            {
                "items": [
                    {"track": {"id": "old", "uri": "spotify:track:old", "added_at": old_date.isoformat()}},
                    {"track": {"id": "new", "uri": "spotify:track:new", "added_at": new_date.isoformat()}},
                ],
                "next": None,
            },
        ]

        svc = SpotifyService(client)
        now = datetime(2025, 6, 15, 12, 0)
        tracks = svc.get_recent_tracks(now=now, recent_days=30)

        uris = {t.uri for t in tracks}
        assert uris == {"spotify:track:new"}


# ---------------------------------------------------------------------------
# get_top_tracks
# ---------------------------------------------------------------------------


class TestGetTopTracks:
    """Test fetching most-played tracks across multiple time ranges."""

    def test_groups_tracks_by_time_range(self):
        """History capture needs to retain the source interval for each track."""
        client = FakeSpotifyClient()

        def mock_top_tracks(time_range: str = "medium_term", limit: int = 50) -> dict[str, Any]:
            return {
                "items": [
                    {"id": time_range, "uri": f"spotify:track:{time_range}"},
                ],
                "next": None,
            }

        client.current_user_top_tracks = mock_top_tracks

        svc = SpotifyService(client)
        grouped = svc.get_top_tracks_by_term(terms=["short_term", "medium_term"])

        assert grouped["short_term"][0].uri == "spotify:track:short_term"
        assert grouped["medium_term"][0].uri == "spotify:track:medium_term"

    def test_fetches_across_multiple_terms(self):
        """Verify all configured time ranges are queried."""
        client = FakeSpotifyClient()
        client.top_tracks_calls = []

        # Pre-populate with data for each term.
        short_term_data = [
            {"id": "a", "uri": "spotify:track:a"},
        ]
        medium_term_data = [
            {"id": "b", "uri": "spotify:track:b"},
        ]

        # We need to return different data based on the call.
        call_count = [0]

        def mock_top_tracks(time_range: str = "medium_term", limit: int = 50) -> dict[str, Any]:
            call_count[0] += 1
            if time_range == "short_term":
                return {"items": short_term_data, "next": None}
            else:
                return {"items": medium_term_data, "next": None}

        # Patch the method
        client.current_user_top_tracks = mock_top_tracks

        svc = SpotifyService(client)
        terms = ["short_term", "medium_term"]
        tracks = svc.get_top_tracks(terms=terms)

        # Should have 2 tracks total (1 from each term).
        uris = {t.uri for t in tracks}
        assert uris == {"spotify:track:a", "spotify:track:b"}

    def test_deduplicates_across_terms(self):
        """Same track in multiple terms should appear once."""
        client = FakeSpotifyClient()
        track_data = [
            {"id": "a", "uri": "spotify:track:a"},
        ]

        def mock_top_tracks(time_range: str = "medium_term", limit: int = 50) -> dict[str, Any]:
            return {"items": track_data, "next": None}

        client.current_user_top_tracks = mock_top_tracks

        svc = SpotifyService(client)
        terms = ["short_term", "medium_term", "long_term"]
        tracks = svc.get_top_tracks(terms=terms)

        # Should deduplicate — only one track.
        assert len(tracks) == 1
        assert tracks[0].uri == "spotify:track:a"


# ---------------------------------------------------------------------------
# Integration: full curation flow
# ---------------------------------------------------------------------------


class TestFullFlow:
    """End-to-end test of the SpotifyService curation workflow."""

    def test_complete_curation(self):
        """Simulate a full curation run: recent + top → desired tracks."""
        client = FakeSpotifyClient()
        now = datetime(2025, 6, 15, 12, 0, tzinfo=timezone.utc)

        # Recent tracks.
        client.saved_tracks_pages = [
            {
                "items": [
                    {
                        "track": {
                            "id": "r1",
                            "uri": "spotify:track:r1",
                            "added_at": (now - timedelta(days=5)).isoformat(),
                        }
                    },
                    {
                        "track": {
                            "id": "r2",
                            "uri": "spotify:track:r2",
                            "added_at": (now - timedelta(days=10)).isoformat(),
                        }
                    },
                ],
                "next": None,
            },
        ]

        # Top tracks.
        def mock_top_tracks(time_range: str = "medium_term", limit: int = 50) -> dict[str, Any]:
            if time_range == "short_term":
                return {
                    "items": [
                        {"id": "t1", "uri": "spotify:track:t1"},
                        {"id": "r1", "uri": "spotify:track:r1"},  # overlap
                    ],
                    "next": None,
                }
            else:
                return {
                    "items": [
                        {"id": "t2", "uri": "spotify:track:t2"},
                    ],
                    "next": None,
                }

        client.current_user_top_tracks = mock_top_tracks

        # Existing playlist.
        client.playlist_items_store["pl1"] = ["spotify:track:r1", "spotify:track:t1"]
        client.playlists["pl1"] = {"id": "pl1", "name": "Smart Downloads", "public": False}

        svc = SpotifyService(client)

        # Step 1: Get recent tracks.
        recent = svc.get_recent_tracks(now=now, recent_days=30)
        assert len(recent) == 2

        # Step 2: Get top tracks.
        top = svc.get_top_tracks(terms=["short_term", "medium_term"])
        assert len(top) == 3  # t1, r1, t2 (r1 is a different track from t1)

        # Step 3: Find/create playlist.
        playlist = find_or_create_playlist(svc, "Smart Downloads", make_public=False)
        assert playlist["id"] == "pl1"

        # Step 4: Get current URIs.
        current_uris = get_current_playlist_uris(svc, playlist["id"])
        assert set(current_uris) == {"spotify:track:r1", "spotify:track:t1"}

        # Step 5: Compute desired.
        from smartdl.curate import compute_desired_tracks

        desired_tracks = compute_desired_tracks(
            recent_tracks=recent,
            top_tracks=top,
            max_tracks=100,
            recent_days=30,
            recent_weight=0.6,
            now=now,
        )

        # Step 6: Compute diff.
        from smartdl.curate import compute_diff

        desired_uris = {t.uri for t in desired_tracks}
        diff = compute_diff(current_uris, desired_uris)

        # Should add r2 and t2, no removals.
        assert set(diff.to_add) == {"spotify:track:r2", "spotify:track:t2"}
        assert diff.to_remove == []

        # Step 7: Apply delta.
        apply_playlist_delta(svc, playlist["id"], to_add=diff.to_add, to_remove=diff.to_remove)
        assert len(client.added_items) == 1
        assert set(client.added_items[0]) == {"spotify:track:r2", "spotify:track:t2"}

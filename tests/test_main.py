"""Tests for smartdl.main — orchestration with mocked Spotify API."""

from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest

# Ensure src/ is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from smartdl.config import Config  # noqa: E402
from smartdl.curate import Track  # noqa: E402
from smartdl.main import run_curation  # noqa: E402
from smartdl.mix import AudioMetadata  # noqa: E402
from smartdl.spotify import SpotifyService  # noqa: E402


def _make_config(**overrides: dict[str, object]) -> Config:
    """Create a Config with default values, overridden by *overrides*."""
    defaults = dict(
        target_playlist_name="Smart Downloads",
        max_tracks=100,
        recent_days=30,
        top_terms=("short_term", "medium_term"),
        recent_weight=0.6,
        make_public=False,
    )
    defaults.update(overrides)
    return Config(**defaults)


def _make_fake_service() -> mock.MagicMock:
    """Create a mocked SpotifyService for testing."""
    svc = mock.MagicMock(spec=SpotifyService)
    return svc


class TestRunCuration:
    """Test the full curation workflow with mocked Spotify API."""

    @mock.patch("smartdl.main.get_client")
    def test_history_records_source_intervals(self, mock_get_client: mock.MagicMock, tmp_path):
        """A history-enabled run persists source terms and the final selection."""
        config = _make_config()
        svc = _make_fake_service()
        mock_get_client.return_value = None

        now = datetime(2025, 6, 15, 12, 0, tzinfo=timezone.utc)
        recent = [
            Track(
                uri="spotify:track:recent",
                name="Recent",
                added_at=now - timedelta(days=2),
                top_rank=None,
            )
        ]
        top_by_term = {
            "short_term": [
                Track(
                    uri="spotify:track:top",
                    name="Top",
                    added_at=None,
                    top_rank=0,
                )
            ],
            "medium_term": [],
        }

        svc.get_recent_tracks.return_value = recent
        svc.get_top_tracks_by_term.return_value = top_by_term
        svc.find_or_create_playlist.return_value = {"id": "pl1", "name": "Smart Downloads"}
        svc.get_playlist_uris.return_value = []

        history_path = tmp_path / "history.sqlite3"
        with mock.patch("smartdl.main.SpotifyService", return_value=svc):
            run_curation(config, history_path=history_path)

        svc.get_top_tracks_by_term.assert_called_once_with(
            terms=["short_term", "medium_term"]
        )
        with sqlite3.connect(history_path) as connection:
            assert connection.execute("SELECT status FROM runs").fetchone() == ("success",)
            assert set(
                connection.execute(
                    "SELECT source_type, source_term FROM track_sources"
                ).fetchall()
            ) == {("recent", "recent"), ("top", "short_term")}

    @mock.patch("smartdl.main.get_client")
    def test_complete_curation_flow(self, mock_get_client: mock.MagicMock):
        """Simulate a full curation run: fetch → compute → apply delta."""
        config = _make_config()
        svc = _make_fake_service()
        mock_get_client.return_value = None  # Not used since we mock the service.

        now = datetime(2025, 6, 15, 12, 0, tzinfo=timezone.utc)
        recent = [
            Track(uri="spotify:track:r1", name="Recent 1", added_at=now - timedelta(days=5), top_rank=None),
            Track(uri="spotify:track:r2", name="Recent 2", added_at=now - timedelta(days=10), top_rank=None),
        ]
        top = [
            Track(uri="spotify:track:t1", name="Top 1", added_at=None, top_rank=0),
            Track(uri="spotify:track:t2", name="Top 2", added_at=None, top_rank=10),
        ]

        # Mock service methods.
        svc.get_recent_tracks.return_value = recent
        svc.get_top_tracks.return_value = top
        svc.find_or_create_playlist.return_value = {"id": "pl1", "name": "Smart Downloads"}
        svc.get_playlist_uris.return_value = ["spotify:track:r1", "spotify:track:t1"]

        # Patch SpotifyService to return our mock.
        with mock.patch("smartdl.main.SpotifyService", return_value=svc):
            # Run curation.
            run_curation(config, dry_run=False)

        # Verify service calls.
        svc.get_recent_tracks.assert_called_once()
        svc.get_top_tracks.assert_called_once()
        svc.find_or_create_playlist.assert_called_once_with(
            name="Smart Downloads", make_public=False
        )
        svc.get_playlist_uris.assert_called_once_with(playlist_id="pl1")

        # Verify delta was applied.
        svc.apply_delta.assert_called_once()
        call_args = svc.apply_delta.call_args
        assert call_args.kwargs["playlist_id"] == "pl1"

    @mock.patch("smartdl.main.get_client")
    def test_mix_ordering_reorders_after_delta(self, mock_get_client: mock.MagicMock, tmp_path):
        config = _make_config(mix_ordering_enabled=True)
        svc = _make_fake_service()
        mock_get_client.return_value = None

        first = Track(
            uri="spotify:track:first",
            name="First",
            added_at=datetime(2025, 6, 14, tzinfo=timezone.utc),
            top_rank=None,
            artists=("Artist",),
        )
        second = Track(
            uri="spotify:track:second",
            name="Second",
            added_at=datetime(2025, 6, 13, tzinfo=timezone.utc),
            top_rank=None,
            artists=("Artist",),
        )
        third = Track(
            uri="spotify:track:third",
            name="Third",
            added_at=datetime(2025, 6, 12, tzinfo=timezone.utc),
            top_rank=None,
            artists=("Artist",),
        )
        svc.get_recent_tracks.return_value = [first, second, third]
        svc.get_top_tracks.return_value = []
        svc.find_or_create_playlist.return_value = {"id": "pl1", "name": "Smart Downloads"}
        svc.get_playlist_uris.return_value = [first.uri, third.uri, second.uri]

        with (
            mock.patch("smartdl.main.SpotifyService", return_value=svc),
            mock.patch("smartdl.main.load_getsongbpm_api_key", return_value="api-key"),
            mock.patch("smartdl.main.GetSongBPMProvider"),
            mock.patch("smartdl.main.MixMetadataResolver") as resolver_cls,
        ):
            resolver_cls.return_value.resolve.return_value = {
                first.uri: AudioMetadata(bpm=100, key="Am", open_key="8A"),
                second.uri: AudioMetadata(bpm=102, key="C", open_key="8B"),
                third.uri: AudioMetadata(bpm=140, key="F#m", open_key="11A"),
            }
            run_curation(config, history_path=tmp_path / "history.sqlite3")

        svc.reorder_playlist.assert_called_once_with(
            "pl1",
            [first.uri, third.uri, second.uri],
            [first.uri, second.uri, third.uri],
        )

    @mock.patch("smartdl.main.get_client")
    def test_dry_run_does_not_apply_delta(self, mock_get_client: mock.MagicMock):
        """Dry-run should compute and log but not mutate."""
        config = _make_config()
        svc = _make_fake_service()
        mock_get_client.return_value = None  # Not used since we mock the service.

        now = datetime(2025, 6, 15, 12, 0, tzinfo=timezone.utc)
        recent = [
            Track(uri="spotify:track:r1", name="Recent 1", added_at=now - timedelta(days=5), top_rank=None),
        ]
        top: list[Track] = []

        svc.get_recent_tracks.return_value = recent
        svc.get_top_tracks.return_value = top
        svc.find_or_create_playlist.return_value = {"id": "pl1", "name": "Smart Downloads"}
        svc.get_playlist_uris.return_value = []

        # Patch SpotifyService to return our mock.
        with mock.patch("smartdl.main.SpotifyService", return_value=svc):
            # Run curation in dry-run mode.
            run_curation(config, dry_run=True)

        # Verify delta was NOT applied.
        svc.apply_delta.assert_not_called()

    @mock.patch("smartdl.main.get_client")
    def test_empty_source_sets_raise_error(self, mock_get_client: mock.MagicMock):
        """Both source sets empty should raise EmptySourceError."""
        from smartdl.exceptions import EmptySourceError

        config = _make_config()
        svc = _make_fake_service()
        mock_get_client.return_value = None  # Not used since we mock the service.

        svc.get_recent_tracks.return_value = []
        svc.get_top_tracks.return_value = []

        # Patch SpotifyService to return our mock.
        with mock.patch("smartdl.main.SpotifyService", return_value=svc):
            with pytest.raises(EmptySourceError):
                run_curation(config, dry_run=False)

    @mock.patch("smartdl.main.get_client")
    def test_single_source_set_works(self, mock_get_client: mock.MagicMock):
        """Only recent tracks (no top) should still work."""
        config = _make_config()
        svc = _make_fake_service()
        mock_get_client.return_value = None  # Not used since we mock the service.

        now = datetime(2025, 6, 15, 12, 0, tzinfo=timezone.utc)
        recent = [
            Track(uri="spotify:track:r1", name="Recent 1", added_at=now - timedelta(days=5), top_rank=None),
        ]
        top: list[Track] = []

        svc.get_recent_tracks.return_value = recent
        svc.get_top_tracks.return_value = top
        svc.find_or_create_playlist.return_value = {"id": "pl1", "name": "Smart Downloads"}
        svc.get_playlist_uris.return_value = []

        # Patch SpotifyService to return our mock.
        with mock.patch("smartdl.main.SpotifyService", return_value=svc):
            # Should not raise.
            run_curation(config, dry_run=False)
        svc.apply_delta.assert_called_once()

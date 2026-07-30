"""Tests for the durable Smart Downloads history ledger."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from smartdl.config import Config
from smartdl.curate import PlaylistDiff, Track
from smartdl.history import (
    HistoryLedger,
    get_track_durability,
    render_history_report,
)


def _config() -> Config:
    return Config(
        target_playlist_name="Smart Downloads",
        max_tracks=650,
        recent_days=30,
        top_terms=("short_term", "medium_term"),
        recent_weight=0.6,
        make_public=False,
    )


def _track(uri: str, name: str, *, days_ago: int | None = None, rank: int | None = None) -> Track:
    added_at = None
    if days_ago is not None:
        added_at = datetime(2025, 6, 15, 12, tzinfo=timezone.utc) - timedelta(days=days_ago)
    return Track(uri=uri, name=name, added_at=added_at, top_rank=rank)


def _record_run(
    path,
    *,
    started_at: datetime,
    recent_tracks: list[Track],
    top_tracks_by_term: dict[str, list[Track]],
    desired_tracks: list[Track],
    diff: PlaylistDiff,
    current_count: int,
    status: str = "success",
) -> None:
    with HistoryLedger(path) as ledger:
        run_id = ledger.begin_run(_config(), started_at=started_at)
        ledger.record_observation(
            run_id,
            recent_tracks=recent_tracks,
            top_tracks_by_term=top_tracks_by_term,
            desired_tracks=desired_tracks,
            current_count=current_count,
            diff=diff,
        )
        ledger.finish_run(
            run_id,
            status=status,
            finished_at=started_at + timedelta(minutes=1),
        )


def test_records_sources_snapshot_selection_and_changes(tmp_path):
    path = tmp_path / "history.sqlite3"
    shared = _track("spotify:track:shared", "Shared", days_ago=2)
    recent_only = _track("spotify:track:recent", "Recent", days_ago=4)
    top_only = _track("spotify:track:top", "Top", rank=4)

    _record_run(
        path,
        started_at=datetime(2025, 6, 15, 12, tzinfo=timezone.utc),
        recent_tracks=[recent_only, shared],
        top_tracks_by_term={
            "short_term": [_track(shared.uri, shared.name, rank=0), top_only],
            "medium_term": [_track(shared.uri, shared.name, rank=5)],
        },
        desired_tracks=[shared, top_only],
        diff=PlaylistDiff(
            to_add=[top_only.uri],
            to_remove=["spotify:track:old"],
        ),
        current_count=3,
    )

    with sqlite3.connect(path) as connection:
        run = connection.execute(
            "SELECT status, recent_count, top_count, candidate_count, current_count, "
            "desired_count, added_count, removed_count FROM runs"
        ).fetchone()
        assert run == ("success", 2, 2, 3, 3, 2, 1, 1)

        tracks = {
            row[0]: row[1:]
            for row in connection.execute(
                "SELECT uri, name, added_at, top_rank, selected, desired_position "
                "FROM run_tracks"
            )
        }
        assert tracks[shared.uri][3:] == (1, 0)
        assert tracks[recent_only.uri][3:] == (0, None)
        assert tracks[top_only.uri][3:] == (1, 1)

        sources = set(
            connection.execute(
                "SELECT uri, source_type, source_term FROM track_sources"
            ).fetchall()
        )
        assert (shared.uri, "recent", "recent") in sources
        assert (shared.uri, "top", "short_term") in sources
        assert (shared.uri, "top", "medium_term") in sources

        events = set(
            connection.execute("SELECT uri, action FROM playlist_events").fetchall()
        )
        assert events == {(top_only.uri, "add"), ("spotify:track:old", "remove")}


def test_durability_ignores_failed_runs_and_tracks_streaks(tmp_path):
    path = tmp_path / "history.sqlite3"
    song_a = _track("spotify:track:a", "Song A", days_ago=1)
    song_b = _track("spotify:track:b", "Song B", days_ago=2)
    start = datetime(2025, 6, 15, 12, tzinfo=timezone.utc)

    _record_run(
        path,
        started_at=start,
        recent_tracks=[song_a, song_b],
        top_tracks_by_term={},
        desired_tracks=[song_a, song_b],
        diff=PlaylistDiff(to_add=[song_a.uri, song_b.uri], to_remove=[]),
        current_count=0,
    )
    _record_run(
        path,
        started_at=start + timedelta(days=1),
        recent_tracks=[song_a],
        top_tracks_by_term={},
        desired_tracks=[song_a],
        diff=PlaylistDiff(to_add=[], to_remove=[song_b.uri]),
        current_count=2,
    )
    _record_run(
        path,
        started_at=start + timedelta(days=2),
        recent_tracks=[song_b],
        top_tracks_by_term={},
        desired_tracks=[song_b],
        diff=PlaylistDiff(to_add=[song_b.uri], to_remove=[song_a.uri]),
        current_count=1,
        status="failed",
    )

    durability = {row.uri: row for row in get_track_durability(path)}
    assert durability[song_a.uri].selected_runs == 2
    assert durability[song_a.uri].longest_streak == 2
    assert durability[song_a.uri].currently_selected is True
    assert durability[song_b.uri].selected_runs == 1
    assert durability[song_b.uri].currently_selected is False

    report = render_history_report(path)
    assert "Longest-lived tracks" in report
    assert "Song A" in report
    assert "success" in report
    assert "failed" in report


def test_report_handles_missing_database(tmp_path):
    report = render_history_report(tmp_path / "missing.sqlite3")
    assert "No history recorded" in report

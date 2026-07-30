"""Durable SQLite history for Smart Downloads runs.

The ledger stores source-interval observations, the desired playlist snapshot,
and the add/remove delta for every run.  It is intentionally local and uses
only the Python standard library so the mini PC does not need another service.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final

from smartdl.config import Config
from smartdl.curate import PlaylistDiff, Track
from smartdl.mix import AudioMetadata

DEFAULT_HISTORY_PATH: Final = Path("history.sqlite3")
RUN_STATUSES: Final = frozenset({"running", "success", "dry_run", "failed"})

SCHEMA: Final = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('running', 'success', 'dry_run', 'failed')),
    target_playlist_name TEXT NOT NULL,
    max_tracks INTEGER NOT NULL,
    recent_days INTEGER NOT NULL,
    recent_weight REAL NOT NULL,
    top_terms TEXT NOT NULL,
    make_public INTEGER NOT NULL,
    recent_count INTEGER NOT NULL DEFAULT 0,
    top_count INTEGER NOT NULL DEFAULT 0,
    candidate_count INTEGER NOT NULL DEFAULT 0,
    current_count INTEGER,
    desired_count INTEGER NOT NULL DEFAULT 0,
    added_count INTEGER NOT NULL DEFAULT 0,
    removed_count INTEGER NOT NULL DEFAULT 0,
    error TEXT
);

CREATE TABLE IF NOT EXISTS run_tracks (
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    uri TEXT NOT NULL,
    name TEXT NOT NULL,
    added_at TEXT,
    top_rank INTEGER,
    selected INTEGER NOT NULL CHECK (selected IN (0, 1)),
    desired_position INTEGER,
    PRIMARY KEY (run_id, uri)
);

CREATE TABLE IF NOT EXISTS track_sources (
    run_id INTEGER NOT NULL,
    uri TEXT NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN ('recent', 'top')),
    source_term TEXT NOT NULL,
    rank INTEGER,
    added_at TEXT,
    PRIMARY KEY (run_id, uri, source_type, source_term),
    FOREIGN KEY (run_id, uri) REFERENCES run_tracks(run_id, uri) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS playlist_events (
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    uri TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('add', 'remove')),
    name TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (run_id, uri, action)
);

CREATE INDEX IF NOT EXISTS idx_run_tracks_uri ON run_tracks(uri);
CREATE INDEX IF NOT EXISTS idx_run_tracks_selected ON run_tracks(selected);
CREATE INDEX IF NOT EXISTS idx_track_sources_term ON track_sources(source_term);
CREATE INDEX IF NOT EXISTS idx_playlist_events_run ON playlist_events(run_id);

CREATE TABLE IF NOT EXISTS audio_metadata (
    uri TEXT PRIMARY KEY,
    track_name TEXT NOT NULL,
    artist_names TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'not_found')),
    bpm REAL,
    key TEXT,
    open_key TEXT,
    mode TEXT,
    source TEXT,
    matched_title TEXT,
    matched_artist TEXT,
    match_score REAL,
    fetched_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audio_metadata_status ON audio_metadata(status);
"""


@dataclass(frozen=True)
class RunSummary:
    """One row in the run timeline."""

    run_id: int
    started_at: str
    finished_at: str | None
    status: str
    recent_count: int
    top_count: int
    candidate_count: int
    current_count: int | None
    desired_count: int
    added_count: int
    removed_count: int
    error: str | None


@dataclass(frozen=True)
class TrackDurability:
    """Playlist-retention statistics for one track."""

    uri: str
    name: str
    selected_runs: int
    longest_streak: int
    retention_percent: float
    first_selected_at: str
    last_selected_at: str
    currently_selected: bool


@dataclass(frozen=True)
class TrackSnapshot:
    """A track's state in one recorded run."""

    run_id: int
    started_at: str
    status: str
    name: str
    selected: bool
    desired_position: int | None
    added_at: str | None
    top_rank: int | None
    source_terms: tuple[str, ...]
    actions: tuple[str, ...]


def _normalize_datetime(value: datetime) -> datetime:
    """Normalize a datetime for safe comparison and storage."""
    timestamp = value
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp.astimezone(timezone.utc)


def _timestamp(value: datetime | None = None) -> str:
    """Serialize a timestamp as a UTC ISO-8601 string."""
    timestamp = _normalize_datetime(value or datetime.now(timezone.utc))
    return timestamp.isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )


def _connect(path: str | Path) -> sqlite3.Connection:
    connection = sqlite3.connect(str(path))
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _validate_status(status: str) -> None:
    if status not in RUN_STATUSES:
        raise ValueError(f"Unknown history run status: {status!r}")


def _validate_limit(limit: int) -> int:
    if limit <= 0:
        raise ValueError("History report limit must be positive")
    return limit


class HistoryLedger:
    """Append observations and outcomes for Smart Downloads runs."""

    def __init__(self, path: str | Path = DEFAULT_HISTORY_PATH) -> None:
        self.path = Path(path)
        self.connection = _connect(self.path)
        self.connection.executescript(SCHEMA)
        self.connection.commit()

    def __enter__(self) -> HistoryLedger:
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _traceback: Any) -> None:
        self.close()

    def close(self) -> None:
        self.connection.close()

    def get_audio_metadata(self, uri: str) -> AudioMetadata | None:
        """Return a successful cached lookup for a Spotify URI, if present."""
        row = self.connection.execute(
            """
            SELECT bpm, key, open_key, mode, source, matched_title,
                   matched_artist, match_score, status
            FROM audio_metadata WHERE uri=?
            """,
            (uri,),
        ).fetchone()
        if row is None or row["status"] != "ok":
            return None
        return AudioMetadata(
            bpm=row["bpm"],
            key=row["key"],
            open_key=row["open_key"],
            mode=row["mode"],
            source=row["source"] or "getsongbpm",
            matched_title=row["matched_title"] or "",
            matched_artist=row["matched_artist"] or "",
            match_score=row["match_score"] or 0.0,
        )

    def has_audio_metadata(
        self,
        uri: str,
        *,
        max_age_days: int | None = None,
    ) -> bool:
        """Return whether a cached success or recent miss exists."""
        row = self.connection.execute(
            "SELECT status, fetched_at FROM audio_metadata WHERE uri=?", (uri,)
        ).fetchone()
        if row is None:
            return False
        if row["status"] == "ok" or max_age_days is None:
            return True
        try:
            fetched_at = datetime.fromisoformat(row["fetched_at"].replace("Z", "+00:00"))
        except (AttributeError, ValueError):
            return False
        age_seconds = (
            datetime.now(timezone.utc) - _normalize_datetime(fetched_at)
        ).total_seconds()
        return age_seconds < max_age_days * 86400

    def save_audio_metadata(
        self,
        track: Track,
        metadata: AudioMetadata | None,
        *,
        status: str,
        fetched_at: datetime | None = None,
    ) -> None:
        """Persist a successful provider result or a not-found marker."""
        if status not in {"ok", "not_found"}:
            raise ValueError(f"Unknown audio metadata status: {status!r}")
        if status == "ok" and metadata is None:
            raise ValueError("Successful audio metadata requires metadata")
        self.connection.execute(
            """
            INSERT INTO audio_metadata (
                uri, track_name, artist_names, status, bpm, key, open_key, mode,
                source, matched_title, matched_artist, match_score, fetched_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(uri) DO UPDATE SET
                track_name=excluded.track_name,
                artist_names=excluded.artist_names,
                status=excluded.status,
                bpm=excluded.bpm,
                key=excluded.key,
                open_key=excluded.open_key,
                mode=excluded.mode,
                source=excluded.source,
                matched_title=excluded.matched_title,
                matched_artist=excluded.matched_artist,
                match_score=excluded.match_score,
                fetched_at=excluded.fetched_at
            """,
            (
                track.uri,
                track.name,
                json.dumps(list(track.artists)),
                status,
                metadata.bpm if metadata is not None else None,
                metadata.key if metadata is not None else None,
                metadata.open_key if metadata is not None else None,
                metadata.mode if metadata is not None else None,
                metadata.source if metadata is not None else None,
                metadata.matched_title if metadata is not None else None,
                metadata.matched_artist if metadata is not None else None,
                metadata.match_score if metadata is not None else None,
                _timestamp(fetched_at),
            ),
        )
        self.connection.commit()

    def begin_run(self, config: Config, *, started_at: datetime | None = None) -> int:
        """Create a running entry and return its database ID."""
        cursor = self.connection.execute(
            """
            INSERT INTO runs (
                started_at, status, target_playlist_name, max_tracks, recent_days,
                recent_weight, top_terms, make_public
            ) VALUES (?, 'running', ?, ?, ?, ?, ?, ?)
            """,
            (
                _timestamp(started_at),
                config.target_playlist_name,
                config.max_tracks,
                config.recent_days,
                config.recent_weight,
                json.dumps(list(config.top_terms)),
                int(config.make_public),
            ),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def record_observation(
        self,
        run_id: int,
        *,
        recent_tracks: Sequence[Track],
        top_tracks_by_term: Mapping[str, Sequence[Track]],
        desired_tracks: Sequence[Track],
        current_count: int | None = None,
        diff: PlaylistDiff | None = None,
    ) -> None:
        """Record source membership, playlist selection, and optional changes."""
        aggregates: dict[str, dict[str, Any]] = {}
        source_rows: list[tuple[str, str, str, int | None, str | None]] = []

        def observe(
            track: Track,
            *,
            source_type: str,
            source_term: str,
            rank: int | None,
            added_at: datetime | None,
        ) -> None:
            aggregate = aggregates.setdefault(
                track.uri,
                {"name": track.name, "added_at": None, "top_rank": None},
            )
            if track.name and not aggregate["name"]:
                aggregate["name"] = track.name
            if added_at is not None:
                added_at = _normalize_datetime(added_at)
                existing_added_at = aggregate["added_at"]
                if existing_added_at is None or added_at > existing_added_at:
                    aggregate["added_at"] = added_at
            if rank is not None:
                existing_rank = aggregate["top_rank"]
                if existing_rank is None or rank < existing_rank:
                    aggregate["top_rank"] = rank
            source_rows.append(
                (
                    track.uri,
                    source_type,
                    source_term,
                    rank,
                    _timestamp(added_at) if added_at is not None else None,
                )
            )

        for track in recent_tracks:
            observe(
                track,
                source_type="recent",
                source_term="recent",
                rank=None,
                added_at=track.added_at,
            )

        for term, tracks in top_tracks_by_term.items():
            for track in tracks:
                observe(
                    track,
                    source_type="top",
                    source_term=term,
                    rank=track.top_rank,
                    added_at=None,
                )

        desired_positions = {track.uri: position for position, track in enumerate(desired_tracks)}
        for position, track in enumerate(desired_tracks):
            if track.uri not in aggregates:
                aggregates[track.uri] = {
                    "name": track.name,
                    "added_at": track.added_at,
                    "top_rank": track.top_rank,
                }
            desired_positions[track.uri] = position

        try:
            for uri, aggregate in aggregates.items():
                self.connection.execute(
                    """
                    INSERT INTO run_tracks (
                        run_id, uri, name, added_at, top_rank, selected, desired_position
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(run_id, uri) DO UPDATE SET
                        name=excluded.name,
                        added_at=excluded.added_at,
                        top_rank=excluded.top_rank,
                        selected=excluded.selected,
                        desired_position=excluded.desired_position
                    """,
                    (
                        run_id,
                        uri,
                        aggregate["name"],
                        _timestamp(aggregate["added_at"])
                        if aggregate["added_at"] is not None
                        else None,
                        aggregate["top_rank"],
                        int(uri in desired_positions),
                        desired_positions.get(uri),
                    ),
                )

            for uri, source_type, source_term, rank, added_at in source_rows:
                self.connection.execute(
                    """
                    INSERT INTO track_sources (
                        run_id, uri, source_type, source_term, rank, added_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(run_id, uri, source_type, source_term) DO UPDATE SET
                        rank=excluded.rank,
                        added_at=excluded.added_at
                    """,
                    (run_id, uri, source_type, source_term, rank, added_at),
                )

            if diff is not None:
                for uri in diff.to_add:
                    self._record_event(run_id, uri, "add", aggregates)
                for uri in diff.to_remove:
                    self._record_event(run_id, uri, "remove", aggregates)

            top_uris = {
                track.uri
                for tracks in top_tracks_by_term.values()
                for track in tracks
            }
            self.connection.execute(
                """
                UPDATE runs
                SET recent_count=?, top_count=?, candidate_count=?, desired_count=?,
                    current_count=COALESCE(?, current_count),
                    added_count=COALESCE(?, added_count),
                    removed_count=COALESCE(?, removed_count)
                WHERE id=?
                """,
                (
                    len(recent_tracks),
                    len(top_uris),
                    len(aggregates),
                    len(desired_tracks),
                    current_count,
                    len(diff.to_add) if diff is not None else None,
                    len(diff.to_remove) if diff is not None else None,
                    run_id,
                ),
            )
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise

    def _record_event(
        self,
        run_id: int,
        uri: str,
        action: str,
        aggregates: Mapping[str, Mapping[str, Any]],
    ) -> None:
        name = str(aggregates.get(uri, {}).get("name", ""))
        self.connection.execute(
            """
            INSERT INTO playlist_events (run_id, uri, action, name)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(run_id, uri, action) DO UPDATE SET name=excluded.name
            """,
            (run_id, uri, action, name),
        )

    def finish_run(
        self,
        run_id: int,
        *,
        status: str,
        finished_at: datetime | None = None,
        error: str | None = None,
    ) -> None:
        """Mark a run as successful, dry-run, or failed."""
        _validate_status(status)
        if status == "running":
            raise ValueError("A run cannot be finished with status 'running'")
        self.connection.execute(
            """
            UPDATE runs SET status=?, finished_at=?, error=? WHERE id=?
            """,
            (status, _timestamp(finished_at), error, run_id),
        )
        self.connection.commit()


def _existing_connection(path: str | Path) -> sqlite3.Connection | None:
    if not Path(path).exists():
        return None
    return _connect(path)


def get_run_timeline(path: str | Path, *, limit: int = 20) -> list[RunSummary]:
    """Return the newest ledger runs, including failures."""
    limit = _validate_limit(limit)
    connection = _existing_connection(path)
    if connection is None:
        return []
    try:
        rows = connection.execute(
            """
            SELECT id, started_at, finished_at, status, recent_count, top_count,
                   candidate_count, current_count, desired_count, added_count,
                   removed_count, error
            FROM runs ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [
            RunSummary(
                run_id=row["id"],
                started_at=row["started_at"],
                finished_at=row["finished_at"],
                status=row["status"],
                recent_count=row["recent_count"],
                top_count=row["top_count"],
                candidate_count=row["candidate_count"],
                current_count=row["current_count"],
                desired_count=row["desired_count"],
                added_count=row["added_count"],
                removed_count=row["removed_count"],
                error=row["error"],
            )
            for row in rows
        ]
    finally:
        connection.close()


def get_track_durability(
    path: str | Path, *, limit: int = 20
) -> list[TrackDurability]:
    """Return tracks ranked by playlist longevity across successful runs."""
    limit = _validate_limit(limit)
    connection = _existing_connection(path)
    if connection is None:
        return []
    try:
        successful_runs = connection.execute(
            "SELECT id, started_at FROM runs WHERE status='success' ORDER BY id"
        ).fetchall()
        if not successful_runs:
            return []

        run_index = {row["id"]: index for index, row in enumerate(successful_runs)}
        selected_rows = connection.execute(
            """
            SELECT rt.run_id, rt.uri, rt.name, r.started_at
            FROM run_tracks AS rt
            JOIN runs AS r ON r.id=rt.run_id
            WHERE r.status='success' AND rt.selected=1
            ORDER BY rt.run_id
            """
        ).fetchall()

        by_uri: dict[str, dict[str, Any]] = {}
        for row in selected_rows:
            record = by_uri.setdefault(
                row["uri"],
                {
                    "name": row["name"],
                    "indices": [],
                    "first": row["started_at"],
                    "last": row["started_at"],
                },
            )
            if row["name"]:
                record["name"] = row["name"]
            record["indices"].append(run_index[row["run_id"]])
            record["last"] = row["started_at"]

        last_index = len(successful_runs) - 1
        durability: list[TrackDurability] = []
        for uri, record in by_uri.items():
            indices = record["indices"]
            longest_streak = 0
            current_streak = 0
            previous_index: int | None = None
            for index in indices:
                if previous_index is not None and index == previous_index + 1:
                    current_streak += 1
                else:
                    current_streak = 1
                longest_streak = max(longest_streak, current_streak)
                previous_index = index

            selected_runs = len(indices)
            durability.append(
                TrackDurability(
                    uri=uri,
                    name=record["name"],
                    selected_runs=selected_runs,
                    longest_streak=longest_streak,
                    retention_percent=100.0 * selected_runs / len(successful_runs),
                    first_selected_at=record["first"],
                    last_selected_at=record["last"],
                    currently_selected=indices[-1] == last_index,
                )
            )

        durability.sort(
            key=lambda item: (
                item.currently_selected,
                item.longest_streak,
                item.selected_runs,
                item.last_selected_at,
            ),
            reverse=True,
        )
        return durability[:limit]
    finally:
        connection.close()


def get_track_timeline(path: str | Path, uri: str) -> list[TrackSnapshot]:
    """Return source and playlist state for one track across all runs."""
    connection = _existing_connection(path)
    if connection is None:
        return []
    try:
        rows = connection.execute(
            """
            SELECT r.id, r.started_at, r.status, rt.name, rt.selected,
                   rt.desired_position, rt.added_at, rt.top_rank
            FROM run_tracks AS rt
            JOIN runs AS r ON r.id=rt.run_id
            WHERE rt.uri=? ORDER BY r.id
            """,
            (uri,),
        ).fetchall()
        snapshots: list[TrackSnapshot] = []
        for row in rows:
            source_terms = tuple(
                source_row["source_term"]
                for source_row in connection.execute(
                    """
                    SELECT source_term FROM track_sources
                    WHERE run_id=? AND uri=? ORDER BY source_type, source_term
                    """,
                    (row["id"], uri),
                ).fetchall()
            )
            actions = tuple(
                action_row["action"]
                for action_row in connection.execute(
                    """
                    SELECT action FROM playlist_events
                    WHERE run_id=? AND uri=? ORDER BY action
                    """,
                    (row["id"], uri),
                ).fetchall()
            )
            snapshots.append(
                TrackSnapshot(
                    run_id=row["id"],
                    started_at=row["started_at"],
                    status=row["status"],
                    name=row["name"],
                    selected=bool(row["selected"]),
                    desired_position=row["desired_position"],
                    added_at=row["added_at"],
                    top_rank=row["top_rank"],
                    source_terms=source_terms,
                    actions=actions,
                )
            )
        return snapshots
    finally:
        connection.close()


def render_history_report(
    path: str | Path = DEFAULT_HISTORY_PATH,
    *,
    limit: int = 20,
    track_uri: str | None = None,
) -> str:
    """Render a concise timeline and track-longevity report."""
    if not Path(path).exists():
        return f"No history recorded at {path}."

    runs = get_run_timeline(path, limit=limit)
    if not runs:
        return f"No history recorded at {path}."

    lines = [
        "Smart Downloads history",
        f"Database: {path}",
        "",
        "Run timeline (newest first):",
    ]
    for run in runs:
        current_count = "?" if run.current_count is None else str(run.current_count)
        lines.append(
            f"  #{run.run_id} {run.started_at} {run.status}: "
            f"sources={run.recent_count}+{run.top_count} "
            f"candidates={run.candidate_count} playlist={current_count}->{run.desired_count} "
            f"add={run.added_count} remove={run.removed_count}"
        )
        if run.error:
            lines.append(f"      error: {run.error}")

    if track_uri is not None:
        snapshots = get_track_timeline(path, track_uri)
        lines.extend(["", f"Track timeline: {track_uri}"])
        if not snapshots:
            lines.append("  No observations recorded.")
        for snapshot in snapshots:
            sources = ",".join(snapshot.source_terms) or "none"
            actions = ",".join(snapshot.actions) or "none"
            lines.append(
                f"  #{snapshot.run_id} {snapshot.started_at} {snapshot.status}: "
                f"selected={snapshot.selected} sources={sources} actions={actions}"
            )
        return "\n".join(lines)

    lines.extend(["", "Longest-lived tracks (successful runs):"])
    durability = get_track_durability(path, limit=limit)
    if not durability:
        lines.append("  No successful playlist snapshots recorded.")
    for track in durability:
        current = "current" if track.currently_selected else "not current"
        lines.append(
            f"  {track.name or '(unknown name)'} | {track.selected_runs} runs | "
            f"streak {track.longest_streak} | {track.retention_percent:.0f}% | {current} | "
            f"{track.uri}"
        )
    return "\n".join(lines)

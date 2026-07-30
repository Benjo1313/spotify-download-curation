"""CLI entry point — orchestrates one curation run.

Modes:
- Default: run one curation pass.
- ``--login``: one-time interactive OAuth bootstrap.
- ``--dry-run``: compute and log the diff without mutating.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from smartdl.auth import bootstrap_login, get_client
from smartdl.config import (
    Config,
    ConfigError,
    load_config,
    load_getsongbpm_api_key,
)
from smartdl.curate import Track, compute_diff, compute_desired_tracks
from smartdl.getsongbpm import GetSongBPMProvider, MixMetadataResolver
from smartdl.history import DEFAULT_HISTORY_PATH, HistoryLedger, render_history_report
from smartdl.mix import order_tracks_for_mix
from smartdl.spotify import SpotifyService, merge_top_tracks

logger = logging.getLogger(__name__)


def _maybe_order_for_mix(
    config: Config,
    tracks: list[Track],
    *,
    current_uris: list[str],
    ledger: HistoryLedger | None,
) -> tuple[list[Track], bool]:
    """Resolve optional audio metadata and return a stable mix order."""
    if not config.mix_ordering_enabled:
        return tracks, False
    if ledger is None:
        logger.warning("Mix ordering is enabled but history caching is disabled; skipping")
        return tracks, False

    api_key = load_getsongbpm_api_key()
    if api_key is None:
        logger.info(
            "Mix ordering is enabled but GETSONGBPM_API_KEY is not set; "
            "keeping curation order"
        )
        return tracks, False

    provider = GetSongBPMProvider(api_key)
    metadata = MixMetadataResolver(provider, ledger).resolve(tracks)
    if not metadata:
        logger.info("No BPM/key metadata matched; keeping curation order")
        return tracks, False

    ordered = order_tracks_for_mix(
        tracks,
        metadata,
        preferred_uris=current_uris,
        key_weight=config.mix_key_weight,
        bpm_tolerance=config.mix_bpm_tolerance,
    )
    logger.info(
        "Mix metadata: %d/%d tracks; computed stable BPM/key order",
        len(metadata),
        len(tracks),
    )
    return ordered, True


def run_curation(
    config: Config,
    *,
    dry_run: bool = False,
    history_path: str | Path | None = None,
) -> None:
    """Execute one curation pass.

    Args:
        config: Validated configuration.
        dry_run: If True, compute and log the diff without mutating the playlist.

    Raises:
        EmptySourceError: If both source sets are empty (likely API hiccup).
    """
    from smartdl.exceptions import EmptySourceError

    ledger = HistoryLedger(history_path) if history_path is not None else None
    run_id: int | None = None

    try:
        logger.info("Starting curation run...")
        if ledger is not None:
            run_id = ledger.begin_run(config)

        client = get_client()
        svc = SpotifyService(client)
        now = datetime.now(timezone.utc)

        # Step 1: Get recent tracks.
        logger.info("Fetching recently-added tracks...")
        recent_tracks = svc.get_recent_tracks(now=now, recent_days=config.recent_days)
        logger.info("Found %d recently-added tracks.", len(recent_tracks))

        # Step 2: Get top tracks.  Preserve the term mapping when history is
        # enabled; the normal API still exposes the deduplicated list.
        logger.info("Fetching most-played tracks...")
        if ledger is not None:
            top_tracks_by_term = svc.get_top_tracks_by_term(terms=list(config.top_terms))
            top_tracks = merge_top_tracks(top_tracks_by_term)
        else:
            top_tracks_by_term = {}
            top_tracks = svc.get_top_tracks(terms=list(config.top_terms))
        logger.info("Found %d most-played tracks.", len(top_tracks))

        # Step 3: Compute desired tracks.
        logger.info(
            "Computing desired playlist (cap=%d, weight=%.2f)...",
            config.max_tracks,
            config.recent_weight,
        )
        desired_tracks = compute_desired_tracks(
            recent_tracks=recent_tracks,
            top_tracks=top_tracks,
            max_tracks=config.max_tracks,
            recent_days=config.recent_days,
            recent_weight=config.recent_weight,
            now=now,
        )
        logger.info("Desired playlist: %d tracks.", len(desired_tracks))

        if ledger is not None and run_id is not None:
            ledger.record_observation(
                run_id,
                recent_tracks=recent_tracks,
                top_tracks_by_term=top_tracks_by_term,
                desired_tracks=desired_tracks,
            )

        # Empty-set guard: if both source sets are empty, abort without mutating.
        if len(recent_tracks) == 0 and len(top_tracks) == 0:
            raise EmptySourceError(
                "Both recent and top source sets are empty. "
                "This may indicate an API hiccup. Aborting without mutating."
            )

        # Step 4: Find or create playlist.
        logger.info("Looking up playlist '%s'...", config.target_playlist_name)
        playlist = svc.find_or_create_playlist(
            name=config.target_playlist_name,
            make_public=config.make_public,
        )
        logger.info("Using playlist: %s (id=%s)", playlist["name"], playlist["id"])

        # Step 5: Get current URIs.
        current_uris = svc.get_playlist_uris(playlist_id=playlist["id"])
        logger.info("Current playlist: %d tracks.", len(current_uris))

        # Optional metadata enrichment is deliberately after the empty-source
        # guard and after reading the current order, so a provider outage
        # cannot prevent normal curation and the order can remain stable.
        desired_tracks, mix_ordering_active = _maybe_order_for_mix(
            config,
            desired_tracks,
            current_uris=current_uris,
            ledger=ledger,
        )

        # Step 6: Compute diff.
        desired_uris = {t.uri for t in desired_tracks}
        diff = compute_diff(current_uris, desired_uris)
        logger.info("Diff: add=%d, remove=%d", len(diff.to_add), len(diff.to_remove))

        if ledger is not None and run_id is not None:
            ledger.record_observation(
                run_id,
                recent_tracks=recent_tracks,
                top_tracks_by_term=top_tracks_by_term,
                desired_tracks=desired_tracks,
                current_count=len(current_uris),
                diff=diff,
            )

        # Step 7: Apply or report.
        if dry_run:
            logger.info(
                "[DRY RUN] Would add %d tracks, remove %d tracks.",
                len(diff.to_add),
                len(diff.to_remove),
            )
            if ledger is not None and run_id is not None:
                ledger.finish_run(run_id, status="dry_run")
            return

        # Step 8: Apply delta.
        logger.info("Applying playlist delta...")
        svc.apply_delta(
            playlist_id=playlist["id"],
            to_add=diff.to_add,
            to_remove=diff.to_remove,
        )
        desired_order = [track.uri for track in desired_tracks]
        if mix_ordering_active:
            # The add endpoint appends batches and the diff is set-based, so
            # reread the playlist before comparing order. This also protects
            # against a partial mutation or a duplicate item.
            current_after_delta = svc.get_playlist_uris(playlist_id=playlist["id"])
        else:
            current_after_delta = []
        if mix_ordering_active and current_after_delta != desired_order:
            moves = svc.reorder_playlist(
                playlist["id"], current_after_delta, desired_order
            )
            logger.info("Mix ordering complete. Reordered=%d moves", moves)
        logger.info(
            "Curation complete. Added=%d Removed=%d Total=%d",
            len(diff.to_add),
            len(diff.to_remove),
            len(desired_tracks),
        )
        if ledger is not None and run_id is not None:
            ledger.finish_run(run_id, status="success")
    except Exception as error:
        if ledger is not None and run_id is not None:
            try:
                ledger.finish_run(run_id, status="failed", error=str(error))
            except Exception:
                logger.exception("Could not record failed history run %s", run_id)
        raise
    finally:
        if ledger is not None:
            ledger.close()


def cli() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description="Spotify Smart Downloads")
    parser.add_argument(
        "--login",
        action="store_true",
        help="Run one-time OAuth bootstrap (opens browser).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Compute and log the diff without mutating the playlist.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default="config.toml",
        help="Path to config.toml (default: config.toml).",
    )
    parser.add_argument(
        "--cache",
        type=Path,
        default=".cache",
        help="Path to OAuth cache file (default: .cache).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    parser.add_argument(
        "--history",
        type=Path,
        default=DEFAULT_HISTORY_PATH,
        help="SQLite history path (default: history.sqlite3).",
    )
    parser.add_argument(
        "--history-report",
        action="store_true",
        help="Print the history timeline and longest-lived tracks.",
    )
    parser.add_argument(
        "--history-track",
        help="Print the source and playlist timeline for one Spotify track URI.",
    )
    parser.add_argument(
        "--history-limit",
        type=int,
        default=20,
        help="Rows/tracks to include in history reports (default: 20).",
    )

    args = parser.parse_args()

    # Configure logging.
    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if args.history_report or args.history_track:
        try:
            print(
                render_history_report(
                    args.history,
                    limit=args.history_limit,
                    track_uri=args.history_track,
                )
            )
        except (OSError, ValueError) as e:
            logger.error("History report failed: %s", e)
            sys.exit(1)
        return

    # Handle --login mode.
    if args.login:
        try:
            bootstrap_login(cache_path=args.cache)
        except Exception as e:
            logger.error("Login failed: %s", e)
            sys.exit(1)
        return

    # Default mode: run curation.
    try:
        config = load_config(args.config)
    except (FileNotFoundError, ConfigError) as e:
        logger.error("Config error: %s", e)
        sys.exit(1)

    try:
        run_curation(config, dry_run=args.dry_run, history_path=args.history)
    except Exception as e:
        logger.error("Curation failed: %s", e)
        sys.exit(1)


if __name__ == "__main__":
    cli()

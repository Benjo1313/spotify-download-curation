"""Tests for stable BPM/key-aware playlist ordering."""

from __future__ import annotations

from datetime import datetime, timezone

from smartdl.curate import Track
from smartdl.mix import AudioMetadata, order_tracks_for_mix


def _track(uri: str, name: str) -> Track:
    return Track(
        uri=uri,
        name=name,
        added_at=None,
        top_rank=None,
        artists=("Artist",),
    )


def test_orders_tracks_by_compatible_bpm_and_open_key() -> None:
    tracks = [
        _track("spotify:track:a", "A"),
        _track("spotify:track:c", "C"),
        _track("spotify:track:b", "B"),
        _track("spotify:track:d", "D"),
    ]
    metadata = {
        "spotify:track:a": AudioMetadata(bpm=100, key="Am", open_key="8A"),
        "spotify:track:b": AudioMetadata(bpm=102, key="C", open_key="8B"),
        "spotify:track:c": AudioMetadata(bpm=140, key="F#m", open_key="11A"),
        "spotify:track:d": AudioMetadata(bpm=104, key="G", open_key="9B"),
    }

    ordered = order_tracks_for_mix(
        tracks,
        metadata,
        preferred_uris=[track.uri for track in tracks],
        key_weight=0.35,
        bpm_tolerance=6.0,
    )

    assert [track.uri for track in ordered] == [
        "spotify:track:a",
        "spotify:track:b",
        "spotify:track:d",
        "spotify:track:c",
    ]


def test_treats_half_or_double_bpm_as_compatible() -> None:
    tracks = [_track("spotify:track:a", "A"), _track("spotify:track:b", "B")]
    metadata = {
        "spotify:track:a": AudioMetadata(bpm=80, key="C", open_key="8B"),
        "spotify:track:b": AudioMetadata(bpm=160, key="C", open_key="8B"),
    }

    ordered = order_tracks_for_mix(
        tracks,
        metadata,
        preferred_uris=[track.uri for track in tracks],
        key_weight=0.35,
        bpm_tolerance=6.0,
    )

    assert [track.uri for track in ordered] == [track.uri for track in tracks]


def test_uses_existing_playlist_order_as_stable_tiebreaker() -> None:
    tracks = [_track("spotify:track:a", "A"), _track("spotify:track:b", "B")]
    metadata = {
        "spotify:track:a": AudioMetadata(bpm=100, key="C", open_key="8B"),
        "spotify:track:b": AudioMetadata(bpm=100, key="C", open_key="8B"),
    }

    ordered = order_tracks_for_mix(
        tracks,
        metadata,
        preferred_uris=["spotify:track:b", "spotify:track:a"],
        key_weight=0.35,
        bpm_tolerance=6.0,
    )

    assert [track.uri for track in ordered] == [
        "spotify:track:b",
        "spotify:track:a",
    ]


def test_returns_original_order_without_metadata() -> None:
    tracks = [_track("spotify:track:a", "A"), _track("spotify:track:b", "B")]

    ordered = order_tracks_for_mix(
        tracks,
        {},
        preferred_uris=[track.uri for track in tracks],
        key_weight=0.35,
        bpm_tolerance=6.0,
    )

    assert ordered == tracks

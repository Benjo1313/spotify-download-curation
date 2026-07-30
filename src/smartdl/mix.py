"""Pure helpers for making a stable, BPM/key-aware playlist sequence."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping, Sequence

from smartdl.curate import Track


@dataclass(frozen=True)
class AudioMetadata:
    """BPM and harmonic metadata for one track."""

    bpm: float | None
    key: str | None = None
    open_key: str | None = None
    mode: str | None = None
    source: str = "getsongbpm"
    matched_title: str = ""
    matched_artist: str = ""
    match_score: float = 0.0


_OPEN_KEY_RE = re.compile(r"^(?P<number>1[0-2]|[1-9])(?P<letter>[ABabmMdD])$")


def _open_key(value: str | None) -> tuple[int, str] | None:
    if not value:
        return None
    match = _OPEN_KEY_RE.match(value.strip())
    if match is None:
        return None
    letter = match.group("letter").lower()
    normalized_letter = "A" if letter in {"a", "m"} else "B"
    return int(match.group("number")), normalized_letter


def _circular_distance(first: int, second: int, size: int) -> int:
    distance = abs(first - second)
    return min(distance, size - distance)


def _key_gap(first: AudioMetadata, second: AudioMetadata) -> float:
    """Return a normalized harmonic distance in the range [0, 1]."""
    first_open = _open_key(first.open_key)
    second_open = _open_key(second.open_key)
    if first_open is not None and second_open is not None:
        first_number, first_letter = first_open
        second_number, second_letter = second_open
        number_gap = _circular_distance(first_number, second_number, 12)
        if number_gap == 0 and first_letter == second_letter:
            return 0.0
        if number_gap == 0 or (number_gap == 1 and first_letter == second_letter):
            return 0.25
        if number_gap == 1:
            return 0.5
        return 1.0

    if first.key and second.key and first.key.casefold() == second.key.casefold():
        return 0.0
    if first.key is None or second.key is None:
        return 0.5
    return 1.0


def _bpm_gap(first: AudioMetadata, second: AudioMetadata, tolerance: float) -> float:
    """Return a normalized BPM distance, accounting for half/double tempo."""
    if first.bpm is None or second.bpm is None:
        return 0.5
    differences = (
        abs(first.bpm - second.bpm),
        abs((first.bpm * 2.0) - second.bpm),
        abs(first.bpm - (second.bpm * 2.0)),
    )
    return min(1.0, min(differences) / tolerance)


def _transition_cost(
    first: AudioMetadata | None,
    second: AudioMetadata | None,
    *,
    key_weight: float,
    bpm_tolerance: float,
) -> float:
    if first is None or second is None:
        return 1.0
    bpm_weight = 1.0 - key_weight
    return bpm_weight * _bpm_gap(first, second, bpm_tolerance) + key_weight * _key_gap(
        first, second
    )


def order_tracks_for_mix(
    tracks: Sequence[Track],
    metadata: Mapping[str, AudioMetadata],
    *,
    preferred_uris: Sequence[str] = (),
    key_weight: float = 0.35,
    bpm_tolerance: float = 6.0,
) -> list[Track]:
    """Build a deterministic greedy sequence with compatible transitions.

    The first track follows the existing playlist order when possible. Each
    next track minimizes a weighted BPM/key transition cost. Existing order
    is used as the final tie-breaker, so an already-ordered playlist remains
    stable across nightly runs.

    If no metadata is available, the curation order is returned unchanged.
    """
    if not tracks or not metadata:
        return list(tracks)
    if not 0.0 <= key_weight <= 1.0:
        raise ValueError("key_weight must be in [0.0, 1.0]")
    if bpm_tolerance <= 0.0:
        raise ValueError("bpm_tolerance must be positive")

    original_position = {track.uri: position for position, track in enumerate(tracks)}
    preferred_position = {
        uri: position for position, uri in enumerate(preferred_uris)
    }
    remaining = {track.uri: track for track in tracks}
    ordered: list[Track] = []

    first_uri = next(
        (uri for uri in preferred_uris if uri in remaining),
        min(
            remaining,
            key=lambda uri: (original_position[uri], uri),
        ),
    )
    current = remaining.pop(first_uri)
    ordered.append(current)

    while remaining:
        current_metadata = metadata.get(current.uri)
        next_uri = min(
            remaining,
            key=lambda uri: (
                _transition_cost(
                    current_metadata,
                    metadata.get(uri),
                    key_weight=key_weight,
                    bpm_tolerance=bpm_tolerance,
                ),
                preferred_position.get(uri, len(preferred_position) + original_position[uri]),
                original_position[uri],
                uri,
            ),
        )
        current = remaining.pop(next_uri)
        ordered.append(current)

    return ordered

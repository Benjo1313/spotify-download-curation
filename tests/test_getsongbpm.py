"""Tests for GetSongBPM lookup and metadata caching."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest

from smartdl.curate import Track
from smartdl.getsongbpm import (
    GetSongBPMError,
    GetSongBPMProvider,
    MixMetadataResolver,
)
from smartdl.history import HistoryLedger


def _track(uri: str, name: str, artist: str = "Artist") -> Track:
    return Track(
        uri=uri,
        name=name,
        added_at=None,
        top_rank=None,
        artists=(artist,),
    )


def test_provider_parses_best_song_match() -> None:
    requests: list[tuple[str, dict[str, str]]] = []

    def transport(url: str, headers: dict[str, str]) -> dict:
        requests.append((url, headers))
        return {
            "search": [
                {
                    "title": "Other Song",
                    "tempo": "140",
                    "key_of": "C",
                    "open_key": "8B",
                    "artist": {"name": "Other Artist"},
                },
                {
                    "title": "Midnight Drive",
                    "tempo": "124",
                    "key_of": "F#m",
                    "open_key": "11A",
                    "artist": {"name": "The Artist"},
                },
            ]
        }

    provider = GetSongBPMProvider("secret-key", transport=transport)
    metadata = provider.lookup(_track("spotify:track:a", "Midnight Drive", "The Artist"))

    assert metadata is not None
    assert metadata.bpm == 124
    assert metadata.key == "F#m"
    assert metadata.open_key == "11A"
    assert metadata.match_score == 1.0
    assert requests[0][1] == {"X-API-KEY": "secret-key"}
    assert "type=both" in requests[0][0]
    assert "song%3AMidnight+Drive" in requests[0][0]


def test_provider_skips_request_without_api_key() -> None:
    calls = 0

    def transport(_url: str, _headers: dict[str, str]) -> dict:
        nonlocal calls
        calls += 1
        return {"search": []}

    provider = GetSongBPMProvider(None, transport=transport)

    assert provider.lookup(_track("spotify:track:a", "Song")) is None
    assert calls == 0


def test_provider_rejects_weak_or_malformed_matches() -> None:
    def transport(_url: str, _headers: dict[str, str]) -> dict:
        return {
            "search": [
                {"title": "Unrelated", "tempo": "120", "artist": {"name": "Nobody"}},
                "not-a-song-object",
            ]
        }

    provider = GetSongBPMProvider("secret-key", transport=transport)
    assert provider.lookup(_track("spotify:track:a", "Target", "Artist")) is None


def test_provider_reports_invalid_response_and_transport_errors() -> None:
    invalid = GetSongBPMProvider(
        "secret-key", transport=lambda _url, _headers: {"search": {}}
    )
    with pytest.raises(GetSongBPMError, match="invalid search"):
        invalid.lookup(_track("spotify:track:a", "Song"))

    failing = GetSongBPMProvider(
        "secret-key",
        transport=mock.Mock(side_effect=OSError("offline")),
    )
    with pytest.raises(GetSongBPMError, match="response failed"):
        failing.lookup(_track("spotify:track:a", "Song"))


def test_resolver_caches_success_and_not_found_results(tmp_path: Path) -> None:
    calls: list[str] = []

    def transport(url: str, _headers: dict[str, str]) -> dict:
        calls.append(url)
        if "Found" in url:
            return {
                "search": [
                    {
                        "title": "Found",
                        "tempo": "120",
                        "key_of": "Am",
                        "open_key": "8A",
                        "artist": {"name": "Artist"},
                    }
                ]
            }
        return {"search": []}

    provider = GetSongBPMProvider("secret-key", transport=transport)
    path = tmp_path / "history.sqlite3"
    found = _track("spotify:track:found", "Found")
    missing = _track("spotify:track:missing", "Missing")

    with HistoryLedger(path) as ledger:
        resolver = MixMetadataResolver(provider, ledger)
        first = resolver.resolve([found, missing])
        second = resolver.resolve([found, missing])

    assert first == second
    assert first[found.uri].bpm == 120
    assert set(first) == {found.uri}
    assert len(calls) == 2

    with HistoryLedger(path) as ledger:
        assert ledger.get_audio_metadata(found.uri) == first[found.uri]
        assert ledger.has_audio_metadata(missing.uri) is True

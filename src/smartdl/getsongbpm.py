"""Optional GetSongBPM metadata lookup with durable negative-result caching."""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from difflib import SequenceMatcher
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from smartdl.curate import Track
from smartdl.history import HistoryLedger
from smartdl.mix import AudioMetadata

logger = logging.getLogger(__name__)

GETSONGBPM_BASE_URL = "https://api.getsong.co"
GETSONGBPM_PROVIDER = "getsongbpm"
NEGATIVE_CACHE_DAYS = 30
Transport = Callable[[str, dict[str, str]], Mapping[str, Any]]


class GetSongBPMError(RuntimeError):
    """Raised when the metadata provider cannot be reached or parsed."""


def _http_json(url: str, headers: dict[str, str]) -> Mapping[str, Any]:
    request = Request(url, headers=headers, method="GET")
    try:
        with urlopen(request, timeout=15) as response:
            return json.load(response)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as error:
        raise GetSongBPMError(f"GetSongBPM request failed: {error}") from error


def _normalize_text(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    ascii_text = decomposed.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", ascii_text.casefold())).strip()


def _artist_name(value: Any) -> str:
    if isinstance(value, Mapping):
        return str(value.get("name", ""))
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        names = [_artist_name(item) for item in value]
        return ", ".join(name for name in names if name)
    return ""


def _match_score(track: Track, candidate: Mapping[str, Any]) -> float:
    candidate_title = str(candidate.get("title", ""))
    title_score = SequenceMatcher(
        None, _normalize_text(track.name), _normalize_text(candidate_title)
    ).ratio()
    if not track.artists:
        return title_score
    candidate_artist = _artist_name(candidate.get("artist"))
    artist_score = SequenceMatcher(
        None,
        _normalize_text(track.artists[0]),
        _normalize_text(candidate_artist),
    ).ratio()
    return 0.65 * title_score + 0.35 * artist_score


def _number(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0.0 else None


class GetSongBPMProvider:
    """Search GetSongBPM for a track and return its audio metadata."""

    def __init__(
        self,
        api_key: str | None,
        *,
        transport: Transport | None = None,
        base_url: str = GETSONGBPM_BASE_URL,
    ) -> None:
        self.api_key = api_key.strip() if api_key else None
        self.transport = transport or _http_json
        self.base_url = base_url.rstrip("/")

    def lookup(self, track: Track) -> AudioMetadata | None:
        """Look up one track, returning ``None`` when no confident match exists."""
        if not self.api_key:
            return None

        lookup = f"song:{track.name}"
        if track.artists:
            lookup += f" artist:{track.artists[0]}"
        query = urlencode({"type": "both", "lookup": lookup, "limit": 10})
        url = f"{self.base_url}/search/?{query}"
        try:
            payload = self.transport(url, {"X-API-KEY": self.api_key})
        except GetSongBPMError:
            raise
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError) as error:
            raise GetSongBPMError(f"GetSongBPM response failed: {error}") from error

        candidates = payload.get("search", [])
        if not isinstance(candidates, list):
            raise GetSongBPMError("GetSongBPM returned an invalid search response")
        songs = [candidate for candidate in candidates if isinstance(candidate, Mapping)]
        if not songs:
            return None

        candidate = max(songs, key=lambda song: _match_score(track, song))
        score = _match_score(track, candidate)
        if score < 0.72:
            logger.info("No confident GetSongBPM match for %s", track.name)
            return None

        bpm = _number(candidate.get("tempo"))
        key = candidate.get("key_of")
        open_key = candidate.get("open_key")
        if bpm is None and not key and not open_key:
            return None
        return AudioMetadata(
            bpm=bpm,
            key=str(key) if key else None,
            open_key=str(open_key) if open_key else None,
            source=GETSONGBPM_PROVIDER,
            matched_title=str(candidate.get("title", "")),
            matched_artist=_artist_name(candidate.get("artist")),
            match_score=round(score, 4),
        )


class MixMetadataResolver:
    """Resolve metadata while reusing the SQLite cache owned by the ledger."""

    def __init__(
        self,
        provider: GetSongBPMProvider,
        ledger: HistoryLedger,
        *,
        negative_cache_days: int = NEGATIVE_CACHE_DAYS,
    ) -> None:
        self.provider = provider
        self.ledger = ledger
        self.negative_cache_days = negative_cache_days

    def resolve(self, tracks: Sequence[Track]) -> dict[str, AudioMetadata]:
        """Return cached or newly fetched metadata keyed by Spotify URI."""
        resolved: dict[str, AudioMetadata] = {}
        for track in tracks:
            cached = self.ledger.get_audio_metadata(track.uri)
            if cached is not None:
                resolved[track.uri] = cached
                continue
            if self.ledger.has_audio_metadata(
                track.uri, max_age_days=self.negative_cache_days
            ):
                continue
            try:
                metadata = self.provider.lookup(track)
            except GetSongBPMError as error:
                logger.warning("Could not enrich %s: %s", track.name, error)
                continue
            status = "ok" if metadata is not None else "not_found"
            self.ledger.save_audio_metadata(track, metadata, status=status)
            if metadata is not None:
                resolved[track.uri] = metadata
        return resolved

"""Configuration loading and validation for Smart Downloads.

Loads ``config.toml`` (stdlib ``tomllib``), validates values, and exposes
environment-secrets as a frozen dataclass.  All knobs live in the config file;
secrets come from environment variables.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Defaults (matching config.toml spec)
# ---------------------------------------------------------------------------

DEFAULT_TARGET_PLAYLIST_NAME: Final = "Smart Downloads"
DEFAULT_MAX_TRACKS: Final = 650
DEFAULT_RECENT_DAYS: Final = 30
DEFAULT_TOP_TERMS: Final = ["short_term", "medium_term"]
DEFAULT_RECENT_WEIGHT: Final = 0.6
DEFAULT_MAKE_PUBLIC: Final = False
DEFAULT_MIX_ORDERING_ENABLED: Final = False
DEFAULT_MIX_BPM_TOLERANCE: Final = 6.0
DEFAULT_MIX_KEY_WEIGHT: Final = 0.35

VALID_TOP_TERMS: Final = {"short_term", "medium_term", "long_term"}

# ---------------------------------------------------------------------------
# Custom exceptions
# ---------------------------------------------------------------------------


class SmartDLError(Exception):
    """Base exception for Smart Downloads."""


class ConfigError(SmartDLError):
    """Raised when config.toml is missing, unreadable, or invalid."""


# ---------------------------------------------------------------------------
# Frozen dataclass
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Config:
    """All configuration values for one run."""

    target_playlist_name: str
    max_tracks: int
    recent_days: int
    top_terms: tuple[str, ...]
    recent_weight: float
    make_public: bool
    mix_ordering_enabled: bool = DEFAULT_MIX_ORDERING_ENABLED
    mix_bpm_tolerance: float = DEFAULT_MIX_BPM_TOLERANCE
    mix_key_weight: float = DEFAULT_MIX_KEY_WEIGHT


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _validate(config_dict: dict) -> None:
    """Validate raw config values.  Raises ``ConfigError`` on any issue."""
    max_tracks = config_dict.get("max_tracks", DEFAULT_MAX_TRACKS)
    if not isinstance(max_tracks, int) or max_tracks <= 0:
        raise ConfigError(
            f"max_tracks must be a positive integer, got {max_tracks!r}"
        )

    recent_days = config_dict.get("recent_days", DEFAULT_RECENT_DAYS)
    if not isinstance(recent_days, int) or recent_days <= 0:
        raise ConfigError(
            f"recent_days must be a positive integer, got {recent_days!r}"
        )

    recent_weight = config_dict.get("recent_weight", DEFAULT_RECENT_WEIGHT)
    if not isinstance(recent_weight, (int, float)) or not (0.0 <= recent_weight <= 1.0):
        raise ConfigError(
            f"recent_weight must be in [0.0, 1.0], got {recent_weight!r}"
        )

    top_terms = config_dict.get("top_terms", DEFAULT_TOP_TERMS)
    if not isinstance(top_terms, list):
        raise ConfigError(f"top_terms must be a list, got {type(top_terms).__name__}")
    for term in top_terms:
        if term not in VALID_TOP_TERMS:
            raise ConfigError(
                f"invalid top_terms {term!r}; valid values: {sorted(VALID_TOP_TERMS)}"
            )

    mix_ordering_enabled = config_dict.get(
        "mix_ordering_enabled", DEFAULT_MIX_ORDERING_ENABLED
    )
    if not isinstance(mix_ordering_enabled, bool):
        raise ConfigError(
            "mix_ordering_enabled must be a boolean, "
            f"got {mix_ordering_enabled!r}"
        )

    mix_bpm_tolerance = config_dict.get(
        "mix_bpm_tolerance", DEFAULT_MIX_BPM_TOLERANCE
    )
    if not isinstance(mix_bpm_tolerance, (int, float)) or mix_bpm_tolerance <= 0:
        raise ConfigError(
            "mix_bpm_tolerance must be positive, "
            f"got {mix_bpm_tolerance!r}"
        )

    mix_key_weight = config_dict.get("mix_key_weight", DEFAULT_MIX_KEY_WEIGHT)
    if not isinstance(mix_key_weight, (int, float)) or not (0.0 <= mix_key_weight <= 1.0):
        raise ConfigError(
            f"mix_key_weight must be in [0.0, 1.0], got {mix_key_weight!r}"
        )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def load_config(path: str | Path = "config.toml") -> Config:
    """Load and validate a ``config.toml`` file.

    Args:
        path: Path to the TOML file.  Defaults to ``config.toml`` in cwd.

    Returns:
        A frozen :class:`Config` with all fields populated (defaults applied).

    Raises:
        FileNotFoundError: If *path* does not exist.
        ConfigError: On any validation failure.
    """
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")

    with open(path, "rb") as f:
        raw = tomllib.load(f)

    _validate(raw)

    return Config(
        target_playlist_name=raw.get("target_playlist_name", DEFAULT_TARGET_PLAYLIST_NAME),
        max_tracks=raw.get("max_tracks", DEFAULT_MAX_TRACKS),
        recent_days=raw.get("recent_days", DEFAULT_RECENT_DAYS),
        top_terms=tuple(raw.get("top_terms", DEFAULT_TOP_TERMS)),
        recent_weight=float(raw.get("recent_weight", DEFAULT_RECENT_WEIGHT)),
        make_public=raw.get("make_public", DEFAULT_MAKE_PUBLIC),
        mix_ordering_enabled=raw.get(
            "mix_ordering_enabled", DEFAULT_MIX_ORDERING_ENABLED
        ),
        mix_bpm_tolerance=float(
            raw.get("mix_bpm_tolerance", DEFAULT_MIX_BPM_TOLERANCE)
        ),
        mix_key_weight=float(raw.get("mix_key_weight", DEFAULT_MIX_KEY_WEIGHT)),
    )


def load_env_secrets(env: dict[str, str] | None = None) -> dict[str, str]:
    """Read Spotify OAuth secrets from *env* (defaults to ``os.environ``).

    Returns a dict with exactly three keys.  Raises :class:`ValueError` if any
    of the three expected variables is missing.
    """
    required = ("SPOTIPY_CLIENT_ID", "SPOTIPY_CLIENT_SECRET", "SPOTIPY_REDIRECT_URI")
    if env is not None:
        source = env
    else:
        # Load a local .env (if present) into the process environment before
        # reading.  No-op when the file is absent; never overrides real env vars.
        load_dotenv(override=False)
        source = dict(os.environ)

    missing = [k for k in required if not source.get(k)]
    if missing:
        raise ValueError(f"Missing environment variables: {', '.join(missing)}")

    return {k: source[k] for k in required}


def load_getsongbpm_api_key(env: dict[str, str] | None = None) -> str | None:
    """Return the optional GetSongBPM key without making it a hard dependency."""
    if env is not None:
        value = env.get("GETSONGBPM_API_KEY")
    else:
        load_dotenv(override=False)
        value = os.getenv("GETSONGBPM_API_KEY")
    return value.strip() if value and value.strip() else None

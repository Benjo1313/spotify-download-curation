"""Tests for smartdl.config — load and validate config.toml."""

from __future__ import annotations

import sys
import os
from pathlib import Path
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

import pytest

# Ensure src/ is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from smartdl.config import (  # noqa: E402
    Config,
    ConfigError,
    load_config,
    load_env_secrets,
    load_getsongbpm_api_key,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_env(overrides: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        "SPOTIPY_CLIENT_ID": "cid",
        "SPOTIPY_CLIENT_SECRET": "csec",
        "SPOTIPY_REDIRECT_URI": "http://localhost:8888/callback",
    }
    if overrides:
        env.update(overrides)
    return env


# ---------------------------------------------------------------------------
# load_config: happy path
# ---------------------------------------------------------------------------


class TestLoadConfig:
    """Tests for the load_config() function."""

    def test_loads_valid_config(self):
        cfg = load_config(FIXTURES / "valid_config.toml")
        assert cfg.target_playlist_name == "Smart Downloads"
        assert cfg.max_tracks == 650
        assert cfg.recent_days == 30
        assert cfg.top_terms == ("short_term", "medium_term")
        assert cfg.recent_weight == 0.6
        assert cfg.make_public is False

    def test_minimal_config_applies_defaults(self):
        """Only max_tracks provided — all other fields get defaults."""
        cfg = load_config(FIXTURES / "minimal_config.toml")
        assert cfg.max_tracks == 100
        # Defaults per the spec
        assert cfg.target_playlist_name == "Smart Downloads"
        assert cfg.recent_days == 30
        assert cfg.top_terms == ("short_term", "medium_term")
        assert cfg.recent_weight == 0.6
        assert cfg.make_public is False

    def test_make_public_can_be_true(self):
        path = FIXTURES / "valid_config.toml"
        # Read and flip make_public
        with open(path) as f:
            original = f.read()
        modified = original.replace("false", "true")
        tmp = FIXTURES / "_tmp_true.toml"
        try:
            tmp.write_text(modified)
            cfg = load_config(tmp)
            assert cfg.make_public is True
        finally:
            tmp.unlink()

    def test_loads_mix_ordering_options(self):
        path = FIXTURES / "valid_config.toml"
        content = path.read_text() + (
            "\nmix_ordering_enabled = true\n"
            "mix_bpm_tolerance = 5.0\n"
            "mix_key_weight = 0.4\n"
        )
        tmp = FIXTURES / "_tmp_mix.toml"
        try:
            tmp.write_text(content)
            cfg = load_config(tmp)
            assert cfg.mix_ordering_enabled is True
            assert cfg.mix_bpm_tolerance == 5.0
            assert cfg.mix_key_weight == 0.4
        finally:
            tmp.unlink()

    def test_missing_file_raises(self):
        with pytest.raises(FileNotFoundError):
            load_config(FIXTURES / "nonexistent.toml")


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


class TestValidation:
    """Tests that bad config values are rejected."""

    def test_recent_weight_out_of_range_high(self):
        with pytest.raises(ConfigError, match="recent_weight"):
            load_config(FIXTURES / "bad_recent_weight.toml")

    def test_recent_weight_out_of_range_low(self):
        path = FIXTURES / "bad_recent_weight.toml"
        modified = path.read_text().replace("1.5", "-0.1")
        tmp = FIXTURES / "_tmp_low.toml"
        try:
            tmp.write_text(modified)
            with pytest.raises(ConfigError, match="recent_weight"):
                load_config(tmp)
        finally:
            tmp.unlink()

    def test_max_tracks_zero(self):
        with pytest.raises(ConfigError, match="max_tracks"):
            load_config(FIXTURES / "bad_max_tracks.toml")

    def test_max_tracks_negative(self):
        path = FIXTURES / "bad_max_tracks.toml"
        modified = path.read_text().replace("= 0", "= -10")
        tmp = FIXTURES / "_tmp_neg.toml"
        try:
            tmp.write_text(modified)
            with pytest.raises(ConfigError, match="max_tracks"):
                load_config(tmp)
        finally:
            tmp.unlink()

    def test_recent_days_non_positive(self):
        with pytest.raises(ConfigError, match="recent_days"):
            load_config(FIXTURES / "negative_recent_days.toml")

    def test_invalid_top_term(self):
        with pytest.raises(ConfigError, match="top_terms"):
            load_config(FIXTURES / "bad_top_terms.toml")

    def test_top_terms_can_be_empty(self):
        """An empty top_terms list is valid (no top tracks to union)."""
        path = FIXTURES / "minimal_config.toml"
        content = path.read_text().replace(
            "max_tracks = 100",
            'max_tracks = 100\ntop_terms = []',
        )
        tmp = FIXTURES / "_tmp_empty_terms.toml"
        try:
            tmp.write_text(content)
            cfg = load_config(tmp)
            assert cfg.top_terms == ()
        finally:
            tmp.unlink()


# ---------------------------------------------------------------------------
# Config frozen dataclass
# ---------------------------------------------------------------------------


class TestConfigDataclass:
    """Tests for the frozen Config dataclass."""

    def test_is_frozen(self):
        cfg = Config(
            target_playlist_name="Test",
            max_tracks=100,
            recent_days=30,
            top_terms=("short_term",),
            recent_weight=0.5,
            make_public=False,
        )
        with pytest.raises(AttributeError):
            cfg.max_tracks = 200  # type: ignore[misc]

    def test_equality(self):
        a = Config(
            target_playlist_name="X",
            max_tracks=50,
            recent_days=10,
            top_terms=("short_term",),
            recent_weight=0.3,
            make_public=False,
        )
        b = Config(
            target_playlist_name="X",
            max_tracks=50,
            recent_days=10,
            top_terms=("short_term",),
            recent_weight=0.3,
            make_public=False,
        )
        assert a == b

    def test_hashable(self):
        cfg = Config(
            target_playlist_name="X",
            max_tracks=50,
            recent_days=10,
            top_terms=("short_term",),
            recent_weight=0.3,
            make_public=False,
        )
        s = {cfg}
        assert cfg in s


# ---------------------------------------------------------------------------
# load_env_secrets
# ---------------------------------------------------------------------------


class TestLoadEnvSecrets:
    """Tests for the load_env_secrets() helper."""

    def test_returns_all_three_vars(self):
        secrets = load_env_secrets(_make_env())
        assert secrets["SPOTIPY_CLIENT_ID"] == "cid"
        assert secrets["SPOTIPY_CLIENT_SECRET"] == "csec"
        assert secrets["SPOTIPY_REDIRECT_URI"] == "http://localhost:8888/callback"

    def test_missing_var_raises(self):
        env = {"SPOTIPY_CLIENT_ID": "cid"}  # missing other two
        with pytest.raises(ValueError, match="SPOTIPY_CLIENT_SECRET"):
            load_env_secrets(env)

    def test_missing_redirect_uri_raises(self):
        env = {"SPOTIPY_CLIENT_ID": "cid", "SPOTIPY_CLIENT_SECRET": "csec"}
        with pytest.raises(ValueError, match="SPOTIPY_REDIRECT_URI"):
            load_env_secrets(env)

    def test_custom_redirect_uri(self):
        env = _make_env({"SPOTIPY_REDIRECT_URI": "http://custom:9999/cb"})
        secrets = load_env_secrets(env)
        assert secrets["SPOTIPY_REDIRECT_URI"] == "http://custom:9999/cb"

    def test_optional_getsongbpm_key_is_trimmed(self):
        assert load_getsongbpm_api_key({"GETSONGBPM_API_KEY": "  key  "}) == "key"
        assert load_getsongbpm_api_key({}) is None

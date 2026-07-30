"""Tests for smartdl.auth — OAuth bootstrap and client creation.

Mostly integration tests that require a real Spotify app.  Unit tests mock
the environment variables.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

import pytest

# Ensure src/ is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from smartdl.auth import get_client, bootstrap_login, SCOPES  # noqa: E402


class TestGetClient:
    """Test client creation with mocked environment."""

    @mock.patch.dict(
        "os.environ",
        {
            "SPOTIPY_CLIENT_ID": "test_client_id",
            "SPOTIPY_CLIENT_SECRET": "test_client_secret",
            "SPOTIPY_REDIRECT_URI": "http://localhost:8888/callback",
        },
        clear=True,
    )
    def test_get_client_returns_spotipy_client(self):
        """get_client() should return a Spotipy client instance."""
        # Mock SpotifyOAuth to avoid actual network calls.
        with mock.patch("smartdl.auth.SpotifyOAuth") as mock_oauth_cls:
            mock_oauth_instance = mock.MagicMock()
            mock_oauth_cls.return_value = mock_oauth_instance

            # Mock spotipy.Spotify to avoid actual network calls.
            with mock.patch("smartdl.auth.spotipy.Spotify") as mock_spotipy:
                mock_client = mock.MagicMock()
                mock_spotipy.return_value = mock_client

                client = get_client(cache_path="/tmp/test.cache")

                # Verify SpotifyOAuth was constructed with correct params.
                mock_oauth_cls.assert_called_once_with(
                    client_id="test_client_id",
                    client_secret="test_client_secret",
                    redirect_uri="http://localhost:8888/callback",
                    scope=SCOPES,
                    cache_path="/tmp/test.cache",
                )

                # Verify Spotipy client was created.
                mock_spotipy.assert_called_once_with(auth_manager=mock_oauth_instance)
                assert client == mock_client

    @mock.patch.dict(
        "os.environ",
        {
            "SPOTIPY_CLIENT_ID": "test_client_id",
            # Missing SPOTIPY_CLIENT_SECRET and SPOTIPY_REDIRECT_URI
        },
        clear=True,
    )
    @mock.patch("smartdl.config.load_dotenv")
    def test_get_client_raises_with_missing_vars(self, mock_load_dotenv):
        """get_client() should raise ValueError if env vars are missing.

        ``load_dotenv`` is stubbed so the test never reads a real ``.env`` on
        disk — the assertion must depend only on the patched environment.
        """
        with pytest.raises(ValueError, match="SPOTIPY_CLIENT_SECRET"):
            get_client()


class TestBootstrapLogin:
    """Test OAuth bootstrap flow (mocked)."""

    @mock.patch.dict(
        "os.environ",
        {
            "SPOTIPY_CLIENT_ID": "test_client_id",
            "SPOTIPY_CLIENT_SECRET": "test_client_secret",
            "SPOTIPY_REDIRECT_URI": "http://localhost:8888/callback",
        },
        clear=True,
    )
    def test_bootstrap_login_performs_handshake(self):
        """With no cached token, it captures the auth code and exchanges it."""
        with mock.patch("smartdl.auth.SpotifyOAuth") as mock_oauth_cls:
            mock_oauth_instance = mock.MagicMock()
            mock_oauth_cls.return_value = mock_oauth_instance
            # No usable cached token -> must run the handshake.
            mock_oauth_instance.cache_handler.get_cached_token.return_value = None
            mock_oauth_instance.get_auth_response.return_value = "auth-code-123"

            bootstrap_login(cache_path="/tmp/test.cache")

            # The redirect was captured and the code exchanged for a token.
            mock_oauth_instance.get_auth_response.assert_called_once_with()
            mock_oauth_instance.get_access_token.assert_called_once_with(
                "auth-code-123", as_dict=False
            )

    @mock.patch.dict(
        "os.environ",
        {
            "SPOTIPY_CLIENT_ID": "test_client_id",
            "SPOTIPY_CLIENT_SECRET": "test_client_secret",
            "SPOTIPY_REDIRECT_URI": "http://localhost:8888/callback",
        },
        clear=True,
    )
    def test_bootstrap_login_skips_when_token_valid(self):
        """An already-valid cached token short-circuits the handshake."""
        with mock.patch("smartdl.auth.SpotifyOAuth") as mock_oauth_cls:
            mock_oauth_instance = mock.MagicMock()
            mock_oauth_cls.return_value = mock_oauth_instance
            mock_oauth_instance.cache_handler.get_cached_token.return_value = {
                "access_token": "x"
            }
            mock_oauth_instance.validate_token.return_value = True

            bootstrap_login(cache_path="/tmp/test.cache")

            mock_oauth_instance.get_auth_response.assert_not_called()
            mock_oauth_instance.get_access_token.assert_not_called()

    @mock.patch.dict(
        "os.environ",
        {
            "SPOTIPY_CLIENT_ID": "test_client_id",
            "SPOTIPY_CLIENT_SECRET": "test_client_secret",
            "SPOTIPY_REDIRECT_URI": "http://localhost:8888/callback",
        },
        clear=True,
    )
    def test_bootstrap_login_raises_autherror_on_failure(self):
        """A failure during the handshake is wrapped in AuthError."""
        from smartdl.exceptions import AuthError

        with mock.patch("smartdl.auth.SpotifyOAuth") as mock_oauth_cls:
            mock_oauth_instance = mock.MagicMock()
            mock_oauth_cls.return_value = mock_oauth_instance
            mock_oauth_instance.cache_handler.get_cached_token.return_value = None
            mock_oauth_instance.get_auth_response.side_effect = RuntimeError("denied")

            with pytest.raises(AuthError):
                bootstrap_login(cache_path="/tmp/test.cache")

"""OAuth authentication for Spotify Web API.

Handles token caching and refresh.  The first run requires an interactive
browser login; subsequent runs use the cached refresh token silently.
"""

from __future__ import annotations

import logging
from pathlib import Path

import spotipy
from spotipy.oauth2 import SpotifyOAuth

from smartdl.config import load_env_secrets
from smartdl.exceptions import AuthError

logger = logging.getLogger(__name__)

# OAuth scopes required by the app.
SCOPES: str = (
    "user-library-read "
    "user-top-read "
    "playlist-modify-private "
    "playlist-modify-public "
    "playlist-read-private"
)


def get_client(cache_path: str | Path = ".cache") -> spotipy.Spotify:
    """Build a Spotipy client from cached credentials.

    Args:
        cache_path: Path to the OAuth cache file.  Defaults to ``.cache`` in cwd.

    Returns:
        A configured :class:`spotipy.Spotify` client with a valid access token.

    Raises:
        ValueError: If the required environment variables are missing.
    """
    secrets = load_env_secrets()
    oauth = SpotifyOAuth(
        client_id=secrets["SPOTIPY_CLIENT_ID"],
        client_secret=secrets["SPOTIPY_CLIENT_SECRET"],
        redirect_uri=secrets["SPOTIPY_REDIRECT_URI"],
        scope=SCOPES,
        cache_path=str(cache_path),
    )
    return spotipy.Spotify(auth_manager=oauth)


def bootstrap_login(cache_path: str | Path = ".cache") -> None:
    """Run the interactive OAuth flow once to obtain a refresh token.

    Opens a browser for the user to consent, captures the authorization-code
    redirect, and writes the token to *cache_path*.  Subsequent runs use
    :func:`get_client` for silent refresh.

    spotipy's ``get_auth_response`` spins up a temporary local server on the
    ``SPOTIPY_REDIRECT_URI`` host/port (or prompts for the pasted URL when no
    server is possible) and returns the authorization code, which we then
    exchange for a cached token.
    """
    secrets = load_env_secrets()
    oauth = SpotifyOAuth(
        client_id=secrets["SPOTIPY_CLIENT_ID"],
        client_secret=secrets["SPOTIPY_CLIENT_SECRET"],
        redirect_uri=secrets["SPOTIPY_REDIRECT_URI"],
        scope=SCOPES,
        cache_path=str(cache_path),
        open_browser=True,
    )

    # Reuse an existing valid token if one is already cached.
    token_info = oauth.cache_handler.get_cached_token()
    if token_info and oauth.validate_token(token_info):
        logger.info("Existing valid token found at %s; nothing to do.", cache_path)
        return

    try:
        # get_auth_response() handles the browser open + redirect capture and
        # returns the authorization code; get_access_token() exchanges it and
        # writes the token to the cache.
        code = oauth.get_auth_response()
        oauth.get_access_token(code, as_dict=False)
        logger.info("OAuth token cached successfully at %s", cache_path)
    except Exception as e:
        logger.error("OAuth bootstrap failed: %s", e)
        raise AuthError(f"OAuth bootstrap failed: {e}") from e

# Spotify Smart Downloads — Implementation Plan

> A spec for an implementing agent. The goal, constraints, architecture, and a
> phase-by-phase TDD build order are all here. Read it fully before writing code.

## Problem

Liked Songs on iPhone is **all-or-nothing** for offline download. The user keeps
everything in Liked Songs at Lossless, which balloons to 65+ GB and overflows
device storage.

## Core constraint (read this first)

**The Spotify Web API cannot toggle offline download.** There is no endpoint to
mark a playlist/track as downloaded. Downloads are controlled only by the
in-app "Download" switch.

Therefore this program does **not** download anything. It **curates a single,
size-capped playlist** ("Smart Downloads") containing the user's recently-added
and most-played songs. The user then manually toggles Download **ON** for that
one playlist and **OFF** for Liked Songs. Because the playlist auto-updates and
is capped, downloaded storage stays bounded permanently.

## Locked decisions

- **"Most played" source:** Spotify's own `/me/top/tracks` (no database, no
  polling). Not custom play-count logging.
- **Language/runtime:** Python 3.11+ with [`spotipy`](https://spotipy.readthedocs.io).
- **Host:** an always-on mini PC on the user's Tailscale network. Schedule via a
  **systemd timer** (daily). Not cron, not GitHub Actions.

## Spotify API surface

| Need | Endpoint (spotipy method) | Notes |
|------|---------------------------|-------|
| Recently added | `current_user_saved_tracks()` | Paginated; each item has `added_at` (ISO-8601 UTC). Filter by `recent_days`. |
| Most played | `current_user_top_tracks(time_range=..., limit=50)` | `short_term` ≈ 4 wks, `medium_term` ≈ 6 mo, `long_term` ≈ years. Max 50 per term. |
| Read playlist | `playlist_items()` | Page through current URIs to diff. |
| Find/create playlist | `current_user_playlists()`, `user_playlist_create()` | Match by name; create if missing. |
| Mutate playlist | `playlist_add_items()`, `playlist_remove_all_occurrences_of_items()` | Batch in chunks of 100 (API limit). |

**OAuth scopes:** `user-library-read`, `user-top-read`,
`playlist-modify-private`, `playlist-modify-public`, `playlist-read-private`.

## Configuration (`config.toml`)

Nothing hardcoded. All knobs live here:

```toml
target_playlist_name = "Smart Downloads"
max_tracks    = 650          # storage budget. ~20-40 MB/song lossless -> ~650 ≈ 20 GB
recent_days   = 30           # liked songs added within last N days
top_terms     = ["short_term", "medium_term"]  # most-played windows to union
recent_weight = 0.6          # 0..1 — when over cap, weight recency vs top-rank
make_public   = false        # private playlist by default
```

Secrets come from **environment variables**, never the file:
`SPOTIPY_CLIENT_ID`, `SPOTIPY_CLIENT_SECRET`, `SPOTIPY_REDIRECT_URI`
(default `http://localhost:8888/callback`).

## Algorithm — one idempotent run

1. **Auth** from cached refresh token (`auth.py`). Fail clearly if no token.
2. **Recent set:** page `current_user_saved_tracks()`, keep tracks with
   `added_at >= now - recent_days`. Capture `added_at` for ranking.
3. **Top set:** for each term in `top_terms`, call `current_user_top_tracks()`.
   Capture rank position (0 = most played) for ranking.
4. **Union + dedupe** by track URI. A track may be in both sets — merge its
   recency and best top-rank.
5. **Cap:** if `len > max_tracks`, score each track and keep the top
   `max_tracks`. Scoring blend (normalize each component to 0..1, higher = keep):
   - `recency_score` = how recently added (newer → higher); tracks not in the
     recent set get 0.
   - `top_score` = inverse of best top-rank (rank 0 → 1.0); tracks not in any
     top set get 0.
   - `score = recent_weight * recency_score + (1 - recent_weight) * top_score`
6. **Diff:** read current playlist URIs. `to_add = desired - current`,
   `to_remove = current - desired`. Preserve existing entries (don't clear and
   rebuild — only touch the delta).
7. **Apply:** add/remove in chunks of 100.
8. **Log** one line: `added=X removed=Y total=Z cap=max_tracks`.

Re-running with no changes must be a no-op (idempotent).

## Repo layout

```
spotify-smart-downloads/
  pyproject.toml
  config.toml                 # committed; safe defaults, no secrets
  .env.example                # documents required env vars
  src/smartdl/
    __init__.py
    config.py                 # load + validate config.toml, parse env
    auth.py                   # OAuth bootstrap + cached-token refresh -> Spotify client
    spotify.py                # thin API wrappers (liked, top, playlist read/find/create/mutate)
    curate.py                 # PURE logic: union, dedupe, score, trim, diff
    main.py                   # orchestrate one run; CLI entry
  deploy/
    smartdl.service           # systemd oneshot unit
    smartdl.timer             # daily trigger
  tests/
    test_curate.py            # the important tests — pure logic, no network
    fixtures/                 # sample API responses
  README.md
```

## Structural recommendations

Opinions on *how* to build it — an implementing agent should follow these unless
it has a concrete reason not to.

- **Functional core, imperative shell.** `curate.py` is the pure core: plain data
  in, plain data out, **no `import spotipy`**, no clock/network/env access. Pass
  "now" in as a parameter so recency tests are deterministic. Everything that
  touches the outside world (`auth.py`, `spotify.py`, `main.py`) is the thin
  shell. This boundary is the single most important design decision — it's what
  makes the logic testable without mocking HTTP.

- **Immutable value types, not dicts.** Model the track as a
  `@dataclass(frozen=True)`:
  ```python
  @dataclass(frozen=True)
  class Track:
      uri: str
      name: str
      added_at: datetime | None   # None if not in the recent set
      top_rank: int | None        # best (lowest) rank across terms; None if not top
  ```
  Frozen dataclasses match the "create new, never mutate" standard and give clean
  equality for set diffing. Same for the loaded `Config` — a frozen dataclass
  validated at load, not a raw dict passed around.

- **Define the diff result as a type, not a tuple.** A
  `@dataclass(frozen=True) PlaylistDiff(to_add: list[str], to_remove: list[str])`
  reads better than returning `(adds, removes)` and is trivial to assert on.

- **Use a `Protocol` for the Spotify client, not `MagicMock`.** Have `spotify.py`
  depend on a small `Protocol` describing only the methods it calls. Tests supply
  a hand-written fake implementing that Protocol. This is more robust than mocking
  spotipy internals — refactors to spotipy won't silently pass on stale mocks.

- **Stdlib first, minimal deps.** Config parsing uses `tomllib` (stdlib in 3.11+)
  — no toml dependency. CLI uses `argparse` — no `click`. Runtime deps stay just
  **`spotipy`** and **`python-dotenv`**. Fewer deps = less to break on the mini PC.

- **Real logging, single-line summary.** Use the stdlib `logging` module (not
  `print`) so `journalctl` captures levels. The per-run summary is one INFO line;
  warnings (e.g. the empty-set abort) are WARNING; auth failure is ERROR.

- **Typed custom exceptions.** A `SmartDLError` base with `AuthError` /
  `EmptySourceError` subclasses lets `main.py` exit with a clear message and a
  non-zero code, which the systemd unit then reflects in `systemctl status`.

- **CLI stays tiny.** Exactly three modes on `main.py`: default (run once),
  `--login` (one-time interactive token bootstrap), `--dry-run` (compute and log
  the diff, mutate nothing). Resist adding more — config.toml carries the knobs.

- **The empty-set guard lives in the shell, not the core.** `curate.py` stays
  honest: empty desired set ⇒ empty result. `main.py` makes the *policy* decision
  to abort-without-mutating when **both source sets** came back empty (an API
  hiccup), because that's an IO/operational concern, not curation logic. Keeps the
  core's contract clean and the safety check where it belongs.

- **Recency scoring:** linear decay by age within the window —
  `recency_score = 1 - (age_days / recent_days)`, clamped to [0, 1]. Simple,
  explainable, and easy to unit-test against fixed dates. Avoid min-max
  normalization across the set; it makes scores depend on the batch and tests
  brittle.

## Build order (TDD — tests first each phase)

Keep `curate.py` **pure** (plain dicts/dataclasses in, lists out, no network) so
it's fully unit-testable. That's where the real logic and the bugs are.

**Phase 1 — config**
- Test: loads `config.toml`, applies defaults, rejects bad values (e.g.
  `recent_weight` out of 0..1, `max_tracks <= 0`).
- Implement `config.py`.

**Phase 2 — curation logic (the core)**
- Define a small `Track` shape: `uri`, `name`, `added_at | None`, `top_rank | None`.
- Tests for:
  - dedupe by URI across recent ∪ top, merging recency + best rank
  - under-cap: returns full union
  - over-cap: keeps exactly `max_tracks`, highest scored
  - `recent_weight = 1.0` → pure recency order; `0.0` → pure top-rank order
  - diff: correct `to_add` / `to_remove`; identical sets → both empty (no-op)
  - empty inputs don't crash
- Implement `curate.py`.

**Phase 3 — Spotify wrappers**
- Tests with a mocked spotipy client (no live calls): pagination collects all
  pages; chunking splits >100 into ≤100 batches; find-or-create returns existing
  playlist by name before creating.
- Implement `spotify.py`.

**Phase 4 — auth**
- `auth.py`: build `SpotifyOAuth` with a cache file path; expose
  `get_client()`. Add a `--login` bootstrap path in `main.py` that runs the
  interactive flow once. Light tests (mostly integration, run manually).

**Phase 5 — orchestration**
- `main.py`: wire it together; `--dry-run` flag that logs the diff without
  mutating. Test the run flow with everything mocked end-to-end.

**Phase 6 — deploy**
- systemd unit + timer (see below). README bootstrap steps.

Target ≥80% coverage, concentrated in `curate.py` and `spotify.py`.

## One-time token bootstrap (headless mini PC)

The mini PC is headless; OAuth needs a browser once.

1. On the **Mac**, set the three `SPOTIPY_*` env vars and run
   `python -m smartdl.main --login`. Complete the browser consent. This writes a
   `.cache` token file.
2. **Copy** the `.cache` file to the same path on the mini PC.
3. From then on spotipy refreshes the access token silently; no browser needed.

`SPOTIPY_REDIRECT_URI` must exactly match what's registered in the Spotify
Developer dashboard (`http://localhost:8888/callback`).

## systemd (mini PC)

`deploy/smartdl.service` — oneshot that runs one curation pass:

```ini
[Unit]
Description=Spotify Smart Downloads curation
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
EnvironmentFile=/home/<user>/spotify-smart-downloads/.env
WorkingDirectory=/home/<user>/spotify-smart-downloads
ExecStart=/home/<user>/spotify-smart-downloads/.venv/bin/python -m smartdl.main
```

`deploy/smartdl.timer` — daily:

```ini
[Unit]
Description=Run Spotify Smart Downloads daily

[Timer]
OnCalendar=daily
Persistent=true   # catch up if the box was off at trigger time

[Install]
WantedBy=timers.target
```

Enable: `systemctl --user enable --now smartdl.timer`.
Logs: `journalctl --user -u smartdl.service`.

## Storage budgeting note

Spotify Lossless ≈ FLAC 24-bit/44.1k ≈ **20–40 MB/song**. `max_tracks = 650`
targets ~20 GB. Tune `max_tracks` to the real device budget once measured. The
in-app Download quality can also be lowered independently for more songs per GB.

## Edge cases to handle

- **No token / expired refresh:** clear error telling the user to re-run
  `--login`. Don't crash silently.
- **Empty recent + empty top:** valid; result is an empty desired set. Don't
  wipe the playlist contents unless that's genuinely the desired state — but per
  the diff logic an empty desired set WOULD remove everything. Guard: if both
  source sets are empty (likely an API hiccup), **abort without mutating** and
  log a warning.
- **Rate limits (429):** spotipy retries by default; surface persistent failures.
- **Track relinking / unavailable tracks:** dedupe on the returned URI; tolerate
  gaps.
- **Local files in Liked Songs:** skip items with no Spotify URI.

## Out of scope

- Automating the actual download toggle (impossible via API — see top).
- Custom play-count logging / database (decided against).
- Multi-user support.

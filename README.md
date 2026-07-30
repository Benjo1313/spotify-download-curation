# Spotify Smart Downloads

Keeps a single, size-capped Spotify playlist (**"Smart Downloads"**) auto-updated
with your recently-added and most-played songs — so you can download *that one
playlist* offline instead of your entire Liked Songs library, and keep iPhone
storage bounded.

> **Important:** Spotify's API cannot toggle offline downloads. This tool only
> curates the playlist. You toggle **Download ON** for "Smart Downloads" and
> **OFF** for Liked Songs once, in the app. See `IMPLEMENTATION_PLAN.md`.

## Status

✅ **Implemented and verified live.** Core curation and the history ledger are
validated against the Spotify Web API. The optional BPM/key mix ordering layer
is covered by the local test suite and activates when its provider key is set.

## Quick start

1. Create a Spotify app at <https://developer.spotify.com/dashboard>. Add
   redirect URI `http://localhost:8888/callback`. Copy the Client ID/Secret.
2. `cp .env.example .env` and fill in the values.
3. One-time login on a machine with a browser: `python -m smartdl.main --login`.
4. Copy the generated `.cache` token file to the mini PC.
5. Install the systemd timer from `deploy/` (see plan).

## Config

Tunable knobs live in `config.toml`; secrets in `.env` (never committed).

### Configuration options

| Key | Default | Description |
|-----|---------|-------------|
| `target_playlist_name` | `"Smart Downloads"` | Name of the curated playlist. |
| `max_tracks` | `650` | Storage budget (~20 GB at lossless). |
| `recent_days` | `30` | Liked songs added within last N days. |
| `top_terms` | `["short_term", "medium_term"]` | Most-played windows to union. |
| `recent_weight` | `0.6` | Blend weight: 0..1 (recency vs top-rank). |
| `make_public` | `false` | Make the playlist public. |
| `mix_ordering_enabled` | `false` | Enable optional BPM/key-aware playlist ordering. |
| `mix_bpm_tolerance` | `6.0` | BPM distance treated as a close transition. |
| `mix_key_weight` | `0.35` | Harmonic-key weight versus BPM distance. |

### Optional mix ordering

Spotify no longer exposes audio features to this app's API token, so the
ordering layer uses GetSongBPM when `GETSONGBPM_API_KEY` is present. Results
and not-found lookups are cached in the history database. The playlist is
reordered only when the computed order changes; missing credentials or lookup
failures leave normal curation untouched. GetSongBPM requires a free API key
and a backlink to <https://getsongbpm.com>.

## History ledger

Each curation run records a local SQLite snapshot at `history.sqlite3` on the
scheduled host. The ledger keeps the source interval for every observed track,
the selected playlist snapshot, and add/remove events. It is ignored by Git
and contains no Spotify credentials.

View the run timeline and longest-lived tracks:

```bash
python -m smartdl.main --history-report
```

Inspect one track across runs:

```bash
python -m smartdl.main --history-track spotify:track:<id>
```

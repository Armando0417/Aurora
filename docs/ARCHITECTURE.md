# Architecture Walkthrough

This document explains the repo in terms of data flow, responsibilities, and the reasoning behind each script.

## High-Level Design

As stated in the ReadMEcodebase is built around a simple idea:

- Spotify liked songs are the canonical list.
- The local archive is the target state.
- Jellyfin is a downstream consumer of that archive.

In the case that you don't want to use Jellyfin, then... ignore all the Jellyfin bits. You would
only need to obtain the songs, and polish them. However, the goal was to make the repo move data between
those three states.

## Synchronization Layer

### `sync_service.py`

`sync_service.py` sits between retrieval and acquisition. You don't need to run it directly.

Its responsibilities are:

1. Compare Spotify liked songs against the local archive.
2. Build the missing-song delta.
3. Optionally stage those missing songs into Spotify buffer playlists.

The current matching strategy in `match_songs()` is intentionally simple:

- normalize titles to lowercase
- compare by title membership against the local archive
- return tracks present in Spotify but not found locally

That makes it easy to reason about, but it also means the sync pass is only as accurate as the local title metadata.
However, the local title metadata after the aurora_polish.py script is finished, will be identical to Spotify.

## Primary Data Flow

### 1. Spotify liked songs are fetched

`fetch_service.fetch_spotify()` authenticates with Spotify through `spotipy`, pages through `current_user_saved_tracks`, and returns a list of dictionaries like:

```json
{
  "title": "Song Title",
  "artist": "Artist A, Artist B",
  "album": "Album Name",
  "uri": "spotify:track:...",
  "duration_ms": 123456,
  "added_at": "2026-02-24T01:15:51Z"
}
```

That output is the shared currency of the repo. Several scripts depend on this exact shape.

As such, if you want to fit a Database, then you minimum need those fields in the Schema.

### 2. The local archive is scanned

`fetch_service.fetch_voyage()` looks in `VOYAGER_RECORDS_DIR` and reads audio tags from supported files with `mutagen`. It returns local song dictionaries that can be compared against Spotify results.

Important detail:

- The local scan is flat-directory oriented. (So it is not recursive)
- It reads metadata, not folder hierarchies or album structures.

### 3. Missing tracks are acquired

There are two acquisition strategies in the repo.

#### Manual acquisition: `odyssey.py`

`odyssey.py` is a Tkinter GUI.

Its flow is:

1. Authenticate with Spotify.
2. Load liked songs into a table.
3. Let the user select a song.
4. Once a song is selected, it will place in the clipboard the song title and artist.
5. You can now find a song on Youtube that sounds right to you.
6. Grab the URL and place it in the second input box.
7. Download audio with `yt-dlp`.
8. Apply Spotify metadata with `mutagen`.
9. Move the finished file into the chosen output folder.

This is the safest workflow when you care about source selection quality and want a human in the loop.

#### Automated acquisition: `aurora_scraper.py`

`aurora_scraper.py` automates the YouTube search and selection step.

Its flow is:

1. Search YouTube through `yt-dlp` using the Spotify title and artist.
2. Pull several candidate entries.
3. Score each candidate using:
   - title similarity
   - artist evidence in title/uploader
   - duration closeness to Spotify
   - bitrate availability
   - penalties for likely wrong variants like `nightcore`, `sped up`, `karaoke`, `cover`, and `live`
4. Select the highest-scoring viable candidate or skip it if none are found.
5. Download the file with shared helpers from `odyssey.py`.
6. Apply Spotify metadata.
7. Move the file into the archive.
8. Log downloaded, skipped, flagged, and failed songs.

This file is the default acquisition strategy however if you find that it is missing a lot of songs, you can try `odyssey.py` or `capture_service.py`as a fallback.

## Shared Utility Layer

`odyssey.py` is more than just a GUI. It also contains shared primitives that other scripts reuse:

- `download_audio_from_youtube()`
- `apply_spotify_metadata()`
- `build_output_path()`
- `sanitize_filename_component()`

That means `odyssey.py` is effectively both:

- an end-user app
- a utility module

This is convenient for a personal toolkit, but it also means the file has two responsibilities.

They are there simply because I never opted to move them away as the project scale grew.

## Post-Processing Layer

### `aurora_polish.py`

This script finalizes a local archive after acquisition.

It does two jobs:

- Loudness normalization metadata
  - For Opus/OGG it writes `R128_TRACK_GAIN`.
  - For MP3/M4A/FLAC it writes ReplayGain-style tags.
  - By default it does not re-encode audio.
  - A destructive `--reencode` mode exists for players that ignore gain tags. (Important if your chosen player does not support gain tags.)
- Cover art embedding
  - Matches files to Spotify tracks with fuzzy matching.
  - Pulls album art from Spotify.
  - Embeds art using the correct tag mechanism for each format.

This script is about making the archive nicer to use, not about acquiring songs.

### `aurora_audit.py`

This script checks whether the local archive still matches Spotify expectations.

It verifies:

- file readability
- duration differences
- bitrate and codec
- missing or mismatched metadata
- fuzzy match confidence against Spotify tracks

Its output is both:

- a console summary
- a structured JSON report

This is the script you would run when you want to justify that the archive is in good shape (songs sound good, metadata is good, etc).

## Distribution Layer

### `jellyfin_playlist_sync.py`

This script is separate from the download pipeline.

Its purpose is:

1. Load Spotify liked songs, either from live API calls or from `liked_songs.json`.
2. Load Jellyfin audio items through the Jellyfin API.
3. Normalize titles and artist aliases.
4. Match Spotify tracks to Jellyfin items.
5. Create a Jellyfin playlist.
6. Add matched items in Spotify order.

The key design choice here is that the matching logic is conservative:

- exact normalized title buckets first
- artist alias overlap second
- ambiguous multi-match cases are skipped rather than guessed

That design avoids silently corrupting playlist order with wrong matches.

## Capture Pipeline

### `capture_service.py`

This script is the most platform-specific part of the repo.

It continuously polls the currently playing Spotify track and records system audio using FFmpeg routed through a virtual audio cable.

Its flow is:

1. Poll Spotify playback state.
2. Detect track changes.
3. Start FFmpeg recording from the configured virtual audio device.
4. Stop when the track should be complete.
5. Trim silence.
6. Encode to MP3.
7. Apply Spotify metadata.
8. Move the result into `CAPTURE_OUTPUT/`.
9. Append success or failure into `capture_log.json`.

This is fundamentally different from the YouTube-based workflows. It is a recording pipeline, not a download pipeline.

> Warning though, the first song it records will likely be clipped at the start. This is because timing it with Spotify playback is tricky.

You also do need Virtual Audio Cables for this to work and setting the Virtual Audio Cable device as the audio output. You will not be able to
listen to spotify music while it is playing.

## Diagnostic Scripts

### `aurora_export.py`

Exports liked songs to JSON. Useful for dashboards or for offline reuse.

### `Aurora_dump.py`

Builds a JSON amplitude/RMS map per file. (Just for sanity checks)

### `Aurora_compare.py`

Plots RMS curves to compare files visually. (Just for sanity checks)

## Important Matching Logic

If someone asks "how does it know two songs are the same?", the answer differs by pipeline.

### Spotify vs local archive

The simpler paths mostly rely on:

- filename parsing
- local tag extraction
- fuzzy title and artist matching

### Spotify vs YouTube

`aurora_scraper.py` uses a stronger scoring model:

- normalized title similarity
- artist alias evidence
- duration tolerance
- stream bitrate check
- penalties for suspicious variants
- small bonuses for official-looking uploads

### Spotify vs Jellyfin

`jellyfin_playlist_sync.py` normalizes Unicode, strips punctuation, builds artist aliases, then prefers exact normalized title matches plus artist overlap.

## Current Release Caveats

- The code assumes Windows-style paths in several places.
- FFmpeg and virtual-audio-device requirements are external and not validated automatically.
- The repo is script-driven, not packaged as a library.

# Aurora

Aurora is a set of utilities for transfering your Spotify library into a local music archive. The repository is
composed of multiple scripts that each work on particular aspects of the process. 

## Goal

The goal I had was simple: Take my spotify library, and sync it with my Jellyfin server, creating a mirrored copy
with syncronization features as I used spotify a lot on my computer but not on my phone.

## How It Works

The general flow is as follows:

1. Read liked songs from Spotify.
2. Compare them against a local archive.
3. Acquire missing tracks from YouTube or from live playback capture.
4. Tag, polish, and audit the resulting files.
5. Mirror the final collection into Jellyfin in Spotify order.

## What The Code Does

The repo is structured into two "branches":

- `Odyssey`: a manual desktop tool
- `Aurora_service`: a set of command-line scripts for fetching, polishing, auditing, exporting, and capturing songs for the same archive.

The big two scripts are:
- Odyssey.py (the manual desktop tool)
- Aurora_scraper.py (The automated downloader)

> If you are wondering why there's a manual download option, well... finding perfect matches with Youtube is a real pain. So, if you spot a song that 
> didn't download the correct version, you can use the manual download option to fix it.

There is also a Jellyfin sync script that creates a Jellyfin playlist in the same order as your Spotify liked songs.

---

## Core Scripts

### Main workflow scripts

- `fetch_service.py`
  - Fetches liked songs from Spotify.
  - Scans the local archive directory and reads local audio metadata.
> This file is simply to see if a song is already in the local archive.
- `odyssey.py`
  - Tkinter GUI for manual Spotify-to-YouTube archival.
  - Also contains the shared download, tagging, and filename helpers reused by other scripts.
> This file is for manual song downloads.
- `aurora_scraper.py`
  - Searches YouTube with `yt-dlp`, scores candidate videos, downloads the best match, tags it, and saves it into the archive.
> This file is for automated song downloads.
- `sync_service.py`
  - Compares Spotify liked songs against the local archive and prepares Spotify buffer playlists for missing tracks.
- `aurora_polish.py`
  - Adds loudness metadata and Spotify album art to local files.
> Please, run this script always. If you don't, the songs would most likely play but with really bad audio. 
- `aurora_audit.py`
  - Audits the local archive against Spotify metadata and exports a report.
> This is a script to verify the integrity of the local archive compared to spotify. 
- `jellyfin_playlist_sync.py`
  - Creates a Jellyfin playlist that mirrors Spotify liked-song order.
> If you don't want to use Jellyfin, you can skip this script.
- `capture_service.py`
  - Monitors the currently playing Spotify track and records system audio through FFmpeg plus a virtual cable device.
> This is for capturing live performance audio. If you are wondering why... well... there's some songs that just aren't on youtube so you can record them.
> It does need a virtual cable device. The code is Windows-first. Some paths and capture assumptions are Windows-specific.

### Support and diagnostic scripts

- `aurora_export.py`
  - Exports liked songs to JSON.
> In case you want to use it for an automated dashboard, or storing it in a database, etc.
- `Aurora_dump.py`
  - Dumps RMS loudness data to JSON for manual audio comparison work.
> This is a helper script for comparing the RMS loudness of downloaded files.
- `Aurora_compare.py`
  - Plots RMS loudness curves for manual comparison.
> Same as Aurora_dump but with a plot.
- `capture_config.py`
  - Central configuration for `capture_service.py`.
> This is a helper script for `capture_service.py`.


## Mental Model

If you need to explain the project quickly, this is the clean summary:

> This project treats Spotify liked songs as the source of truth, then builds a local archive around that source. It can fetch the cloud library, acquire missing songs, apply the same exact Spotify metadata, improve playback metadata like loudness and artwork, audit the final files, and recreate the same order inside Jellyfin.

The deeper architecture is documented in [docs/ARCHITECTURE.md](/docs/ARCHITECTURE.md).

## Environment

### Python

- Python 3.11+ is the safest target.
- The code is Windows-first. Some paths and capture assumptions are Windows-specific. (So no Linux or MacOS support but it shouldn't be too hard to port it)

### External tools

- `ffmpeg`
  - Required for download post-processing, loudness analysis, and audio capture. Basically the heart of the project.
- VB-Audio Virtual Cable or equivalent
  - Required only for `capture_service.py`. This is a Windows-specific tool.

### Environment variables

Create a `.env` file using [.env.example](/.env.example).

Spotify variables:

- `SPOTIPY_CLIENT_ID`
- `SPOTIPY_CLIENT_SECRET`
- `SPOTIPY_REDIRECT_URI`

Optional archive/Jellyfin variables:

- `VOYAGER_RECORDS_DIR`
- `JELLYFIN_URL`
- `JELLYFIN_API_KEY`
- `JELLYFIN_USER_ID`
- `JELLYFIN_VERIFY_SSL`

## Installation

```powershell
# First, git clone the project
git clone https://github.com/Armando0417/Aurora

# Then cd into the project directory
cd Aurora

# Then create a virtual environment
python -m venv venv
.\venv\Scripts\activate

# Then install requirements
pip install -r requirements.txt
```

## Usage

Keep this flow in mind as you use the project:
1. Set up the file paths (just in case it's your first time)
2. Obtain songs (using `odyssey.py` or `aurora_scraper.py` or `capture_serivce.py`)
3. Polish them (using `aurora_polish.py`)
4. Enjoy, or audit them (using `aurora_audit.py`)

Optional: Mirror them in Jellyfin (using `jellyfin_playlist_sync.py`)

### 1. Manual archival with Odyssey

```powershell
python odyssey.py
```

Use this when you want to choose the YouTube source yourself.

### 2. Export liked songs to JSON

```powershell
python aurora_export.py --output liked_songs.json
```

### 3. Polish a local archive

```powershell
python aurora_polish.py --dir "E:/Records/"
```

### 4. Audit a local archive against Spotify

```powershell
python aurora_audit.py --dir "E:/Records/"
```

### 5. Create a Jellyfin playlist in Spotify order

```powershell
python jellyfin_playlist_sync.py --playlist-name "Spotify Liked Songs"
```

### 6. Capture currently playing Spotify audio

```powershell
python capture_service.py
```

## Important Runtime Files

The scripts generate or consume several local artifacts:

- `.spotify_aurora_cache`
- `.spotify_odyssey_cache`
- `.odyssey_downloads/`
- `CAPTURE_OUTPUT/`
- `aurora_run_log.json`
- `aurora_download_history.csv`
- `flagged_songs.json`
- `aurora_audit_report.json`
- `liked_songs.json`

> These are all created or consumed by the scripts.

## Known Limitations

- The repo is centered on Spotify liked songs, not arbitrary Spotify playlists.
- File matching is heuristic-based, not guaranteed exact. But there's only so much you can do with spotify -> youtube song matching
- Local archive assumptions are mostly flat-directory, filename-driven, and Windows-oriented.

## Release Notes

Before publishing the repo, read [docs/RELEASE_CHECKLIST.md](/c:/Users/arman/Documents/Projects/Spotify_playlist_sync/docs/RELEASE_CHECKLIST.md).

"""
═══════════════════════════════════════════════════════════════════════════════
    AURORA::POLISH
    Post-Download Loudness Normalization & Cover Art Embedder
═══════════════════════════════════════════════════════════════════════════════

    Runs after the scraper to finalize the archive:
        1. Measures loudness of each file via ffmpeg
        2. Writes R128/ReplayGain tags (metadata-only, zero quality loss)
        3. Downloads album art from Spotify and embeds it into each file

    By default, all operations are metadata-only — audio data is never touched.
    Use --reencode to bake loudness into the audio (lossy, for players that
    ignore gain tags like some Jellyfin configurations).

    Usage:
        python aurora_polish.py                          # tag-only (default)
        python aurora_polish.py --dir "E:/Records/"
        python aurora_polish.py --reencode               # lossy re-encode (two-pass)
        python aurora_polish.py --skip-loudness
        python aurora_polish.py --skip-art
"""

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional, List, Dict, Tuple
from urllib.request import urlopen, Request

import spotipy
from dotenv import load_dotenv
from mutagen import File as MutagenFile
from mutagen.oggopus import OggOpus
from mutagen.mp4 import MP4, MP4Cover
from mutagen.mp3 import MP3
from mutagen.id3 import ID3, APIC, ID3NoHeaderError
from mutagen.flac import Picture
from rapidfuzz import fuzz
from spotipy.oauth2 import SpotifyOAuth


# ═══════════════════════════════════════════════════════════════════════════════
#  CONFIGURATION
# ═══════════════════════════════════════════════════════════════════════════════

DEFAULT_DIR = Path("E:/Records/")
TARGET_LUFS = -14.0
SUPPORTED_EXTENSIONS = ('.opus', '.ogg', '.m4a', '.mp3', '.flac', '.webm')


# ═══════════════════════════════════════════════════════════════════════════════
#  SPOTIFY AUTH
# ═══════════════════════════════════════════════════════════════════════════════

def build_spotify_client() -> spotipy.Spotify:
    load_dotenv()
    return spotipy.Spotify(auth_manager=SpotifyOAuth(
        client_id=os.getenv("SPOTIPY_CLIENT_ID"),
        client_secret=os.getenv("SPOTIPY_CLIENT_SECRET"),
        redirect_uri=os.getenv("SPOTIPY_REDIRECT_URI"),
        scope="user-library-read",
        show_dialog=True,
        cache_path=".spotify_aurora_cache",
    ))


# ═══════════════════════════════════════════════════════════════════════════════
#  FILE SCANNING & MATCHING
# ═══════════════════════════════════════════════════════════════════════════════

def scan_directory(music_dir: Path) -> List[Path]:
    """Scan directory for supported audio files."""
    files = []
    for f in music_dir.iterdir():
        if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS:
            files.append(f)
    return sorted(files)


def parse_filename(filename: str) -> Tuple[str, str]:
    """Parse 'Artist - Title.ext' into (artist, title)."""
    stem = Path(filename).stem
    if ' - ' in stem:
        parts = stem.split(' - ', 1)
        return parts[0].strip(), parts[1].strip()
    return 'Unknown Artist', stem.strip()


def match_files_to_spotify(files: List[Path], spotify_songs: list) -> List[Tuple[Path, Optional[dict], float]]:
    """Match each local file to its best Spotify track."""
    matches = []
    for filepath in files:
        artist, title = parse_filename(filepath.name)
        local_ref = f"{title} {artist}".lower()

        best_match = None
        best_score = 0

        for song in spotify_songs:
            spot_ref = f"{song['title']} {song['artist']}".lower()
            score = fuzz.token_sort_ratio(local_ref, spot_ref)
            if score > best_score:
                best_score = score
                best_match = song

        matches.append((filepath, best_match if best_score >= 50 else None, best_score))
    return matches


# ═══════════════════════════════════════════════════════════════════════════════
#  LOUDNESS: MEASURE & TAG
# ═══════════════════════════════════════════════════════════════════════════════

def measure_loudness(filepath: Path) -> Optional[float]:
    """Measure integrated loudness (LUFS) via ffmpeg. Returns input_i or None."""
    try:
        null_target = "NUL" if os.name == "nt" else "/dev/null"
        result = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-nostats",
                "-i", str(filepath),
                "-af", f"loudnorm=I={TARGET_LUFS}:print_format=json",
                "-f", "null", null_target,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )

        json_match = re.search(r'\{[^{}]*"input_i"[^{}]*\}', result.stderr, re.DOTALL)
        if json_match:
            data = json.loads(json_match.group())
            return float(data["input_i"])
    except Exception as e:
        print(f"      ⚠ Measurement failed: {e}")
    return None


def has_r128_tag(filepath: Path) -> bool:
    """Check if file already has R128 gain tag."""
    try:
        audio = OggOpus(filepath)
        return "R128_TRACK_GAIN" in (audio.tags or {})
    except Exception:
        return False


def has_cover_art(filepath: Path) -> bool:
    """Check if file already has embedded cover art."""
    try:
        ext = filepath.suffix.lower()

        if ext in ('.opus', '.ogg'):
            audio = OggOpus(filepath)
            # Opus stores pictures as base64-encoded METADATA_BLOCK_PICTURE
            return "metadata_block_picture" in (audio.tags or {})

        elif ext == '.m4a':
            audio = MP4(filepath)
            return "covr" in (audio.tags or {})

        elif ext == '.mp3':
            try:
                tags = ID3(filepath)
                return any(tag.startswith("APIC") for tag in tags)
            except ID3NoHeaderError:
                return False

        elif ext == '.flac':
            audio = MutagenFile(filepath)
            return len(audio.pictures) > 0 if audio else False

    except Exception:
        pass
    return False


def write_r128_gain(filepath: Path, measured_lufs: float) -> bool:
    """Write R128_TRACK_GAIN to Opus file. Metadata only, no re-encode."""
    try:
        audio = OggOpus(filepath)
        gain_db = TARGET_LUFS - measured_lufs
        gain_q78 = int(round(gain_db * 256))  # R128 uses Q7.8 format (1/256 dB)
        audio["R128_TRACK_GAIN"] = str(gain_q78)
        audio.save()
        return True
    except Exception as e:
        print(f"      ⚠ R128 tag write failed: {e}")
        return False


def write_replaygain(filepath: Path, measured_lufs: float) -> bool:
    """Write ReplayGain tags for non-Opus formats."""
    try:
        audio = MutagenFile(filepath, easy=True)
        if audio is None:
            return False
        gain_db = TARGET_LUFS - measured_lufs
        audio["replaygain_track_gain"] = [f"{gain_db:.2f} dB"]
        audio.save()
        return True
    except Exception as e:
        print(f"      ⚠ ReplayGain tag write failed: {e}")
        return False


def process_loudness(filepath: Path, force: bool = False, reencode: bool = False) -> str:
    """
    Measure and normalize loudness for a single file.

    Default mode (reencode=False):
        Metadata-only — writes R128 gain tags for Opus/OGG, ReplayGain tags
        for other formats. Audio data is never touched. Zero quality loss.

    Re-encode mode (reencode=True):
        Bakes normalization into the audio via ffmpeg loudnorm using two-pass
        mode for higher accuracy. Use this only if your player ignores gain
        tags (e.g. some Jellyfin configs). This is a lossy operation.
    """
    ext = filepath.suffix.lower()

    if not force and ext in ('.opus', '.ogg', '.webm') and has_r128_tag(filepath):
        return "already processed"

    # Measure current loudness
    lufs = measure_loudness(filepath)
    if lufs is None:
        return "measurement failed"

    gain_needed = TARGET_LUFS - lufs

    # Skip if already close to target (within 1 dB)
    if abs(gain_needed) <= 1.0 and not force:
        return f"already normalized ({lufs:.1f} LUFS)"

    if not reencode:
        # ── Tag-only normalization (preserves audio quality) ────────────
        if ext in ('.opus', '.ogg', '.webm'):
            success = write_r128_gain(filepath, lufs)
        else:
            success = write_replaygain(filepath, lufs)

        if success:
            return f"tagged ({lufs:.1f} LUFS, gain {gain_needed:+.1f} dB)"
        else:
            return "tag write failed"

    # ── Re-encode mode: two-pass loudnorm for accuracy ──────────────────
    # Pass 1: Measure exact loudness parameters
    temp_path = filepath.with_suffix(f".tmp{ext}")

    try:
        null_target = "NUL" if os.name == "nt" else "/dev/null"
        measure_cmd = [
            "ffmpeg", "-hide_banner", "-nostats",
            "-i", str(filepath),
            "-af", f"loudnorm=I={TARGET_LUFS}:TP=-1:LRA=11:print_format=json",
            "-f", "null", null_target,
        ]
        measure_result = subprocess.run(
            measure_cmd, capture_output=True, text=True, timeout=120
        )

        # Extract measured values for pass 2
        json_match = re.search(
            r'\{[^{}]*"input_i"[^{}]*\}', measure_result.stderr, re.DOTALL
        )
        if not json_match:
            return "two-pass measurement failed"

        measured = json.loads(json_match.group())

        # Pass 2: Apply with exact measured values (linear mode, no dynamic compression)
        loudnorm_filter = (
            f"loudnorm=I={TARGET_LUFS}:TP=-1:LRA=11"
            f":measured_I={measured['input_i']}"
            f":measured_TP={measured['input_tp']}"
            f":measured_LRA={measured['input_lra']}"
            f":measured_thresh={measured['input_thresh']}"
            f":offset={measured['target_offset']}"
            f":linear=true"
        )

        # Match codec to source
        if ext in ('.opus', '.ogg', '.webm'):
            codec_args = ["-c:a", "libopus", "-b:a", "256k"]
        elif ext == '.m4a':
            codec_args = ["-c:a", "aac", "-b:a", "256k"]
        elif ext == '.mp3':
            codec_args = ["-c:a", "libmp3lame", "-b:a", "320k"]
        else:
            codec_args = ["-c:a", "libopus", "-b:a", "256k"]

        encode_cmd = [
            "ffmpeg", "-hide_banner", "-nostats", "-y",
            "-i", str(filepath),
            "-af", loudnorm_filter,
        ] + codec_args + [
            "-map_metadata", "0",
            str(temp_path),
        ]

        result = subprocess.run(encode_cmd, capture_output=True, text=True, timeout=120)

        if result.returncode != 0:
            if temp_path.exists():
                temp_path.unlink()
            return f"ffmpeg failed (exit {result.returncode})"

        # Replace original with normalized version
        filepath.unlink()
        temp_path.rename(filepath)

        # Also write the R128 tag for players that support it
        if ext in ('.opus', '.ogg', '.webm'):
            write_r128_gain(filepath, TARGET_LUFS)

        return f"re-encoded ({lufs:.1f} → {TARGET_LUFS:.1f} LUFS, {gain_needed:+.1f} dB, two-pass)"

    except Exception as e:
        if temp_path.exists():
            temp_path.unlink()
        return f"re-encode failed: {e}"


# ═══════════════════════════════════════════════════════════════════════════════
#  COVER ART: DOWNLOAD & EMBED
# ═══════════════════════════════════════════════════════════════════════════════

def download_image(url: str) -> Optional[bytes]:
    """Download image from URL, return bytes or None."""
    try:
        req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urlopen(req, timeout=15) as resp:
            return resp.read()
    except Exception as e:
        print(f"      ⚠ Image download failed: {e}")
        return None


def get_album_art_url(sp: spotipy.Spotify, uri: str) -> Optional[str]:
    """Get the highest-resolution album art URL from Spotify."""
    try:
        track_id = uri.split(":")[-1]
        track = sp.track(track_id)
        images = (track.get("album") or {}).get("images") or []
        if images:
            # Images are sorted by size, first is largest
            return images[0]["url"]
    except Exception:
        pass
    return None


def embed_art_opus(filepath: Path, image_data: bytes) -> bool:
    """Embed cover art into Opus/OGG file using METADATA_BLOCK_PICTURE."""
    try:
        audio = OggOpus(filepath)

        # Build a FLAC Picture block
        pic = Picture()
        pic.type = 3  # Front cover
        pic.mime = "image/jpeg"
        pic.desc = "Cover"
        pic.data = image_data

        # Encode as base64 for Vorbis comment storage
        pic_data = pic.write()
        encoded = base64.b64encode(pic_data).decode("ascii")

        audio["metadata_block_picture"] = [encoded]
        audio.save()
        return True
    except Exception as e:
        print(f"      ⚠ Opus art embed failed: {e}")
        return False


def embed_art_m4a(filepath: Path, image_data: bytes) -> bool:
    """Embed cover art into M4A/MP4 file."""
    try:
        audio = MP4(filepath)
        if audio.tags is None:
            audio.add_tags()
        audio.tags["covr"] = [MP4Cover(image_data, imageformat=MP4Cover.FORMAT_JPEG)]
        audio.save()
        return True
    except Exception as e:
        print(f"      ⚠ M4A art embed failed: {e}")
        return False


def embed_art_mp3(filepath: Path, image_data: bytes) -> bool:
    """Embed cover art into MP3 file."""
    try:
        try:
            tags = ID3(filepath)
        except ID3NoHeaderError:
            audio = MP3(filepath)
            audio.add_tags()
            audio.save()
            tags = ID3(filepath)

        tags.add(APIC(
            encoding=3,  # UTF-8
            mime="image/jpeg",
            type=3,  # Front cover
            desc="Cover",
            data=image_data,
        ))
        tags.save()
        return True
    except Exception as e:
        print(f"      ⚠ MP3 art embed failed: {e}")
        return False


def embed_cover_art(filepath: Path, image_data: bytes) -> bool:
    """Embed cover art into any supported format."""
    ext = filepath.suffix.lower()
    if ext in ('.opus', '.ogg'):
        return embed_art_opus(filepath, image_data)
    elif ext == '.m4a':
        return embed_art_m4a(filepath, image_data)
    elif ext == '.mp3':
        return embed_art_mp3(filepath, image_data)
    elif ext == '.flac':
        try:
            audio = MutagenFile(filepath)
            pic = Picture()
            pic.type = 3
            pic.mime = "image/jpeg"
            pic.desc = "Cover"
            pic.data = image_data
            audio.add_picture(pic)
            audio.save()
            return True
        except Exception as e:
            print(f"      ⚠ FLAC art embed failed: {e}")
            return False
    return False


# ═══════════════════════════════════════════════════════════════════════════════
#  MAIN PIPELINE
# ═══════════════════════════════════════════════════════════════════════════════

def run_polish(
    music_dir: Path = DEFAULT_DIR,
    skip_loudness: bool = False,
    skip_art: bool = False,
    force: bool = False,
    reencode: bool = False,
) -> dict:
    """
    Main pipeline: scan files, match to Spotify, apply loudness tags and cover art.
    """
    mode_label = "RE-ENCODE (two-pass)" if reencode else "TAG-ONLY (no quality loss)"
    print("\n" + "═" * 75)
    print("    AURORA::POLISH — Post-Download Finalizer")
    print(f"    Target: {music_dir}")
    print(f"    Loudness: {'SKIP' if skip_loudness else f'{mode_label} @ {TARGET_LUFS} LUFS'}")
    print(f"    Cover Art: {'SKIP' if skip_art else 'Spotify album art'}")
    print(f"    Force: {'YES (overwrite existing)' if force else 'NO (skip tagged files)'}")
    print("═" * 75 + "\n")

    # ─── Scan files ──────────────────────────────────────────────────────
    print(">> POLISH::SCAN Finding audio files...")
    files = scan_directory(music_dir)
    if not files:
        print(">> POLISH::SCAN No audio files found.")
        return {}
    print(f">> POLISH::SCAN Found {len(files)} files\n")

    # ─── Spotify matching (needed for cover art) ─────────────────────────
    sp = None
    matches = None
    if not skip_art:
        print(">> POLISH::MATCH Loading Spotify library...")
        sp = build_spotify_client()
        spotify_songs = []

        # Fetch all liked songs
        results = sp.current_user_saved_tracks(limit=50)
        while results:
            for item in results['items']:
                track = item.get('track')
                if track:
                    spotify_songs.append({
                        'title': track['name'],
                        'artist': ', '.join(a['name'] for a in track['artists']),
                        'uri': track['uri'],
                    })
            if results['next']:
                results = sp.next(results)
            else:
                break

        print(f">> POLISH::MATCH Loaded {len(spotify_songs)} tracks")
        print(">> POLISH::MATCH Matching files to Spotify...")
        matches = match_files_to_spotify(files, spotify_songs)
        matched = sum(1 for _, s, _ in matches if s is not None)
        print(f">> POLISH::MATCH Matched {matched}/{len(files)}\n")

    # ─── Process each file ───────────────────────────────────────────────
    print(">> POLISH::PROCESS Starting...\n")

    stats = {
        "loudness_tagged": 0,
        "loudness_skipped": 0,
        "loudness_failed": 0,
        "art_embedded": 0,
        "art_skipped": 0,
        "art_failed": 0,
        "art_no_match": 0,
    }

    # Cache downloaded art by URI to avoid re-downloading for same album
    art_cache: Dict[str, Optional[bytes]] = {}

    for i, filepath in enumerate(files):
        print(f"  [{i+1}/{len(files)}] {filepath.name}")

        # ── Loudness ─────────────────────────────────────────────────
        if not skip_loudness:
            status = process_loudness(filepath, force=force, reencode=reencode)
            print(f"      Loudness: {status}")
            if ("tagged" in status or "re-encoded" in status) and "already" not in status:
                stats["loudness_tagged"] += 1
            elif "already" in status:
                stats["loudness_skipped"] += 1
            else:
                stats["loudness_failed"] += 1

        # ── Cover Art ────────────────────────────────────────────────
        if not skip_art and matches:
            # Check if already has art
            if not force and has_cover_art(filepath):
                print(f"      Art: already embedded")
                stats["art_skipped"] += 1
                continue

            # Find this file's Spotify match
            match_entry = None
            for fp, song, conf in matches:
                if fp == filepath:
                    match_entry = song
                    break

            if match_entry is None:
                print(f"      Art: no Spotify match")
                stats["art_no_match"] += 1
                continue

            uri = match_entry.get("uri", "")

            # Check cache
            if uri in art_cache:
                image_data = art_cache[uri]
            else:
                art_url = get_album_art_url(sp, uri)
                if art_url:
                    image_data = download_image(art_url)
                else:
                    image_data = None
                art_cache[uri] = image_data
                time.sleep(0.1)  # Be polite to Spotify API

            if image_data:
                ok = embed_cover_art(filepath, image_data)
                if ok:
                    print(f"      Art: embedded")
                    stats["art_embedded"] += 1
                else:
                    stats["art_failed"] += 1
            else:
                print(f"      Art: no image available")
                stats["art_failed"] += 1

    # ═══════════════════════════════════════════════════════════════════════
    #  REPORT
    # ═══════════════════════════════════════════════════════════════════════

    print(f"\n{'═' * 75}")
    print(f"  AURORA::POLISH — Complete")
    print(f"{'═' * 75}")

    if not skip_loudness:
        print(f"\n  Loudness:")
        print(f"  ┌─ Tagged:   {stats['loudness_tagged']}")
        print(f"  ├─ Skipped:  {stats['loudness_skipped']}")
        print(f"  └─ Failed:   {stats['loudness_failed']}")

    if not skip_art:
        print(f"\n  Cover Art:")
        print(f"  ┌─ Embedded: {stats['art_embedded']}")
        print(f"  ├─ Skipped:  {stats['art_skipped']}")
        print(f"  ├─ No Match: {stats['art_no_match']}")
        print(f"  └─ Failed:   {stats['art_failed']}")

    print(f"\n{'═' * 75}\n")

    return stats


# ═══════════════════════════════════════════════════════════════════════════════
#  CLI
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AURORA::POLISH — Loudness & Art Finalizer")
    parser.add_argument("--dir", "-d", type=str, default=str(DEFAULT_DIR),
                        help=f"Music directory (default: {DEFAULT_DIR})")
    parser.add_argument("--skip-loudness", action="store_true",
                        help="Skip loudness measurement and tagging")
    parser.add_argument("--skip-art", action="store_true",
                        help="Skip cover art embedding")
    parser.add_argument("--force", action="store_true",
                        help="Overwrite existing tags and art")
    parser.add_argument("--reencode", action="store_true",
                        help="Re-encode audio with loudnorm (lossy). Default is tag-only (lossless).")

    args = parser.parse_args()
    run_polish(
        music_dir=Path(args.dir),
        skip_loudness=args.skip_loudness,
        skip_art=args.skip_art,
        force=args.force,
        reencode=args.reencode,
    )
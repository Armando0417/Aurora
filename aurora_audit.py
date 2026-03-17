"""
═══════════════════════════════════════════════════════════════════════════════
    AURORA::AUDIT
    Post-Download Archive Integrity & Accuracy Checker
═══════════════════════════════════════════════════════════════════════════════

    Scans the local Voyager archive and compares each file against its
    Spotify counterpart to verify:
        - Duration accuracy (local vs Spotify duration_ms)
        - Audio quality (bitrate, sample rate, codec)
        - Metadata completeness (title, artist, album tags)
        - File integrity (readable by mutagen)

    Usage:
        python aurora_audit.py
        python aurora_audit.py --dir "V:/music/Liked Songs/"
        python aurora_audit.py --dir "E:/Records/" --tolerance 5
        python aurora_audit.py --export audit_report.json

    The audit matches local files to Spotify tracks using the
    existing fetch_service functions, then pulls full track metadata
    from the Spotify API for comparison.
"""

import argparse
import json
import os
import sys
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

import spotipy
from dotenv import load_dotenv
from mutagen import File as MutagenFile
from rapidfuzz import fuzz
from spotipy.oauth2 import SpotifyOAuth

import fetch_service


# ═══════════════════════════════════════════════════════════════════════════════
#  CONFIGURATION
# ═══════════════════════════════════════════════════════════════════════════════

DEFAULT_DIR = Path("V:/music/Liked Songs/")
DEFAULT_DURATION_TOLERANCE = 3  # seconds — flag if off by more than this


# ═══════════════════════════════════════════════════════════════════════════════
#  DATA STRUCTURES
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class AuditEntry:
    filename: str
    filepath: str

    # Match info
    matched: bool
    spotify_title: str = ""
    spotify_artist: str = ""
    spotify_album: str = ""
    spotify_uri: str = ""
    match_confidence: float = 0.0

    # Duration
    local_duration_sec: float = 0.0
    spotify_duration_sec: float = 0.0
    duration_diff_sec: float = 0.0
    duration_ok: bool = True

    # Quality
    bitrate_kbps: Optional[float] = None
    sample_rate: Optional[int] = None
    channels: Optional[int] = None
    codec: str = ""
    quality_grade: str = ""  # "high", "ok", "low", "unknown"

    # Metadata
    has_title_tag: bool = False
    has_artist_tag: bool = False
    has_album_tag: bool = False
    tag_title: str = ""
    tag_artist: str = ""
    tag_album: str = ""
    title_match: bool = True
    artist_match: bool = True
    metadata_ok: bool = True

    # Integrity
    readable: bool = True
    error: str = ""

    # Overall
    status: str = "ok"  # "ok", "warning", "error"
    issues: list = None

    def __post_init__(self):
        if self.issues is None:
            self.issues = []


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
#  FILE ANALYSIS
# ═══════════════════════════════════════════════════════════════════════════════

def analyze_audio_file(filepath: Path) -> dict:
    """
    Extract duration, quality, and tag info from a local audio file.
    Returns a dict with all extracted info, or error info if unreadable.
    """
    info = {
        "readable": False,
        "duration_sec": 0.0,
        "bitrate_kbps": None,
        "sample_rate": None,
        "channels": None,
        "codec": "",
        "has_title": False,
        "has_artist": False,
        "has_album": False,
        "tag_title": "",
        "tag_artist": "",
        "tag_album": "",
        "error": "",
    }

    try:
        audio = MutagenFile(filepath)

        if audio is None:
            info["error"] = "Mutagen returned None — unsupported format"
            return info

        info["readable"] = True
        info["duration_sec"] = audio.info.length if audio.info else 0.0

        # Quality info
        audio_info = audio.info
        if audio_info:
            info["bitrate_kbps"] = getattr(audio_info, "bitrate", None)
            if info["bitrate_kbps"] and info["bitrate_kbps"] > 1000:
                # mutagen reports in bps for some formats
                info["bitrate_kbps"] = info["bitrate_kbps"] / 1000.0

            # For Opus/OGG: mutagen doesn't report bitrate, calculate from file size
            if info["bitrate_kbps"] is None and info["duration_sec"] > 0:
                try:
                    file_size_bytes = os.path.getsize(filepath)
                    info["bitrate_kbps"] = (file_size_bytes * 8 / info["duration_sec"]) / 1000.0
                except Exception:
                    pass

            info["sample_rate"] = getattr(audio_info, "sample_rate", None)
            info["channels"] = getattr(audio_info, "channels", None)
            info["codec"] = type(audio_info).__name__

        # Try reading tags via easy interface
        easy = MutagenFile(filepath, easy=True)
        if easy and easy.tags:
            title_vals = easy.get("title", [])
            artist_vals = easy.get("artist", [])
            album_vals = easy.get("album", [])

            info["has_title"] = len(title_vals) > 0
            info["has_artist"] = len(artist_vals) > 0
            info["has_album"] = len(album_vals) > 0
            info["tag_title"] = title_vals[0] if title_vals else ""
            info["tag_artist"] = artist_vals[0] if artist_vals else ""
            info["tag_album"] = album_vals[0] if album_vals else ""

    except Exception as e:
        info["error"] = str(e)

    return info


def grade_quality(bitrate_kbps: Optional[float], codec: str) -> str:
    """Assign a quality grade based on bitrate and codec."""
    if bitrate_kbps is None:
        return "unknown"

    # Opus/AAC are more efficient than MP3 at the same bitrate
    efficient_codecs = ("opusinfo", "mp4asc", "aacinfo", "oggvorbisinfo", "opusfileinfo", "oggopusinfo")
    is_efficient = codec.lower().replace(" ", "") in efficient_codecs or "opus" in codec.lower() or "aac" in codec.lower() or "ogg" in codec.lower()

    if is_efficient:
        if bitrate_kbps >= 128:
            return "high"
        elif bitrate_kbps >= 96:
            return "ok"
        else:
            return "low"
    else:
        # MP3 etc
        if bitrate_kbps >= 192:
            return "high"
        elif bitrate_kbps >= 128:
            return "ok"
        else:
            return "low"


# ═══════════════════════════════════════════════════════════════════════════════
#  MATCHING
# ═══════════════════════════════════════════════════════════════════════════════

def match_local_to_spotify(
    local_songs: list,
    spotify_songs: list,
) -> list:
    """
    Match each local file to its Spotify counterpart using fuzzy title matching.
    Returns list of (local_song, spotify_song, confidence) tuples.
    """
    matches = []

    for local in local_songs:
        local_title = local.get("title", "").strip().lower()
        local_artist = local.get("artist", "").strip().lower()
        local_ref = f"{local_title} {local_artist}"

        best_match = None
        best_score = 0

        for spot in spotify_songs:
            spot_ref = f"{spot['title'].strip().lower()} {spot['artist'].strip().lower()}"
            score = fuzz.token_sort_ratio(local_ref, spot_ref)

            if score > best_score:
                best_score = score
                best_match = spot

        matches.append((local, best_match, best_score))

    return matches


# ═══════════════════════════════════════════════════════════════════════════════
#  AUDIT PIPELINE
# ═══════════════════════════════════════════════════════════════════════════════

def run_audit(
    music_dir: Path = DEFAULT_DIR,
    duration_tolerance: float = DEFAULT_DURATION_TOLERANCE,
    export_path: Optional[Path] = None,
) -> dict:
    """
    Full audit pipeline:
        1. Scan local Voyager archive
        2. Fetch Spotify liked songs
        3. Match local files to Spotify tracks
        4. Fetch full Spotify metadata for matched tracks
        5. Compare duration, quality, and metadata
        6. Generate report
    """
    print("\n" + "═" * 75)
    print("    AURORA::AUDIT — Archive Integrity & Accuracy Check")
    print(f"    Target: {music_dir}")
    print(f"    Duration tolerance: ±{duration_tolerance}s")
    print("═" * 75 + "\n")

    # ─── Step 1: Scan local files ────────────────────────────────────────
    print(">> AUDIT::SCAN Scanning local archive...")

    if not music_dir.exists():
        print(f">> AUDIT::SCAN ⚠ Directory not found: {music_dir}")
        return {"entries": [], "summary": {}}

    supported_extensions = ('.mp3', '.m4a', '.flac', '.ogg', '.opus', '.wav', '.webm', '.aac')
    local_songs = []

    for filename in os.listdir(music_dir):
        filepath = music_dir / filename
        if not filepath.is_file():
            continue
        if not filename.lower().endswith(supported_extensions):
            continue

        # Parse "Artist - Title.ext" from filename
        stem = filepath.stem
        if ' - ' in stem:
            parts = stem.split(' - ', 1)
            artist = parts[0].strip()
            title = parts[1].strip()
        else:
            artist = 'Unknown Artist'
            title = stem.strip()

        local_songs.append({
            'title': title,
            'artist': artist,
            'album': 'Unknown Album',
            'filepath': str(filepath),
        })

    if not local_songs:
        print(">> AUDIT::SCAN No local files found. Nothing to audit.")
        return {"entries": [], "summary": {}}

    print(f">> AUDIT::SCAN Found {len(local_songs)} files\n")

    # ─── Step 2: Fetch Spotify library ───────────────────────────────────
    print(">> AUDIT::FETCH Loading Spotify liked songs...")
    spotify_songs = fetch_service.fetch_spotify()
    print(f">> AUDIT::FETCH Loaded {len(spotify_songs)} tracks\n")

    # ─── Step 3: Match local to Spotify ──────────────────────────────────
    print(">> AUDIT::MATCH Matching local files to Spotify tracks...")
    matches = match_local_to_spotify(local_songs, spotify_songs)
    matched_count = sum(1 for _, sp, score in matches if sp and score >= 50)
    print(f">> AUDIT::MATCH Matched {matched_count}/{len(local_songs)} files\n")

    # ─── Step 4: Authenticate for full metadata lookups ──────────────────
    sp = build_spotify_client()

    # ─── Step 5: Audit each file ─────────────────────────────────────────
    print(">> AUDIT::CHECK Running checks...\n")
    entries: List[AuditEntry] = []

    for i, (local, spotify_match, confidence) in enumerate(matches):
        filepath = Path(local["filepath"])
        filename = filepath.name

        entry = AuditEntry(
            filename=filename,
            filepath=str(filepath),
            matched=(spotify_match is not None and confidence >= 50),
            match_confidence=confidence,
        )

        # ── Analyze local file ───────────────────────────────────────
        file_info = analyze_audio_file(filepath)

        entry.readable = file_info["readable"]
        entry.local_duration_sec = file_info["duration_sec"]
        entry.bitrate_kbps = file_info["bitrate_kbps"]
        entry.sample_rate = file_info["sample_rate"]
        entry.channels = file_info["channels"]
        entry.codec = file_info["codec"]
        entry.quality_grade = grade_quality(file_info["bitrate_kbps"], file_info["codec"])

        entry.has_title_tag = file_info["has_title"]
        entry.has_artist_tag = file_info["has_artist"]
        entry.has_album_tag = file_info["has_album"]
        entry.tag_title = file_info["tag_title"]
        entry.tag_artist = file_info["tag_artist"]
        entry.tag_album = file_info["tag_album"]

        if file_info["error"]:
            entry.error = file_info["error"]

        if not file_info["readable"]:
            entry.status = "error"
            entry.issues.append(f"UNREADABLE: {file_info['error']}")
            entries.append(entry)
            continue

        # ── Compare against Spotify ──────────────────────────────────
        if entry.matched and spotify_match:
            entry.spotify_title = spotify_match["title"]
            entry.spotify_artist = spotify_match["artist"]
            entry.spotify_album = spotify_match.get("album", "")
            entry.spotify_uri = spotify_match.get("uri", "")

            # Fetch full track metadata for duration
            try:
                track_id = entry.spotify_uri.split(":")[-1]
                track_meta = sp.track(track_id)
                entry.spotify_duration_sec = (track_meta.get("duration_ms") or 0) / 1000.0
            except Exception:
                entry.spotify_duration_sec = 0

            # Duration check
            if entry.spotify_duration_sec > 0 and entry.local_duration_sec > 0:
                entry.duration_diff_sec = abs(entry.local_duration_sec - entry.spotify_duration_sec)
                entry.duration_ok = entry.duration_diff_sec <= duration_tolerance

                if not entry.duration_ok:
                    entry.issues.append(
                        f"DURATION: Off by {entry.duration_diff_sec:.1f}s "
                        f"(local={entry.local_duration_sec:.1f}s, spotify={entry.spotify_duration_sec:.1f}s)"
                    )

            # Metadata accuracy
            if entry.has_title_tag:
                title_sim = fuzz.ratio(entry.tag_title.lower(), entry.spotify_title.lower())
                entry.title_match = title_sim >= 80
                if not entry.title_match:
                    entry.issues.append(
                        f"TITLE_MISMATCH: Tag='{entry.tag_title}' vs Spotify='{entry.spotify_title}'"
                    )

            if entry.has_artist_tag:
                artist_sim = fuzz.token_sort_ratio(entry.tag_artist.lower(), entry.spotify_artist.lower())
                entry.artist_match = artist_sim >= 70
                if not entry.artist_match:
                    entry.issues.append(
                        f"ARTIST_MISMATCH: Tag='{entry.tag_artist}' vs Spotify='{entry.spotify_artist}'"
                    )
        else:
            entry.issues.append(f"NO_MATCH: Could not match to any Spotify track (confidence={confidence:.0f})")

        # ── Quality check ────────────────────────────────────────────
        if entry.quality_grade == "low":
            entry.issues.append(
                f"LOW_QUALITY: {entry.bitrate_kbps:.0f}kbps {entry.codec}"
            )

        # ── Missing tags ─────────────────────────────────────────────
        missing_tags = []
        if not entry.has_title_tag:
            missing_tags.append("title")
        if not entry.has_artist_tag:
            missing_tags.append("artist")
        if not entry.has_album_tag:
            missing_tags.append("album")

        if missing_tags:
            entry.metadata_ok = False
            entry.issues.append(f"MISSING_TAGS: {', '.join(missing_tags)}")

        # ── Set overall status ───────────────────────────────────────
        if any(i.startswith(("UNREADABLE", "LOW_QUALITY")) for i in entry.issues):
            entry.status = "error"
        elif entry.issues:
            entry.status = "warning"
        else:
            entry.status = "ok"

        entries.append(entry)

        # Progress indicator
        if (i + 1) % 25 == 0 or i == len(matches) - 1:
            print(f"   [{i+1}/{len(matches)}] checked...")

    # ═══════════════════════════════════════════════════════════════════════
    #  REPORT
    # ═══════════════════════════════════════════════════════════════════════

    ok_count = sum(1 for e in entries if e.status == "ok")
    warn_count = sum(1 for e in entries if e.status == "warning")
    err_count = sum(1 for e in entries if e.status == "error")

    # Issue breakdown
    issue_counts = {}
    for e in entries:
        for issue in e.issues:
            key = issue.split(":")[0]
            issue_counts[key] = issue_counts.get(key, 0) + 1

    # Quality distribution
    quality_dist = {}
    for e in entries:
        quality_dist[e.quality_grade] = quality_dist.get(e.quality_grade, 0) + 1

    # Duration stats
    duration_diffs = [e.duration_diff_sec for e in entries if e.matched and e.spotify_duration_sec > 0]
    avg_duration_diff = sum(duration_diffs) / len(duration_diffs) if duration_diffs else 0

    # Bitrate stats
    bitrates = [e.bitrate_kbps for e in entries if e.bitrate_kbps is not None]
    avg_bitrate = sum(bitrates) / len(bitrates) if bitrates else 0
    min_bitrate = min(bitrates) if bitrates else 0
    max_bitrate = max(bitrates) if bitrates else 0

    summary = {
        "total_files": len(entries),
        "ok": ok_count,
        "warnings": warn_count,
        "errors": err_count,
        "matched_to_spotify": matched_count,
        "unmatched": len(entries) - matched_count,
        "issue_breakdown": issue_counts,
        "quality_distribution": quality_dist,
        "duration": {
            "avg_diff_sec": round(avg_duration_diff, 2),
            "within_tolerance": sum(1 for e in entries if e.duration_ok),
            "outside_tolerance": sum(1 for e in entries if not e.duration_ok and e.matched),
        },
        "bitrate": {
            "avg_kbps": round(avg_bitrate, 1),
            "min_kbps": round(min_bitrate, 1),
            "max_kbps": round(max_bitrate, 1),
        },
    }

    # ── Print report ─────────────────────────────────────────────────────
    print(f"\n{'═' * 75}")
    print(f"  AURORA::AUDIT — Report")
    print(f"{'═' * 75}")
    print(f"\n  Total files:  {len(entries)}")
    print(f"  ┌─ ✓ OK:       {ok_count}")
    print(f"  ├─ ⚠ Warning:  {warn_count}")
    print(f"  └─ ✗ Error:    {err_count}")

    print(f"\n  Spotify Match: {matched_count}/{len(entries)}")

    print(f"\n  Quality Distribution:")
    for grade in ("high", "ok", "low", "unknown"):
        count = quality_dist.get(grade, 0)
        if count > 0:
            bar = "█" * min(count, 50)
            print(f"    {grade:>7}: {count:>4}  {bar}")

    print(f"\n  Bitrate: avg={avg_bitrate:.0f}kbps  min={min_bitrate:.0f}kbps  max={max_bitrate:.0f}kbps")
    print(f"  Duration: avg diff={avg_duration_diff:.2f}s  ({summary['duration']['outside_tolerance']} outside ±{duration_tolerance}s)")

    if issue_counts:
        print(f"\n  Issue Breakdown:")
        for issue, count in sorted(issue_counts.items(), key=lambda x: -x[1]):
            print(f"    {issue}: {count}")

    # ── Show worst offenders ─────────────────────────────────────────────
    problem_entries = [e for e in entries if e.issues]
    if problem_entries:
        print(f"\n  {'─' * 60}")
        print(f"  Files with issues ({len(problem_entries)}):\n")
        for e in sorted(problem_entries, key=lambda x: len(x.issues), reverse=True)[:20]:
            status_icon = "✗" if e.status == "error" else "⚠"
            print(f"  {status_icon} {e.filename}")
            for issue in e.issues:
                print(f"      → {issue}")
            print()

        if len(problem_entries) > 20:
            print(f"  ... and {len(problem_entries) - 20} more (see full report JSON)")

    print(f"{'═' * 75}\n")

    # ── Export ────────────────────────────────────────────────────────────
    report = {
        "timestamp": datetime.now().isoformat(),
        "config": {
            "music_dir": str(music_dir),
            "duration_tolerance_sec": duration_tolerance,
        },
        "summary": summary,
        "entries": [asdict(e) for e in entries],
    }

    out_path = export_path or (music_dir / "aurora_audit_report.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    print(f">> Full report saved: {out_path}\n")

    return report


# ═══════════════════════════════════════════════════════════════════════════════
#  CLI
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="AURORA::AUDIT — Check local archive against Spotify"
    )
    parser.add_argument(
        "--dir", "-d",
        type=str,
        default=str(DEFAULT_DIR),
        help=f"Music directory to audit (default: {DEFAULT_DIR})",
    )
    parser.add_argument(
        "--tolerance", "-t",
        type=float,
        default=DEFAULT_DURATION_TOLERANCE,
        help=f"Duration tolerance in seconds (default: {DEFAULT_DURATION_TOLERANCE})",
    )
    parser.add_argument(
        "--export", "-e",
        type=str,
        default=None,
        help="Export path for JSON report (default: <dir>/aurora_audit_report.json)",
    )

    args = parser.parse_args()
    export = Path(args.export) if args.export else None

    run_audit(
        music_dir=Path(args.dir),
        duration_tolerance=args.tolerance,
        export_path=export,
    )
"""
═══════════════════════════════════════════════════════════════════════════════
    AURORA::EXPORT
    Export liked songs list to JSON for the Progress Tracker
═══════════════════════════════════════════════════════════════════════════════

    Runs fetch_service.fetch_spotify() and saves the result as a JSON file
    that the Library Progress Tracker HTML dashboard can load.

    Usage:
        python aurora_export.py
        python aurora_export.py --output liked_songs.json
"""

import argparse
import json
from pathlib import Path
import fetch_service


def export_liked_songs(output_path: Path):
    """Fetch liked songs from Spotify and write them to a JSON file."""
    print(">> AURORA::EXPORT Fetching liked songs from Spotify...")
    songs = fetch_service.fetch_spotify()

    print(f">> AURORA::EXPORT Writing {len(songs)} songs to {output_path}...")
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(songs, f, indent=2, ensure_ascii=False)

    print(f">> AURORA::EXPORT ━━━━━━━━━━━━━━━━━━━━ [COMPLETE]")
    print(f"   Output: {output_path.resolve()}")
    print(f"   Load this file into the Library Progress Tracker.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Export Spotify liked songs to JSON")
    parser.add_argument(
        "--output", "-o",
        type=str,
        default="liked_songs.json",
        help="Output JSON file path (default: liked_songs.json)",
    )
    args = parser.parse_args()
    export_liked_songs(Path(args.output))

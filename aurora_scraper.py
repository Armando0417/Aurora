"""
═══════════════════════════════════════════════════════════════════════════════
    AURORA::SCRAPER
    Automated YouTube Acquisition Engine
═══════════════════════════════════════════════════════════════════════════════

    Note: This ONLY works for downloading all the songs in your 'Liked Songs' list
    in spotify. NOT Individual playlists.

    Replaces the manual Odyssey workflow with an automated pipeline:
        1. Takes the missing_songs delta from sync_service
        2. Searches YouTube for each track via yt-dlp
        3. Scores candidates on duration, title similarity, and quality
        4. Downloads the best match and applies Spotify metadata
        5. Flags ambiguous/low-quality results for manual handling

    Reuses production-ready functions from odyssey.py:
        - download_audio_from_youtube()
        - apply_spotify_metadata()
        - build_output_path()


"""

import csv
import json
import os
import re
import shutil
import time
import unicodedata
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

import spotipy
import yt_dlp
from dotenv import load_dotenv
from rapidfuzz import fuzz
from spotipy.oauth2 import SpotifyOAuth

# ─── Reuse from Odyssey ─────────────────────────────────────────────────────
from odyssey import (
    download_audio_from_youtube,
    apply_spotify_metadata,
    build_output_path,
    sanitize_filename_component,
)


# ═══════════════════════════════════════════════════════════════════════════════
#  CONFIGURATION
# ═══════════════════════════════════════════════════════════════════════════════

# Default output directory for downloaded songs
DEFAULT_OUTPUT_DIR = Path("E:/Records/")

# Scoring thresholds
DURATION_TOLERANCE_SEC = 3       # ±3 seconds from Spotify duration
TITLE_SIMILARITY_THRESHOLD = 60  # Base title threshold (doc suggested ~60)
ARTIST_EVIDENCE_THRESHOLD = 45   # Artist evidence via title/uploader text
TITLE_ONLY_STRONG_THRESHOLD = 88 # Allow title-only YT uploads, but require stronger confidence
STRONG_TITLE_THRESHOLD = 76      # Artist-backed soft-duration fallback
MIN_AUDIO_BITRATE_KBPS = 120    # Flag below this bitrate

# Artists that require manual sourcing
# Artists that require manual sourcing
MANUAL_SOURCE_ARTISTS = {
    # This is in the case that you want to manually source the albums from another place.
    }

# Albums to skip entirely (already sourced elsewhere)
SKIP_ALBUMS = {
    # This is in the case that you want to manually source the albums from another place.
}

# yt-dlp search result count
SEARCH_RESULT_COUNT = 5

# Paths for output logs
RUN_LOG_FILENAME = "aurora_run_log.json"
FLAGGED_SONGS_FILENAME = "flagged_songs.json"
DOWNLOAD_HISTORY_FILENAME = "aurora_download_history.csv"

# Common YouTube variants that are often the wrong version for archival.
# These are penalties (not hard rejects) unless the Spotify title itself includes them.
VARIANT_PENALTIES = {
    "nightcore": 60,
    "sped up": 55,
    "speed up": 55,
    "slowed": 45,
    "karaoke": 60,
    "instrumental": 35,
    "cover": 40,
    "mashup": 60,
    "bass boosted": 35,
    "8d": 30,
    "reverb": 20,
    "extended": 12,
    "loop": 20,
    "live": 18,
    "remix": 15,
    "shorts": 35,
    "tutorial": 50,
}


# ═══════════════════════════════════════════════════════════════════════════════
#  DATA STRUCTURES
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class CandidateScore:
    """
    Score breakdown for a single YouTube candidate.
    
    It is a dataclass because we want to be able to better structure the results.
    """
    url: str
    yt_title: str
    duration_sec: float
    duration_diff: float
    title_similarity: float
    audio_bitrate: Optional[float]
    passed_duration: bool
    passed_similarity: bool
    passed_quality: bool
    total_score: float = 0.0
    artist_similarity: float = 0.0
    variant_penalty: float = 0.0
    official_bonus: float = 0.0


@dataclass
class ScrapeResult:
    """Result of processing a single song."""
    title: str
    artist: str
    album: str
    uri: str
    status: str  # "downloaded", "flagged", "error"
    flag_reason: str = ""
    output_path: str = ""
    youtube_url: str = ""
    error_message: str = ""


DOWNLOAD_HISTORY_COLUMNS = [
    "timestamp",
    "title",
    "artist",
    "album",
    "uri",
    "output_path",
    "youtube_url",
    "status",
]


def append_download_history(downloaded: List[dict], log_dir: Path) -> Optional[Path]:
    """
    Append successful downloads to a cumulative CSV history.
    This file is never overwritten, so it can be audited across runs.
    """
    if not downloaded:
        return None

    history_path = log_dir / DOWNLOAD_HISTORY_FILENAME
    file_exists = history_path.exists()
    timestamp = datetime.now().isoformat()

    with open(history_path, "a", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=DOWNLOAD_HISTORY_COLUMNS)
        if not file_exists:
            writer.writeheader()

        for entry in downloaded:
            writer.writerow({
                "timestamp": timestamp,
                "title": entry.get("title", ""),
                "artist": entry.get("artist", ""),
                "album": entry.get("album", ""),
                "uri": entry.get("uri", ""),
                "output_path": entry.get("output_path", ""),
                "youtube_url": entry.get("youtube_url", ""),
                "status": entry.get("status", "downloaded"),
            })

    return history_path


# ═══════════════════════════════════════════════════════════════════════════════
#  SPOTIFY AUTH (mirrors fetch_service pattern)
# ═══════════════════════════════════════════════════════════════════════════════

def build_spotify_client() -> spotipy.Spotify:
    """Authenticate with Spotify using .env credentials."""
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
#  YOUTUBE SEARCH & SCORING
# ═══════════════════════════════════════════════════════════════════════════════

def _normalize_match_text(text: str) -> str:
    """Normalize text for fuzzy matching while preserving non-Latin letters."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower().replace("&", " and ")
    text = re.sub(r"[’'`]", "", text)

    # Preserve letters/numbers from any script (CJK, kana, Cyrillic, etc.),
    # but collapse punctuation/symbols to spaces for stable tokenization.
    normalized_chars = []
    for ch in text:
        if ch.isalnum():
            normalized_chars.append(ch)
        else:
            normalized_chars.append(" ")

    text = "".join(normalized_chars)
    return re.sub(r"\s+", " ", text).strip()


def _phrase_present(text: str, phrase: str) -> bool:
    if not text or not phrase:
        return False
    return re.search(rf"\b{re.escape(phrase)}\b", text) is not None


def _artist_aliases(spotify_artist: str) -> List[str]:
    """
    Build artist aliases from a Spotify artist string.
    Example: "A, B & C feat. D" -> ["a b c feat d" (full), "a", "b", "c", "d"]
    """
    if not spotify_artist:
        return []

    aliases: List[str] = []
    full = _normalize_match_text(spotify_artist)
    if full:
        aliases.append(full)

    split_text = re.sub(r"\b(feat|featuring|ft)\.?\b", ",", spotify_artist, flags=re.IGNORECASE)
    split_text = split_text.replace("&", ",").replace("/", ",")
    for part in split_text.split(","):
        alias = _normalize_match_text(part)
        if alias and alias not in aliases:
            aliases.append(alias)

    # Keep the list small; primary artists matter most for matching.
    return aliases[:6]


def _alias_tokens_present(alias: str, text: str) -> bool:
    """True if every alias token is present as a token in the target text."""
    if not alias or not text:
        return False
    alias_tokens = [t for t in alias.split() if len(t) >= 2]
    if not alias_tokens:
        return False
    target_tokens = set(text.split())
    return all(tok in target_tokens for tok in alias_tokens)


def _compute_title_similarity(spotify_title: str, yt_title: str) -> float:
    """
    Title-only similarity that tolerates common YouTube extra text.
    Uses token-based fuzzy metrics instead of raw string equality.
    """
    spot = _normalize_match_text(spotify_title)
    yt = _normalize_match_text(yt_title)
    if not spot or not yt:
        return 0.0

    token_set = fuzz.token_set_ratio(spot, yt)
    token_sort = fuzz.token_sort_ratio(spot, yt)
    exactish = fuzz.ratio(spot, yt)

    # Weighted blend: token_set handles extra YT descriptors; token_sort/exactish
    # prevents overrating unrelated titles that only share a few tokens.
    return max(exactish, (token_set * 0.7) + (token_sort * 0.3))


def _compute_artist_evidence(spotify_artist: str, yt_title: str, yt_uploader: str) -> Tuple[float, bool, bool]:
    """
    Returns:
        (best_artist_similarity, artist_seen_in_title, artist_seen_in_uploader)
    """
    aliases = _artist_aliases(spotify_artist)
    title_norm = _normalize_match_text(yt_title)
    uploader_norm = _normalize_match_text(yt_uploader)

    best_score = 0.0
    seen_in_title = False
    seen_in_uploader = False

    for alias in aliases:
        if title_norm:
            seen_in_title = seen_in_title or _alias_tokens_present(alias, title_norm)
            title_score = fuzz.token_set_ratio(alias, title_norm)
            if len(alias) >= 4:
                title_score = max(title_score, fuzz.partial_ratio(alias, title_norm))
            best_score = max(best_score, title_score)

        if uploader_norm:
            seen_in_uploader = seen_in_uploader or _alias_tokens_present(alias, uploader_norm)
            uploader_score = fuzz.token_set_ratio(alias, uploader_norm)
            if len(alias) >= 4:
                uploader_score = max(uploader_score, fuzz.partial_ratio(alias, uploader_norm))
            best_score = max(best_score, uploader_score)

    return best_score, seen_in_title, seen_in_uploader


def _compute_variant_penalty(spotify_title: str, yt_title: str) -> float:
    """
    Penalize YT variants like "nightcore", "sped up", "karaoke", etc.
    Penalties are skipped if the phrase is genuinely in the Spotify title.
    """
    yt_norm = _normalize_match_text(yt_title)
    spot_norm = _normalize_match_text(spotify_title)
    penalty = 0.0

    for phrase, points in VARIANT_PENALTIES.items():
        if _phrase_present(yt_norm, phrase) and not _phrase_present(spot_norm, phrase):
            penalty += points

    return min(penalty, 90.0)


def _compute_official_bonus(yt_title: str, yt_uploader: str) -> float:
    """Small bonus for official uploads / topic channels (tie-breaker only)."""
    title_norm = _normalize_match_text(yt_title)
    uploader_norm = _normalize_match_text(yt_uploader)
    bonus = 0.0

    if _phrase_present(title_norm, "official audio"):
        bonus += 8
    elif _phrase_present(title_norm, "official music video"):
        bonus += 5
    elif _phrase_present(title_norm, "official video"):
        bonus += 4

    if _phrase_present(title_norm, "provided to youtube by"):
        bonus += 8

    if _phrase_present(uploader_norm, "topic"):
        bonus += 6
    elif _phrase_present(uploader_norm, "vevo"):
        bonus += 3

    return min(bonus, 12.0)


def search_youtube(query: str, max_results: int = SEARCH_RESULT_COUNT) -> list:
    """
    Search YouTube via yt-dlp and return metadata for the top results.
    No API key required — uses yt-dlp's built-in ytsearch.
    """
    search_query = f"ytsearch{max_results}:{query}"

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "noplaylist": True,
    }
    
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            result = ydl.extract_info(search_query, download=False)
            entries = result.get("entries", []) if result else []
            return [e for e in entries if e is not None]
    except Exception as e:
        print(f"   ⚠ YouTube search failed for '{query}': {e}")
        return []


def get_best_audio_bitrate(entry: dict) -> Optional[float]:
    """
    Extract the best available audio bitrate (kbps) from a yt-dlp entry.
    Returns None if bitrate info isn't available.
    """
    formats = entry.get("formats") or []
    best_abr = None

    for fmt in formats:
        # Only consider audio-only or audio-containing formats
        if fmt.get("acodec", "none") == "none":
            continue
        abr = fmt.get("abr")
        if abr and (best_abr is None or abr > best_abr):
            best_abr = abr

    return best_abr


def score_candidate(
    entry: dict,
    spotify_title: str,
    spotify_artist: str,
    spotify_duration_sec: float,
) -> CandidateScore:
    """
    Score a single YouTube candidate against the Spotify track metadata.

    Scoring criteria:
        - Duration match (within ±3 seconds)
        - Strong title similarity via rapidfuzz (title-only aware)
        - Artist evidence from YT title/uploader (but title-only uploads are allowed)
        - Penalties for common wrong-version variants (cover/nightcore/etc.)
        - Audio quality (bitrate check)
    """
    yt_title = entry.get("title", "")
    yt_uploader = entry.get("uploader") or entry.get("channel") or ""
    yt_duration = entry.get("duration") or 0
    yt_url = entry.get("webpage_url") or ""
    if not yt_url:
        raw_url = str(entry.get("url") or "")
        if raw_url.startswith("http"):
            yt_url = raw_url
        else:
            video_id = entry.get("id")
            yt_url = f"https://www.youtube.com/watch?v={video_id}" if video_id else raw_url

    # Duration check
    has_duration_target = spotify_duration_sec > 0
    if has_duration_target:
        duration_diff = abs(yt_duration - spotify_duration_sec)
        passed_duration = duration_diff <= DURATION_TOLERANCE_SEC
        soft_duration = duration_diff <= DURATION_TOLERANCE_SEC * 2  # ±6s soft pass
    else:
        duration_diff = 0.0
        passed_duration = True
        soft_duration = True

    # Title similarity is title-focused (so title-only uploads can match).
    # Artist evidence is scored separately and used to gate/rank candidates.
    title_similarity = _compute_title_similarity(spotify_title, yt_title)
    artist_similarity, artist_in_title, artist_in_uploader = _compute_artist_evidence(
        spotify_artist, yt_title, yt_uploader
    )
    passed_similarity = title_similarity >= TITLE_SIMILARITY_THRESHOLD
    strong_similarity = title_similarity >= STRONG_TITLE_THRESHOLD
    artist_evidence = (
        artist_in_title
        or artist_in_uploader
        or artist_similarity >= ARTIST_EVIDENCE_THRESHOLD
    )

    # Penalize likely alternate versions (covers, sped-up edits, etc.).
    variant_penalty = _compute_variant_penalty(spotify_title, yt_title)
    heavy_variant_penalty = variant_penalty >= 35
    official_bonus = _compute_official_bonus(yt_title, yt_uploader)

    # Audio quality
    best_abr = get_best_audio_bitrate(entry)
    passed_quality = best_abr is None or best_abr >= MIN_AUDIO_BITRATE_KBPS

    # Composite score / viability:
    #   - Prefer matches with title + artist evidence + duration
    #   - Still allow title-only YT uploads, but only with stronger title confidence
    #     and a very close duration (or clear "official" signal)
    score = 0.0
    is_viable = False

    title_only_confident = (
        has_duration_target
        and passed_duration
        and title_similarity >= TITLE_ONLY_STRONG_THRESHOLD
        and not heavy_variant_penalty
        and (duration_diff <= 1.5 or official_bonus >= 4)
    )

    if has_duration_target and passed_similarity and passed_duration and artist_evidence:
        # Standard pass: good title + artist evidence + duration
        is_viable = True
    elif has_duration_target and title_only_confident:
        # Accept title-only uploads (common on YT), but with stricter evidence.
        is_viable = True
    elif has_duration_target and strong_similarity and soft_duration and artist_evidence and variant_penalty < 50:
        # Strong title + artist evidence can compensate for slight duration drift.
        is_viable = True
    elif (not has_duration_target) and (
        (artist_evidence and title_similarity >= STRONG_TITLE_THRESHOLD and variant_penalty < 50)
        or (title_similarity >= 94 and not heavy_variant_penalty and official_bonus >= 4)
    ):
        # Fallback when Spotify duration is unavailable.
        is_viable = True

    if is_viable and passed_quality:
        duration_bonus = 0.0
        if has_duration_target:
            duration_bonus = max(0, 1.0 - (duration_diff / (DURATION_TOLERANCE_SEC * 2))) * 20

        artist_bonus = 0.0
        if artist_in_title:
            artist_bonus += 12
        elif artist_in_uploader:
            artist_bonus += 8
        else:
            artist_bonus += min(artist_similarity, 100) * 0.04  # up to +4

        score = title_similarity + duration_bonus + artist_bonus + official_bonus - variant_penalty
        if best_abr and best_abr >= MIN_AUDIO_BITRATE_KBPS:
            score += 5  # Small quality bonus
        score = max(score, 0.0)

    return CandidateScore(
        url=yt_url,
        yt_title=yt_title,
        duration_sec=yt_duration,
        duration_diff=duration_diff,
        title_similarity=title_similarity,
        audio_bitrate=best_abr,
        passed_duration=passed_duration,
        passed_similarity=passed_similarity,
        passed_quality=passed_quality,
        total_score=score,
        artist_similarity=artist_similarity,
        variant_penalty=variant_penalty,
        official_bonus=official_bonus,
    )


def evaluate_candidates(
    entries: list,
    spotify_title: str,
    spotify_artist: str,
    spotify_duration_sec: float,
) -> Tuple[Optional[CandidateScore], List[CandidateScore]]:
    """
    Score all YouTube candidates, return (best_match, all_scores).
    best_match is None if no candidate passes all filters.
    """
    scores = []
    for entry in entries:
        score = score_candidate(entry, spotify_title, spotify_artist, spotify_duration_sec)
        scores.append(score)

    # Filter to candidates that passed viability check (score > 0)
    passing = [s for s in scores if s.total_score > 0]

    if not passing:
        return None, scores

    # Return the highest-scoring candidate
    best = max(passing, key=lambda s: s.total_score)
    return best, scores


# ═══════════════════════════════════════════════════════════════════════════════
#  FLAG DETECTION
# ═══════════════════════════════════════════════════════════════════════════════

def check_song_flags(artist: str, album: str) -> Optional[str]:
    """Check if the song should be flagged or skipped based on artist or album."""
    # Album skip — FGO OST songs are sourced separately
    album_lower = album.lower()
    for skip_album in SKIP_ALBUMS:
        if skip_album in album_lower:
            return f"ALBUM_SKIP: Album '{album}' is sourced separately."

    # Artist flag — manual sourcing required
    artist_lower = artist.lower()
    for flagged_artist in MANUAL_SOURCE_ARTISTS:
        if flagged_artist in artist_lower:
            return f"ARTIST: Songs by '{artist}' require manual sourcing."

    return None


def determine_flag_reason(scores: List[CandidateScore]) -> str:
    """
    When no candidate passes all filters, determine the primary reason.
    """
    if not scores:
        return "NO_RESULTS: No YouTube results found for this query."

    # Check if any had acceptable similarity but failed duration
    has_similar = any(s.passed_similarity for s in scores)
    has_duration = any(s.passed_duration for s in scores)
    has_quality = any(s.passed_quality for s in scores)

    if has_similar and not has_duration:
        return "DURATION: No YouTube result within ±3 seconds of Spotify track duration."
    if has_duration and not has_similar:
        return "SIMILARITY: No YouTube result matched the song title/artist closely enough."
    if has_similar and has_duration and not has_quality:
        return "QUALITY: Best available audio stream is below 120kbps."

    return "MULTIPLE: No candidate passed all filters (duration, similarity, quality)."


# ═══════════════════════════════════════════════════════════════════════════════
#  CORE SCRAPE PIPELINE
# ═══════════════════════════════════════════════════════════════════════════════

def scrape_song(
    song: dict,
    sp: spotipy.Spotify,
    output_dir: Path,
    temp_dir: Path,
) -> ScrapeResult:
    """
    Process a single missing song through the full pipeline:
        1. Check for artist flag
        2. Search YouTube
        3. Score candidates
        4. Download best match
        5. Apply Spotify metadata
        6. Move to output directory

    Args:
        song: Dict with keys: title, artist, album, uri, duration_ms (optional), added_at
        sp: Authenticated Spotify client (for fetching full track metadata)
        output_dir: Final destination for downloaded files
        temp_dir: Temporary download directory

    Returns:
        ScrapeResult with status and details
    """
    title = song.get("title", "Unknown")
    artist = song.get("artist", "Unknown")
    album = song.get("album", "Unknown")
    uri = song.get("uri", "")

    print(f"\n>> SCRAPER::PROCESS [{title}] by [{artist}]")

    # ─── Step 0: Skip if already downloaded ──────────────────────────────
    candidate_stem = output_dir / f"{sanitize_filename_component(artist)} - {sanitize_filename_component(title)}"
    for ext in ('.mp3', '.m4a', '.opus', '.webm', '.ogg', '.flac', '.wav'):
        if candidate_stem.with_suffix(ext).exists():
            print(f"   ⏭ Already exists: {candidate_stem.with_suffix(ext).name}")
            return ScrapeResult(
                title=title, artist=artist, album=album, uri=uri,
                status="skipped",
                output_path=str(candidate_stem.with_suffix(ext)),
            )

    # ─── Step 1: Artist/Album flag check ────────────────────────────────
    song_flag = check_song_flags(artist, album)
    if song_flag:
        print(f"   🟠 FLAGGED — {song_flag}")
        return ScrapeResult(
            title=title, artist=artist, album=album, uri=uri,
            status="flagged", flag_reason=song_flag,
        )

    # ─── Step 2: Get Spotify duration for scoring ────────────────────────
    spotify_duration_sec = 0
    track_meta = None
    try:
        # Extract track ID from URI (spotify:track:XXXX)
        track_id = uri.split(":")[-1] if uri else None
        if track_id:
            track_meta = sp.track(track_id)
            spotify_duration_sec = (track_meta.get("duration_ms") or 0) / 1000.0
    except Exception as e:
        print(f"   ⚠ Could not fetch Spotify track metadata: {e}")
        # If we have duration_ms in the song dict (from fetch_service), use that
        duration_ms = song.get("duration_ms")
        if duration_ms:
            spotify_duration_sec = duration_ms / 1000.0

    print(f"   Duration target: {spotify_duration_sec:.1f}s")

    # ─── Step 3: Search YouTube ──────────────────────────────────────────
    search_query = f"{title} {artist}"
    print(f"   Searching: \"{search_query}\"")
    entries = search_youtube(search_query)

    if not entries:
        # Fallback: try title-only search
        print(f"   No results. Retrying with title only...")
        entries = search_youtube(title)

    if not entries:
        reason = "NO_RESULTS: No YouTube results found for this query."
        print(f"   🟠 FLAGGED — {reason}")
        return ScrapeResult(
            title=title, artist=artist, album=album, uri=uri,
            status="flagged", flag_reason=reason,
        )

    print(f"   Found {len(entries)} candidates")

    # ─── Step 4: Score candidates ────────────────────────────────────────
    best, all_scores = evaluate_candidates(
        entries, title, artist, spotify_duration_sec
    )

    # If no match found, try a fallback title-only search before giving up
    if best is None and f"{title} {artist}" == search_query:
        print(f"   No match from full query. Retrying with title only...")
        fallback_entries = search_youtube(title)
        if fallback_entries:
            best_fb, fb_scores = evaluate_candidates(
                fallback_entries, title, artist, spotify_duration_sec
            )
            if best_fb is not None:
                best = best_fb
                all_scores = fb_scores
                print(f"   Fallback search found a match!")

    # Log top candidates for debugging
    for i, s in enumerate(sorted(all_scores, key=lambda x: x.total_score, reverse=True)[:3]):
        status_markers = []
        if not s.passed_duration:
            status_markers.append("DUR")
        if not s.passed_similarity:
            status_markers.append("SIM")
        if not s.passed_quality:
            status_markers.append("QUAL")
        fail_str = f" [FAIL: {','.join(status_markers)}]" if status_markers else " ✓"
        print(f"   #{i+1}: title={s.title_similarity:.0f} artist={s.artist_similarity:.0f} "
              f"dur_diff={s.duration_diff:.1f}s var_pen={s.variant_penalty:.0f} "
              f"abr={s.audio_bitrate or '?'}kbps score={s.total_score:.1f}{fail_str}")
        print(f"        \"{s.yt_title[:70]}\"")

    if best is None:
        reason = determine_flag_reason(all_scores)
        print(f"   🟠 FLAGGED — {reason}")
        return ScrapeResult(
            title=title, artist=artist, album=album, uri=uri,
            status="flagged", flag_reason=reason,
        )

    # ─── Step 5: Download ────────────────────────────────────────────────
    print(f"   🟢 MATCH — score={best.total_score:.1f}, downloading...")
    try:
        downloaded_file = download_audio_from_youtube(best.url, temp_dir)
    except Exception as e:
        error_msg = f"Download failed: {e}"
        print(f"   🔴 ERROR — {error_msg}")
        return ScrapeResult(
            title=title, artist=artist, album=album, uri=uri,
            status="error", error_message=error_msg,
        )

    # ─── Step 6: Apply Spotify metadata ──────────────────────────────────
    if track_meta:
        try:
            apply_spotify_metadata(downloaded_file, track_meta)
            print(f"   Tagged with Spotify metadata")
        except Exception as e:
            print(f"   ⚠ Metadata tagging failed (continuing anyway): {e}")
    else:
        print(f"   ⚠ No Spotify metadata available, skipping tagging")

    # ─── Step 7: Move to output directory ────────────────────────────────
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        destination = build_output_path(output_dir, artist, title, downloaded_file.suffix)
        shutil.move(str(downloaded_file), str(destination))
        print(f"   Saved: {destination.name}")
    except Exception as e:
        error_msg = f"File move failed: {e}"
        print(f"   🔴 ERROR — {error_msg}")
        return ScrapeResult(
            title=title, artist=artist, album=album, uri=uri,
            status="error", error_message=error_msg,
            youtube_url=best.url,
        )

    return ScrapeResult(
        title=title, artist=artist, album=album, uri=uri,
        status="downloaded",
        output_path=str(destination),
        youtube_url=best.url,
    )


# ═══════════════════════════════════════════════════════════════════════════════
#  BATCH RUNNER
# ═══════════════════════════════════════════════════════════════════════════════

def run_scraper(
    missing_songs: list,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    log_dir: Optional[Path] = None,
) -> dict:
    """
    Process a list of missing songs through the auto-scraper pipeline.

    This is the main entry point — callable as a module function from
    sync_service.py as a drop-in replacement for the spotdl call.

    Args:
        missing_songs: List of song dicts from the AURORA delta
                       (output of fetch_service.fetch_spotify())
        output_dir: Directory where downloaded files are saved
        log_dir: Directory for run logs (defaults to output_dir)

    Returns:
        dict with keys: downloaded, flagged, errors, summary
    """
    if log_dir is None:
        log_dir = output_dir
    log_dir.mkdir(parents=True, exist_ok=True)

    print("\n" + "═" * 75)
    print("    AURORA::SCRAPER — Automated Acquisition Engine")
    print(f"    Target: {len(missing_songs)} tracks")
    print(f"    Output: {output_dir}")
    print("═" * 75)

    sp = build_spotify_client()
    temp_dir = Path(".aurora_temp_downloads")
    temp_dir.mkdir(parents=True, exist_ok=True)

    results: List[ScrapeResult] = []
    downloaded = []
    flagged = []
    errors = []
    skipped = []

    for i, song in enumerate(missing_songs):
        print(f"\n{'─' * 60}")
        print(f"  [{i+1}/{len(missing_songs)}]")

        result = scrape_song(song, sp, output_dir, temp_dir)
        results.append(result)

        if result.status == "downloaded":
            downloaded.append(asdict(result))
        elif result.status == "flagged":
            flagged.append(asdict(result))
        elif result.status == "skipped":
            skipped.append(asdict(result))
        else:
            errors.append(asdict(result))

        # Brief pause between searches to be polite to YouTube
        if i < len(missing_songs) - 1:
            time.sleep(1.5)

    # ─── Write run log ───────────────────────────────────────────────────
    run_log = {
        "timestamp": datetime.now().isoformat(),
        "total_processed": len(missing_songs),
        "summary": {
            "downloaded": len(downloaded),
            "flagged": len(flagged),
            "skipped": len(skipped),
            "errors": len(errors),
        },
        "downloaded": downloaded,
        "flagged": flagged,
        "skipped": skipped,
        "errors": errors,
    }

    log_path = log_dir / RUN_LOG_FILENAME
    with open(log_path, "w", encoding="utf-8") as f:
        json.dump(run_log, f, indent=2, ensure_ascii=False)
    print(f"\n>> Run log saved: {log_path}")

    # ─── Write flagged songs separately (for the progress tracker) ───────
    flagged_path = log_dir / FLAGGED_SONGS_FILENAME
    with open(flagged_path, "w", encoding="utf-8") as f:
        json.dump(flagged, f, indent=2, ensure_ascii=False)
    print(f">> Flagged songs saved: {flagged_path}")

    # ─── Append successful downloads to cumulative history CSV ───────────
    history_path = append_download_history(downloaded, log_dir)
    if history_path:
        print(f">> Download history updated: {history_path}")

    # ─── Cleanup temp directory ──────────────────────────────────────────
    try:
        shutil.rmtree(temp_dir, ignore_errors=True)
    except Exception:
        pass

    # ─── Final report ────────────────────────────────────────────────────
    print(f"\n{'═' * 75}")
    print(f"  AURORA::SCRAPER — Run Complete")
    print(f"  ┌─ Downloaded: {len(downloaded)}")
    print(f"  ├─ Skipped:    {len(skipped)}")
    print(f"  ├─ Flagged:    {len(flagged)}")
    print(f"  └─ Errors:     {len(errors)}")
    print(f"{'═' * 75}\n")

    return run_log


# ═══════════════════════════════════════════════════════════════════════════════
#  STANDALONE EXECUTION
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    """
    Standalone mode: Run the full pipeline using fetch_service to get
    the missing songs delta, then scrape them all.
    """
    import fetch_service
    from sync_service import match_songs

    print("\n" + "═" * 75)
    print("    ▄▀█ █ █ █▀█ █▀█ █▀█ ▄▀█")
    print("    █▀█ █▄█ █▀▄ █▄█ █▀▄ █▀█")
    print("    SCRAPER — Standalone Acquisition Mode")
    print("═" * 75 + "\n")

    # Phase 1: Fetch archives
    print(">> Fetching Spotify archive...")
    spotify_archive = fetch_service.fetch_spotify()

    print(">> Scanning local Voyager archive...")
    voyager_archive = fetch_service.fetch_voyage()

    # Phase 2: Compute delta
    missing = match_songs(spotify_archive, voyager_archive)

    if not missing:
        print(">> Archives fully synchronized. Nothing to scrape.")
    else:
        print(f">> {len(missing)} tracks missing. Starting acquisition...\n")
        run_scraper(missing)

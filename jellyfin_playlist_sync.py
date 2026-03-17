from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence

import requests
from dotenv import load_dotenv


ARTIST_SPLIT_RE = re.compile(r"\s*(?:,|&|;|/|\bfeat\.?\b|\bft\.?\b|\bx\b)\s*", re.IGNORECASE)
PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
SPACE_RE = re.compile(r"\s+")


class ConfigError(RuntimeError):
    """Raised when required configuration is missing."""


def normalize_text(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "")
    text = text.casefold()
    text = PUNCT_RE.sub(" ", text)
    text = SPACE_RE.sub(" ", text).strip()
    return text


def parse_bool(value: Optional[str], default: bool) -> bool:
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return default


def build_artist_aliases(names: Iterable[str]) -> set[str]:
    aliases: set[str] = set()
    for raw_name in names:
        if not raw_name:
            continue
        normalized_full = normalize_text(raw_name)
        if normalized_full:
            aliases.add(normalized_full)
        for part in ARTIST_SPLIT_RE.split(raw_name):
            normalized_part = normalize_text(part)
            if normalized_part:
                aliases.add(normalized_part)
    return aliases


@dataclass(frozen=True)
class SpotifyTrack:
    title: str
    artists: List[str]
    uri: str
    added_at: str

    @property
    def normalized_title(self) -> str:
        return normalize_text(self.title)

    @property
    def artist_aliases(self) -> set[str]:
        aliases = build_artist_aliases(self.artists)
        if self.artists:
            aliases.add(normalize_text(", ".join(self.artists)))
        return aliases


@dataclass(frozen=True)
class JellyfinTrack:
    item_id: str
    title: str
    normalized_title: str
    artist_aliases: set[str]


class JellyfinClient:
    def __init__(self, base_url: str, api_key: str, verify_ssl: bool = True, timeout: int = 30) -> None:
        self.base_url = base_url.rstrip("/")
        self.verify_ssl = verify_ssl
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Accept": "application/json",
                "X-Emby-Token": api_key,
            }
        )

    def request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        url = f"{self.base_url}{path}"
        response = self.session.request(
            method=method,
            url=url,
            params=params,
            json=json_body,
            timeout=self.timeout,
            verify=self.verify_ssl,
        )
        if response.status_code >= 400:
            error_preview = response.text.strip().replace("\n", " ")
            if len(error_preview) > 320:
                error_preview = f"{error_preview[:320]}..."
            raise RuntimeError(
                f"Jellyfin API error {response.status_code} for {method} {path}: {error_preview}"
            )
        if not response.content:
            return {}
        try:
            payload = response.json()
            if isinstance(payload, dict):
                return payload
            return {}
        except ValueError:
            return {}


def require_env_var(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ConfigError(f"Missing required environment variable: {name}")
    return value


def load_liked_songs_from_fetch_service(oldest_first: bool = False) -> List[SpotifyTrack]:
    # Reuse the project's existing Spotify retrieval flow.
    try:
        import fetch_service
    except Exception as exc:
        raise RuntimeError(f"Unable to import fetch_service.py: {exc}") from exc

    try:
        raw_tracks = fetch_service.fetch_spotify()
    except Exception as exc:
        raise RuntimeError(f"fetch_service.fetch_spotify() failed: {exc}") from exc

    tracks: List[SpotifyTrack] = []
    for item in raw_tracks:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or item.get("name") or "").strip()
        if not title:
            continue

        artist_text = str(item.get("artist") or "").strip()
        artists = [part.strip() for part in ARTIST_SPLIT_RE.split(artist_text) if part.strip()]

        tracks.append(
            SpotifyTrack(
                title=title,
                artists=artists,
                uri=str(item.get("uri") or "").strip(),
                added_at=str(item.get("added_at") or ""),
            )
        )

    if oldest_first:
        tracks.reverse()
    return tracks


def load_liked_songs_from_json(json_path: str, oldest_first: bool = False) -> List[SpotifyTrack]:
    try:
        with open(json_path, "r", encoding="utf-8") as file_handle:
            payload = json.load(file_handle)
    except FileNotFoundError as exc:
        raise RuntimeError(f"Liked songs file not found: {json_path}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON in liked songs file: {json_path}") from exc

    if not isinstance(payload, list):
        raise RuntimeError(f"Expected a list of songs in {json_path}")

    tracks: List[SpotifyTrack] = []
    for item in payload:
        if not isinstance(item, dict):
            continue

        title = str(item.get("title") or item.get("name") or "").strip()
        if not title:
            continue

        artists_field = item.get("artists")
        if isinstance(artists_field, list):
            artists = [str(name).strip() for name in artists_field if str(name).strip()]
        else:
            artist_text = str(item.get("artist") or "").strip()
            artists = [part.strip() for part in ARTIST_SPLIT_RE.split(artist_text) if part.strip()]

        tracks.append(
            SpotifyTrack(
                title=title,
                artists=artists,
                uri=str(item.get("uri") or "").strip(),
                added_at=str(item.get("added_at") or ""),
            )
        )

    if oldest_first:
        tracks.reverse()
    return tracks


def resolve_jellyfin_user_id(client: JellyfinClient, env_user_id: Optional[str]) -> str:
    if env_user_id:
        return env_user_id
    current_user = client.request("GET", "/Users/Me")
    user_id = current_user.get("Id", "").strip()
    if not user_id:
        raise RuntimeError("Unable to resolve Jellyfin user id. Set JELLYFIN_USER_ID.")
    return user_id


def fetch_jellyfin_audio_tracks(client: JellyfinClient, user_id: str) -> List[JellyfinTrack]:
    tracks: List[JellyfinTrack] = []
    start_index = 0
    limit = 200

    while True:
        payload = client.request(
            "GET",
            f"/Users/{user_id}/Items",
            params={
                "Recursive": "true",
                "IncludeItemTypes": "Audio",
                "Fields": "Artists,AlbumArtist",
                "StartIndex": start_index,
                "Limit": limit,
            },
        )
        page_items = payload.get("Items", [])
        if not page_items:
            break

        for item in page_items:
            item_id = (item.get("Id") or "").strip()
            title = (item.get("Name") or "").strip()
            if not item_id or not title:
                continue

            raw_artists: List[str] = []
            artists = item.get("Artists")
            if isinstance(artists, list):
                raw_artists.extend(
                    name.strip() for name in artists if isinstance(name, str) and name.strip()
                )

            album_artist = item.get("AlbumArtist")
            if isinstance(album_artist, str) and album_artist.strip():
                raw_artists.append(album_artist.strip())

            tracks.append(
                JellyfinTrack(
                    item_id=item_id,
                    title=title,
                    normalized_title=normalize_text(title),
                    artist_aliases=build_artist_aliases(raw_artists),
                )
            )

        start_index += len(page_items)
        total_count = payload.get("TotalRecordCount")
        if isinstance(total_count, int) and start_index >= total_count:
            break
        if len(page_items) < limit and not isinstance(total_count, int):
            break

    return tracks


def build_jellyfin_title_index(jellyfin_tracks: Sequence[JellyfinTrack]) -> Dict[str, List[JellyfinTrack]]:
    index: Dict[str, List[JellyfinTrack]] = {}
    for track in jellyfin_tracks:
        if not track.normalized_title:
            continue
        index.setdefault(track.normalized_title, []).append(track)
    return index


def pick_best_jellyfin_match(
    spotify_track: SpotifyTrack,
    title_candidates: Sequence[JellyfinTrack],
) -> Optional[JellyfinTrack]:
    if not title_candidates:
        return None

    spotify_aliases = spotify_track.artist_aliases
    if spotify_aliases:
        ranked: List[tuple[int, JellyfinTrack]] = []
        for candidate in title_candidates:
            overlap = len(spotify_aliases.intersection(candidate.artist_aliases))
            if overlap > 0:
                ranked.append((overlap, candidate))
        if ranked:
            ranked.sort(key=lambda item: item[0], reverse=True)
            return ranked[0][1]

    if len(title_candidates) == 1:
        return title_candidates[0]

    return None


def extract_playlist_id(payload: Dict[str, Any]) -> Optional[str]:
    for key in ("Id", "PlaylistId", "ResultingPlaylistId"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()

    playlist_obj = payload.get("Playlist")
    if isinstance(playlist_obj, dict):
        playlist_id = playlist_obj.get("Id")
        if isinstance(playlist_id, str) and playlist_id.strip():
            return playlist_id.strip()

    return None


def create_jellyfin_playlist(
    client: JellyfinClient,
    user_id: str,
    playlist_name: str,
    seed_item_ids: Optional[Sequence[str]] = None,
) -> str:
    params: Dict[str, str] = {
        "Name": playlist_name,
        "UserId": user_id,
        "MediaType": "Audio",
    }
    if seed_item_ids:
        params["Ids"] = ",".join(seed_item_ids)

    payload = client.request("POST", "/Playlists", params=params)
    playlist_id = extract_playlist_id(payload)
    if not playlist_id:
        raise RuntimeError(f"Playlist was created but no playlist id was returned. Response: {payload}")
    return playlist_id


def add_playlist_item(client: JellyfinClient, user_id: str, playlist_id: str, item_id: str) -> None:
    client.request(
        "POST",
        f"/Playlists/{playlist_id}/Items",
        params={
            "UserId": user_id,
            "Ids": item_id,
        },
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Create a Jellyfin playlist that follows Spotify liked-song order. "
            "Missing Jellyfin tracks are skipped."
        )
    )
    parser.add_argument(
        "--source",
        choices=("json", "spotify"),
        default="spotify",
        help=(
            "Where liked-song order comes from. "
            "'spotify' reuses fetch_service.fetch_spotify(); "
            "'json' reads liked_songs.json."
        ),
    )
    parser.add_argument(
        "--liked-json",
        default="liked_songs.json",
        help="Path to liked songs JSON (used when --source json).",
    )
    parser.add_argument(
        "--playlist-name",
        default="Spotify Liked Songs",
        help="Target playlist name in Jellyfin.",
    )
    parser.add_argument(
        "--oldest-first",
        action="store_true",
        help="Reverse Spotify order so the oldest liked songs are added first.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be matched without creating a Jellyfin playlist.",
    )
    return parser.parse_args()


def main() -> int:
    load_dotenv()
    args = parse_args()

    try:
        jellyfin_url = require_env_var("JELLYFIN_URL")
        jellyfin_api_key = require_env_var("JELLYFIN_API_KEY")
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        return 1

    jellyfin_user_id_env = os.getenv("JELLYFIN_USER_ID", "").strip() or None
    verify_ssl = parse_bool(os.getenv("JELLYFIN_VERIFY_SSL"), default=True)

    if args.source == "spotify":
        try:
            spotify_tracks = load_liked_songs_from_fetch_service(oldest_first=args.oldest_first)
        except Exception as exc:
            print(f"Spotify authentication failed: {exc}")
            return 1

        print("Loaded Spotify liked songs using fetch_service.")
        print(f"Spotify liked songs fetched: {len(spotify_tracks)}")
    else:
        print(f"Loading liked songs from JSON: {args.liked_json}")
        try:
            spotify_tracks = load_liked_songs_from_json(args.liked_json, oldest_first=args.oldest_first)
        except Exception as exc:
            print(f"Failed to load liked songs JSON: {exc}")
            return 1
        print(f"Liked songs loaded from JSON: {len(spotify_tracks)}")

    jellyfin_client = JellyfinClient(
        base_url=jellyfin_url,
        api_key=jellyfin_api_key,
        verify_ssl=verify_ssl,
    )

    try:
        jellyfin_user_id = resolve_jellyfin_user_id(jellyfin_client, jellyfin_user_id_env)
    except Exception as exc:
        print(f"Jellyfin authentication failed: {exc}")
        return 1

    print("Loading Jellyfin audio items...")
    jellyfin_tracks = fetch_jellyfin_audio_tracks(jellyfin_client, jellyfin_user_id)
    print(f"Jellyfin audio items fetched: {len(jellyfin_tracks)}")

    title_index = build_jellyfin_title_index(jellyfin_tracks)

    matched_pairs: List[tuple[SpotifyTrack, JellyfinTrack]] = []
    missing_tracks: List[SpotifyTrack] = []

    for spotify_track in spotify_tracks:
        candidates = title_index.get(spotify_track.normalized_title, [])
        match = pick_best_jellyfin_match(spotify_track, candidates)
        if match:
            matched_pairs.append((spotify_track, match))
        else:
            missing_tracks.append(spotify_track)

    print(f"Matched tracks: {len(matched_pairs)}")
    print(f"Missing tracks: {len(missing_tracks)}")

    if missing_tracks:
        preview_count = min(10, len(missing_tracks))
        print(f"Missing preview ({preview_count}):")
        for missing in missing_tracks[:preview_count]:
            artists_label = ", ".join(missing.artists) if missing.artists else "Unknown Artist"
            print(f"  - {missing.title} | {artists_label}")

    if args.dry_run:
        print("Dry run enabled. No playlist created.")
        return 0

    seed_count = 0
    try:
        playlist_id = create_jellyfin_playlist(
            client=jellyfin_client,
            user_id=jellyfin_user_id,
            playlist_name=args.playlist_name,
            seed_item_ids=None,
        )
    except Exception as exc:
        if matched_pairs:
            print(
                "Empty playlist creation failed; retrying with a first track seed. "
                f"Reason: {exc}"
            )
            first_item_id = matched_pairs[0][1].item_id
            playlist_id = create_jellyfin_playlist(
                client=jellyfin_client,
                user_id=jellyfin_user_id,
                playlist_name=args.playlist_name,
                seed_item_ids=[first_item_id],
            )
            seed_count = 1
        else:
            print(f"Playlist creation failed: {exc}")
            return 1

    print(f"Created Jellyfin playlist '{args.playlist_name}' (id: {playlist_id})")

    add_failures = 0
    total_to_add = len(matched_pairs)
    for index, (_, jellyfin_track) in enumerate(matched_pairs[seed_count:], start=seed_count + 1):
        try:
            add_playlist_item(
                client=jellyfin_client,
                user_id=jellyfin_user_id,
                playlist_id=playlist_id,
                item_id=jellyfin_track.item_id,
            )
        except Exception as exc:
            add_failures += 1
            print(f"Failed to add track {index}/{total_to_add} ({jellyfin_track.title}): {exc}")
            continue

        if index % 50 == 0 or index == total_to_add:
            print(f"Added {index}/{total_to_add} tracks to playlist...")

    print("Sync complete.")
    print(f"Playlist name: {args.playlist_name}")
    print(f"Spotify tracks scanned: {len(spotify_tracks)}")
    print(f"Jellyfin tracks added: {total_to_add - add_failures}")
    print(f"Tracks skipped (not found): {len(missing_tracks)}")
    if add_failures:
        print(f"Tracks failed to add due to API errors: {add_failures}")

    return 0


if __name__ == "__main__":
    sys.exit(main())

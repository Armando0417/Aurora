"""
Odyssey GUI for manual Spotify-to-local archival workflow.

Workflow:
1. Load liked songs from Spotify.
2. Click a song to copy "title artist" to clipboard.
3. Paste your manually found YouTube link for that song.
4. App downloads the audio.
5. App applies Spotify metadata and moves file to output folder.
"""

from __future__ import annotations

import queue
import re
import shutil
import threading
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import spotipy
import tkinter as tk
import yt_dlp
from dotenv import load_dotenv
from mutagen import File as MutagenFile
from mutagen.easyid3 import EasyID3
from mutagen.id3 import ID3NoHeaderError
from mutagen.mp3 import MP3
from rapidfuzz import fuzz
from spotipy.oauth2 import SpotifyOAuth
from tkinter import filedialog, messagebox, ttk


FUZZY_MATCH_THRESHOLD = 50.0


class ConfigError(RuntimeError):
    """Raised when required local configuration is missing."""


@dataclass
class SongRecord:
    row_id: str
    track_id: Optional[str]
    uri: str
    title: str
    artists: str
    album: str
    added_at: str
    youtube_url: str = ""
    download_path: Optional[Path] = None
    output_path: Optional[Path] = None
    status: str = "pending"


def sanitize_filename_component(text: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", text).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned or "untitled"


def build_spotify_client() -> spotipy.Spotify:
    load_dotenv()
    client_id = os.getenv("SPOTIPY_CLIENT_ID")
    client_secret = os.getenv("SPOTIPY_CLIENT_SECRET")
    redirect_uri = os.getenv("SPOTIPY_REDIRECT_URI")

    missing = [
        key
        for key, value in [
            ("SPOTIPY_CLIENT_ID", client_id),
            ("SPOTIPY_CLIENT_SECRET", client_secret),
            ("SPOTIPY_REDIRECT_URI", redirect_uri),
        ]
        if not value
    ]
    if missing:
        raise ConfigError(f"Missing environment variables: {', '.join(missing)}")

    auth = SpotifyOAuth(
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=redirect_uri,
        scope="user-library-read",
        show_dialog=True,
        cache_path=".spotify_odyssey_cache",
    )
    return spotipy.Spotify(auth_manager=auth)


def fetch_liked_songs(sp: spotipy.Spotify) -> List[SongRecord]:
    songs: List[SongRecord] = []
    results = sp.current_user_saved_tracks(limit=50)
    index = 0

    while results:
        for item in results.get("items", []):
            track = item.get("track") or {}
            artists = ", ".join(
                artist.get("name", "")
                for artist in track.get("artists", [])
                if artist.get("name")
            ) or "Unknown Artist"
            title = track.get("name") or "Unknown Title"
            album = (track.get("album") or {}).get("name") or "Unknown Album"
            track_id = track.get("id")
            uri = track.get("uri") or ""

            row_id = f"song-{index}"
            songs.append(
                SongRecord(
                    row_id=row_id,
                    track_id=track_id,
                    uri=uri,
                    title=title,
                    artists=artists,
                    album=album,
                    added_at=item.get("added_at", ""),
                )
            )
            index += 1

        if results.get("next"):
            results = sp.next(results)
        else:
            results = None

    return songs


def _coalesce_video_info(info: dict) -> dict:
    entries = info.get("entries")
    if not entries:
        return info

    for entry in entries:
        if entry:
            return entry
    raise RuntimeError("No downloadable media found in the provided URL.")


def _resolve_downloaded_path(info: dict, ydl: yt_dlp.YoutubeDL) -> Path:
    requested_downloads = info.get("requested_downloads") or []
    for item in requested_downloads:
        filepath = item.get("filepath")
        if filepath:
            return Path(filepath)

    filename = info.get("_filename")
    if filename:
        return Path(filename)

    return Path(ydl.prepare_filename(info))


def _probe_source_codec(url: str) -> Optional[str]:
    """Probe the best audio stream to determine its codec before downloading.

    Returns the codec name (e.g. 'opus', 'aac', 'mp3', 'vorbis') or None if
    probing fails.  This lets us decide whether to remux (stream-copy) or
    re-encode *before* we pull any bytes.
    """
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as ydl:
            info = ydl.extract_info(url, download=False)
            info = _coalesce_video_info(info)

            # yt-dlp populates 'acodec' on the selected format when we use
            # format selection.  Walk requested_formats first (merge cases),
            # then fall back to top-level acodec.
            for fmt in info.get("requested_formats") or []:
                acodec = (fmt.get("acodec") or "").lower()
                if acodec and acodec != "none":
                    return acodec

            acodec = (info.get("acodec") or "").lower()
            if acodec and acodec != "none":
                return acodec

            # Last resort: scan the formats list for the best audio entry.
            for fmt in reversed(info.get("formats") or []):
                if fmt.get("vcodec") in (None, "none") and fmt.get("acodec"):
                    return fmt["acodec"].lower()
    except Exception:
        pass
    return None


# Codecs that can be remuxed (stream-copied) without quality loss into a
# Matroska/WebM or native container.
_REMUX_SAFE_CODECS = {"opus", "aac", "mp3", "flac", "vorbis", "alac"}

# Map source codec → preferred container extension when remuxing.
_CODEC_TO_EXT = {
    "opus": ".opus",
    "vorbis": ".ogg",
    "aac": ".m4a",
    "mp3": ".mp3",
    "flac": ".flac",
    "alac": ".m4a",
}


def download_audio_from_youtube(url: str, download_dir: Path) -> Path:
    """Download the best audio stream from a YouTube URL.

    Strategy (in priority order):
      1. **Remux (stream-copy)** — if the source codec is one we can safely
         remux, we pull the stream and just change the container.  Zero
         transcoding, zero quality loss.  This is the ideal path and covers
         the vast majority of YouTube content (Opus 128-160 kbps).
      2. **Passthrough** — if probing fails, download whatever yt-dlp picks as
         ``bestaudio`` with no postprocessors at all.  This keeps the file in
         its original container/codec.  Still zero re-encoding.
      3. **Re-encode (last resort)** — only if the above paths somehow produce
         an unplayable file could we add a re-encode step, but this path is
         intentionally *not* automated so we can investigate rather than
         silently degrade quality.
    """
    download_dir.mkdir(parents=True, exist_ok=True)

    source_codec = _probe_source_codec(url)

    if source_codec and source_codec in _REMUX_SAFE_CODECS:
        # ── Path 1: Remux (stream-copy) ──────────────────────────────
        target_ext = _CODEC_TO_EXT.get(source_codec, ".mka")
        ydl_opts = {
            "format": "bestaudio/best",
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "outtmpl": str(download_dir / f"%(id)s{target_ext}"),
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": source_codec if source_codec != "aac" else "m4a",
                "nopostoverwrites": False,
            }],
            # Tell ffmpeg to stream-copy instead of re-encoding.
            "postprocessor_args": {"ffmpeg": ["-c:a", "copy"]},
        }
    else:
        # ── Path 2: Passthrough (no postprocessors) ──────────────────
        # No FFmpegExtractAudio at all — keep whatever container/codec
        # yt-dlp downloads natively.  This avoids any accidental transcode.
        ydl_opts = {
            "format": "bestaudio/best",
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "outtmpl": str(download_dir / "%(id)s.%(ext)s"),
        }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        info = _coalesce_video_info(info)
        downloaded_file = _resolve_downloaded_path(info, ydl)

    if downloaded_file.exists():
        return downloaded_file

    # Fallback for edge cases where downloader rewrites the target path.
    video_id = info.get("id")
    if video_id:
        candidates = sorted(
            download_dir.glob(f"*{video_id}*"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if candidates:
            return candidates[0]

    raise RuntimeError("Download completed but local file path could not be resolved.")


def _write_mp3_tags(file_path: Path, tags: Dict[str, List[str]]) -> None:
    try:
        audio = EasyID3(file_path)
    except ID3NoHeaderError:
        mp3 = MP3(file_path, ID3=EasyID3)
        mp3.add_tags()
        mp3.save()
        audio = EasyID3(file_path)

    for key, value in tags.items():
        audio[key] = value
    audio.save()


def apply_spotify_metadata(file_path: Path, track_meta: dict) -> None:
    artist_names = ", ".join(
        artist.get("name", "")
        for artist in track_meta.get("artists", [])
        if artist.get("name")
    )
    album = track_meta.get("album") or {}

    tags: Dict[str, List[str]] = {
        "title": [track_meta.get("name") or "Unknown Title"],
        "artist": [artist_names or "Unknown Artist"],
        "album": [album.get("name") or "Unknown Album"],
    }

    release_date = album.get("release_date")
    if release_date:
        tags["date"] = [str(release_date)[:4]]

    track_number = track_meta.get("track_number")
    total_tracks = album.get("total_tracks")
    if track_number:
        if total_tracks:
            tags["tracknumber"] = [f"{track_number}/{total_tracks}"]
        else:
            tags["tracknumber"] = [str(track_number)]

    disc_number = track_meta.get("disc_number")
    if disc_number:
        tags["discnumber"] = [str(disc_number)]

    if file_path.suffix.lower() == ".mp3":
        _write_mp3_tags(file_path, tags)
        return

    audio = MutagenFile(file_path, easy=True)
    if audio is None:
        raise RuntimeError(f"Unsupported or unreadable audio file: {file_path}")

    for key, value in tags.items():
        try:
            audio[key] = value
        except Exception:
            continue
    audio.save()


def build_output_path(output_dir: Path, artists: str, title: str, suffix: str) -> Path:
    artist = sanitize_filename_component(artists)
    title = sanitize_filename_component(title)
    ext = suffix.lower()
    candidate = output_dir / f"{artist} - {title}{ext}"
    index = 1
    while candidate.exists():
        candidate = output_dir / f"{artist} - {title} ({index}){ext}"
        index += 1
    return candidate


class OdysseyApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Odyssey")
        self.root.geometry("1200x760")

        self.spotify_client: Optional[spotipy.Spotify] = None
        self.songs: List[SongRecord] = []
        self.song_map: Dict[str, SongRecord] = {}
        self.selected_row_id: Optional[str] = None
        self.worker_queue: "queue.Queue[tuple]" = queue.Queue()
        self.process_queue: "queue.Queue[tuple]" = queue.Queue()
        self.loading = False
        self.processing = False

        self.output_dir_var = tk.StringVar(value=str(Path("E:/Records/Manual_dl").resolve()))
        self.status_var = tk.StringVar(value="Ready.")
        self.selected_song_var = tk.StringVar(value="No song selected.")
        self.clipboard_var = tk.StringVar(value="Select a song to copy search text.")
        self.youtube_link_var = tk.StringVar()
        self.download_file_var = tk.StringVar()
        self.song_filter_var = tk.StringVar()
        self.song_filter_var.trace_add("write", self._on_song_filter_changed)

        self.load_button: ttk.Button
        self.song_tree: ttk.Treeview
        self.process_button: ttk.Button
        self._build_ui()

    def _build_ui(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)

        header = ttk.Frame(self.root, padding=(10, 10, 10, 8))
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(2, weight=1)

        self.load_button = ttk.Button(header, text="Load Liked Songs", command=self.load_liked_songs)
        self.load_button.grid(row=0, column=0, padx=(0, 10))

        ttk.Label(header, text="Output folder:").grid(row=0, column=1, sticky="w")
        ttk.Entry(header, textvariable=self.output_dir_var).grid(row=0, column=2, sticky="ew", padx=8)
        ttk.Button(header, text="Browse", command=self.browse_output_dir).grid(row=0, column=3)

        body = ttk.Panedwindow(self.root, orient=tk.HORIZONTAL)
        body.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))

        list_panel = ttk.Frame(body)
        list_panel.columnconfigure(0, weight=1)
        list_panel.rowconfigure(1, weight=1)

        search_bar = ttk.Frame(list_panel)
        search_bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        search_bar.columnconfigure(1, weight=1)
        ttk.Label(search_bar, text="Find song:").grid(row=0, column=0, sticky="w")
        song_filter_entry = ttk.Entry(search_bar, textvariable=self.song_filter_var)
        song_filter_entry.grid(row=0, column=1, sticky="ew", padx=6)
        song_filter_entry.bind("<Escape>", lambda _event: self.song_filter_var.set(""))
        ttk.Button(search_bar, text="Clear", command=lambda: self.song_filter_var.set("")).grid(
            row=0, column=2, sticky="e"
        )

        columns = ("title", "artist", "album", "status")
        self.song_tree = ttk.Treeview(list_panel, columns=columns, show="headings", selectmode="browse")
        self.song_tree.heading("title", text="Title")
        self.song_tree.heading("artist", text="Artist")
        self.song_tree.heading("album", text="Album")
        self.song_tree.heading("status", text="Status")
        self.song_tree.column("title", width=300, anchor="w")
        self.song_tree.column("artist", width=230, anchor="w")
        self.song_tree.column("album", width=220, anchor="w")
        self.song_tree.column("status", width=150, anchor="w")
        self.song_tree.grid(row=1, column=0, sticky="nsew")
        self.song_tree.bind("<<TreeviewSelect>>", self.on_song_selected)

        song_scroll = ttk.Scrollbar(list_panel, orient="vertical", command=self.song_tree.yview)
        song_scroll.grid(row=1, column=1, sticky="ns")
        self.song_tree.configure(yscrollcommand=song_scroll.set)
        body.add(list_panel, weight=3)

        details = ttk.Frame(body, padding=10)
        details.columnconfigure(1, weight=1)
        body.add(details, weight=2)

        ttk.Label(details, text="Selected song:").grid(row=0, column=0, sticky="w", pady=(0, 4))
        ttk.Label(details, textvariable=self.selected_song_var, wraplength=360).grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(0, 8)
        )
        ttk.Label(details, textvariable=self.clipboard_var, wraplength=360).grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(0, 14)
        )

        ttk.Label(details, text="YouTube link:").grid(row=3, column=0, sticky="w")
        ttk.Entry(details, textvariable=self.youtube_link_var).grid(row=3, column=1, columnspan=2, sticky="ew", padx=6)

        ttk.Label(details, text="Downloaded file (auto):").grid(row=4, column=0, sticky="w", pady=(10, 0))
        ttk.Entry(details, textvariable=self.download_file_var, state="readonly").grid(
            row=4, column=1, columnspan=2, sticky="ew", padx=6, pady=(10, 0)
        )

        self.process_button = ttk.Button(details, text="Download + Process Song", command=self.process_selected_song)
        self.process_button.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(16, 6))

        instructions = (
            "1) Select a track to auto-copy search text.\n"
            "2) Paste your YouTube link.\n"
            "3) Click Download + Process Song.\n"
            "4) App downloads, tags metadata, and moves to output."
        )
        ttk.Label(details, text=instructions, wraplength=360).grid(row=6, column=0, columnspan=3, sticky="w")

        ttk.Label(self.root, textvariable=self.status_var, anchor="w", relief=tk.SUNKEN, padding=6).grid(
            row=2, column=0, sticky="ew"
        )

    def browse_output_dir(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.output_dir_var.get() or str(Path.cwd()))
        if chosen:
            self.output_dir_var.set(chosen)
            self.set_status(f"Output folder set to: {chosen}")

    def set_status(self, message: str) -> None:
        self.status_var.set(message)

    def load_liked_songs(self) -> None:
        if self.loading:
            return
        self.loading = True
        self.load_button.configure(state=tk.DISABLED)
        self.set_status("Authenticating and loading liked songs...")
        threading.Thread(target=self._load_liked_songs_worker, daemon=True).start()
        self.root.after(120, self._poll_load_worker)

    def _load_liked_songs_worker(self) -> None:
        try:
            spotify_client = build_spotify_client()
            songs = fetch_liked_songs(spotify_client)
            self.worker_queue.put(("ok", spotify_client, songs))
        except Exception as exc:
            self.worker_queue.put(("error", exc, None))

    def _poll_load_worker(self) -> None:
        try:
            result = self.worker_queue.get_nowait()
        except queue.Empty:
            self.root.after(120, self._poll_load_worker)
            return

        status = result[0]
        if status == "ok":
            self.spotify_client = result[1]
            self.songs = result[2]
            self.song_map = {song.row_id: song for song in self.songs}
            self._populate_song_tree()
            self.set_status(f"Loaded {len(self.songs)} liked songs.")
        else:
            err = result[1]
            self.set_status("Failed to load liked songs.")
            messagebox.showerror("Spotify Load Error", str(err))

        self.loading = False
        self.load_button.configure(state=tk.NORMAL)

    def _normalize_filter_text(self, text: str) -> str:
        normalized = re.sub(r"[^\w\s]", " ", text.lower())
        normalized = re.sub(r"\s+", " ", normalized).strip()
        return normalized

    def _song_match_score(self, song: SongRecord, query: str) -> float:
        haystack = self._normalize_filter_text(f"{song.title} {song.artists} {song.album}")
        if not haystack:
            return 0.0

        token_set = fuzz.token_set_ratio(query, haystack)
        partial = fuzz.partial_ratio(query, haystack)
        ratio = fuzz.ratio(query, haystack)
        score = max(token_set, (partial * 0.55) + (token_set * 0.35) + (ratio * 0.10))

        if query in haystack:
            score += 20.0

        return min(score, 120.0)

    def _get_filtered_songs(self) -> List[SongRecord]:
        query = self._normalize_filter_text(self.song_filter_var.get())
        if not query:
            return list(self.songs)

        scored: List[tuple[float, SongRecord]] = []
        for song in self.songs:
            score = self._song_match_score(song, query)
            if score >= FUZZY_MATCH_THRESHOLD:
                scored.append((score, song))

        scored.sort(key=lambda item: (-item[0], item[1].title.lower(), item[1].artists.lower()))
        return [song for _, song in scored]

    def _persist_current_youtube_link(self) -> None:
        if self.selected_row_id and self.selected_row_id in self.song_map:
            previous_link = self.youtube_link_var.get().strip()
            if previous_link:
                self.song_map[self.selected_row_id].youtube_url = previous_link

    def _on_song_filter_changed(self, *_args: str) -> None:
        if not self.songs:
            return

        self._persist_current_youtube_link()
        self._populate_song_tree(preserve_selection=True)

    def _populate_song_tree(self, preserve_selection: bool = False) -> None:
        previous_selection = self.selected_row_id if preserve_selection else None

        for item_id in self.song_tree.get_children():
            self.song_tree.delete(item_id)

        for song in self._get_filtered_songs():
            self.song_tree.insert(
                "",
                "end",
                iid=song.row_id,
                values=(song.title, song.artists, song.album, song.status),
            )

        if previous_selection and self.song_tree.exists(previous_selection):
            self.song_tree.selection_set(previous_selection)
            self.song_tree.focus(previous_selection)
            self.song_tree.see(previous_selection)
            return

        self.selected_row_id = None
        self.selected_song_var.set("No song selected.")
        self.clipboard_var.set("Select a song to copy search text.")
        self.youtube_link_var.set("")
        self.download_file_var.set("")

    def _get_selected_song(self) -> Optional[SongRecord]:
        if not self.selected_row_id:
            return None
        return self.song_map.get(self.selected_row_id)

    def _refresh_song_row(self, song: SongRecord) -> None:
        if self.song_tree.exists(song.row_id):
            self.song_tree.item(song.row_id, values=(song.title, song.artists, song.album, song.status))

    def on_song_selected(self, _event: tk.Event) -> None:
        selection = self.song_tree.selection()
        if not selection:
            return

        self._persist_current_youtube_link()

        row_id = selection[0]
        song = self.song_map.get(row_id)
        if not song:
            return

        self.selected_row_id = row_id
        self.selected_song_var.set(f"{song.title} - {song.artists}")
        self.youtube_link_var.set(song.youtube_url)
        self.download_file_var.set(str(song.download_path) if song.download_path else "")

        clipboard_text = f"{song.title} {song.artists}"
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(clipboard_text)
            self.root.update()
            self.clipboard_var.set(f'Copied to clipboard: "{clipboard_text}"')
        except tk.TclError:
            self.clipboard_var.set(f'Clipboard unavailable. Search text: "{clipboard_text}"')

        if song.status == "pending":
            song.status = "query copied"
            self._refresh_song_row(song)
        self.set_status(f"Selected: {song.title}")

    def process_selected_song(self) -> None:
        if self.processing:
            return

        song = self._get_selected_song()
        if not song:
            messagebox.showwarning("No Song Selected", "Select a song first.")
            return
        if not self.spotify_client:
            messagebox.showwarning("Not Connected", "Load songs from Spotify first.")
            return

        link = self.youtube_link_var.get().strip() or song.youtube_url.strip()
        if not link:
            messagebox.showwarning("Missing Link", "Paste a YouTube link for the selected song.")
            return
        song.youtube_url = link

        output_text = self.output_dir_var.get().strip()
        if not output_text:
            messagebox.showwarning("Missing Output Folder", "Choose an output folder first.")
            return

        output_dir = Path(output_text)
        output_dir.mkdir(parents=True, exist_ok=True)

        track_ref = song.track_id or song.uri
        if not track_ref:
            messagebox.showerror("Spotify Track Error", "Selected song has no Spotify ID/URI.")
            return

        song.status = "downloading"
        self._refresh_song_row(song)
        self.processing = True
        self.process_button.configure(state=tk.DISABLED)
        self.set_status(f"Downloading and processing: {song.title}")
        self.download_file_var.set("")

        threading.Thread(
            target=self._process_song_worker,
            args=(song.row_id, track_ref, link, output_dir),
            daemon=True,
        ).start()
        self.root.after(120, self._poll_process_worker)

    def _process_song_worker(
        self,
        row_id: str,
        track_ref: str,
        youtube_url: str,
        output_dir: Path,
    ) -> None:
        try:
            if not self.spotify_client:
                raise RuntimeError("Spotify client not available.")

            track_meta = self.spotify_client.track(track_ref)
            title = track_meta.get("name") or "Unknown Title"
            artists = ", ".join(
                artist.get("name", "")
                for artist in track_meta.get("artists", [])
                if artist.get("name")
            ) or "Unknown Artist"

            temp_download_dir = (Path.cwd() / ".odyssey_downloads").resolve()
            downloaded_file = download_audio_from_youtube(youtube_url, temp_download_dir)
            apply_spotify_metadata(downloaded_file, track_meta)

            destination = build_output_path(output_dir, artists, title, downloaded_file.suffix)
            shutil.move(str(downloaded_file), str(destination))

            self.process_queue.put(("ok", row_id, destination, title, artists))
        except Exception as exc:
            self.process_queue.put(("error", row_id, exc))

    def _poll_process_worker(self) -> None:
        try:
            result = self.process_queue.get_nowait()
        except queue.Empty:
            self.root.after(120, self._poll_process_worker)
            return

        status = result[0]
        row_id = result[1]
        song = self.song_map.get(row_id)

        if status == "ok":
            destination: Path = result[2]
            title: str = result[3]
            artists: str = result[4]

            if song:
                song.title = title
                song.artists = artists
                song.download_path = destination
                song.output_path = destination
                song.status = "complete"
                self._refresh_song_row(song)
            if self.selected_row_id == row_id:
                self.selected_song_var.set(f"{title} - {artists}")
                self.download_file_var.set(str(destination))

            self.set_status(f"Complete: {destination.name}")
            messagebox.showinfo("Success", f"Downloaded, tagged, and moved to:\n{destination}")
        else:
            exc = result[2]
            if song:
                song.status = f"error ({type(exc).__name__})"
                self._refresh_song_row(song)
            self.set_status("Processing failed.")
            messagebox.showerror("Processing Error", str(exc))

        self.processing = False
        self.process_button.configure(state=tk.NORMAL)


def main() -> None:
    root = tk.Tk()
    OdysseyApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
"""AURORA::CAPTURE - Spotify audio capture pipeline for Voyager Records."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import spotipy
from dotenv import load_dotenv
from spotipy.exceptions import SpotifyException
from spotipy.oauth2 import SpotifyOAuth

import capture_config as config
from odyssey import apply_spotify_metadata, build_output_path, sanitize_filename_component


class ConfigError(RuntimeError):
    """Raised when required local configuration is missing."""


@dataclass
class PlaybackSnapshot:
    track_id: str
    title: str
    artists: str
    duration_ms: int
    progress_ms: int
    is_playing: bool
    track_meta: dict[str, Any]


@dataclass
class PollResult:
    status: str
    snapshot: Optional[PlaybackSnapshot] = None


@dataclass
class ActiveRecording:
    track_id: str
    title: str
    artists: str
    duration_ms: int
    remaining_ms: int
    track_meta: dict[str, Any]
    temp_wav_path: Path
    trimmed_wav_path: Path
    temp_mp3_path: Path
    process: subprocess.Popen
    timer: threading.Timer
    started_at: str


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_spotify_client() -> spotipy.Spotify:
    """Builds a Spotify client using the project's .env credentials."""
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
        scope=config.SPOTIFY_SCOPE,
        show_dialog=True,
        cache_path=config.SPOTIFY_CACHE_PATH,
    )
    return spotipy.Spotify(auth_manager=auth)


class AuroraCaptureService:
    """Coordinates polling Spotify, recording audio, and writing processed files."""

    def __init__(self) -> None:
        self.output_folder = Path(config.OUTPUT_FOLDER)
        self.poll_interval_seconds = config.POLL_INTERVAL_SECONDS
        self.paused_poll_interval_seconds = config.PAUSED_POLL_INTERVAL_SECONDS
        self.pause_flag_path = Path(config.PAUSE_FLAG_PATH)
        self.log_path = Path(config.LOG_PATH)
        self.temp_wav_base_path = Path(config.TEMP_WAV_PATH)

        self.state_lock = threading.Lock()
        self.log_lock = threading.Lock()
        self.stop_event = threading.Event()

        self.active_recording: Optional[ActiveRecording] = None
        self.last_detected_track_id: Optional[str] = None
        self.api_backoff_seconds = float(self.poll_interval_seconds)

        self.pause_notice_shown = False
        self.flag_notice_shown = False

        self.spotify = build_spotify_client()
        self.session_log = self._load_or_init_session_log()

    def run(self) -> None:
        self.output_folder.mkdir(parents=True, exist_ok=True)

        print(">> AURORA::CAPTURE [START] Session initialized.")
        print(f">> AURORA::CAPTURE [CONFIG] Output folder: {self.output_folder.resolve()}")
        print(f">> AURORA::CAPTURE [CONFIG] Log file: {self.log_path.resolve()}")

        try:
            while not self.stop_event.is_set():
                poll = self._poll_current_playback()

                if poll.status == "error":
                    continue

                if poll.status in {"inactive", "paused"}:
                    self._handle_inactive_playback(poll.status)
                    time.sleep(self.paused_poll_interval_seconds)
                    continue

                snapshot = poll.snapshot
                if snapshot is None:
                    time.sleep(self.poll_interval_seconds)
                    continue

                if self.pause_notice_shown:
                    print(">> AURORA::CAPTURE [PLAYBACK] Resume detected. Capture monitoring active.")
                    self.pause_notice_shown = False

                if self.last_detected_track_id != snapshot.track_id:
                    self._discard_mismatched_recording(snapshot.track_id)

                    if self.pause_flag_path.exists():
                        if not self.flag_notice_shown:
                            print(">> AURORA::CAPTURE [PAUSE.FLAG] pause.flag detected; waiting before next track.")
                            self.flag_notice_shown = True
                        time.sleep(self.poll_interval_seconds)
                        continue

                    if self.flag_notice_shown:
                        print(">> AURORA::CAPTURE [PAUSE.FLAG] pause.flag removed; resuming capture.")
                        self.flag_notice_shown = False

                    if self._start_recording(snapshot):
                        self.last_detected_track_id = snapshot.track_id

                time.sleep(self.poll_interval_seconds)
        except KeyboardInterrupt:
            print("\n>> AURORA::CAPTURE [STOP] Keyboard interrupt received.")
        finally:
            self.shutdown()

    def shutdown(self) -> None:
        self.stop_event.set()
        self._discard_active_recording(reason="service_shutdown")
        print(">> AURORA::CAPTURE [STOP] Service terminated.")

    def _load_or_init_session_log(self) -> dict[str, Any]:
        default_log = {
            "session_start": utc_now_iso(),
            "completed": [],
            "skipped": [],
            "errors": [],
        }

        if not self.log_path.exists():
            self._write_session_log(default_log)
            return default_log

        try:
            with self.log_path.open("r", encoding="utf-8") as handle:
                existing = json.load(handle)
            if not isinstance(existing, dict):
                raise ValueError("Log root must be an object.")
        except Exception:
            self._write_session_log(default_log)
            return default_log

        existing.setdefault("session_start", utc_now_iso())
        existing.setdefault("completed", [])
        existing.setdefault("skipped", [])
        existing.setdefault("errors", [])
        self._write_session_log(existing)
        return existing

    def _write_session_log(self, payload: dict[str, Any]) -> None:
        temp_path = self.log_path.with_suffix(f"{self.log_path.suffix}.tmp")
        with temp_path.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
        temp_path.replace(self.log_path)

    def _append_log_entry(self, bucket: str, payload: dict[str, Any]) -> None:
        with self.log_lock:
            self.session_log.setdefault(bucket, []).append(payload)
            self._write_session_log(self.session_log)

    def _poll_current_playback(self) -> PollResult:
        try:
            playback = self.spotify.current_playback()
            self.api_backoff_seconds = float(self.poll_interval_seconds)
        except SpotifyException as exc:
            wait_seconds = self._compute_spotify_backoff(exc)
            print(
                f">> AURORA::CAPTURE [API] Spotify error {exc.http_status}; "
                f"backing off for {wait_seconds:.1f}s."
            )
            time.sleep(wait_seconds)
            return PollResult(status="error")
        except Exception as exc:
            wait_seconds = self.api_backoff_seconds
            self.api_backoff_seconds = min(
                self.api_backoff_seconds * 2,
                float(config.MAX_API_BACKOFF_SECONDS),
            )
            print(
                ">> AURORA::CAPTURE [API] Unexpected playback polling error; "
                f"backing off for {wait_seconds:.1f}s. ({exc})"
            )
            time.sleep(wait_seconds)
            return PollResult(status="error")

        snapshot = self._parse_playback(playback)
        if snapshot is None:
            return PollResult(status="inactive")
        if not snapshot.is_playing:
            return PollResult(status="paused", snapshot=snapshot)
        return PollResult(status="playing", snapshot=snapshot)

    def _compute_spotify_backoff(self, exc: SpotifyException) -> float:
        wait_seconds = self.api_backoff_seconds
        if exc.http_status == 429:
            headers = getattr(exc, "headers", None) or {}
            retry_after = headers.get("Retry-After") or headers.get("retry-after")
            if retry_after is not None:
                try:
                    wait_seconds = float(retry_after)
                except ValueError:
                    wait_seconds = self.api_backoff_seconds

        wait_seconds = max(wait_seconds, float(self.poll_interval_seconds))
        self.api_backoff_seconds = min(
            max(wait_seconds * 2, self.api_backoff_seconds * 2),
            float(config.MAX_API_BACKOFF_SECONDS),
        )
        return wait_seconds

    def _parse_playback(self, playback: Optional[dict[str, Any]]) -> Optional[PlaybackSnapshot]:
        if not playback:
            return None

        item = playback.get("item") or {}
        track_id = item.get("id")
        if not track_id:
            return None

        title = item.get("name") or "Unknown Title"
        artists = ", ".join(
            artist.get("name", "")
            for artist in item.get("artists", [])
            if artist.get("name")
        ) or "Unknown Artist"

        duration_ms = int(item.get("duration_ms") or 0)
        progress_ms = int(playback.get("progress_ms") or 0)
        if progress_ms < 0:
            progress_ms = 0
        if duration_ms > 0 and progress_ms > duration_ms:
            progress_ms = duration_ms

        return PlaybackSnapshot(
            track_id=track_id,
            title=title,
            artists=artists,
            duration_ms=duration_ms,
            progress_ms=progress_ms,
            is_playing=bool(playback.get("is_playing")),
            track_meta=item,
        )

    def _handle_inactive_playback(self, reason: str) -> None:
        if not self.pause_notice_shown:
            if reason == "paused":
                print(">> AURORA::CAPTURE [PLAYBACK] Spotify paused. Waiting for resume...")
            else:
                print(">> AURORA::CAPTURE [PLAYBACK] No active playback/device. Waiting...")
            self.pause_notice_shown = True

        self.last_detected_track_id = None
        self._discard_active_recording(reason=f"playback_{reason}")

    def _discard_mismatched_recording(self, current_track_id: str) -> None:
        with self.state_lock:
            active = self.active_recording

        if active and active.track_id != current_track_id:
            self._discard_active_recording(reason="track_transition")

    def _start_recording(self, snapshot: PlaybackSnapshot) -> bool:
        remaining_ms = snapshot.duration_ms - snapshot.progress_ms
        remaining_ms = max(remaining_ms, int(config.MINIMUM_REMAINING_MS))

        temp_wav, trimmed_wav, temp_mp3 = self._build_temp_paths(snapshot.track_id)

        command = [
            config.FFMPEG_BINARY,
            "-y",
            "-f",
            "dshow",
            "-i",
            f"audio={config.VIRTUAL_CABLE_DEVICE}",
            "-ar",
            config.FFMPEG_SAMPLE_RATE,
            "-ac",
            config.FFMPEG_CHANNELS,
            str(temp_wav),
        ]

        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception as exc:
            message = f"Failed to start FFmpeg recorder: {exc}"
            print(f">> AURORA::CAPTURE [ERROR] {message}")
            self._append_log_entry(
                "errors",
                {
                    "recorded_at": utc_now_iso(),
                    "track_id": snapshot.track_id,
                    "title": snapshot.title,
                    "artist": snapshot.artists,
                    "error": message,
                },
            )
            return False

        timer = threading.Timer(
            remaining_ms / 1000.0,
            self._timer_stop_callback,
            args=(snapshot.track_id,),
        )
        recording = ActiveRecording(
            track_id=snapshot.track_id,
            title=snapshot.title,
            artists=snapshot.artists,
            duration_ms=snapshot.duration_ms,
            remaining_ms=remaining_ms,
            track_meta=snapshot.track_meta,
            temp_wav_path=temp_wav,
            trimmed_wav_path=trimmed_wav,
            temp_mp3_path=temp_mp3,
            process=process,
            timer=timer,
            started_at=utc_now_iso(),
        )

        with self.state_lock:
            self.active_recording = recording

        timer.start()
        print(
            f">> AURORA::CAPTURE [TRACK] Recording started: "
            f"{snapshot.artists} - {snapshot.title} ({remaining_ms / 1000.0:.2f}s remaining)"
        )
        return True

    def _timer_stop_callback(self, track_id: str) -> None:
        recording = self._pop_active_recording(expected_track_id=track_id, cancel_timer=False)
        if recording is None:
            return

        self._terminate_ffmpeg(recording.process)
        worker = threading.Thread(
            target=self._process_recording,
            args=(recording,),
            daemon=True,
        )
        worker.start()

    def _discard_active_recording(self, reason: str) -> None:
        recording = self._pop_active_recording(expected_track_id=None, cancel_timer=True)
        if recording is None:
            return

        self._terminate_ffmpeg(recording.process)
        self._cleanup_paths(
            recording.temp_wav_path,
            recording.trimmed_wav_path,
            recording.temp_mp3_path,
        )

        self._append_log_entry(
            "skipped",
            {
                "recorded_at": utc_now_iso(),
                "track_id": recording.track_id,
                "title": recording.title,
                "artist": recording.artists,
                "duration_ms": recording.duration_ms,
                "reason": reason,
            },
        )
        print(
            f">> AURORA::CAPTURE [SKIP] Discarded partial recording: "
            f"{recording.artists} - {recording.title} ({reason})"
        )

    def _pop_active_recording(
        self,
        expected_track_id: Optional[str],
        cancel_timer: bool,
    ) -> Optional[ActiveRecording]:
        with self.state_lock:
            if self.active_recording is None:
                return None

            if expected_track_id and self.active_recording.track_id != expected_track_id:
                return None

            recording = self.active_recording
            self.active_recording = None

        if cancel_timer:
            recording.timer.cancel()
        return recording

    def _terminate_ffmpeg(self, process: subprocess.Popen) -> None:
        if process.poll() is not None:
            return

        try:
            process.send_signal(signal.SIGTERM)
        except Exception:
            process.terminate()

        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)

    def _process_recording(self, recording: ActiveRecording) -> None:
        try:
            if not recording.temp_wav_path.exists():
                raise RuntimeError(f"Temporary WAV missing: {recording.temp_wav_path}")

            silence_filter = (
                "silenceremove="
                f"start_periods=1:start_silence={config.SILENCE_START_DURATION}:"
                f"start_threshold={config.SILENCE_THRESHOLD_DB}:"
                f"stop_periods=1:stop_silence={config.SILENCE_STOP_DURATION}:"
                f"stop_threshold={config.SILENCE_THRESHOLD_DB}"
            )

            self._run_ffmpeg(
                [
                    "-i",
                    str(recording.temp_wav_path),
                    "-af",
                    silence_filter,
                    str(recording.trimmed_wav_path),
                ]
            )

            self._run_ffmpeg(
                [
                    "-i",
                    str(recording.trimmed_wav_path),
                    "-b:a",
                    config.MP3_BITRATE,
                    str(recording.temp_mp3_path),
                ]
            )

            apply_spotify_metadata(recording.temp_mp3_path, recording.track_meta)
            destination = build_output_path(
                self.output_folder,
                recording.artists,
                recording.title,
                ".mp3",
            )
            shutil.move(str(recording.temp_mp3_path), str(destination))

            self._append_log_entry(
                "completed",
                {
                    "recorded_at": utc_now_iso(),
                    "track_id": recording.track_id,
                    "title": recording.title,
                    "artist": recording.artists,
                    "duration_ms": recording.duration_ms,
                    "output_path": str(destination.resolve()),
                },
            )
            print(f">> AURORA::CAPTURE [DONE] {destination.name}")
        except Exception as exc:
            self._append_log_entry(
                "errors",
                {
                    "recorded_at": utc_now_iso(),
                    "track_id": recording.track_id,
                    "title": recording.title,
                    "artist": recording.artists,
                    "error": str(exc),
                    "traceback": traceback.format_exc(limit=10),
                },
            )
            print(
                ">> AURORA::CAPTURE [ERROR] Post-processing failed for "
                f"{recording.artists} - {recording.title}: {exc}"
            )
        finally:
            self._cleanup_paths(
                recording.temp_wav_path,
                recording.trimmed_wav_path,
                recording.temp_mp3_path,
            )

    def _run_ffmpeg(self, args: list[str]) -> None:
        command = [config.FFMPEG_BINARY, "-y", *args]
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            stderr = (result.stderr or "").strip()
            if len(stderr) > 600:
                stderr = stderr[-600:]
            raise RuntimeError(f"FFmpeg failed ({result.returncode}): {stderr}")

    def _build_temp_paths(self, track_id: str) -> tuple[Path, Path, Path]:
        base = self.temp_wav_base_path
        parent = base.parent
        if str(parent) and str(parent) != ".":
            parent.mkdir(parents=True, exist_ok=True)

        wav_suffix = base.suffix or ".wav"
        safe_id = sanitize_filename_component(track_id or "unknown")
        stamp = int(time.time() * 1000)
        stem = f"{base.stem}_{safe_id}_{stamp}"

        temp_wav = parent / f"{stem}{wav_suffix}"
        trimmed_wav = parent / f"{stem}_trimmed{wav_suffix}"
        temp_mp3 = parent / f"{stem}.mp3"
        return temp_wav, trimmed_wav, temp_mp3

    def _cleanup_paths(self, *paths: Path) -> None:
        for path in paths:
            try:
                if path.exists():
                    path.unlink()
            except Exception:
                continue


def main() -> None:
    service = AuroraCaptureService()
    service.run()


if __name__ == "__main__":
    main()

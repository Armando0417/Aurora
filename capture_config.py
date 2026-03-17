"""Configuration for the AURORA::CAPTURE service."""

from __future__ import annotations

OUTPUT_FOLDER = "CAPTURE_OUTPUT/"
POLL_INTERVAL_SECONDS = 2
PAUSED_POLL_INTERVAL_SECONDS = 5

VIRTUAL_CABLE_DEVICE = "CABLE Output (VB-Audio Virtual Cable)"
FFMPEG_BINARY = "ffmpeg"
FFMPEG_SAMPLE_RATE = "44100"
FFMPEG_CHANNELS = "2"

MP3_BITRATE = "320k"

SILENCE_THRESHOLD_DB = "-50dB"
SILENCE_START_DURATION = 0.1
SILENCE_STOP_DURATION = 0.3

TEMP_WAV_PATH = "temp_capture.wav"
LOG_PATH = "capture_log.json"
PAUSE_FLAG_PATH = "pause.flag"

SPOTIFY_CACHE_PATH = ".spotify_aurora_cache"
SPOTIFY_SCOPE = "user-read-playback-state user-read-currently-playing"

MAX_API_BACKOFF_SECONDS = 60
MINIMUM_REMAINING_MS = 1000

"""
═══════════════════════════════════════════════════════════════════════════════
    AURORA::Compare
    Audio Analyzer
═══════════════════════════════════════════════════════════════════════════════

    In a similar fashion to Aurora_dump.py, this script analyzes audio files and 
    outputs a plot containing the RMS (Root Mean Square) of each chunk of audio
    and displays it as a graph of time vs. loudness.
    
    In the case you want to visualize those RMS, use this script instead of 
    Aurora_dump.py.
"""


import sys
from pathlib import Path

import numpy as np
import matplotlib.pyplot as plt
from pydub import AudioSegment


# -----------------------------
# CONFIG
# -----------------------------
# Put your files here.
FILES = [
]

# Manual alignment offsets in seconds.
# Positive = shift RIGHT (starts later on graph)
# Negative = shift LEFT (starts earlier on graph)
ALIGN_OFFSETS = {
    # Format:
    # "FILE PATH": OFFSET AS A FLOAT (Ie decimals)
}

# Window size for RMS loudness calculation.
# Smaller = more detail, noisier graph
# Bigger = smoother graph
WINDOW_MS = 50

# Step between windows.
# Smaller = more points, smoother overlay
HOP_MS = 20

# If True, normalize each song to its own max RMS so shape is easier to compare.
# If False, keep absolute relative loudness between files.
NORMALIZE_PER_TRACK = False


# -----------------------------
# AUDIO HELPERS
# -----------------------------
def load_audio_mono(filepath: str):
    audio = AudioSegment.from_file(filepath)
    audio = audio.set_channels(1)

    samples = np.array(audio.get_array_of_samples(), dtype=np.float32)

    # Normalize by sample width
    max_possible = float(1 << (8 * audio.sample_width - 1))
    samples = samples / max_possible

    return samples, audio.frame_rate


def rms_curve(samples: np.ndarray, sr: int, window_ms: int, hop_ms: int):
    window_size = max(1, int(sr * window_ms / 1000))
    hop_size = max(1, int(sr * hop_ms / 1000))

    rms_values = []
    times = []

    for start in range(0, len(samples) - window_size + 1, hop_size):
        chunk = samples[start:start + window_size]
        rms = np.sqrt(np.mean(chunk ** 2))
        center_time = (start + window_size / 2) / sr

        rms_values.append(rms)
        times.append(center_time)

    return np.array(times), np.array(rms_values)


# -----------------------------
# MAIN
# -----------------------------
def main():
    missing = [f for f in FILES if not Path(f).exists()]
    if missing:
        print("Missing files:")
        for f in missing:
            print(f"  - {f}")
        sys.exit(1)

    plt.figure(figsize=(14, 7))

    for filepath in FILES:
        samples, sr = load_audio_mono(filepath)
        times, loudness = rms_curve(samples, sr, WINDOW_MS, HOP_MS)

        if NORMALIZE_PER_TRACK and loudness.max() > 0:
            loudness = loudness / loudness.max()

        offset = ALIGN_OFFSETS.get(filepath, 0.0)
        times = times + offset

        plt.plot(times, loudness, label=Path(filepath).name)

    plt.title("Song Loudness Comparison")
    plt.xlabel("Time (seconds)")
    plt.ylabel("RMS Loudness")
    plt.legend()
    plt.grid(True, alpha=0.3)
    plt.tight_layout()
    plt.show()


if __name__ == "__main__":
    main()
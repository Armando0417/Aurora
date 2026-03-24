"""
═══════════════════════════════════════════════════════════════════════════════
    AURORA::Dump
    Audio Analyzer
═══════════════════════════════════════════════════════════════════════════════

    This script analyzes audio files and outputs a JSON file containing
    the RMS (Root Mean Square) of each chunk of audio in the file.
    
    It is a simple tool that can be used to quickly analyze how accurate the 
    audio is between the Original Source and the downloaded ones. 
    
    A simple test would include using Aurora_Capture.py to record a song, and then
    downloading the same song using Odyssey.py and comparing their RMS values.
"""


import json
from pathlib import Path

import numpy as np
from pydub import AudioSegment


# Files to analyze
FILES = [
# Add your file paths here (e.g., "CAPTURE_OUTPUT/recorded.mp3", "CAPTURE_OUTPUT/normalized.opus")
]

# Output JSON file 
OUTPUT_JSON = "song_amplitude_map.json"

# Chunk size in milliseconds
CHUNK_MS = 1000


def load_audio_mono(filepath: str):
    audio = AudioSegment.from_file(filepath)
    audio = audio.set_channels(1)

    samples = np.array(audio.get_array_of_samples(), dtype=np.float32)

    max_possible = float(1 << (8 * audio.sample_width - 1))
    samples = samples / max_possible

    return samples, audio.frame_rate


def rms_per_second(samples: np.ndarray, sr: int, chunk_ms: int = 1000):
    chunk_size = int(sr * chunk_ms / 1000)
    results = []

    total_chunks = int(np.ceil(len(samples) / chunk_size))

    for i in range(total_chunks):
        start = i * chunk_size
        end = min(start + chunk_size, len(samples))
        chunk = samples[start:end]

        if len(chunk) == 0:
            continue

        rms = float(np.sqrt(np.mean(chunk ** 2)))
        peak = float(np.max(np.abs(chunk)))

        results.append({
            "second": i,
            "start_time": i * (chunk_ms / 1000),
            "end_time": end / sr,
            "rms": rms,
            "peak": peak,
        })

    return results


def main():
    output = {}

    for filepath in FILES:
        path = Path(filepath)
        if not path.exists():
            print(f"Skipping missing file: {filepath}")
            continue

        print(f"Processing: {filepath}")
        samples, sr = load_audio_mono(filepath)

        output[path.name] = {
            "sample_rate": sr,
            "duration_seconds": len(samples) / sr,
            "chunks": rms_per_second(samples, sr, CHUNK_MS),
        }

    with open(OUTPUT_JSON, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2)

    print(f"Done. Wrote {OUTPUT_JSON}")


if __name__ == "__main__":
    main()
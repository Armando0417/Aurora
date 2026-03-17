from mutagen.easyid3 import EasyID3
from tqdm import tqdm
import os

folder = "E:/Liked Songs"

# Collect all MP3 files first
mp3_files = []
for root, dirs, files in os.walk(folder):
    for file in files:
        if file.lower().endswith(".mp3"):
            mp3_files.append(os.path.join(root, file))

# Process them with a progress bar
for path in tqdm(mp3_files, desc="Updating metadata", unit="file"):
    try:
        audio = EasyID3(path)
        audio["album"] = ["Liked Songs Archive"]
        audio.save()
    except Exception as e:
        tqdm.write(f"Skipping {path} ({e})")

print("\n✅ Process complete! Updated metadata for all files.")

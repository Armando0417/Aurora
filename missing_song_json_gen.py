import os
from dotenv import load_dotenv
import spotipy
from spotipy.oauth2 import SpotifyOAuth

from mutagen.easyid3 import EasyID3
from tqdm import tqdm


# NOTE: Make sure your .env file is set up correctly with your Spotify API keys
load_dotenv()
CLIENT_ID       = os.getenv("SPOTIPY_CLIENT_ID")
CLIENT_SECRET   = os.getenv("SPOTIPY_CLIENT_SECRET")
REDIRECT_URI    = os.getenv("SPOTIPY_REDIRECT_URI")

# Define the permissions (scopes) we need
SCOPE = "user-library-read playlist-modify-public playlist-modify-private"

# --- 2. Authentication (Same as before) ---
sp = spotipy.Spotify(auth_manager=SpotifyOAuth(
    client_id=CLIENT_ID,
    client_secret=CLIENT_SECRET,
    redirect_uri=REDIRECT_URI,
    scope=SCOPE,
    show_dialog=True
))
user_id = sp.current_user()['id']

# --- 3. Fetch All Liked Songs (Saved Tracks) (Same as before) ---
print("Fetching all Liked Songs...")
track_uris = []
results.sp.
results = sp.current_user_saved_tracks(limit=50)

class Track:
    def __init__(self, name, uri):
        self.name = name
        self.uri = uri

    def __str__(self):
        return f"{self.name} ({self.uri})"


missing_songs = {}

while results:
    for item in results['items']:
        track = item.get('track')
        print(track['name'])
#         if track:
#             track_uris.append(track['uri'])
#             missing_songs[track['name']] = Track(track['name'], track['uri'])
    
#     if results['next']:
#         results = sp.next(results)
#     else:
#         results = None

# total_songs = len(track_uris)
# print(f"Found {total_songs} total songs in your Liked Songs library.")


# folder = "E:/Songs"
# pops = 0

# # Collect all MP3 files first
# mp3_files = []
# for root, dirs, files in os.walk(folder):
#     for file in files:
#         if file.lower().endswith(".mp3"):
#             mp3_files.append(os.path.join(root, file))
#             name = file.split(".mp3")[0]
#             if name in missing_songs:
#                 pops += 1
#                 missing_songs.pop(name)


print ("Number of pops: " + str(pops))

print ("-------------------------------------------")

print ("Missing_songs " + "\n")

for song in missing_songs:
    print (song)
import os
from dotenv import load_dotenv
import spotipy
from spotipy.oauth2 import SpotifyOAuth

# --- 1. Load Credentials (Same as before) ---
# NOTE: Make sure your .env file is set up correctly with your Spotify API keys
load_dotenv()
CLIENT_ID = os.getenv("SPOTIPY_CLIENT_ID")
CLIENT_SECRET = os.getenv("SPOTIPY_CLIENT_SECRET")
REDIRECT_URI = os.getenv("SPOTIPY_REDIRECT_URI")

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
# print("Fetching all Liked Songs...")
# track_uris = []
# results = sp.current_user_saved_tracks(limit=50)

# while results:
#     for item in results['items']:
#         # Ensure 'track' exists and is not None (e.g., skips local files)
#         track = item.get('track')
#         if track:
#             track_uris.append(track['uri'])
    
#     if results['next']:
#         results = sp.next(results)
#     else:
#         results = None

# total_songs = len(track_uris)
# print(f"Found {total_songs} total songs in your Liked Songs library.")







results = sp.current_user_saved_tracks(limit=1)

item = results["items"][0]
track = item["track"]

print("First liked song:")
print(f"Title : {track['name']}")
print(f"Artist: {', '.join(a['name'] for a in track['artists'])}")
print(f"Album : {track['album']['name']}")
print(f"URI   : {track['uri']}")
print(f"Added : {item['added_at']}")













# --- 4. Create Batch Playlists (The New Logic) ---
# batch_size = 100  
# batch_number = 1
# created_playlists = 0

# print(f"\nCreating playlists in batches of {batch_size} songs...")

# # Iterate through the track_uris list, stepping by the batch_size
# for i in range(0, total_songs, batch_size):
#     # Get the current batch of URIs (up to 100)
#     current_batch = track_uris[i:i + batch_size]
    
#     # 4a. Define Playlist Name
#     playlist_name = f"Liked Songs Archive Batch - {batch_number}"
    
#     # 4b. Create the Playlist
#     new_playlist = sp.user_playlist_create(
#         user=user_id, 
#         name=playlist_name, 
#         public=False, # Set to True if you want it public
#         description=f"Batch {batch_number} of Liked Songs Archive ({len(current_batch)} songs)"
#     )
#     playlist_id = new_playlist['id']
    
#     # 4c. Add the Songs to the new Playlist
#     sp.playlist_add_items(playlist_id, current_batch)
    
#     print(f"✅ Created and populated: '{playlist_name}' with {len(current_batch)} songs.")
    
#     batch_number += 1
#     created_playlists += 1

# print(f"\nProcess complete! Created {created_playlists} new batch playlists.")
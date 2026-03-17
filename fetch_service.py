'''
═══════════════════════════════════════════════════════════════════════════════
    AURORA::FETCH_SERVICE
    Archive Retrieval & Cataloging System
═══════════════════════════════════════════════════════════════════════════════
    
    This module handles the retrieval of song data from two sources:
    - Spotify's cloud archive (via API)
    - Voyager Records (local file system)
    
    Both return standardized song dictionaries for comparison.
'''

import os
from dotenv import load_dotenv
import spotipy
from spotipy.oauth2 import SpotifyOAuth
from mutagen.easyid3 import EasyID3
from mutagen.flac import FLAC
from mutagen import File


def fetch_spotify():
    '''
    ╔═══════════════════════════════════════════════════════════════════════╗
    ║  SPOTIFY CLOUD ARCHIVE RETRIEVAL                                      ║
    ╚═══════════════════════════════════════════════════════════════════════╝
    
    Fetches liked songs from Spotify's servers (all pages).
    Returns a list of song dictionaries with metadata.
    
    Returns:
        list[dict]: Song data with keys: 'title', 'artist', 'album', 'uri', 'duration_ms', 'added_at'
    '''
    print(">> AURORA::FETCH [SPOTIFY] Initializing cloud connection...")
    
    # Load credentials
    load_dotenv()
    CLIENT_ID = os.getenv("SPOTIPY_CLIENT_ID")
    CLIENT_SECRET = os.getenv("SPOTIPY_CLIENT_SECRET")
    REDIRECT_URI = os.getenv("SPOTIPY_REDIRECT_URI")
    
    SCOPE = "user-library-read playlist-modify-public playlist-modify-private"
    
    # Authenticate
    sp = spotipy.Spotify(auth_manager=SpotifyOAuth(
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        redirect_uri=REDIRECT_URI,
        scope=SCOPE,
        show_dialog=True
    ))
    
    print(">> AURORA::FETCH [SPOTIFY] Authentication verified. Beginning retrieval...")
    
    songs = []
    results = sp.current_user_saved_tracks(limit=50)
    
    while results:
        for item in results['items']:
            track = item.get('track')
            if track:
                song_data = {
                    'title': track['name'],
                    'artist': ', '.join(a['name'] for a in track['artists']),
                    'album': track['album']['name'],
                    'uri': track['uri'],
                    'duration_ms': track.get('duration_ms'),
                    'added_at': item['added_at']
                }
                songs.append(song_data)
        
        # Check if there's more to fetch
        if results['next']:
            results = sp.next(results)
        else:
            results = None
    
    print(f">> AURORA::FETCH [SPOTIFY] Retrieved {len(songs)} tracks from cloud archive.")
    print(f">> AURORA::FETCH [SPOTIFY] ━━━━━━━━━━━━━━━━━━━━ [COMPLETE]\n")
    
    return songs


def fetch_voyage():
    '''
    ╔═══════════════════════════════════════════════════════════════════════╗
    ║  VOYAGER RECORDS LOCAL ARCHIVE SCAN                                   ║
    ╚═══════════════════════════════════════════════════════════════════════╝
    
    Scans the local music directory and extracts metadata from audio files.
    Supports common music formats used by Odyssey/AURORA. Ignores non-audio files.
    
    Returns:
        list[dict]: Song data with keys: 'title', 'artist', 'album', 'filepath'
    '''
    load_dotenv()
    ROOT_DIR = os.getenv("VOYAGER_RECORDS_DIR", "E:/Records/")
    
    print(">> AURORA::FETCH [VOYAGER] Scanning local archive directory...")
    print(f">> AURORA::FETCH [VOYAGER] Target: {ROOT_DIR}")
    
    if not os.path.exists(ROOT_DIR):
        print(">> AURORA::FETCH [VOYAGER] ⚠ WARNING: Directory not found. Returning empty archive.")
        return []
    
    songs = []
    supported_extensions = ('.mp3', '.flac', '.opus', '.ogg', '.m4a')
    
    for filename in os.listdir(ROOT_DIR):
        filepath = os.path.join(ROOT_DIR, filename)
        
        # Skip directories and non-audio files
        if not os.path.isfile(filepath):
            continue
        if not filename.lower().endswith(supported_extensions):
            continue
        
        try:
            # Extract metadata using mutagen
            audio = File(filepath, easy=True)
            
            if audio is None:
                print(f">> AURORA::FETCH [VOYAGER] ⚠ Could not read metadata: {filename}")
                continue
            
            # Extract metadata (with fallbacks)
            title = audio.get('title', [filename])[0] if audio.get('title') else filename
            artist = audio.get('artist', ['Unknown Artist'])[0] if audio.get('artist') else 'Unknown Artist'
            album = audio.get('album', ['Unknown Album'])[0] if audio.get('album') else 'Unknown Album'
            
            song_data = {
                'title': title,
                'artist': artist,
                'album': album,
                'filepath': filepath
            }
            songs.append(song_data)
            
        except Exception as e:
            print(f">> AURORA::FETCH [VOYAGER] ⚠ Error reading {filename}: {e}")
            continue
    
    print(f">> AURORA::FETCH [VOYAGER] Cataloged {len(songs)} tracks from local storage.")
    print(f">> AURORA::FETCH [VOYAGER] ━━━━━━━━━━━━━━━━━━━━ [COMPLETE]\n")
    
    return songs


if __name__ == "__main__":
    print("\n" + "═" * 75)
    print("    AURORA::FETCH_SERVICE // DIAGNOSTIC MODE")
    print("═" * 75 + "\n")
    
    spotify_songs = fetch_spotify()
    voyager_songs = fetch_voyage()
    
    print(">> AURORA::FETCH [DIAGNOSTIC] Sample Spotify Entry:")
    if spotify_songs:
        print(f"   {spotify_songs[0]}\n")
    
    print(">> AURORA::FETCH [DIAGNOSTIC] Sample Voyager Entry:")
    if voyager_songs:
        print(f"   {voyager_songs[0]}\n")
    
    print(">> AURORA::FETCH [DIAGNOSTIC] ━━━━━━━━━━━━━━━━━━━━ [END]\n")

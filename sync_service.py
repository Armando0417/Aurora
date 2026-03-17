'''
═══════════════════════════════════════════════════════════════════════════════
    AURORA::SYNC_SERVICE
    Voyager Records Synchronization Protocol
═══════════════════════════════════════════════════════════════════════════════

    This file orchestrates the synchronization between Spotify's cloud archive
    and the local Voyager Records storage system.
    
    Process Flow:
        1. Fetch archives from both sources
        2. Compare and identify missing tracks
        3. Prepare buffer playlists for download queue
        
    The buffer playlists act as a staging area for songs awaiting local archival.
'''

import spotipy
from spotipy.oauth2 import SpotifyOAuth
import os
from dotenv import load_dotenv
import fetch_service
import spotdl


def match_songs(liked_songs: list, archive_songs: list):
    '''
    ╔═══════════════════════════════════════════════════════════════════════╗
    ║  ARCHIVE COMPARISON & DELTA CALCULATION                               ║
    ╚═══════════════════════════════════════════════════════════════════════╝
    
    Compares Spotify liked songs against the local Voyager archive.
    Uses title-based matching to identify songs missing from local storage.
    
    Args:
        liked_songs (list): Song data from Spotify
        archive_songs (list): Song data from Voyager Records
        
    Returns:
        list: Songs present in Spotify but missing from Voyager
    '''
    print(">> AURORA::MATCH Initiating comparison protocol...")
    print(f">> AURORA::MATCH Cloud Archive: {len(liked_songs)} tracks")
    print(f">> AURORA::MATCH Local Archive: {len(archive_songs)} tracks")
    
    # Create a set of normalized titles from the local archive for fast lookup
    # Normalize by stripping whitespace and converting to lowercase
    archive_titles = {
        song['title'].strip().lower() 
        for song in archive_songs
    }
    
    # Find songs in Spotify that aren't in the local archive
    missing_songs = []
    for song in liked_songs:
        normalized_title = song['title'].strip().lower()
        if normalized_title not in archive_titles:
            missing_songs.append(song)
    
    print(f">> AURORA::MATCH Delta identified: {len(missing_songs)} tracks require download.")
    print(f">> AURORA::MATCH ━━━━━━━━━━━━━━━━━━━━ [COMPLETE]\n")
    
    return missing_songs


def prepare_buffer_playlist(missing_songs: list):
    '''
    ╔═══════════════════════════════════════════════════════════════════════╗
    ║  BUFFER PLAYLIST PREPARATION                                          ║
    ╚═══════════════════════════════════════════════════════════════════════╝
    
    Creates or updates buffer playlists to queue missing songs for download.
    
    Behavior:
        - Creates playlists named "SYNC_BUFFER" (or "SYNC_BUFFER_01", "02", etc.)
        - Clears existing buffer playlists if found
        - Splits into multiple playlists if >100 songs (Spotify limit)
        
    Args:
        missing_songs (list): Songs to add to the buffer
    '''
    if not missing_songs:
        print(">> AURORA::BUFFER No songs require buffering. Archives are synchronized.")
        return
    
    print(">> AURORA::BUFFER Initializing playlist buffer system...")
    
    # Authenticate with Spotify
    load_dotenv()
    CLIENT_ID = os.getenv("SPOTIPY_CLIENT_ID")
    CLIENT_SECRET = os.getenv("SPOTIPY_CLIENT_SECRET")
    REDIRECT_URI = os.getenv("SPOTIPY_REDIRECT_URI")
    
    SCOPE = "user-library-read playlist-modify-public playlist-modify-private"
    
    sp = spotipy.Spotify(auth_manager=SpotifyOAuth(
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        redirect_uri=REDIRECT_URI,
        scope=SCOPE,
        show_dialog=True
    ))
    
    user_id = sp.current_user()['id']
    
    # Fetch existing playlists and find/clear existing buffers
    print(">> AURORA::BUFFER Scanning for existing buffer playlists...")
    existing_buffers = {}
    
    playlists = sp.current_user_playlists(limit=50)
    while playlists:
        for playlist in playlists['items']:
            if playlist['name'].startswith('SYNC_BUFFER'):
                existing_buffers[playlist['name']] = playlist['id']
                print(f">> AURORA::BUFFER Found existing buffer: {playlist['name']}")
        
        if playlists['next']:
            playlists = sp.next(playlists)
        else:
            break
    
    # Clear existing buffers
    for buffer_name, buffer_id in existing_buffers.items():
        print(f">> AURORA::BUFFER Clearing {buffer_name}...")
        # Get all tracks in the playlist
        tracks = sp.playlist_tracks(buffer_id)
        track_uris = [item['track']['uri'] for item in tracks['items'] if item['track']]
        
        if track_uris:
            # Remove all tracks
            sp.playlist_remove_all_occurrences_of_items(buffer_id, track_uris)
    
    # Calculate how many playlists we need
    BATCH_SIZE = 100
    total_songs = len(missing_songs)
    num_playlists_needed = (total_songs + BATCH_SIZE - 1) // BATCH_SIZE  # Ceiling division
    
    print(f">> AURORA::BUFFER Preparing {num_playlists_needed} buffer playlist(s) for {total_songs} tracks...")
    
    # Create/populate buffer playlists
    for i in range(num_playlists_needed):
        batch_start = i * BATCH_SIZE
        batch_end = min(batch_start + BATCH_SIZE, total_songs)
        current_batch = missing_songs[batch_start:batch_end]
        
        # Determine playlist name
        if num_playlists_needed == 1:
            playlist_name = "SYNC_BUFFER"
        else:
            playlist_name = f"SYNC_BUFFER_{i+1:02d}"
        
        # Check if this buffer already exists
        if playlist_name in existing_buffers:
            playlist_id = existing_buffers[playlist_name]
            print(f">> AURORA::BUFFER Reusing existing buffer: {playlist_name}")
        else:
            # Create new playlist
            new_playlist = sp.user_playlist_create(
                user=user_id,
                name=playlist_name,
                public=False,
                description=f"AURORA sync buffer - {len(current_batch)} tracks awaiting download"
            )
            playlist_id = new_playlist['id']
            print(f">> AURORA::BUFFER Created new buffer: {playlist_name}")
        
        # Add songs to the playlist
        track_uris = [song['uri'] for song in current_batch]
        sp.playlist_add_items(playlist_id, track_uris)
        
        print(f">> AURORA::BUFFER [{playlist_name}] Queued {len(current_batch)} tracks")
    
    print(f">> AURORA::BUFFER ━━━━━━━━━━━━━━━━━━━━ [COMPLETE]\n")


if __name__ == "__main__":
    print("\n" + "═" * 75)
    print("    ▄▀█ █ █ █▀█ █▀█ █▀█ ▄▀█")
    print("    █▀█ █▄█ █▀▄ █▄█ █▀▄ █▀█")
    print("    VOYAGER RECORDS SYNCHRONIZATION PROTOCOL v1.0")
    print("═" * 75 + "\n")
    
    print(">> AURORA::INIT System online. Commencing archive synchronization...\n")
    
    # ═══════════════════════════════════════════════════════════════════════
    # PHASE 1: ARCHIVE RETRIEVAL
    # ═══════════════════════════════════════════════════════════════════════
    print("╔═══════════════════════════════════════════════════════════════════════╗")
    print("║  PHASE 1: ARCHIVE RETRIEVAL                                           ║")
    print("╚═══════════════════════════════════════════════════════════════════════╝\n")
    
    spotify_archive = fetch_service.fetch_spotify()
    voyager_archive = []
    
    # ═══════════════════════════════════════════════════════════════════════
    # PHASE 2: COMPARISON & DELTA CALCULATION
    # ═══════════════════════════════════════════════════════════════════════
    print("╔═══════════════════════════════════════════════════════════════════════╗")
    print("║  PHASE 2: ARCHIVE COMPARISON                                          ║")
    print("╚═══════════════════════════════════════════════════════════════════════╝\n")
    
    missing_songs = match_songs(spotify_archive, voyager_archive)
    
    if missing_songs:
        print(f">> AURORA::REPORT Discrepancy detected:")
        print(f"   ┌─ Missing Tracks: {len(missing_songs)}")
        print(f"   └─ Sample: '{missing_songs[0]['title']}' by {missing_songs[0]['artist']}")
        if len(missing_songs) > 1:
            print(f"              '{missing_songs[1]['title']}' by {missing_songs[1]['artist']}")
        print()
    else:
        print(">> AURORA::REPORT Archives are fully synchronized. No action required.\n")
    
    # ═══════════════════════════════════════════════════════════════════════
    # PHASE 3: BUFFER PREPARATION
    # ═══════════════════════════════════════════════════════════════════════
    print("╔═══════════════════════════════════════════════════════════════════════╗")
    print("║  PHASE 3: BUFFER PREPARATION                                          ║")
    print("╚═══════════════════════════════════════════════════════════════════════╝\n")
    # spotdl.download(missing_songs[0]['uri'])
    import subprocess

    uri = missing_songs[0]['uri']

    subprocess.run(["spotdl", uri])
    
    # prepare_buffer_playlist(missing_songs)
    
    # ═══════════════════════════════════════════════════════════════════════
    # COMPLETION
    # ═══════════════════════════════════════════════════════════════════════
    print("═" * 75)
    print(">> AURORA::SYSTEM Synchronization protocol complete.")
    print(">> AURORA::SYSTEM All systems nominal. Standing by...")
    print("═" * 75 + "\n")
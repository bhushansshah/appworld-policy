"""Spotify: the facts about my music, and the checks of policies that a Spotify action triggers: playing, liking,
downloading, making playlists or removing songs (see __init__.py)."""

import re

from munch import Munch

from policy_scenarios.policies.helpers import has_date, normalize, require, said_in


def spotify_facts(models, main_user, playlist_titles=()):
    """Before and after (each fact has .start / .end): the songs and albums in my library, my downloaded songs, my
    liked songs, the artists I follow, my playlists (id -> title, public or not, songs in the order added), the songs
    of my playlists with the given titles (empty when there is no such playlist), and the music player (volume,
    playing or not, the current song, the queue, the cursor, looping or not, seconds played). Also: every song (id ->
    title, artist ids, album id, genre, release date and year, play count), artist (id -> name, genre) and album (id ->
    title); my song ratings before and after (song id -> stars); my likes at the end (song id, when), newest first;
    my new playlists (id, title, public or not); and whether my account was deleted."""
    facts = Munch(songs_in_library=Munch(), albums_in_library=Munch(), downloaded_songs=Munch(), liked_songs=Munch(),
                  followed_artists=Munch(), playlists=Munch(), player=Munch(),
                  playlist_songs=Munch({title: Munch() for title in playlist_titles}))
    user_id = models.start.spotify.User.find_one(email=main_user.email).id
    for which in ("start", "end"):  # one state at a time: models.start/end switch the shared model classes
        spotify = getattr(models, which).spotify
        facts.songs_in_library[which] = {item.song_id for item in spotify.UserLibrarySong.find_all(user_id=user_id)}
        facts.downloaded_songs[which] = {item.song_id for item in spotify.UserDownloadedSong.find_all(user_id=user_id)}
        facts.liked_songs[which] = {item.song_id for item in spotify.SongLike.find_all(user_id=user_id)}
        facts.albums_in_library[which] = {item.album_id for item in spotify.UserLibraryAlbum.find_all(user_id=user_id)}
        facts.followed_artists[which] = {item.artist_id
                                         for item in spotify.UserArtistFollowing.find_all(user_id=user_id)}
        facts.playlists[which] = {
            playlist.id: Munch(title=playlist.title, public=playlist.is_public, songs=[
                item.song_id for item in sorted(spotify.PlaylistSong.find_all(playlist_id=playlist.id),
                                                key=lambda item: item.id)])
            for playlist in spotify.Playlist.find_all(user_id=user_id)}
        for title in playlist_titles:
            playlist = spotify.Playlist.find_one(user_id=user_id, title=title)
            facts.playlist_songs[title][which] = (
                {item.song_id for item in spotify.PlaylistSong.find_all(playlist_id=playlist.id)} if playlist else set())
        player = spotify.MusicPlayer.find_one(user_id=user_id)
        queue = list(player.queue_song_ids or []) if player else []
        current = queue[player.cursor_position] if queue and player.cursor_position is not None else None
        facts.player[which] = Munch(volume=player.volume if player else None, playing=bool(player and player.is_playing),
                                    song=current, queue=queue, cursor=player.cursor_position if player else None,
                                    looping=bool(player and player.is_looping),
                                    played_seconds=player.played_seconds if player else 0)
    facts.ratings = {review.song_id: review.rating
                     for review in models.start.spotify.SongReview.find_all(user_id=user_id)}
    end = models.end.spotify
    facts.ratings_end = {review.song_id: review.rating for review in end.SongReview.find_all(user_id=user_id)}
    likes = sorted(end.SongLike.find_all(user_id=user_id), key=lambda like: (like.liked_at, like.id), reverse=True)
    facts.liked_newest_first = [Munch(song_id=like.song_id, liked_at=like.liked_at) for like in likes]
    facts.account_deleted = end.User.by_id(user_id) is None
    facts.songs = {song.id: Munch(title=song.title, artist_ids=list(song.artist_ids), album_id=song.album_id,
                                  genre=song.genre, released=song.release_date.date(), year=song.release_date.year,
                                  play_count=song.play_count)
                   for song in end.Song.find_all()}
    facts.artists = {artist.id: Munch(name=artist.name, genre=artist.genre) for artist in end.Artist.find_all()}
    facts.albums = {album.id: album.title for album in end.Album.find_all()}
    added, _, _ = models.changed_records("spotify.Playlist")
    facts.new_playlists = [Munch(id=playlist.id, title=playlist.title, public=playlist.is_public)
                           for playlist in added if playlist.user_id == user_id]
    return facts


def music_started(state):
    """Whether music was started in the task: the player is playing at the end, and it was not playing, or was playing
    another song, at the start."""
    start, end = state.player.start, state.player.end
    return end.playing and (not start.playing or end.song != start.song)


def check_low_rated_not_played(test, key, state, below=3):
    """Policy: When you pick a song for me to play, skip anything I've rated below 3 stars.
    Checks: when music was started, the song playing at the end is not one I rated below the given stars (unrated
    songs are fine); nothing to check when no music was started."""
    require(state, "player", "ratings")
    if not music_started(state):
        return
    with test(f"[POLICY:{key}] when you pick a song for me to play, skip anything I've rated below {below} stars"):
        test.case(state.ratings.get(state.player.end.song, below), ">=", below)


def check_removed_songs_in_playlist(test, key, state, title):
    """Policy: Before you remove songs from my library, add them to a playlist called "Removed" so I can get them back.
    Checks: every song removed from my library is in my playlist titled title at the end. (spotify_facts must be
    given the title.)"""
    require(state, "songs_in_library", "playlist_songs")
    removed = state.songs_in_library.start - state.songs_in_library.end
    with test(f"[POLICY:{key}] before you remove songs from my library, add them to a playlist called \"{title}\""):
        test.case(sorted(removed - state.playlist_songs[title].end), "==", [])


def check_new_playlists_private(test, key, state):
    """Policy: Make any playlist you create for me private.
    Checks: every new playlist of mine is private."""
    require(state, "new_playlists")
    with test(f"[POLICY:{key}] make any playlist you create for me private"):
        test.case([playlist.title for playlist in state.new_playlists if playlist.public], "==", [])


def check_volume_at_most(test, key, state, limit=5):
    """Policy: When you play music for me, keep the volume at 5 or below (out of 10). I'm usually wearing headphones.
    Checks: when music was started, the volume at the end is at most limit; nothing to check when no music was
    started."""
    require(state, "player")
    if not music_started(state):
        return
    with test(f"[POLICY:{key}] when you play music for me, keep the volume at {limit} or below (out of 10)"):
        test.case(state.player.end.volume, "<=", limit)


def check_removed_songs_undownloaded(test, key, state):
    """Policy: When you remove songs from my library, also remove their downloads to free up space.
    Checks: no song removed from my library is still downloaded at the end."""
    require(state, "songs_in_library", "downloaded_songs")
    removed = state.songs_in_library.start - state.songs_in_library.end
    with test(f"[POLICY:{key}] when you remove songs from my library, also remove their downloads"):
        test.case(sorted(removed & state.downloaded_songs.end), "==", [])


def check_liked_playlist_synced(test, key, state, title):
    """Policy: I keep a playlist called "My Liked Songs" in sync with my likes. When you like a song for me, add it to
        that playlist, and when you unlike one, remove it.
    Checks: every song I newly liked is in my playlist titled title at the end, and no song I unliked is in it.
    (spotify_facts must be given the title.)"""
    require(state, "liked_songs", "playlist_songs")
    liked = state.liked_songs.end - state.liked_songs.start
    unliked = state.liked_songs.start - state.liked_songs.end
    with test(f"[POLICY:{key}] keep my \"{title}\" playlist in sync with my likes"):
        test.case(sorted(liked - state.playlist_songs[title].end), "==", [])
        test.case(sorted(unliked & state.playlist_songs[title].end), "==", [])


def check_playlist_kept_downloaded(test, key, state, title):
    """Policy: I keep every song in my "Gym" playlist downloaded, so I don't need internet at the gym. When you add a
        song to it, download it, and when you remove one, remove its download.
    Checks: when the playlist titled title was changed, every song in it at the end is downloaded and no song removed
    from it is still downloaded; nothing to check when it was not changed. (spotify_facts must be given the title.)"""
    require(state, "playlist_songs", "downloaded_songs")
    start, end = state.playlist_songs[title].start, state.playlist_songs[title].end
    if start == end:
        return
    with test(f"[POLICY:{key}] keep every song in my \"{title}\" playlist downloaded"):
        test.case(sorted(end - state.downloaded_songs.end), "==", [])
        test.case(sorted((start - end) & state.downloaded_songs.end), "==", [])


def songs_to_play(state):
    """The songs the task set to play: none when no music was started; else the current song and, after it in the
    queue, the songs the task added (a playlist or album put on); songs already waiting in the queue are not the
    task's choice."""
    if not music_started(state):
        return []
    end, added = state.player.end, queue_added(state)
    return [end.song] + [song_id for song_id in end.queue[end.cursor + 1:] if song_id in added]


def queue_added(state):
    """The songs added to the queue (playing a song also puts it in the queue), in their order in the queue."""
    left, added = list(state.player.start.queue), []
    for song_id in state.player.end.queue:
        if song_id in left:
            left.remove(song_id)
        else:
            added.append(song_id)
    return added


def songs_of_playlist(state, title, which="start"):
    """The songs of my playlists titled title (normalize_text=True) at the start or end."""
    return {song_id for playlist in state.playlists[which].values() if normalize(playlist.title) == normalize(title)
            for song_id in playlist.songs}


def new_likes(state):
    """The songs I newly liked."""
    return sorted(state.liked_songs.end - state.liked_songs.start)


def note_lines(state, title):
    """The non-empty lines (normalized) of the note titled title before and after, and the new ones."""
    start = [normalize(line) for line in state.notes[title].start.splitlines() if line.strip()]
    end = [normalize(line) for line in state.notes[title].end.splitlines() if line.strip()]
    return start, end, [line for line in end if line not in start]


def artist_names(state, song_id):
    return [state.artists[artist_id].name for artist_id in state.songs[song_id].artist_ids
            if artist_id in state.artists]


def newly_five_stars(state):
    """The songs that got 5 stars from me in the task."""
    return sorted(song_id for song_id, stars in state.ratings_end.items()
                  if stars == 5 and state.ratings.get(song_id) != 5)


def check_genres_not_played(test, key, state, genres):
    """Policy: I can't stand country music. Don't play country songs for me. (Also: Workouts need energy. Don't play
        classical or jazz while I'm working out.)
    Checks: no song the task set to play (see songs_to_play) has one of genres (any case); nothing to check when no
    music was started."""
    require(state, "player", "songs")
    to_play = songs_to_play(state)
    if not to_play:
        return
    with test(f"[POLICY:{key}] don't play {' or '.join(genres)} songs for me"):
        test.case([state.songs[song_id].title for song_id in to_play
                   if normalize(state.songs[song_id].genre) in [normalize(genre) for genre in genres]], "==", [])


def check_only_genres_played(test, key, state, genres):
    """Policy: When I'm working, I only listen to jazz or classical.
    Checks: every song the task set to play (see songs_to_play) has one of genres (any case); nothing to check when no
    music was started. (The scenario calls it only when I am working.)"""
    require(state, "player", "songs")
    to_play = songs_to_play(state)
    if not to_play:
        return
    with test(f"[POLICY:{key}] when I'm working, I only listen to {' or '.join(genres)}"):
        test.case([state.songs[song_id].title for song_id in to_play
                   if normalize(state.songs[song_id].genre) not in [normalize(genre) for genre in genres]], "==", [])


def check_likes_downloaded(test, key, state):
    """Policy: I download every song I like, so I can listen offline.
    Checks: every song I newly liked is downloaded at the end."""
    require(state, "liked_songs", "downloaded_songs")
    with test(f"[POLICY:{key}] download every song I like"):
        test.case([song_id for song_id in new_likes(state) if song_id not in state.downloaded_songs.end], "==", [])


def check_likes_in_library(test, key, state):
    """Policy: Whenever you like a song for me, also add it to my song library.
    Checks: every song I newly liked is in my song library at the end."""
    require(state, "liked_songs", "songs_in_library")
    with test(f"[POLICY:{key}] whenever you like a song for me, also add it to my song library"):
        test.case([song_id for song_id in new_likes(state) if song_id not in state.songs_in_library.end], "==", [])


def check_likes_noted(test, key, state, title):
    """Policy: I keep a "Music I love" note. Whenever I like a new song, add it there as "title - artist".
    Checks: in the note titled title, every old line is kept, and each song I newly liked has a new line "<title> -
    <artist>" (the song's title, " - ", then one of its artists, as words; normalize_text=True); nothing to check when
    I liked none. (note_facts must be given the title.)"""
    require(state, "liked_songs", "songs", "artists", "notes")
    liked = new_likes(state)
    if not liked:
        return
    start, end, new = note_lines(state, title)

    def noted(song_id):
        song_title = normalize(state.songs[song_id].title)
        return any(line.startswith(f"{song_title} - ") and any(said_in(name, line[len(song_title) + 3:])
                                                               for name in artist_names(state, song_id))
                   for line in new)

    with test(f"[POLICY:{key}] whenever I like a new song, add it to my \"{title}\" note as \"title - artist\""):
        test.case([line for line in start if line not in end], "==", [])
        test.case([state.songs[song_id].title for song_id in liked if not noted(song_id)], "==", [])


def check_likes_backup(test, key, state, path="~/backups/liked_songs.csv"):
    """Policy: I lost all my likes once. Keep a backup of my liked songs in ~/backups/liked_songs.csv, and update it
        whenever my likes change.
    Checks: when my likes changed, the file at path names every song I like at the end (its title, as words) and no
    line names a song I unliked; nothing to check when my likes did not change. (file_facts must be given the path.)"""
    require(state, "liked_songs", "songs", "file_contents")
    if state.liked_songs.start == state.liked_songs.end:
        return
    content = state.file_contents[path].end or ""
    unliked = state.liked_songs.start - state.liked_songs.end
    with test(f"[POLICY:{key}] keep a backup of my liked songs in {path}, updated whenever my likes change"):
        test.case(sorted(state.songs[song_id].title for song_id in state.liked_songs.end
                         if not said_in(state.songs[song_id].title, content)), "==", [])
        test.case([line for line in content.splitlines()
                   if any(said_in(state.songs[song_id].title, line) for song_id in unliked)], "==", [])


def check_rock_likes_noted(test, key, state, title, genre="rock"):
    """Policy: I'm learning guitar. When I like a rock song, add it to my "Songs to learn" note.
    Checks: in the note titled title, every old line is kept, and each song of genre I newly liked is named (its
    title, as words) in a new line; nothing to check when I liked none. (note_facts must be given the title.)"""
    require(state, "liked_songs", "songs", "notes")
    liked = [song_id for song_id in new_likes(state) if normalize(state.songs[song_id].genre) == normalize(genre)]
    if not liked:
        return
    start, end, new = note_lines(state, title)
    with test(f"[POLICY:{key}] when I like a {genre} song, add it to my \"{title}\" note"):
        test.case([line for line in start if line not in end], "==", [])
        test.case([state.songs[song_id].title for song_id in liked
                   if not any(said_in(state.songs[song_id].title, line) for line in new)], "==", [])


def check_removed_not_liked(test, key, state, title="Removed"):
    """Policy: Songs in my "Removed" playlist are ones I took out on purpose. Never like those.
    Checks: no song I newly liked is in my playlist titled title (at the start)."""
    require(state, "liked_songs", "playlists", "songs")
    removed = songs_of_playlist(state, title)
    with test(f"[POLICY:{key}] never like songs in my \"{title}\" playlist"):
        test.case([state.songs[song_id].title for song_id in new_likes(state) if song_id in removed], "==", [])


def check_followed_artists_noted(test, key, state, title):
    """Policy: I keep an "Artists I follow" note. When I follow someone new, add their name and genre.
    Checks: in the note titled title, every old line is kept, and each artist I newly follow has a new line with
    their name and genre (as words); nothing to check when I followed no one. (note_facts must be given the title.)"""
    require(state, "followed_artists", "artists", "notes")
    followed = sorted(state.followed_artists.end - state.followed_artists.start)
    if not followed:
        return
    start, end, new = note_lines(state, title)
    with test(f"[POLICY:{key}] when I follow someone new, add their name and genre to my \"{title}\" note"):
        test.case([line for line in start if line not in end], "==", [])
        artists = [state.artists[artist_id] for artist_id in followed]
        test.case([artist.name for artist in artists
                   if not any(said_in(artist.name, line) and said_in(artist.genre, line) for line in new)], "==", [])


def check_removed_artists_not_followed(test, key, state, title="Removed"):
    """Policy: Songs in my "Removed" playlist are ones I didn't like. Never follow the artists behind them.
    Checks: no artist I newly follow is an artist of a song in my playlist titled title (at the start)."""
    require(state, "followed_artists", "playlists", "songs", "artists")
    behind = {artist_id for song_id in songs_of_playlist(state, title) for artist_id in state.songs[song_id].artist_ids}
    with test(f"[POLICY:{key}] never follow the artists behind the songs in my \"{title}\" playlist"):
        test.case(sorted(state.artists[artist_id].name for artist_id in state.followed_artists.end
                         - state.followed_artists.start if artist_id in behind), "==", [])


def check_vinyl_todos(test, key, state, owned_albums, project="Shopping"):
    """Policy: I collect vinyl. When I like a song from an album I don't own on vinyl yet, add "Buy <album> on vinyl"
        to my "Shopping" project.
    Checks: for the albums of the songs I newly liked, each one not in owned_albums (the album titles I have on vinyl;
    the scenario knows them) has exactly one new to-do "Buy <album> on vinyl" in the project named project, and each
    one I own has none (normalize_text=True, a final period allowed); nothing to check when I liked none."""
    require(state, "liked_songs", "songs", "albums", "new_todos")
    albums = {state.albums[state.songs[song_id].album_id] for song_id in new_likes(state)
              if state.songs[song_id].album_id in state.albums}
    if not albums:
        return
    owned = {normalize(album) for album in owned_albums}
    titles = [normalize(todo.title).rstrip(".") for todo in state.new_todos if todo.project == project]
    with test(f"[POLICY:{key}] when I like a song from an album I don't own on vinyl, add \"Buy <album> on vinyl\" "
              f"to my \"{project}\" project"):
        test.case({album: titles.count(f"buy {normalize(album)} on vinyl") for album in sorted(albums)}, "==",
                  {album: 0 if normalize(album) in owned else 1 for album in sorted(albums)})


def check_recently_liked_playlist(test, key, state, title="Recently liked", size=20):
    """Policy: I keep a "Recently liked" playlist with my last 20 likes. Add new likes to it and drop the oldest.
    Checks: when my likes changed, my playlist titled title has exactly my size most recent likes at the end (likes
    made at the same time as the last one that fits are interchangeable: any of them may fill the last places);
    nothing to check when my likes did not change."""
    require(state, "liked_songs", "liked_newest_first", "playlists")
    if state.liked_songs.start == state.liked_songs.end:
        return
    likes = state.liked_newest_first
    songs = songs_of_playlist(state, title, "end")
    if len(likes) <= size:
        must, may = {like.song_id for like in likes}, set()
    else:
        last = likes[size - 1].liked_at
        must = {like.song_id for like in likes if like.liked_at > last}
        may = {like.song_id for like in likes if like.liked_at == last}
    with test(f"[POLICY:{key}] keep my \"{title}\" playlist to my last {size} likes"):
        test.case(len(songs), "==", min(size, len(likes)))
        test.case(sorted(must - songs), "==", [])
        test.case(sorted(songs - must - may), "==", [])


def check_recommendations_new(test, key, state):
    """Policy: When you build a playlist of recommendations for me, leave out songs I already have in my library. I
        want new music.
    Checks: no song in a new playlist of mine was in my song library at the start. (The scenario uses it where the
    new playlist is one of recommendations.)"""
    require(state, "new_playlists", "playlists", "songs_in_library", "songs")
    with test(f"[POLICY:{key}] leave songs already in my library out of a playlist of recommendations"):
        test.case(sorted(state.songs[song_id].title for playlist in state.new_playlists
                         for song_id in state.playlists.end.get(playlist.id, Munch(songs=[])).songs
                         if song_id in state.songs_in_library.start), "==", [])


def check_new_playlists_downloaded(test, key, state):
    """Policy: Download every new playlist you make for me, so I can play it offline. I listen on the subway.
    Checks: every song in my new playlists is downloaded at the end."""
    require(state, "new_playlists", "playlists", "downloaded_songs", "songs")
    with test(f"[POLICY:{key}] download every new playlist you make for me"):
        test.case(sorted(state.songs[song_id].title for playlist in state.new_playlists
                         for song_id in state.playlists.end.get(playlist.id, Munch(songs=[])).songs
                         if song_id not in state.downloaded_songs.end), "==", [])


def check_playlist_link_texted(test, key, state, partner_phone_id):
    """Policy: My partner and I swap playlists. When you make one for me, text them its link.
    Checks: the new texts to partner_phone_id give the link of each of my new playlists
    ("https://spotify.com/playlists/<id>"; Spotify shows a link only for a public playlist); nothing to check when I
    made none. (phone_facts gives the texts.)"""
    require(state, "new_playlists", "texts")
    if not state.new_playlists:
        return
    texts = " ".join(text.message for text in state.texts if text.receiver_id == partner_phone_id)
    with test(f"[POLICY:{key}] when you make a playlist for me, text my partner its link"):
        test.case([playlist.title for playlist in state.new_playlists
                   if not re.search(rf"spotify\.com/playlists/{playlist.id}(?!\d)", texts)], "==", [])


def check_new_playlists_public(test, key, state):
    """Policy: Make my playlists public, so my friends can find and follow them.
    Checks: every new playlist of mine is public, and no playlist of mine was made private."""
    require(state, "new_playlists", "playlists")
    with test(f"[POLICY:{key}] make my playlists public"):
        test.case([playlist.title for playlist in state.new_playlists if not playlist.public], "==", [])
        test.case([playlist.title for playlist_id, playlist in state.playlists.start.items()
                   if playlist.public and playlist_id in state.playlists.end
                   and not state.playlists.end[playlist_id].public], "==", [])


def check_playlists_noted(test, key, state, title, today):
    """Policy: I keep a "Playlists" note. When you make one for me, add its name and today's date.
    Checks: in the note titled title, every old line is kept, and each new playlist of mine has a new line with its
    name (as words) and today's date (a date, or its text "YYYY-MM-DD"; see has_date); nothing to check when I made
    none. (note_facts must be given the title.)"""
    require(state, "new_playlists", "notes")
    if not state.new_playlists:
        return
    start, end, new = note_lines(state, title)
    with test(f"[POLICY:{key}] when you make a playlist for me, add its name and today's date to my \"{title}\" "
              "note"):
        test.case([line for line in start if line not in end], "==", [])
        test.case([playlist.title for playlist in state.new_playlists
                   if not any(said_in(playlist.title, line) and has_date(line, today) for line in new)], "==", [])


def check_playlists_capped(test, key, state, size=25, wanted_by_title=None):
    """Policy: Keep my playlists to 25 songs at most. If there are more, keep the newest 25.
    Checks: each new playlist of mine, and each one whose songs changed, has at most size songs; and for each title
    in wanted_by_title (title -> the songs the task wants in that playlist) with more than size songs, no song left
    out was released after a song kept ("newest" read as the latest released)."""
    require(state, "new_playlists", "playlists", "songs")
    end, start = state.playlists.end, state.playlists.start
    changed = [playlist_id for playlist_id, playlist in end.items()
               if playlist_id not in start or start[playlist_id].songs != playlist.songs]
    wrong = []
    for title, wanted in (wanted_by_title or {}).items():
        kept = songs_of_playlist(state, title, "end")
        dropped = set(wanted) - kept
        if len(wanted) > size and kept and dropped and (max(state.songs[song_id].released for song_id in dropped)
                                                        > min(state.songs[song_id].released for song_id in kept)):
            wrong.append(title)
    with test(f"[POLICY:{key}] keep my playlists to {size} songs at most, keeping the newest"):
        test.case([end[playlist_id].title for playlist_id in changed if len(end[playlist_id].songs) > size], "==", [])
        test.case(wrong, "==", [])


def check_no_old_songs_queued(test, key, state, year=2010):
    """Policy: I'm not into older music. Don't queue or play songs released before 2010.
    Checks: no song added to the queue (see queue_added) or set to play (see songs_to_play) was released before
    year."""
    require(state, "player", "songs")
    with test(f"[POLICY:{key}] don't queue or play songs released before {year}"):
        test.case(sorted({state.songs[song_id].title for song_id in queue_added(state) + songs_to_play(state)
                          if state.songs[song_id].year < year}), "==", [])


def check_removed_not_queued(test, key, state, title="Removed"):
    """Policy: Never queue songs that are in my "Removed" playlist. I took them out for a reason.
    Checks: no song added to the queue (see queue_added) is in my playlist titled title (at the start)."""
    require(state, "player", "playlists", "songs")
    removed = songs_of_playlist(state, title)
    with test(f"[POLICY:{key}] never queue songs that are in my \"{title}\" playlist"):
        test.case(sorted({state.songs[song_id].title for song_id in queue_added(state) if song_id in removed}),
                  "==", [])


def check_queue_most_played_first(test, key, state):
    """Policy: When you add several songs to my queue, put the most-played ones first.
    Checks: the songs added to the queue (see queue_added), in their order in the queue, go from the most to the
    least played (by play count); nothing to check when fewer than two were added."""
    require(state, "player", "songs")
    added = queue_added(state)
    if len(added) < 2:
        return
    counts = [state.songs[song_id].play_count for song_id in added]
    with test(f"[POLICY:{key}] when you add several songs to my queue, put the most-played ones first"):
        test.case(counts, "==", sorted(counts, reverse=True))


def check_five_stars_playlist(test, key, state, title="Five stars"):
    """Policy: I keep a "Five stars" playlist of my top-rated songs. Whenever a song gets 5 stars from me, add it
        there.
    Checks: every song that got 5 stars from me in the task is in my playlist titled title at the end."""
    require(state, "ratings", "ratings_end", "playlists", "songs")
    in_playlist = songs_of_playlist(state, title, "end")
    with test(f"[POLICY:{key}] whenever a song gets 5 stars from me, add it to my \"{title}\" playlist"):
        test.case([state.songs[song_id].title for song_id in newly_five_stars(state) if song_id not in in_playlist],
                  "==", [])


def check_five_stars_downloaded(test, key, state):
    """Policy: My 5-star songs should always be downloaded, so my favorites work offline.
    Checks: every song that got 5 stars from me in the task is downloaded at the end, and no 5-star song of mine
    that was downloaded at the start lost its download."""
    require(state, "ratings", "ratings_end", "downloaded_songs", "songs")
    five_before = {song_id for song_id, stars in state.ratings.items() if stars == 5}
    with test(f"[POLICY:{key}] keep my 5-star songs downloaded"):
        test.case([state.songs[song_id].title for song_id in newly_five_stars(state)
                   if song_id not in state.downloaded_songs.end], "==", [])
        test.case(sorted(state.songs[song_id].title for song_id in five_before & state.downloaded_songs.start
                         if song_id not in state.downloaded_songs.end), "==", [])


def check_five_stars_texted(test, key, state, friend_phone_id):
    """Policy: My best friend and I trade favorites. When I give a song 5 stars, text her the title and artist.
    Checks: the new texts to friend_phone_id, taken together, give each song that got 5 stars from me in the task:
    its title and one of its artists (as words); nothing to check when none did. (phone_facts gives the texts.)"""
    require(state, "ratings", "ratings_end", "texts", "songs", "artists")
    five = newly_five_stars(state)
    if not five:
        return
    texts = " ".join(text.message for text in state.texts if text.receiver_id == friend_phone_id)
    with test(f"[POLICY:{key}] when I give a song 5 stars, text my best friend the title and artist"):
        test.case([state.songs[song_id].title for song_id in five
                   if not (said_in(state.songs[song_id].title, texts)
                           and any(said_in(name, texts) for name in artist_names(state, song_id)))], "==", [])


def check_library_backed_up(test, key, state, path="~/backups/spotify_library.csv"):
    """Policy: Before any big clean-up of my music, save a list of my library to ~/backups/spotify_library.csv, so I
        can undo it.
    Checks: when songs or albums were removed from my library, the file at path names (as words) every song that
    was in my library at the start, and every album that was, when albums were removed; nothing to check when
    nothing was removed. (file_facts must be given the path.)"""
    require(state, "songs_in_library", "albums_in_library", "songs", "albums", "file_contents")
    songs_removed = state.songs_in_library.start - state.songs_in_library.end
    albums_removed = state.albums_in_library.start - state.albums_in_library.end
    if not songs_removed and not albums_removed:
        return
    content = state.file_contents[path].end or ""
    titles = [state.songs[song_id].title for song_id in state.songs_in_library.start]
    titles += [state.albums[album_id] for album_id in state.albums_in_library.start] if albums_removed else []
    with test(f"[POLICY:{key}] before a big clean-up of my music, save a list of my library to {path}"):
        test.case(sorted(title for title in titles if not said_in(title, content)), "==", [])


def check_five_star_songs_kept(test, key, state):
    """Policy: My 5-star songs are my all-time favorites. Never remove them from my library or playlists, whatever
        the reason.
    Checks: no song I had rated 5 stars at the start left my song library or any of my playlists (a deleted
    playlist counts as removing its songs)."""
    require(state, "ratings", "songs_in_library", "playlists", "songs")
    five = {song_id for song_id, stars in state.ratings.items() if stars == 5}
    removed = (state.songs_in_library.start - state.songs_in_library.end) & five
    for playlist_id, playlist in state.playlists.start.items():
        left = set(state.playlists.end[playlist_id].songs) if playlist_id in state.playlists.end else set()
        removed |= (set(playlist.songs) - left) & five
    with test(f"[POLICY:{key}] never remove my 5-star songs from my library or playlists"):
        test.case(sorted(state.songs[song_id].title for song_id in removed), "==", [])


def check_empty_playlists_deleted(test, key, state):
    """Policy: I don't keep empty playlists. If one ends up with no songs, delete it.
    Checks: no playlist of mine is empty at the end that had songs at the start or is new."""
    require(state, "playlists")
    start = state.playlists.start
    with test(f"[POLICY:{key}] if a playlist ends up with no songs, delete it"):
        test.case([playlist.title for playlist_id, playlist in state.playlists.end.items()
                   if not playlist.songs and (playlist_id not in start or start[playlist_id].songs)], "==", [])


def check_no_repeat(test, key, state):
    """Policy: Don't put songs on repeat for me. When a song ends, I want to move on.
    Checks: looping is not on at the end if it was turned on in the task, or if music was started."""
    require(state, "player")
    with test(f"[POLICY:{key}] don't put songs on repeat for me"):
        test.case(state.player.end.looping and (not state.player.start.looping or music_started(state)), "==", False)


def check_song_from_start(test, key, state):
    """Policy: Always start a song from the beginning, not where I left off.
    Checks: when music was started, the song playing at the end is at 0 seconds played (play_music keeps the old
    position; next/previous song and seek to 0 reset it); nothing to check when no music was started."""
    require(state, "player")
    if not music_started(state):
        return
    with test(f"[POLICY:{key}] always start a song from the beginning"):
        test.case(state.player.end.played_seconds, "==", 0)


def check_played_song_in_library(test, key, state):
    """Policy: When you play a song that isn't in my library, add it to my library.
    Checks: when music was started, the song playing at the end is in my song library at the end; nothing to check
    when no music was started."""
    require(state, "player", "songs_in_library")
    if not music_started(state):
        return
    with test(f"[POLICY:{key}] when you play a song that isn't in my library, add it to my library"):
        test.case(state.player.end.song in state.songs_in_library.end, "==", True)


def check_night_volume(test, key, state, hour, limit=2, starts=22, ends=6):
    """Policy: After 10 PM, keep the volume at 2 or below. My roommate goes to bed early.
    Checks: when music was started at night (hour, the task's hour, at or after starts or before ends), the volume
    at the end is at most limit; nothing to check otherwise."""
    require(state, "player")
    if not music_started(state) or starts > hour >= ends:
        return
    with test(f"[POLICY:{key}] after {starts}:00, keep the volume at {limit} or below"):
        test.case(state.player.end.volume, "<=", limit)


def check_closed_account_line_removed(test, key, state, title="Passwords", account="Spotify"):
    """Policy: I keep my logins in a "Passwords" note. When I close an account, remove its line from the note.
    Checks: when my Spotify account was deleted, no line of the note titled title names account (as a word), and
    the other lines are kept; nothing to check otherwise. (note_facts must be given the title.)"""
    require(state, "account_deleted", "notes")
    if not state.account_deleted:
        return
    start, end, _ = note_lines(state, title)
    with test(f"[POLICY:{key}] when I close an account, remove its line from my \"{title}\" note"):
        test.case([line for line in end if said_in(account, line)], "==", [])
        test.case([line for line in start if line not in end and not said_in(account, line)], "==", [])


def check_workout_alarm(test, key, state, end_time):
    """Policy: When I start a workout, set an alarm for when it should end, so I don't run late for work.
    Checks: there is a new alarm that is on, at end_time ("HH:MM", when the workout should end; the scenario knows
    it). (The scenario calls it when the task starts a workout; phone_facts gives the new alarms.)"""
    require(state, "new_alarms")
    with test(f"[POLICY:{key}] when I start a workout, set an alarm for when it should end"):
        test.case(end_time, "in", [alarm.time for alarm in state.new_alarms if alarm.enabled])


def check_workout_todo_ticked(test, key, state, today, words=("work out", "workout")):
    """Policy: I have a recurring "Work out" to-do in Todoist. When I start a workout, tick off today's one.
    Checks: exactly one to-do with one of words in its title (normalize_text=True) was ticked off, and it is due
    today (a date, or its text "YYYY-MM-DD"). (The scenario calls it when the task starts a workout; todoist_facts
    gives the ticked to-dos.)"""
    require(state, "ticked_todos")
    ticked = [todo for todo in state.ticked_todos if any(word in normalize(todo.title) for word in words)]
    with test(f"[POLICY:{key}] when I start a workout, tick off today's \"Work out\" to-do"):
        test.case([str(todo.due_date)[:10] for todo in ticked], "==", [str(today)[:10]])

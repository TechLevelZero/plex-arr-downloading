# AGENTS.md

Guidance for AI coding agents working on this repo or installing it for someone.

## Layout

- `plex_downloading.py`: the whole program. Standard library only; keep it that way.
- `placeholder.mkv`: 100-minute black video, 1 fps, no audio, about 175 KB.
- `placeholder.flac`: 10 seconds of silence. Its tags are replaced for each album.
- `config.example.env`: every setting. The real `config.env` is git-ignored.
- `test_plex_downloading.py`: offline tests. Run `python3 -m unittest`.

## Flow of one update

`queue()` reads an app, `wanted()` groups rows into one entry per movie or show, `sync()` makes the folder and the Plex library match, and `scan_imports()` has Plex scan newly imported folders. `wanted_music()` and `sync_music()` do the same for Lidarr albums, and a failure there must not stop films and TV.

Titles: `label()` picks the text before the name. `read_torrents()` gets exact states from qBittorrent if it is set up; otherwise `label_from_app()` uses the queue's own status. If qBittorrent can't be reached, fall back rather than stop.

Swapping: `find_dead()` adds up trying time per torrent, and `swap_dead()` removes and blocklists the dead ones. Keep it off by default, and keep the check that the app will search again.

Cancelling: `remember()` records what Plex has shown. If one of those files is missing later while still queued, `handle_deleted()` treats it as deleted by the user and calls `cancel()`.

## Rules

- Never print, log or commit tokens, API keys or `config.env`.
- Never loosen the delete guard: a file must match `OURS` or `OURS_MUSIC`, be under `MAX_PLACEHOLDER`, and sit in a Downloading folder.
- Cancelling deletes user data. Keep it off by default, keep the `check_marker()` guard, and never test it on real downloads without asking.
- If an app or Plex can't be reached, stop without deleting anything.
- An update with no changes must send no edits to Plex. Otherwise artwork gets re-uploaded every minute.

## Plex behaviour to know about

- Progress is set with `/:/progress`. In testing, 1 minute was ignored and 12 minutes or more was kept, hence the 100-minute clip.
- The library uses the movie agent because "Other Videos" libraries crop posters to widescreen.
- Plex matches placeholders to real films, giving a `plex://` guid. `sync()` unmatches them. Unmatched items have a `tv.plex.agents.none://` guid, not `local://`.
- Album edits need `artist.id.value`, or Plex answers 400.
- Plex answers 400 to a delete when it can't write to the file.
- Each placeholder gets a random padding block so identical files aren't treated as the same video.

## Installing for a user

1. Find out how the script's machine and Plex each see the shared folder. This is the usual cause of problems.
2. Have the user put secrets in `config.env` themselves, with mode 600.
3. Run `--setup`, then a single update, and check the library in Plex before enabling the service.

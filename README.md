# plex-arr-downloading

See what Radarr, Sonarr and Lidarr are downloading, inside Plex.

Each active download appears in a **Downloading** library with its poster, artwork and description. The title shows the percentage (`45% - Interstellar`) and Plex's own progress bar fills up to match. When a download is imported, its entry disappears and Plex scans just that item's folder, so the real file shows up straight away.

Albums from Lidarr get their own **Downloading Music** library, with the percentage on both the album and the artist.

Optionally, deleting a download in Plex [cancels it](#cancel-from-plex), and dead downloads are [swapped for another copy](#swap-dead-downloads).

## You need

- Python 3.8+ (no extra packages)
- Plex, plus at least one of Radarr, Sonarr and Lidarr
- A folder that both this script and Plex can access

## Install

```sh
sudo git clone https://github.com/TechLevelZero/plex-arr-downloading /opt/plex-arr-downloading
sudo chown -R "$USER" /opt/plex-arr-downloading
cd /opt/plex-arr-downloading
cp config.example.env config.env && chmod 600 config.env
```

Fill in `config.env`:

| Setting | What it is |
|---|---|
| `PLEX_URL`, `PLEX_TOKEN` | Your server and [its token](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/) (the server owner's) |
| `RADARR_*`, `SONARR_*`, `LIDARR_*` | URL and API key (Settings > General). Set at least one app |
| `QBITTORRENT_*` | Optional: URL, username and password, for [more exact labels](#labels) |
| `DOWNLOADING_DIR` | The folder for placeholders, as this script sees it |
| `PLEX_DOWNLOADING_DIR` | The same folder, as Plex sees it |
| `MUSIC_DOWNLOADING_DIR`, `PLEX_MUSIC_DOWNLOADING_DIR` | Only for Lidarr: a second folder for albums, as each side sees it |
| `CANCEL_ON_DELETE` | `1` to cancel downloads by deleting them in Plex. Off by default |
| `SWAP_DEAD_AFTER` | Minutes before a dead download is swapped, e.g. `30`. Off by default |
| `PATH_MAP` | Only if the apps and Plex see your media at different paths, e.g. `/data=/media` |

Use new, empty folders that aren't inside another Plex library. Then:

```sh
python3 plex_downloading.py --setup   # creates the folders and Plex libraries
python3 plex_downloading.py           # updates once
python3 plex_downloading.py --loop    # updates every 60 seconds
```

To run it in the background, set `User=` in `systemd/plex-downloading.service`, then:

```sh
sudo cp systemd/plex-downloading.service /etc/systemd/system/
sudo systemctl enable --now plex-downloading
```

**Updating from an earlier version:** run `git pull`, add any new settings to `config.env`, run `--setup` again, then `sudo systemctl restart plex-downloading`.

## Labels

Titles start with the percentage, or with what is holding the download up:

| Label | Meaning |
|---|---|
| `45%` | Downloading |
| `Queued` | Waiting its turn |
| `Starting` | Getting ready, nothing received yet |
| `FNC` | Found no connections: no one to download from yet (needs `QBITTORRENT_*`) |
| `Stalled` | No data is coming through right now |
| `Paused` | Stopped in the download client |
| `Checking`, `Error` | As reported by qBittorrent (needs `QBITTORRENT_*`) |
| `Importing` | Finished, being moved into your library |
| `Import problem` | Finished, but the app couldn't import it. Check its queue |

A download that is partly done shows both, such as `45% Stalled`. Without `QBITTORRENT_*`, labels come from what Radarr, Sonarr and Lidarr report, so they work with other download clients too.

## Cancel from Plex

With `CANCEL_ON_DELETE=1`, choosing **Delete** on an item in a Downloading library removes that download and its partial files, and stops monitoring the film, album or episodes so it isn't grabbed again. Deleting a show cancels all its current downloads. Deleting an artist cancels all their downloading albums.

Plex must be allowed to delete media (Settings > Library) and have write access to the folder. **If you give Plex write access to your whole media share, Delete also removes real files in your other libraries.** To avoid that, give it write access to the Downloading folders only.

To undo a cancel, turn monitoring back on in the app and search again.

## Swap dead downloads

With `SWAP_DEAD_AFTER=30` and `QBITTORRENT_*` set, a torrent that has received nothing after 30 minutes of trying is removed and blocklisted, and Radarr, Sonarr or Lidarr searches for another copy.

- **Needed in each app:** turn on automatic redownloading under Settings > Download Clients > Failed Download Handling. Without it, nothing is swapped.
- **Left alone:** anything that has received 1 MB or more, even if it stalls later, and torrents you added to qBittorrent yourself.
- **Doesn't count as trying:** waiting in qBittorrent's queue, being stopped, or qBittorrent being offline.
- **Limit:** 5 swaps a day per film, episode or album.
- If there is no other copy, the download simply disappears. The app still picks one up if it is posted later.

## How it works

Every download gets a tiny black placeholder video that is 100 minutes long, so 1% is 1 minute "watched". Placeholders are unlinked from the real film, so playing one doesn't affect your watch history. Albums get a 10-second silent track instead, and no progress bar.

## Good to know

- 0% and 1% show no bar, because Plex ignores positions that short.
- The bar is only visible to the account that owns the token. Everyone else still sees the percentage in the title.
- Downloads can appear in Continue Watching. To stop that, change the library's Visibility under Advanced.
- If you use Seerr or Overseerr, don't enable this library there, or titles may be marked as available too early.
- The script itself only deletes files named like `Title (2020) [movie-12].mkv` or `Album [album-12].flac`, under 1 MB, in the Downloading folders.
- Leave the hidden `.plex-arr-downloading` file in those folders. It stops an unmounted drive looking like you deleted everything.
- Tested with Plex 1.43, Radarr 7, Sonarr 4 and Lidarr 3 on Linux. TV downloads and cancelling have only been tested with sample data so far.

Not affiliated with Plex, Radarr, Sonarr or Lidarr. MIT licensed.

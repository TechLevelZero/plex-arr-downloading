# plex-arr-downloading

See what Radarr and Sonarr are downloading, inside Plex.

Each active download appears in a **Downloading** library with its poster, artwork and description. The title shows the percentage (`45% - Interstellar`) and Plex's own progress bar fills up to match. When a download is imported, its entry disappears and Plex scans just that item's folder, so the real file shows up straight away.

## You need

- Python 3.8+ (no extra packages)
- Plex, plus Radarr and/or Sonarr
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
| `RADARR_*`, `SONARR_*` | URL and API key (Settings > General). Set one app or both |
| `DOWNLOADING_DIR` | The folder for placeholders, as this script sees it |
| `PLEX_DOWNLOADING_DIR` | The same folder, as Plex sees it |
| `PATH_MAP` | Only if Radarr/Sonarr and Plex see your media at different paths, e.g. `/data=/media` |

Use a new, empty folder that isn't inside another Plex library. Then:

```sh
python3 plex_downloading.py --setup   # creates the folder and the Plex library
python3 plex_downloading.py           # updates once
python3 plex_downloading.py --loop    # updates every 60 seconds
```

To run it in the background, set `User=` in `systemd/plex-downloading.service`, then:

```sh
sudo cp systemd/plex-downloading.service /etc/systemd/system/
sudo systemctl enable --now plex-downloading
```

## How it works

Every download gets a tiny black placeholder video that is 100 minutes long, so 1% is 1 minute "watched". Placeholders are unlinked from the real film, so playing one doesn't affect your watch history.

## Good to know

- 0% and 1% show no bar, because Plex ignores positions that short.
- The bar is only visible to the account that owns the token. Everyone else still sees the percentage in the title.
- Downloads can appear in Continue Watching. To stop that, change the library's Visibility under Advanced.
- If you use Seerr or Overseerr, don't enable this library there, or titles may be marked as available too early.
- Only files named like `Title (2020) [movie-12].mkv` and under 1 MB are ever deleted, and only in `DOWNLOADING_DIR`.
- Tested with Plex 1.43, Radarr 7 and Sonarr 4 on Linux. TV downloads have only been tested with sample data so far.

Not affiliated with Plex, Radarr or Sonarr. MIT licensed.

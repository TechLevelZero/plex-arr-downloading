#!/usr/bin/env python3
"""Show active Radarr, Sonarr and Lidarr downloads in Plex, with live progress.

Usage: plex_downloading.py [--config FILE] [--setup | --loop]
  --setup  create the folders and Plex libraries, then exit
  --loop   keep running, updating every INTERVAL seconds (default: update once and exit)
"""
import argparse, datetime, http.cookiejar, json, os, re, sys, time
import urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OURS = re.compile(r"\[((?:movie|tv)-\d+)\]\.mkv$")  # only files named like this are ever deleted
MAX_PLACEHOLDER = 1_000_000                          # ...and only if they are smaller than this
OURS_MUSIC = re.compile(r"\[(album-\d+)\]\.flac$")
MARKER = ".plex-arr-downloading"                     # shows that the real folder is there, not an empty mount point
# app: (item type, queue options, API version, import event)
APPS = {"radarr": ("movie", "includeMovie=true", "v3", "downloadFolderImported"),
        "sonarr": ("series", "includeSeries=true&includeEpisode=true", "v3", "downloadFolderImported"),
        "lidarr": ("artist", "includeArtist=true&includeAlbum=true", "v1", "trackFileImported")}
# app: (endpoint that stops monitoring, its list of ids, the id in a queue row)
UNMONITOR = {"radarr": ("movie/editor", "movieIds", "movieId"), "sonarr": ("episode/monitor", "episodeIds", "episodeId"),
             "lidarr": ("album/monitor", "albumIds", "albumId")}
CFG = {}
TORRENTS = {}  # what qBittorrent says about each download, by hash
ONLINE = [False]  # whether qBittorrent has a working connection
NOTHING = 1_000_000  # a download that received less than this many bytes counts as dead...
MAX_SWAPS = 5        # ...and is swapped at most this often per film, episode or album in 24 hours


def load_config(path):
    values = {}
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip().strip("\"'")
    values.update({k: v for k, v in os.environ.items() if k.startswith(("PLEX_", "RADARR_", "SONARR_", "LIDARR_", "MUSIC_", "QBITTORRENT_")) or
                   k in ("DOWNLOADING_DIR", "CANCEL_ON_DELETE", "SWAP_DEAD_AFTER", "LIBRARY_NAME", "LIBRARY_LANGUAGE", "PATH_MAP", "STATE_FILE", "INTERVAL")})
    values.setdefault("LIBRARY_NAME", "Downloading")
    values.setdefault("MUSIC_LIBRARY_NAME", "Downloading Music")
    values.setdefault("LIBRARY_LANGUAGE", "en-US")
    values.setdefault("STATE_FILE", os.path.join(HERE, "state.json"))
    CFG.clear(); CFG.update(values)
    if not apps():
        sys.exit("Set the URL and API key for at least one of Radarr, Sonarr and Lidarr")
    needed = ["PLEX_URL", "PLEX_TOKEN"]
    needed += ["DOWNLOADING_DIR", "PLEX_DOWNLOADING_DIR"] if video_apps() else []
    needed += ["MUSIC_DOWNLOADING_DIR", "PLEX_MUSIC_DOWNLOADING_DIR"] if "lidarr" in apps() else []
    needed += ["QBITTORRENT_URL"] if swap_after() else []
    missing = [k for k in needed if not CFG.get(k)]
    if missing:
        sys.exit("Missing settings: " + ", ".join(missing))


def swap_after():
    """Seconds a download may receive nothing before it is swapped, or 0 if that is turned off."""
    try:
        return max(0, int(CFG.get("SWAP_DEAD_AFTER") or 0)) * 60
    except ValueError:
        sys.exit("SWAP_DEAD_AFTER must be a number of minutes")


def video_apps():
    return [a for a in apps() if a != "lidarr"]


def apps():
    return [a for a in APPS if CFG.get(f"{a.upper()}_URL") and CFG.get(f"{a.upper()}_API_KEY")]


def plex(path, method="GET", /, **params):
    url = CFG["PLEX_URL"].rstrip("/") + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, method=method, headers={"X-Plex-Token": CFG["PLEX_TOKEN"], "Accept": "application/json"})
    body = urllib.request.urlopen(req, timeout=20).read()
    return json.loads(body).get("MediaContainer", {}) if body.strip().startswith(b"{") else {}


def arr(app, path, method="GET", body=None):
    req = urllib.request.Request(f"{CFG[app.upper() + '_URL'].rstrip('/')}/api/{APPS[app][2]}/{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Api-Key": CFG[app.upper() + "_API_KEY"], "Content-Type": "application/json"})
    reply = urllib.request.urlopen(req, timeout=30).read()
    return json.loads(reply) if reply.strip() else None


def queue(app):
    return arr(app, f"queue?pageSize=500&{APPS[app][1]}")["records"]


def read_torrents():
    """Optional: ask qBittorrent for the real state of each download. Without it, label() uses what the apps report."""
    TORRENTS.clear()
    ONLINE[0] = False
    base = CFG.get("QBITTORRENT_URL", "").rstrip("/")
    if not base:
        return
    try:
        web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        login = urllib.parse.urlencode({"username": CFG.get("QBITTORRENT_USERNAME", ""), "password": CFG.get("QBITTORRENT_PASSWORD", "")})
        web.open(urllib.request.Request(base + "/api/v2/auth/login", data=login.encode(), headers={"Referer": base}), timeout=10).read()
        TORRENTS.update({t["hash"].lower(): t for t in json.load(web.open(base + "/api/v2/torrents/info", timeout=10))})
        ONLINE[0] = json.load(web.open(base + "/api/v2/transfer/info", timeout=10)).get("connection_status") != "disconnected"
    except (OSError, ValueError) as e:
        print("qBittorrent state not available:", e, flush=True)


def label(rows, pct):
    """The start of a title: the percentage, or what is holding the download up."""
    some = f"{pct}% " if pct else ""
    if any(r.get("trackedDownloadState") in ("importFailed", "importBlocked") for r in rows):
        return "Import problem"
    torrents = [TORRENTS[h] for h in {(r.get("downloadId") or "").lower() for r in rows} if h in TORRENTS]
    if not torrents:
        return label_from_app(rows, pct, some)
    if all(t["progress"] == 1 for t in torrents):
        return "Importing"
    torrents = [t for t in torrents if t["progress"] < 1]
    states = {t["state"] for t in torrents}
    if states & {"downloading", "forcedDL"}:
        return f"{pct}%"
    if any(s.startswith("checking") or s == "moving" for s in states):
        return some + "Checking"
    if states & {"metaDL", "forcedMetaDL", "stalledDL"}:
        if not any(t["num_seeds"] + t["num_leechs"] for t in torrents):
            return some + "FNC"  # found no connections
        return some + "Stalled" if pct else "Starting"
    if "queuedDL" in states:
        return some + "Queued"
    if states & {"stoppedDL", "pausedDL"}:
        return some + "Paused"
    if states & {"error", "missingFiles"}:
        return some + "Error"
    return f"{pct}%"


def label_from_app(rows, pct, some):
    status = {r.get("status") for r in rows}
    message = " ".join(r.get("errorMessage") or "" for r in rows).lower()
    if "downloading" in status or not status - {None}:
        return f"{pct}%"
    if status == {"completed"}:
        return "Importing"
    if "stalled" in message:
        return some + "Stalled"
    if "metadata" in message:
        return "Starting"
    if "queued" in status:
        return some + "Queued"
    if "paused" in status:
        return some + "Paused"
    return f"{pct}%"


def find_dead(state, now):
    """Add up how long each download has been trying without receiving anything, and return the dead ones."""
    waiting, dead = state.setdefault("waiting", {}), []
    gap = min(max(now - state.get("last_dead_check", now), 0), 600)  # time the script wasn't running doesn't count
    state["last_dead_check"] = now
    for h in [h for h in waiting if h not in TORRENTS]:
        del waiting[h]
    for h, t in TORRENTS.items():
        if t["progress"] > 0 or t["downloaded"] >= NOTHING:
            waiting.pop(h, None)
        elif h not in waiting:
            waiting[h] = 0
        else:  # queued or stopped downloads, and time offline, don't count
            if ONLINE[0] and t["state"] in ("metaDL", "forcedMetaDL", "stalledDL", "downloading", "forcedDL"):
                waiting[h] += gap
            if waiting[h] >= swap_after():
                dead.append(h)
    return dead


def swap_dead(state, now):
    """Remove and blocklist downloads that received nothing, so the app searches for another copy."""
    if not swap_after() or not TORRENTS:
        return
    dead = find_dead(state, now)
    swaps = {k: [t for t in times if now - t < 86400] for k, times in state.get("swaps", {}).items()}
    state["swaps"] = swaps = {k: times for k, times in swaps.items() if times}
    for app in apps() if dead else ():
        try:
            rows = queue(app)
            for h in dead:
                mine = [r for r in rows if (r.get("downloadId") or "").lower() == h]
                if not mine:
                    continue  # another app's, or added by hand
                key, name = f"{app}-{mine[0].get(UNMONITOR[app][2])}", TORRENTS[h]["name"]
                if len(swaps.get(key, [])) >= MAX_SWAPS:
                    continue
                if not arr(app, "config/downloadclient").get("autoRedownloadFailed"):
                    print(f"not swapped, because {app} is not set to search again after a failed download:", name); continue
                try:
                    arr(app, f"queue/{mine[0]['id']}?removeFromClient=true&blocklist=true&skipRedownload=false", "DELETE")
                except urllib.error.HTTPError as e:
                    if e.code != 404:
                        raise
                swaps.setdefault(key, []).append(now)
                state["waiting"].pop(h, None)
                print("swapped, because nothing was received:", name)
        except OSError as e:
            print("Could not swap in", app, "- will retry:", e, flush=True)


def cancel(app, rows):
    """Stop monitoring first, so it isn't grabbed again, then remove the download and its partial files."""
    path, field, row_id = UNMONITOR[app]
    arr(app, path, "PUT", {field: sorted({r[row_id] for r in rows}), "monitored": False})
    for r in rows:
        try:
            arr(app, f"queue/{r['id']}?removeFromClient=true&blocklist=false&skipRedownload=true", "DELETE")
        except urllib.error.HTTPError as e:
            if e.code != 404:  # 404: already gone with the rest of its season pack
                raise


def check_marker(folder, prefixes, state):
    """Stop if placeholders were here before but the marker is gone: that is a missing drive, not a user deleting things."""
    marker = os.path.join(folder, MARKER)
    if not os.path.exists(marker):
        if any(k.startswith(prefixes) for k in state.setdefault("placed", {})):
            raise FileNotFoundError(f"{marker} is missing. Is the drive mounted? If the folder is right, run --setup.")
        open(marker, "w").close()


def handle_deleted(want, disk, state, find):
    """A placeholder that Plex was showing, but whose file is gone, was deleted by the user: cancel that download."""
    placed, recent = state.setdefault("placed", {}), state.setdefault("cancelled", {})
    now, changed = time.time(), False
    for key in [k for k, t in recent.items() if now - t > 180]:
        del recent[key]
    for key in list(want):
        if key in recent:  # the app can keep listing a cancelled download for a little longer
            del want[key]
        elif key in placed and key not in disk and CFG.get("CANCEL_ON_DELETE", "").lower() in ("1", "true", "yes", "on"):
            app, rows = find(key)
            if any(r.get("trackedDownloadState") in ("importing", "imported") for r in rows):
                continue  # already finished
            cancel(app, rows)
            recent[key] = now
            del placed[key], want[key]
            changed = True
            print("cancelled, because it was deleted in Plex:", key)
    return changed


def remember(prefixes, want, have, state):
    placed = state["placed"]
    for key in [k for k in placed if k.startswith(prefixes) and k not in want]:
        del placed[key]
    placed.update({k: 1 for k in want if k in have})


def wanted(records):
    """Turn queue records into one entry per movie or show."""
    out = {}
    for app, rows in records.items():
        kind = APPS[app][0]
        groups = {}
        for r in rows:
            if r.get(kind):  # a season pack has one row per episode; count each download once
                groups.setdefault(r[kind + "Id"], {})[r.get("downloadId") or r["id"]] = r
        for item_id, group in groups.items():
            downloads = list(group.values())
            media = downloads[0][kind]
            size = sum(r["size"] for r in downloads)
            left = sum(r["sizeleft"] for r in downloads)
            pct = int(100 * (size - left) / size) if size else 0
            name = media["title"]
            if kind == "series":
                seasons = sorted({r["episode"]["seasonNumber"] for r in rows if r.get("seriesId") == item_id and r.get("episode")})
                name += "".join(f" S{n:02d}" for n in seasons)
            images = {i["coverType"]: i.get("remoteUrl") for i in media.get("images", [])}
            key = f"{'movie' if kind == 'movie' else 'tv'}-{item_id}"
            safe = re.sub(r'[\\/:*?"<>|\[\]\s]+', " ", media["title"]).strip(" .")
            out[key] = dict(pct=pct, title=f"{label(downloads, pct)} - {name}", file=f"{safe} ({media.get('year')}) [{key}].mkv",
                            date=(media.get("inCinemas") or media.get("firstAired") or f"{media.get('year') or 2000}-01-01")[:10],
                            summary=media.get("overview") or "", rating=media.get("certification") or "",
                            genres=media.get("genres") or [], poster=images.get("poster"), art=images.get("fanart"))
    return out


def section(music=False):
    pre = "MUSIC_" if music else ""
    for d in plex("/library/sections").get("Directory", []):
        if d["title"] == CFG[pre + "LIBRARY_NAME"] and [l["path"] for l in d["Location"]] == [CFG[f"PLEX_{pre}DOWNLOADING_DIR"].rstrip("/")]:
            return d["key"]


def items(sec):
    out = {}
    for m in plex(f"/library/sections/{sec}/all", type=1).get("Metadata", []):
        k = OURS.search(m["Media"][0]["Part"][0]["file"])
        if k:
            out[k[1]] = m
    return out


def write_placeholder(path):
    # A unique, valid MKV padding block stops Plex mistaking one placeholder for another.
    pad = os.urandom(200)
    with open(os.path.join(HERE, "placeholder.mkv"), "rb") as src, open(path, "wb") as dst:
        dst.write(src.read() + b"\xec" + bytes([0x40 | len(pad) >> 8, len(pad) & 255]) + pad)


def set_progress(item, pct):
    # The placeholder is 100 minutes long, so 1% = 1 minute. Plex ignores positions of a minute or less.
    goal = pct * 60000 if pct >= 2 else 0
    if (item.get("viewOffset") or 0) == goal and not item.get("viewCount"):
        return
    who = dict(key=item["ratingKey"], identifier="com.plexapp.plugins.library")
    if item.get("viewCount") or not goal:
        plex("/:/unscrobble", **who)
    if goal:
        plex("/:/progress", time=goal, state="stopped", **who)


def drop_leftovers(have):
    """Plex keeps old entries when a library folder is empty, so remove ours directly once their files are gone."""
    for item in have.values():
        name = os.path.basename(item["Media"][0]["Part"][0]["file"])
        if OURS.search(name) and not os.path.exists(os.path.join(CFG["DOWNLOADING_DIR"], name)):
            try:
                plex(f"/library/metadata/{item['ratingKey']}", "DELETE")
            except urllib.error.HTTPError as e:
                if e.code != 404:  # already gone
                    raise


def sync(records, state):
    folder = CFG["DOWNLOADING_DIR"]
    if not os.path.isdir(folder):
        sys.exit(f"{folder} does not exist. Is the drive mounted? For a new install, run --setup.")
    sec = section()
    if not sec:
        sys.exit("Plex library not found. Run with --setup first.")
    check_marker(folder, ("movie-", "tv-"), state)
    want = wanted(records)
    disk = {m[1]: f for f in os.listdir(folder) if (m := OURS.search(f))}

    def find(key):
        app = "radarr" if key.startswith("movie-") else "sonarr"
        return app, [r for r in records[app] if r.get(APPS[app][0] + "Id") == int(key.split("-")[1])]
    changed = handle_deleted(want, disk, state, find)
    for key, name in disk.items():
        path = os.path.join(folder, name)
        if key not in want and os.path.getsize(path) < MAX_PLACEHOLDER:
            os.remove(path); changed = True; print("removed", name)
    for key, w in want.items():
        if key not in disk:
            write_placeholder(os.path.join(folder, w["file"])); changed = True; print("added", w["file"])
    have = items(sec)
    if changed or set(have) != set(want):
        plex(f"/library/sections/{sec}/refresh")
        for _ in range(20):
            time.sleep(1.5)
            have = items(sec)
            if set(have) == set(want):
                break
            if not want:
                drop_leftovers(have)
    remember(("movie-", "tv-"), want, have, state)
    done = state.setdefault("details", {})
    for key, w in want.items():
        item = have.get(key)
        if not item:
            print("Plex has not picked this up yet:", w["file"]); continue
        rk, edit = item["ratingKey"], {}
        new = done.get(key) != rk
        if item.get("guid", "").startswith("plex://"):  # unlink from the real film, so its watch history is safe
            plex(f"/library/metadata/{rk}/unmatch", "PUT"); time.sleep(1.5); new = True
        if new or item["title"] != w["title"]:
            edit.update({"title.value": w["title"], "title.locked": 1})
        if new:
            for field, value in (("summary", w["summary"]), ("contentRating", w["rating"]), ("originallyAvailableAt", w["date"]), ("year", w["date"][:4])):
                edit.update({f"{field}.value": value, f"{field}.locked": 1})
            edit.update({f"genre[{n}].tag.tag": g for n, g in enumerate(w["genres"])})
        if edit:
            plex(f"/library/sections/{sec}/all", "PUT", type=1, id=rk, **edit)
        if new:
            for kind in ("poster", "art"):
                if w[kind]:
                    plex(f"/library/metadata/{rk}/{kind}s", "POST", url=w[kind])
            plex(f"/library/sections/{sec}/all", "PUT", type=1, id=rk, **{"thumb.locked": 1, "art.locked": 1})
            done[key] = rk
        set_progress(item, w["pct"])
    for key in [k for k in done if k not in want]:
        del done[key]


def wanted_music(rows):
    """Turn Lidarr queue rows into one entry per album. The artist shows the average of their albums."""
    groups, by_artist, out = {}, {}, {}
    for r in rows:
        if r.get("album") and r.get("artist"):
            groups.setdefault(r["albumId"], {})[r.get("downloadId") or r["id"]] = r

    def clean(name):
        return re.sub(r'[\\/:*?"<>|\[\]\s]+', " ", name).strip(" .") or "Unknown"
    for album_id, group in groups.items():
        downloads = list(group.values())
        album, artist = downloads[0]["album"], downloads[0]["artist"]["artistName"]
        size = sum(r["size"] for r in downloads)
        left = sum(r["sizeleft"] for r in downloads)
        pct = int(100 * (size - left) / size) if size else 0
        text = label(downloads, pct)
        by_artist.setdefault(artist, []).append((pct, text))
        cover = next((i.get("remoteUrl") for i in album.get("images", []) if i["coverType"] == "cover"), None)
        out[f"album-{album_id}"] = dict(title=f"{text} - {album['title']}", album=album["title"], artist=artist, cover=cover,
                                        date=(album.get("releaseDate") or "")[:10],
                                        file=os.path.join(clean(artist), clean(album["title"]), f"{clean(album['title'])} [album-{album_id}].flac"))
    for w in out.values():
        albums = by_artist[w["artist"]]
        same = len({text for _, text in albums}) == 1
        w["artist_title"] = f"{albums[0][1] if same else str(sum(pct for pct, _ in albums) // len(albums)) + '%'} - {w['artist']}"
    return out


def write_music_placeholder(path, w):
    """Copy the silent clip, replacing its tags with this album's."""
    with open(os.path.join(HERE, "placeholder.flac"), "rb") as f:
        data = f.read()
    pos, info, last = 4, b"", False
    while not last:
        last, kind, size = data[pos] & 128, data[pos] & 127, int.from_bytes(data[pos + 1:pos + 4], "big")
        if kind == 0:
            info = data[pos + 4:pos + 4 + size]
        pos += 4 + size

    def field(value):
        return len(value).to_bytes(4, "little") + value
    tags = dict(ARTIST=w["artist"], ALBUMARTIST=w["artist"], ALBUM=w["album"], TITLE="Still downloading", TRACKNUMBER="1", DATE=w["date"])
    tags = [f"{k}={v}".encode() for k, v in tags.items() if v]
    comment = field(b"plex-arr-downloading") + len(tags).to_bytes(4, "little") + b"".join(map(field, tags))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"fLaC\0" + len(info).to_bytes(3, "big") + info + b"\x84" + len(comment).to_bytes(3, "big") + comment + data[pos:])


def music_items(sec):
    """Return our tracks in Plex, and those whose file is gone."""
    have, gone, root = {}, [], CFG["PLEX_MUSIC_DOWNLOADING_DIR"].rstrip("/")
    for m in plex(f"/library/sections/{sec}/all", type=10).get("Metadata", []):
        name = m["Media"][0]["Part"][0]["file"]
        k = OURS_MUSIC.search(name)
        if k and name.startswith(root + "/"):
            if os.path.exists(os.path.join(CFG["MUSIC_DOWNLOADING_DIR"], name[len(root) + 1:])):
                have[k[1]] = m
            else:
                gone.append(m)
    return have, gone


def sync_music(rows, state):
    folder = CFG["MUSIC_DOWNLOADING_DIR"].rstrip("/")
    sec = section(music=True)
    if not sec or not os.path.isdir(folder):
        raise FileNotFoundError("the music folder or Plex library was not found. Is the drive mounted? For a new install, run --setup.")
    check_marker(folder, ("album-",), state)
    want = wanted_music(rows)
    disk = {m[1]: os.path.join(d, f) for d, _, files in os.walk(folder) for f in files if (m := OURS_MUSIC.search(f))}
    changed = handle_deleted(want, disk, state, lambda key: ("lidarr", [r for r in rows if r.get("albumId") == int(key.split("-")[1])]))
    for key, path in disk.items():
        if key not in want and os.path.getsize(path) < MAX_PLACEHOLDER:
            os.remove(path); changed = True; print("removed", os.path.basename(path))
            for parent in (os.path.dirname(path), os.path.dirname(os.path.dirname(path))):
                if parent.startswith(folder + "/") and not os.listdir(parent):
                    os.rmdir(parent)
    for key, w in want.items():
        if key not in disk:
            write_music_placeholder(os.path.join(folder, w["file"]), w); changed = True; print("added", w["file"])
    have, gone = music_items(sec)
    if changed or gone or set(have) != set(want):
        plex(f"/library/sections/{sec}/refresh")
        for _ in range(14):
            time.sleep(1.5)
            have, gone = music_items(sec)
            for m in gone:  # Plex can keep entries whose file is gone
                try:
                    plex(f"/library/metadata/{m['ratingKey']}", "DELETE")
                except urllib.error.HTTPError as e:
                    if e.code != 404:
                        raise
            if set(have) == set(want):
                break
    remember(("album-",), want, have, state)
    done = state.setdefault("music", {})
    shown = {m["ratingKey"]: m for t in (8, 9) for m in plex(f"/library/sections/{sec}/all", type=t).get("Metadata", [])} if want else {}
    for key, w in want.items():
        if key not in have:
            print("Plex has not picked this up yet:", w["file"]); continue
        album, artist = have[key]["parentRatingKey"], have[key]["grandparentRatingKey"]
        owner = {"artist.id.value": artist}  # Plex rejects album edits without this
        if shown.get(album, {}).get("title") != w["title"]:
            plex(f"/library/sections/{sec}/all", "PUT", type=9, id=album, **{"title.value": w["title"], "title.locked": 1}, **owner)
        if shown.get(artist, {}).get("title") != w["artist_title"]:
            plex(f"/library/sections/{sec}/all", "PUT", type=8, id=artist, **{"title.value": w["artist_title"], "title.locked": 1})
        if done.get(key) != album:
            if w["cover"]:
                plex(f"/library/metadata/{album}/posters", "POST", url=w["cover"])
                plex(f"/library/sections/{sec}/all", "PUT", type=9, id=album, **{"thumb.locked": 1}, **owner)
                if not shown.get(artist, {}).get("thumb"):
                    plex(f"/library/metadata/{artist}/posters", "POST", url=w["cover"])
            done[key] = album
    for key in [k for k in done if k not in want]:
        del done[key]


def to_plex_path(path):
    for pair in filter(None, CFG.get("PATH_MAP", "").split(";")):
        a, b = (p.strip().rstrip("/") for p in pair.split("=", 1))
        if path == a or path.startswith(a + "/"):
            return b + path[len(a):]
    return path


def scan_imports(app, state):
    """Ask Plex to scan only the folders of newly imported downloads."""
    now = datetime.datetime.now(datetime.timezone.utc)
    kind, event = APPS[app][0], APPS[app][3]
    since = state.get("since_" + app) or state.get("since") or now.isoformat()
    folders = [(l["path"], d["key"]) for d in plex("/library/sections").get("Directory", []) for l in d["Location"]]
    events = arr(app, f"history/since?eventType={event}&date=" + urllib.parse.quote(since))
    for item_id in {e[kind + "Id"] for e in events}:
        try:
            path = to_plex_path(arr(app, f"{kind}/{item_id}")["path"])
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue  # deleted from the app since
            raise
        for root, key in folders:
            if path.startswith(root.rstrip("/") + "/"):
                plex(f"/library/sections/{key}/refresh", path=path); print("scanned", path)
    state["since_" + app] = (now - datetime.timedelta(seconds=5)).isoformat()


def setup():
    for music in [False] * bool(video_apps()) + [True] * ("lidarr" in apps()):
        pre = "MUSIC_" if music else ""
        name, folder = CFG[pre + "LIBRARY_NAME"], CFG[pre + "DOWNLOADING_DIR"]
        os.makedirs(folder, exist_ok=True)
        open(os.path.join(folder, MARKER), "w").close()
        if section(music):
            print(name, "library already exists"); continue
        # A movie library, because "Other Videos" libraries crop posters to widescreen
        kind, agent, scanner = ("artist", "tv.plex.agents.music", "Plex Music") if music else ("movie", "tv.plex.agents.movie", "Plex Movie")
        plex("/library/sections", "POST", name=name, type=kind, agent=agent, scanner=scanner,
             language=CFG["LIBRARY_LANGUAGE"], location=CFG[f"PLEX_{pre}DOWNLOADING_DIR"].rstrip("/"))
        print(name, "library created" if section(music) else "library was not created by Plex")


def update():
    try:
        with open(CFG["STATE_FILE"], encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        state = {}
    read_torrents()
    try:
        if video_apps():
            sync({a: queue(a) for a in video_apps()}, state)
            for app in video_apps():
                scan_imports(app, state)
        if "lidarr" in apps():
            try:
                sync_music(queue("lidarr"), state)
                scan_imports("lidarr", state)
            except OSError as e:  # a music problem must not hold up films and TV
                print("Music skipped:", e, flush=True)
        swap_dead(state, time.time())
    finally:
        with open(CFG["STATE_FILE"] + ".tmp", "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.replace(CFG["STATE_FILE"] + ".tmp", CFG["STATE_FILE"])


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default=os.path.join(HERE, "config.env"))
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--setup", action="store_true")
    mode.add_argument("--loop", action="store_true")
    a = p.parse_args()
    load_config(a.config)
    if a.setup:
        return setup()
    while True:
        try:
            update()
        except OSError as e:  # includes network and HTTP errors
            if not a.loop:
                sys.exit(f"Update failed: {e}")
            print("Update failed, will retry:", e, flush=True)
        if not a.loop:
            return
        time.sleep(int(CFG.get("INTERVAL", 60)))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Show active Radarr/Sonarr downloads in a Plex library, with live progress.

Usage: plex_downloading.py [--config FILE] [--setup | --loop]
  --setup  create the folder and the Plex library, then exit
  --loop   keep running, updating every INTERVAL seconds (default: update once and exit)
"""
import argparse, datetime, json, os, re, sys, time
import urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OURS = re.compile(r"\[((?:movie|tv)-\d+)\]\.mkv$")  # only files named like this are ever deleted
MAX_PLACEHOLDER = 1_000_000                          # ...and only if they are smaller than this
APPS = {"radarr": ("movie", "includeMovie=true"), "sonarr": ("series", "includeSeries=true&includeEpisode=true")}
CFG = {}


def load_config(path):
    values = {}
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip().strip("\"'")
    values.update({k: v for k, v in os.environ.items() if k.startswith(("PLEX_", "RADARR_", "SONARR_")) or
                   k in ("DOWNLOADING_DIR", "LIBRARY_NAME", "LIBRARY_LANGUAGE", "PATH_MAP", "STATE_FILE", "INTERVAL")})
    missing = [k for k in ("PLEX_URL", "PLEX_TOKEN", "DOWNLOADING_DIR", "PLEX_DOWNLOADING_DIR") if not values.get(k)]
    if missing:
        sys.exit("Missing settings: " + ", ".join(missing))
    values.setdefault("LIBRARY_NAME", "Downloading")
    values.setdefault("LIBRARY_LANGUAGE", "en-US")
    values.setdefault("STATE_FILE", os.path.join(HERE, "state.json"))
    CFG.clear(); CFG.update(values)
    if not apps():
        sys.exit("Set RADARR_URL and RADARR_API_KEY, SONARR_URL and SONARR_API_KEY, or both")


def apps():
    return [a for a in APPS if CFG.get(f"{a.upper()}_URL") and CFG.get(f"{a.upper()}_API_KEY")]


def plex(path, method="GET", /, **params):
    url = CFG["PLEX_URL"].rstrip("/") + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, method=method, headers={"X-Plex-Token": CFG["PLEX_TOKEN"], "Accept": "application/json"})
    body = urllib.request.urlopen(req, timeout=20).read()
    return json.loads(body).get("MediaContainer", {}) if body.strip().startswith(b"{") else {}


def arr(app, path):
    req = urllib.request.Request(f"{CFG[app.upper() + '_URL'].rstrip('/')}/api/v3/{path}", headers={"X-Api-Key": CFG[app.upper() + "_API_KEY"]})
    return json.load(urllib.request.urlopen(req, timeout=20))


def queue():
    return {a: arr(a, f"queue?pageSize=500&{APPS[a][1]}")["records"] for a in apps()}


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
            out[key] = dict(pct=pct, title=f"{pct}% - {name}", file=f"{safe} ({media.get('year')}) [{key}].mkv",
                            date=(media.get("inCinemas") or media.get("firstAired") or f"{media.get('year') or 2000}-01-01")[:10],
                            summary=media.get("overview") or "", rating=media.get("certification") or "",
                            genres=media.get("genres") or [], poster=images.get("poster"), art=images.get("fanart"))
    return out


def section():
    for d in plex("/library/sections").get("Directory", []):
        if d["title"] == CFG["LIBRARY_NAME"] and [l["path"] for l in d["Location"]] == [CFG["PLEX_DOWNLOADING_DIR"].rstrip("/")]:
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
    want = wanted(records)
    disk = {m[1]: f for f in os.listdir(folder) if (m := OURS.search(f))}
    changed = False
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


def to_plex_path(path):
    for pair in filter(None, CFG.get("PATH_MAP", "").split(";")):
        a, b = (p.strip().rstrip("/") for p in pair.split("=", 1))
        if path == a or path.startswith(a + "/"):
            return b + path[len(a):]
    return path


def scan_imports(state):
    """Ask Plex to scan only the folders of newly imported downloads."""
    now = datetime.datetime.now(datetime.timezone.utc)
    since = state.get("since") or now.isoformat()
    folders = [(l["path"], d["key"]) for d in plex("/library/sections").get("Directory", []) for l in d["Location"]]
    for app in apps():
        kind = APPS[app][0]
        events = arr(app, "history/since?eventType=downloadFolderImported&date=" + urllib.parse.quote(since))
        for item_id in {e[kind + "Id"] for e in events}:
            try:
                path = to_plex_path(arr(app, f"{kind}/{item_id}")["path"])
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    continue  # deleted from Radarr/Sonarr since
                raise
            for root, key in folders:
                if path.startswith(root.rstrip("/") + "/"):
                    plex(f"/library/sections/{key}/refresh", path=path); print("scanned", path)
    state["since"] = (now - datetime.timedelta(seconds=5)).isoformat()


def setup():
    os.makedirs(CFG["DOWNLOADING_DIR"], exist_ok=True)
    if section():
        print("Plex library already exists"); return
    plex("/library/sections", "POST", name=CFG["LIBRARY_NAME"], type="movie", agent="tv.plex.agents.movie", scanner="Plex Movie",
         language=CFG["LIBRARY_LANGUAGE"], location=CFG["PLEX_DOWNLOADING_DIR"].rstrip("/"))
    print("Plex library created" if section() else "Plex did not create the library")


def update():
    try:
        with open(CFG["STATE_FILE"], encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        state = {}
    try:
        sync(queue(), state)
        scan_imports(state)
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

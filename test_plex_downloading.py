import os, tempfile, unittest
from unittest import mock
import plex_downloading as pd


def row(kind, left, size=100, download="a", **extra):
    media = {"title": "Some: Title", "year": 2020, "images": [{"coverType": "poster", "remoteUrl": "http://x/p.jpg"}]}
    return {"id": 1, kind + "Id": 7, kind: media, "size": size, "sizeleft": left, "downloadId": download, **extra}


class Tests(unittest.TestCase):
    def test_movie(self):
        w = pd.wanted({"radarr": [row("movie", 55)]})["movie-7"]
        self.assertEqual((w["pct"], w["title"], w["file"]), (45, "45% - Some: Title", "Some Title (2020) [movie-7].mkv"))
        self.assertTrue(pd.OURS.search(w["file"]))

    def test_size_not_known_yet(self):
        self.assertEqual(pd.wanted({"radarr": [row("movie", 0, 0)]})["movie-7"]["pct"], 0)

    def test_season_pack_counts_once(self):
        rows = [row("series", 20, episode={"seasonNumber": 1}) for _ in range(10)]
        rows.append(row("series", 100, download="b", episode={"seasonNumber": 2}))
        self.assertEqual(pd.wanted({"sonarr": rows})["tv-7"]["title"], "40% - Some: Title S01 S02")

    def test_path_map(self):
        pd.CFG.clear(); pd.CFG["PATH_MAP"] = "/data=/media"
        self.assertEqual(pd.to_plex_path("/data/Movies/A"), "/media/Movies/A")
        self.assertEqual(pd.to_plex_path("/database/A"), "/database/A")

    def test_placeholder_is_small_and_unique(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a"), os.path.join(d, "b")
            pd.write_placeholder(a); pd.write_placeholder(b)
            self.assertLess(os.path.getsize(a), pd.MAX_PLACEHOLDER)
            self.assertNotEqual(open(a, "rb").read(), open(b, "rb").read())

    def test_albums(self):
        def album(i, left, download):
            return {"id": i, "albumId": i, "artist": {"artistName": "AC/DC"}, "album": {"title": f"Album {i}", "releaseDate": "2020-01-02T00:00:00Z"},
                    "size": 100, "sizeleft": left, "downloadId": download}
        w = pd.wanted_music([album(1, 50, "a"), album(2, 90, "b")])
        self.assertEqual((w["album-1"]["title"], w["album-1"]["artist_title"]), ("50% - Album 1", "30% - AC/DC"))
        self.assertEqual(w["album-1"]["file"], os.path.join("AC DC", "Album 1", "Album 1 [album-1].flac"))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, w["album-1"]["file"])
            pd.write_music_placeholder(path, w["album-1"])
            data = open(path, "rb").read()
            self.assertTrue(data.startswith(b"fLaC") and b"ALBUM=Album 1" in data and b"DATE=2020-01-02" in data)
            self.assertLess(len(data), pd.MAX_PLACEHOLDER)

    def run_deleted(self, setting, state, disk=(), **extra):
        pd.CFG.clear(); pd.CFG["CANCEL_ON_DELETE"] = setting
        rows = [row("movie", 50, trackedDownloadState="downloading", **extra)]
        want, calls = pd.wanted({"radarr": rows}), []
        with mock.patch.object(pd, "arr", lambda app, path, method="GET", body=None: calls.append((method, path.split("?")[0], body))):
            pd.handle_deleted(want, dict.fromkeys(disk), state, lambda key: ("radarr", rows))
        return want, calls

    def test_delete_cancels_once(self):
        state = {"placed": {"movie-7": 1}}
        want, calls = self.run_deleted("1", state)
        self.assertEqual(calls, [("PUT", "movie/editor", {"movieIds": [7], "monitored": False}), ("DELETE", "queue/1", None)])
        self.assertEqual(want, {})
        self.assertEqual(self.run_deleted("1", state), ({}, []))  # still listed a moment later

    def test_does_not_cancel(self):
        self.assertEqual(self.run_deleted("", {"placed": {"movie-7": 1}})[1], [])                      # turned off
        self.assertEqual(self.run_deleted("1", {})[1], [])                                             # never shown in Plex
        self.assertEqual(self.run_deleted("1", {"placed": {"movie-7": 1}}, disk=["movie-7"])[1], [])   # still there

    def test_labels_from_qbittorrent(self):
        def check(expected, pct, *torrents, **extra):
            pd.TORRENTS.clear()
            pd.TORRENTS.update({str(n): dict(zip(("state", "progress", "num_seeds", "num_leechs"), t)) for n, t in enumerate(torrents)})
            self.assertEqual(pd.label([{"downloadId": str(n), **extra} for n in range(len(torrents))], pct), expected)
        self.addCleanup(pd.TORRENTS.clear)
        check("Queued", 0, ("queuedDL", 0, 0, 0))
        check("FNC", 0, ("metaDL", 0, 0, 0))
        check("Starting", 0, ("stalledDL", 0, 1, 0))
        check("45% Stalled", 45, ("stalledDL", .45, 2, 0))
        check("45% FNC", 45, ("stalledDL", .45, 0, 0))
        check("12%", 12, ("downloading", .12, 3, 0))
        check("Importing", 100, ("stoppedUP", 1, 0, 0))
        check("Import problem", 100, ("stoppedUP", 1, 0, 0), trackedDownloadState="importFailed")
        check("50%", 50, ("stoppedUP", 1, 0, 0), ("downloading", .1, 2, 0))

    def test_labels_from_apps(self):
        pd.TORRENTS.clear()
        for expected, pct, row_ in (("45%", 45, {"status": "downloading"}), ("Queued", 0, {"status": "queued"}), ("30% Paused", 30, {"status": "paused"}),
                                    ("Starting", 0, {"status": "queued", "errorMessage": "qBittorrent is downloading metadata"}),
                                    ("45% Stalled", 45, {"status": "warning", "errorMessage": "The download is stalled with no connections"}),
                                    ("Importing", 100, {"status": "completed"}), ("7%", 7, {})):
            self.assertEqual(pd.label([row_], pct), expected)

    def run_dead(self, minutes, online=True, setting="30", redownload=True, torrent_state="metaDL", **torrent):
        """Check one torrent every 5 minutes. Returns the delete requests and the minute each was sent."""
        pd.CFG.clear(); pd.CFG.update({"SWAP_DEAD_AFTER": setting, "RADARR_URL": "http://x", "RADARR_API_KEY": "x"})
        self.addCleanup(pd.TORRENTS.clear)
        pd.TORRENTS.clear(); pd.TORRENTS["aa"] = {"name": "x", "state": torrent_state, "progress": 0, "downloaded": 0, **torrent}
        pd.ONLINE[0], state, sent = online, {}, []

        def arr(app, path, method="GET", body=None):
            if method == "DELETE":
                sent.append((minute, path))
            return {"autoRedownloadFailed": redownload} if path == "config/downloadclient" else {"records": [{"id": 5, "movieId": 7, "downloadId": "AA"}]}
        with mock.patch.object(pd, "arr", arr), mock.patch("builtins.print"):
            for minute in range(0, minutes + 1, 5):
                pd.swap_dead(state, 1000 + minute * 60)
        return sent

    def test_dead_download_is_swapped(self):
        self.assertEqual(self.run_dead(30), [(30, "queue/5?removeFromClient=true&blocklist=true&skipRedownload=false")])
        self.assertEqual(self.run_dead(25), [])
        self.assertEqual(len(self.run_dead(30, torrent_state="stalledDL")), 1)
        self.assertEqual(len(self.run_dead(600)), pd.MAX_SWAPS)

    def test_not_swapped(self):
        for case in ({"online": False}, {"setting": ""}, {"setting": "0"}, {"redownload": False}, {"downloaded": 5_000_000},
                     {"progress": .4}, {"torrent_state": "queuedDL"}, {"torrent_state": "stoppedDL"}):
            self.assertEqual(self.run_dead(120, **case), [], case)

    def test_missing_drive_is_not_a_delete(self):
        with tempfile.TemporaryDirectory() as d:
            pd.check_marker(d, ("movie-",), {})
            self.assertTrue(os.path.exists(os.path.join(d, pd.MARKER)))
        with tempfile.TemporaryDirectory() as empty:
            with self.assertRaises(FileNotFoundError):
                pd.check_marker(empty, ("movie-",), {"placed": {"movie-7": 1}})


if __name__ == "__main__":
    unittest.main()

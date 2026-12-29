import os, tempfile, unittest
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


if __name__ == "__main__":
    unittest.main()

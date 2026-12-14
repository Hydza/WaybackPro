"""End-to-end test against a fake local 'Wayback' (no internet).

Simulates: paginated CDX, captures in classic HTML and in JSON, a profile holding a
tweet that was never archived on its own, photos deleted from the CDN that only exist
in Wayback in low quality + original, a video only reachable via CDX, a 429 and a
dropped connection.
"""
import json
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from waybackpro.config import Config  # noqa: E402
from waybackpro.export import write_all  # noqa: E402
from waybackpro.pipeline import Archiver  # noqa: E402
from waybackpro.ui import UI  # noqa: E402

JPG = b"\xff\xd8\xff\xe0" + b"J" * 3000
PNG = b"\x89PNG\r\n\x1a\n" + b"P" * 3000
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"M" * 5000

S1, S2, S3, S4 = "1492203955354546179", "1492203955354546200", "1500000000000000001", "1500000000000000002"

TWEET1_HTML = f"""<html><head><meta property="og:image" content="https://pbs.twimg.com/media/PHOTOcdnAAAAAA1.jpg:large"></head><body>
<div class="permalink-tweet-container"><div class="tweet" data-tweet-id="{S1}" data-screen-name="tester">
<p class="js-tweet-text tweet-text">first tweet</p>
<div data-image-url="https://pbs.twimg.com/media/PHOTOcdnAAAAAA1.jpg"></div>
<div data-image-url="https://pbs.twimg.com/media/PHOTOcdxAAAAAA2.jpg"></div>
</div></div>
<div class="replies-to"><div class="tweet" data-tweet-id="{S2}" data-screen-name="tester"><p class="tweet-text">thread</p>
<div data-image-url="https://pbs.twimg.com/media/PHOTOthrAAAAAA3.jpg"></div></div>
<div class="tweet" data-tweet-id="1492203955354546300" data-screen-name="someone_else"><p class="tweet-text">x</p>
<div data-image-url="https://pbs.twimg.com/media/PHOTOajeAAAAAA9.jpg"></div></div></div>
</body></html>"""

TWEET4_JSON = json.dumps({"rest_id": S4, "legacy": {"full_text": "json with video", "created_at": "Sun Mar 06 10:00:00 +0000 2022",
                          "extended_entities": {"media": [{"media_url_https": "https://pbs.twimg.com/ext_tw_video_thumb/777/pu/img/t.jpg"}]}},
                          "core": {"user_results": {"result": {"legacy": {"screen_name": "tester"}}}}})

PROFILE_HTML = f"""<html><body><div class="tweet" data-tweet-id="{S3}" data-screen-name="tester">
<p class="tweet-text">only on the profile</p><div data-image-url="https://pbs.twimg.com/media/PHOTOprfAAAAAA4.png"></div></div></body></html>"""

ARCHIVE = {  # original (no scheme) -> (ts, body)
    f"twitter.com/tester/status/{S1}": ("20220211212103", TWEET1_HTML.encode()),
    f"twitter.com/tester/status/{S4}": ("20220306100000", TWEET4_JSON.encode()),
    "twitter.com/tester": ("20220310000000", PROFILE_HTML.encode()),
    "pbs.twimg.com/media/PHOTOcdxAAAAAA2?format=jpg&name=small": ("20220212000000", JPG[:500] + b"small"),
    "pbs.twimg.com/media/PHOTOcdxAAAAAA2.jpg:orig": ("20220213000000", JPG + b"orig"),
    "pbs.twimg.com/media/PHOTOthrAAAAAA3.jpg": ("20220211212200", JPG + b"thr"),
    "pbs.twimg.com/media/PHOTOprfAAAAAA4.png": ("20220310000001", PNG),
    "video.twimg.com/ext_tw_video/777/pu/vid/1280x720/v.mp4": ("20220306100005", MP4),
    "video.twimg.com/ext_tw_video/777/pu/vid/320x180/v.mp4": ("20220306100006", MP4[:300]),
}
CDN = {"/media/PHOTOcdnAAAAAA1": JPG + b"cdn"}  # the only file still alive on the CDN


class FakeServer(BaseHTTPRequestHandler):
    hits = {}
    lock = threading.Lock()

    def log_message(self, *a):
        pass

    def _send(self, code, body=b"", ctype="text/html", headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        host = self.headers.get("X-Original-Host", "")
        u = urlsplit(self.path)
        with self.lock:
            FakeServer.hits[self.path] = FakeServer.hits.get(self.path, 0) + 1
            n = FakeServer.hits[self.path]
        if host.endswith("twimg.com"):
            body = CDN.get(u.path)
            return self._send(200, body, "image/jpeg") if body else self._send(404, b"no")
        if u.path == "/cdx/search/cdx":
            q = parse_qs(u.query)
            url = q["url"][0]
            if url.startswith("twitter.com/tester/status/") and n == 1:
                return self._send(429, b"slow down", headers={"Retry-After": "0"})
            rows = [["timestamp", "original", "statuscode", "mimetype", "length"]]
            prefix = q.get("matchType", ["exact"])[0] == "prefix"
            filt = " ".join(q.get("filter", []))
            for orig, (ts, body) in sorted(ARCHIVE.items()):
                hit = orig.startswith(url) if prefix else orig == url
                if not hit:
                    continue
                if "!original:.*/status.*" in filt and "/status" in orig:
                    continue
                rows.append([ts, "https://" + orig, "200", "text/html", str(len(body))])
            fl = q["fl"][0].split(",")
            rows = [[dict(zip(["timestamp", "original", "statuscode", "mimetype", "length"], r))[f] for f in fl] if i else fl
                    for i, r in enumerate(rows)]
            # pagination: one row per page, with resumeKey
            start = int(q.get("resumeKey", ["0"])[0])
            page = rows[1 + start: 2 + start]
            out = [rows[0]] + page
            if 2 + start < len(rows) and "showResumeKey" in q:
                out += [[], [str(start + 1)]]
            return self._send(200, json.dumps(out).encode(), "application/json")
        if u.path.startswith("/web/"):
            rest = self.path[len("/web/"):]
            ts, _, orig = rest.partition("/")
            key = orig.split("://", 1)[-1]
            if key == f"twitter.com/tester/status/{S1}" and n == 1:
                self.connection.close()  # dropped connection
                return
            if key in ARCHIVE:
                real_ts, body = ARCHIVE[key]
                if not ts.startswith(real_ts):
                    return self._send(302, b"", headers={"Location": f"/web/{real_ts}id_/{orig}"})
                return self._send(200, body)
            return self._send(404, b"<html><title>Wayback Machine</title>Hrm. The Wayback Machine has not archived that URL.</html>")
        self._send(404)


class TestEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeServer)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        cls.tmp = Path(tempfile.mkdtemp())

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_full_pipeline(self):
        cfg = Config(project_dir=self.tmp / "p", threads=3, rps_wayback=200, rps_cdx=200, rps_twimg=200, timeout=5,
                     retries=3, penalty_scale=0.001,
                     host_map={h: self.base for h in ("web.archive.org", "pbs.twimg.com", "video.twimg.com")})
        ui = UI(quiet=True)
        a = Archiver(cfg, ui)
        try:
            a.db.meta_set("users", ["tester"])
            a.discover(["tester"])
            a.discover_pages(["tester"])
            a.fetch_pages()
            a.fetch_tweets()
            a.fetch_media()
            db = a.db
            tw = {r["sid"]: r for r in db.q("SELECT * FROM tweets")}
            self.assertEqual(tw[S1]["state"], "ok")
            self.assertEqual(tw[S1]["text"], "first tweet")
            self.assertEqual(tw[S2]["state"], "ok", "thread tweet found inside another page")
            self.assertEqual(tw[S3]["state"], "ok", "tweet that only exists on the profile")
            self.assertEqual(tw[S4]["text"], "json with video")
            media = {r["key"]: r for r in db.q("SELECT * FROM media")}
            self.assertNotIn("PHOTOajeAAAAAA9", media, "must not download photos of other people's replies")
            self.assertEqual(media["PHOTOcdnAAAAAA1"]["origin"], "cdn")
            self.assertEqual(media["PHOTOcdxAAAAAA2"]["state"], "ok")
            self.assertEqual(media["PHOTOcdxAAAAAA2"]["variant"], "original", "must prefer :orig over small")
            self.assertEqual(media["PHOTOthrAAAAAA3"]["state"], "ok")
            self.assertEqual(media["PHOTOprfAAAAAA4"]["state"], "ok")
            self.assertTrue(media["PHOTOprfAAAAAA4"]["file"].endswith(".png"))
            self.assertEqual(media["video:777"]["state"], "ok", "video inferred from the thumbnail and found via CDX")
            self.assertEqual(media["video:777"]["size"], len(MP4), "must pick the highest resolution")
            self.assertEqual(media["mini:777"]["state"], "skipped")
            for k in ("PHOTOcdnAAAAAA1", "PHOTOcdxAAAAAA2", "PHOTOthrAAAAAA3", "PHOTOprfAAAAAA4", "video:777"):
                self.assertTrue((cfg.project_dir / media[k]["file"]).exists(), k)
            self.assertFalse(list(cfg.media_dir.glob("*.part")))
            files = write_all(cfg, db, "test")
            html = files[0].read_text(encoding="utf-8")
            self.assertIn("first tweet", html)
            self.assertIn("only on the profile", html)
            # Resuming does not repeat work
            before = sum(FakeServer.hits.values())
            a.fetch_tweets()
            a.fetch_media()
            self.assertEqual(sum(FakeServer.hits.values()), before)
        finally:
            a.close()
            ui.close()

    def test_import_legacy(self):
        legacy = self.tmp / "old_scripts"  # folder layout of the old scripts
        (legacy / "fotos_reparadas").mkdir(parents=True)
        (legacy / "fotos_reparadas" / "FNazJ3lUUAA5BO2.jpg").write_bytes(JPG)
        (legacy / "fotos_reparadas" / "FNcYuTZUcAIGPBI.jpg").write_bytes(b"<html>error</html>" * 20)
        (legacy / "json_descargados").mkdir()
        (legacy / "json_descargados" / f"00001_20220211212103_{S1}_abc.json").write_bytes(TWEET1_HTML.encode())
        (legacy / "links.txt").write_text("﻿\nhttps://web.archive.org/web/20240601191633/https://twitter.com/SampleAuthor/status/1800000000000000123\n"
                                          "https://web.archive.org/web/20220309220536im_/https://pbs.twimg.com/media/FNazJ3lUUAA5BO2.jpg.jpg\n",
                                          encoding="utf-8")
        cfg = Config(project_dir=self.tmp / "imp")
        ui = UI(quiet=True)
        a = Archiver(cfg, ui)
        try:
            tot = a.import_paths([legacy])
            self.assertEqual(tot["tweet"], 1)
            self.assertEqual(tot["media_files"], 1)
            self.assertEqual(tot["invalid"], 1)
            self.assertEqual(tot["snapshots"], 1)
            self.assertEqual(a.db.get_media("FNazJ3lUUAA5BO2")["state"], "ok")
            self.assertEqual(a.db.get_tweet(S1)["state"], "ok")
            caps = a.db.captures_for("1800000000000000123")
            self.assertEqual(caps[0]["ts"], "20240601191633")
        finally:
            a.close()
            ui.close()


if __name__ == "__main__":
    unittest.main()

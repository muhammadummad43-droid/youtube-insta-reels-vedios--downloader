import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import downloader
from app import create_app
from downloader import AppError, JobManager, parse_link

VID = "dQw4w9WgXcQ"
URL = f"https://www.youtube.com/watch?v={VID}"
H = {"X-Requested-With": "ytd"}


class FakeYDL:
    fail = None

    def __init__(self, options):
        self.options = options

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download):
        if download:
            if self.fail:
                raise self.fail
            folder = Path(self.options["outtmpl"]).parent
            (folder / "clip.mp4").write_bytes(b"data")
        return {"duration": 10, "title": "Clip"}


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.jobs = JobManager(self.tmp.name)
        self.client = create_app(self.jobs).test_client()
        FakeYDL.fail = None
        for patch in (mock.patch.object(downloader.yt_dlp, "YoutubeDL", FakeYDL),
                      mock.patch.object(downloader.shutil, "which", lambda _: "ffmpeg")):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.tmp.cleanup)

    def wait(self, job_id):
        for _ in range(200):
            job = self.jobs.get(job_id)
            if job["status"] in ("done", "error"):
                return job
            time.sleep(0.01)
        self.fail("timeout")

    def test_good_links(self):
        for url in (f"https://www.youtube.com/watch?v={VID}&list=x", f"youtu.be/{VID}?si=a",
                    f"https://youtube.com/shorts/{VID}", f"https://m.youtube.com/watch?v={VID}"):
            self.assertEqual(parse_link(url), f"https://www.youtube.com/watch?v={VID}")

    def test_bad_links(self):
        for url in (None, "", 5, "http://127.0.0.1/", "file:///etc/passwd",
                    f"https://youtube.com.evil.com/watch?v={VID}",
                    f"https://user@youtube.com/watch?v={VID}",
                    f"https://youtube.com:8080/watch?v={VID}",
                    "https://youtube.com/playlist?list=abc", "http://[bad", "--exec=rm"):
            with self.assertRaises(AppError, msg=repr(url)):
                parse_link(url)

    def test_instagram_links(self):
        for url in ("https://www.instagram.com/reel/C1a2B3c4D5e/?igsh=x",
                    "instagram.com/reels/C1a2B3c4D5e",
                    "https://www.instagram.com/some.user/reel/C1a2B3c4D5e/"):
            self.assertEqual(parse_link(url), "https://www.instagram.com/reel/C1a2B3c4D5e/")
        self.assertEqual(parse_link("https://instagram.com/p/C1a2B3c4D5e/"),
                         "https://www.instagram.com/p/C1a2B3c4D5e/")
        for url in ("https://instagram.com/someuser", "https://instagram.com/stories/a/123456",
                    "https://instagram.com.evil.com/reel/C1a2B3c4D5e/",
                    "https://instagram.com/reel/../../x"):
            with self.assertRaises(AppError, msg=url):
                parse_link(url)

    def test_carousel_and_instagram_errors(self):
        for entries in ([], [{}, {}]):
            with self.assertRaises(AppError):
                downloader.check_allowed({"_type": "playlist", "entries": entries})
        downloader.check_allowed({"_type": "playlist", "entries": [{"duration": 5}]})
        self.assertIn("login", downloader.friendly_error(
            Exception("Requested content is not available, rate-limit reached or login required")))

    def test_csrf_host_and_bad_body(self):
        self.assertEqual(self.client.post("/api/info", json={"url": VID}).status_code, 403)
        self.assertEqual(self.client.post("/api/info", data="x", headers=H).status_code, 400)
        self.assertEqual(self.client.get("/", headers={"Host": "evil.com"}).status_code, 400)
        r = self.client.post("/api/downloads", headers=H, json={"url": VID, "quality": ["720"]})
        self.assertEqual(r.status_code, 400)

    def test_only_public_files_are_served(self):
        for name, mime in (("app.js", "javascript"), ("style.css", "css"), ("inter.woff2", "")):
            r = self.client.get(f"/static/{name}")
            self.assertEqual(r.status_code, 200, name)
            self.assertIn(mime, r.headers["Content-Type"])
            r.close()
        for name in ("app.py", "downloader.py", "app.html", "README.md", "..%2Fapp.py"):
            self.assertEqual(self.client.get(f"/static/{name}").status_code, 404, name)
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_download_flow(self):
        r = self.client.post("/api/downloads", headers=H,
                             json={"url": f"https://youtu.be/{VID}", "quality": "720"})
        self.assertEqual(r.status_code, 202)
        job_id = r.get_json()["id"]
        self.assertEqual(self.wait(job_id)["status"], "done")
        f = self.client.get(f"/api/downloads/{job_id}/file")
        self.assertEqual(f.data, b"data")
        self.assertIn("attachment", f.headers["Content-Disposition"])
        f.close()

    def test_failure_is_reported_and_cleaned(self):
        FakeYDL.fail = RuntimeError("Private video /secret/path")
        job_id = self.jobs.create(URL, "720")
        job = self.wait(job_id)
        self.assertEqual(job["error"], "This video is private.")
        self.assertFalse((Path(self.tmp.name) / job_id).exists())
        self.assertEqual(self.client.get(f"/api/downloads/{job_id}/file").status_code, 409)

    def test_unknown_job_and_limits(self):
        self.assertEqual(self.client.get("/api/downloads/nope/file").status_code, 404)
        jobs = JobManager(self.tmp.name, workers=0)
        first = jobs.create(URL, "720")
        self.assertEqual(jobs.create(URL, "720"), first)
        for i in range(1, downloader.MAX_PENDING_JOBS):
            jobs.create(f"{URL}{i}", "720")
        with self.assertRaises(AppError):
            jobs.create(URL, "480")

    def test_cancel_queued_then_remove(self):
        jobs = JobManager(self.tmp.name, workers=0)
        client = create_app(jobs).test_client()
        job_id = jobs.create(URL, "720")
        self.assertEqual(client.delete(f"/api/downloads/{job_id}").status_code, 403)
        self.assertEqual(client.delete(f"/api/downloads/{job_id}", headers=H).status_code, 204)
        self.assertEqual(jobs.get(job_id)["status"], "cancelled")
        jobs._run(job_id)  # a cancelled job must never start
        self.assertEqual(jobs.get(job_id)["status"], "cancelled")
        client.delete(f"/api/downloads/{job_id}", headers=H)
        self.assertEqual(client.get("/api/downloads").get_json(), {"jobs": []})

    def test_shutdown_needs_own_page(self):
        called = mock.Mock()
        client = create_app(JobManager(self.tmp.name, workers=0), called).test_client()
        self.assertEqual(client.post("/api/shutdown").status_code, 403)
        called.assert_not_called()
        self.assertEqual(client.post("/api/shutdown", headers=H).status_code, 204)
        called.assert_called_once()

    def test_clip_times(self):
        self.assertEqual(downloader.parse_clip("1:30", "1:02:03"), (90, 3723))
        self.assertEqual(downloader.parse_clip("", "45"), (0, 45))
        self.assertIsNone(downloader.parse_clip(None, ""))
        for bad in (("10", "5"), ("abc", ""), (5, 10), ("-1", ""), ("1:2:3:4", "")):
            with self.assertRaises(AppError, msg=bad):
                downloader.parse_clip(*bad)

    def test_long_and_live_rejected(self):
        for info in ({"duration": 99999}, {"is_live": True}):
            with self.assertRaises(AppError):
                downloader.check_allowed(info)


if __name__ == "__main__":
    unittest.main()

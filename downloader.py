"""Business logic: URL validation, video info, download jobs. No Flask code here."""
import copy
import logging
import queue
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import yt_dlp

log = logging.getLogger(__name__)

VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
INSTAGRAM_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com"}
SHORTCODE = re.compile(r"^[A-Za-z0-9_-]{5,64}$")
QUALITIES = {"1080": 1080, "720": 720, "480": 480, "360": 360, "mp3": None}
WORKERS = 2
MAX_PENDING_JOBS = 20
MP3_KBPS = 192
CLIP_TIMEOUT_SECONDS = 60 * 60
MAX_DURATION_SECONDS = 3 * 60 * 60
MAX_FILE_BYTES = 2 * 1024**3
JOB_TTL_SECONDS = 60 * 60
ACTIVE = {"queued", "downloading", "processing"}


class AppError(Exception):
    """An error whose message is safe to show to the user."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def parse_link(url):
    """Return a rebuilt YouTube/Instagram video URL. Anything else is rejected (blocks SSRF)."""
    if not isinstance(url, str) or not url.strip() or len(url) > 2048:
        raise AppError("Paste a YouTube or Instagram video link.")
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        raise AppError("The link is not in a valid format.")
    if parts.scheme not in ("http", "https") or parts.username or port not in (None, 80, 443):
        raise AppError("The link is not in a valid format.")

    video_id = ""
    segments = [s for s in parts.path.split("/") if s]
    if host in INSTAGRAM_HOSTS:
        return instagram_url(segments)
    if host == "youtu.be" and segments:
        video_id = segments[0]
    elif host in YOUTUBE_HOSTS:
        if segments == ["watch"]:
            video_id = parse_qs(parts.query).get("v", [""])[0]
        elif len(segments) >= 2 and segments[0] in ("shorts", "embed", "live"):
            video_id = segments[1]
    if not VIDEO_ID.fullmatch(video_id):
        raise AppError("Only YouTube video and Instagram Reel/post links are supported.")
    return f"https://www.youtube.com/watch?v={video_id}"


def instagram_url(segments):
    # Share links may include the username: /name/reel/CODE/
    if len(segments) == 3 and segments[1] in ("reel", "p"):
        segments = segments[1:]
    if (len(segments) != 2 or segments[0] not in ("reel", "reels", "p", "tv")
            or not SHORTCODE.fullmatch(segments[1])):
        raise AppError("Provide an Instagram Reel or video post link (profiles and stories are not supported).")
    kind = "reel" if segments[0] == "reels" else segments[0]
    return f"https://www.instagram.com/{kind}/{segments[1]}/"


def friendly_error(exc):
    text = str(exc).lower()
    rules = (
        (("no video in this post", "no video formats"), "This post contains no video."),
        (("login required", "log in", "empty media response", "rate-limit"),
         "Instagram is asking for a login: the post is private or a rate limit was reached. Please try again later."),
        (("private video",), "This video is private."),
        (("confirm your age", "age-restricted"), "Age-restricted videos are not supported."),
        (("not a bot",), "YouTube blocked the request. Please try again later."),
        (("members-only", "join this channel"), "Members-only videos are not supported."),
        (("unavailable", "removed"), "This video is unavailable."),
        (("ffmpeg",), "There is a problem with FFmpeg. Install it as described in the README."),
        (("timed out", "unable to download", "connection", "resolve"),
         "Network or YouTube problem. Check your connection and try again."),
        (("no space left",), "The disk is out of space."),
    )
    for needles, message in rules:
        if any(n in text for n in needles):
            return message
    return "Download failed. Update yt-dlp and try again (see the README)."


class Cancelled(Exception):
    pass


def parse_time(value):
    """'90', '1:30' or '1:02:03' -> seconds. Empty -> None."""
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not re.fullmatch(r"(\d{1,2}:){0,2}\d{1,5}", value.strip()):
        raise AppError("Use a time format such as 1:30 or 1:02:03.")
    seconds = 0
    for part in value.strip().split(":"):
        seconds = seconds * 60 + int(part)
    return seconds


def parse_clip(start, end):
    start, end = parse_time(start), parse_time(end)
    if start is None and end is None:
        return None
    start = start or 0
    if end is not None and end <= start:
        raise AppError("The clip end time must be after the start time.")
    return (start, end)


def format_options(quality):
    if quality == "mp3":
        return {"format": "ba/b"}
    # Prefer H.264 + AAC so the MP4 plays on Windows, iPhone and Android.
    return {
        "format": "bv*+ba/b",
        "format_sort": [f"res:{QUALITIES[quality]}", "vcodec:h264", "acodec:aac"],
        "merge_output_format": "mp4",
    }


def estimate_sizes(info):
    """Approximate bytes per quality, using the same format choice as the download."""
    if info.get("_type") == "playlist":
        info = (list(info.get("entries") or []) or [{}])[0]
    duration = info.get("duration") or 0
    sizes = {}
    for quality in QUALITIES:
        total = None
        try:
            if quality == "mp3":
                total = int(duration * MP3_KBPS * 125) or None
            elif info.get("formats"):
                data = copy.deepcopy(info)
                data.pop("requested_formats", None)
                with yt_dlp.YoutubeDL(base_options() | format_options(quality)) as ydl:
                    chosen = ydl.process_ie_result(data, download=False)
                parts = [f.get("filesize") or f.get("filesize_approx")
                         or int((f.get("tbr") or 0) * 125 * duration)
                         for f in chosen.get("requested_formats") or [chosen]]
                total = sum(parts) if all(parts) else None
        except Exception as exc:  # an estimate must never break the preview
            log.info("no size estimate for %s: %s", quality, exc)
        sizes[quality] = total
    return sizes


def base_options():
    return {
        "noplaylist": True,
        "quiet": True,
        "no_warnings": False,
        "no_color": True,
        "noprogress": True,
        "socket_timeout": 20,
        "retries": 3,
        "fragment_retries": 3,
    }


def fetch_info(url):
    try:
        with yt_dlp.YoutubeDL(base_options()) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as exc:
        log.warning("info failed for %s: %s", url, exc)
        raise AppError(friendly_error(exc), 502)
    if not info:
        raise AppError("Could not retrieve video information.", 502)
    check_allowed(info)
    return {
        "title": info.get("title") or "Untitled",
        "channel": info.get("channel") or info.get("uploader") or "",
        "duration": int(info.get("duration") or 0),
        "sizes": estimate_sizes(info),
        "thumbnail": youtube_thumbnail(url),
    }


def youtube_thumbnail(url):
    # Instagram's CDN blocks embedding its images, so only YouTube gets a preview.
    prefix = "https://www.youtube.com/watch?v="
    if url.startswith(prefix):
        return f"https://i.ytimg.com/vi/{url[len(prefix):]}/hqdefault.jpg"
    return None


def check_allowed(info):
    if info.get("_type") == "playlist":
        entries = list(info.get("entries") or [])
        if not entries:
            raise AppError("No video was found in this post.", 422)
        if len(entries) > 1:
            raise AppError("Posts with more than one video are not supported.", 422)
        info = entries[0]
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        raise AppError("Live or upcoming streams cannot be downloaded.", 422)
    if (info.get("duration") or 0) > MAX_DURATION_SECONDS:
        raise AppError("The video is longer than 3 hours.", 422)


class JobManager:
    """Queue of download jobs processed by a small pool of daemon threads."""

    def __init__(self, root=None, workers=WORKERS):
        self.root = Path(root or tempfile.mkdtemp(prefix="ytd-"))
        self.root.mkdir(parents=True, exist_ok=True)
        self._jobs = {}
        self._cancel = {}
        self._lock = threading.Lock()
        self._queue = queue.Queue()
        for _ in range(workers):
            threading.Thread(target=self._worker, daemon=True).start()

    def create(self, url, quality, clip=None):
        if quality not in QUALITIES:
            raise AppError("Invalid quality selected.")
        if not shutil.which("ffmpeg"):
            raise AppError("FFmpeg is not installed. See the README.", 503)
        self.cleanup()
        with self._lock:
            active = [j for j in self._jobs.values() if j["status"] in ACTIVE]
            for job in active:  # double click: reuse the existing job
                if (job["url"], job["quality"], job["clip"]) == (url, quality, clip):
                    return job["id"]
            if len(active) >= MAX_PENDING_JOBS:
                raise AppError("The queue is full. Wait for some downloads to finish.", 429)
            job_id = secrets.token_hex(16)
            self._jobs[job_id] = {
                "id": job_id, "url": url, "quality": quality, "clip": clip,
                "title": "", "status": "queued", "progress": 0, "speed": None,
                "eta": None, "error": None, "file": None,
                "created": time.time(), "updated": time.time(),
            }
            self._cancel[job_id] = threading.Event()
        self._queue.put(job_id)
        return job_id

    def get(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise AppError("Download not found or expired.", 404)
            return dict(job)

    def all(self):
        self.cleanup()
        with self._lock:
            return sorted((dict(j) for j in self._jobs.values()), key=lambda j: j["created"])

    def cancel(self, job_id):
        """Cancel an active job, or remove a finished one from the list."""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise AppError("Download not found or expired.", 404)
            if job["status"] in ACTIVE:
                self._cancel[job_id].set()
                if job["status"] == "queued":
                    job.update(status="cancelled", updated=time.time())
                return
            del self._jobs[job_id]
            del self._cancel[job_id]
        shutil.rmtree(self.root / job_id, ignore_errors=True)

    def cleanup(self):
        cutoff = time.time() - JOB_TTL_SECONDS
        with self._lock:
            expired = [i for i, j in self._jobs.items()
                       if j["status"] not in ACTIVE and j["updated"] < cutoff]
            for job_id in expired:
                del self._jobs[job_id]
                del self._cancel[job_id]
        for job_id in expired:
            shutil.rmtree(self.root / job_id, ignore_errors=True)

    def _update(self, job_id, **changes):
        with self._lock:
            self._jobs[job_id].update(changes, updated=time.time())

    def _check_cancel(self, event):
        if event.is_set():
            raise Cancelled()

    def _options(self, job_id, quality, folder, event, ceiling):
        finished = set()

        def on_progress(data):
            self._check_cancel(event)
            total = data.get("total_bytes") or data.get("total_bytes_estimate")
            done = data.get("downloaded_bytes") or 0
            if done > MAX_FILE_BYTES:
                raise AppError("The file is larger than 2 GB. Choose a lower quality.", 422)
            parts = len((data.get("info_dict") or {}).get("requested_formats") or []) or 1
            if data.get("status") == "finished":
                finished.add(data.get("filename"))
                fraction = 0
            else:
                fraction = min(done / total, 1) if total else 0
            percent = int((len(finished) + fraction) / max(parts, len(finished), 1) * ceiling)
            self._update(job_id, status="downloading", progress=percent,
                         speed=data.get("speed"), eta=data.get("eta"))

        def on_postprocess(_data):
            self._check_cancel(event)
            self._update(job_id, status="processing", speed=None, eta=None)

        options = base_options() | format_options(quality) | {
            "outtmpl": str(folder / "%(title).80B [%(id)s].%(ext)s"),
            "windowsfilenames": True,
            "max_filesize": MAX_FILE_BYTES,
            "progress_hooks": [on_progress],
            "postprocessor_hooks": [on_postprocess],
        }
        if quality == "mp3":
            options["postprocessors"] = [{"key": "FFmpegExtractAudio",
                                          "preferredcodec": "mp3",
                                          "preferredquality": str(MP3_KBPS)}]
        else:
            options["postprocessors"] = [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}]
        return options

    def _worker(self):
        while True:
            job_id = self._queue.get()
            try:
                self._run(job_id)
            except Exception:  # a worker must survive anything
                log.exception("worker error for job %s", job_id)

    def _run(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job["status"] != "queued":
                return
            job.update(status="downloading", updated=time.time())
            job = dict(job)
            event = self._cancel[job_id]
        folder = self.root / job_id
        clip = job["clip"]
        try:
            folder.mkdir()
            ceiling = 60 if clip else 95
            options = self._options(job_id, job["quality"], folder, event, ceiling)
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(job["url"], download=False)
                check_allowed(info)
                self._check_cancel(event)
                self._update(job_id, title=info.get("title") or "Untitled")
                duration = info.get("duration") or 0
                if clip and duration and clip[0] >= duration:
                    raise AppError("The clip start time is beyond the video length.", 422)
                ydl.extract_info(job["url"], download=True)
            self._check_cancel(event)
            suffix = ".mp3" if job["quality"] == "mp3" else ".mp4"
            # Intermediate files look like "name.f137.mp4"; skip them.
            files = [p for p in folder.glob(f"*{suffix}")
                     if not re.search(r"\.f[\w-]+$|\.temp$", p.stem)]
            if len(files) != 1:
                raise AppError("The file could not be created (it may exceed 2 GB).", 502)
            result = files[0]
            if clip:
                result = self._cut(job_id, result, clip, duration, event)
            self._update(job_id, status="done", progress=100, file=str(result),
                         speed=None, eta=None)
        except Exception as exc:
            shutil.rmtree(folder, ignore_errors=True)
            if event.is_set():
                self._update(job_id, status="cancelled", speed=None, eta=None)
                return
            if isinstance(exc, AppError):
                message = exc.message
            else:
                log.exception("job %s failed", job_id)
                message = friendly_error(exc)
            self._update(job_id, status="error", error=message, speed=None, eta=None)

    def _cut(self, job_id, source, clip, duration, event):
        """Cut locally with FFmpeg: frame accurate, with progress and cancel."""
        start, end = clip
        end = min(end, duration) if end and duration else end or duration
        length = end - start if end else None
        target = source.with_name(f"{source.stem} clip{source.suffix}")
        command = ["ffmpeg", "-nostdin", "-y", "-loglevel", "error",
                   "-ss", str(start), "-i", str(source)]
        if length:
            command += ["-t", str(length)]
        if source.suffix == ".mp3":
            command += ["-c:a", "libmp3lame", "-b:a", f"{MP3_KBPS}k"]
        else:
            command += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart"]
        command += ["-progress", "pipe:1", "-nostats", str(target)]
        self._update(job_id, status="processing", progress=60, speed=None, eta=None)
        with open(source.parent / "ffmpeg.log", "wb") as errors:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors, text=True)
            timer = threading.Timer(CLIP_TIMEOUT_SECONDS, process.kill)
            timer.start()
            try:
                for line in process.stdout:
                    if event.is_set():
                        raise Cancelled()
                    key, _, value = line.strip().partition("=")
                    if key == "out_time_us" and value.isdigit() and length:
                        done = min(int(value) / 1_000_000 / length, 1)
                        self._update(job_id, progress=60 + int(done * 39))
                process.wait()
            finally:
                timer.cancel()
                if process.poll() is None:
                    process.kill()
                    process.wait()
                process.stdout.close()
        if process.returncode != 0 or not target.exists():
            raise AppError("The clip could not be cut. Update FFmpeg and try again.", 502)
        source.unlink(missing_ok=True)
        return target

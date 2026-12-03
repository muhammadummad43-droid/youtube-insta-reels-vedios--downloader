"""HTTP layer. Runs on this computer only (127.0.0.1)."""
import atexit
import logging
import os
import shutil
import threading
import time
import webbrowser
from collections import deque

from pathlib import Path

from flask import Flask, jsonify, render_template, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException

from downloader import ACTIVE, AppError, JobManager, fetch_info, parse_clip, parse_link

HOST, PORT = "127.0.0.1", 5000
BASE_DIR = Path(__file__).resolve().parent
# Everything lives in one flat folder, so only these files may be served to the browser.
PUBLIC_FILES = {"app.js", "style.css", "inter.woff2"}


def create_app(jobs=None, shutdown=None):
    app = Flask(__name__, static_folder=None, template_folder=str(BASE_DIR))
    app.config["MAX_CONTENT_LENGTH"] = 8 * 1024
    # Rejects foreign Host headers (DNS rebinding protection).
    app.config["TRUSTED_HOSTS"] = ["127.0.0.1", "localhost"]
    jobs = jobs or JobManager()
    recent = deque()
    lock = threading.Lock()

    def rate_limit(limit=30, window=60):
        with lock:
            now = time.monotonic()
            while recent and now - recent[0] > window:
                recent.popleft()
            if len(recent) >= limit:
                raise AppError("Too many requests. Please try again in a minute.", 429)
            recent.append(now)

    def require_own_page():
        # A custom header cannot be sent cross-site without CORS approval (CSRF protection).
        if request.headers.get("X-Requested-With") != "ytd":
            raise AppError("Request not allowed.", 403)

    def json_body():
        require_own_page()
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise AppError("Invalid request.")
        return data

    @app.get("/")
    def index():
        return render_template("app.html")

    @app.get("/static/<filename>", endpoint="static")
    def public_file(filename):
        if filename not in PUBLIC_FILES:
            raise AppError("Not found.", 404)
        return send_from_directory(BASE_DIR, filename)

    @app.post("/api/info")
    def info():
        data = json_body()
        url = parse_link(data.get("url"))
        rate_limit()
        return jsonify(fetch_info(url))

    def public(job):
        keys = ("id", "url", "quality", "clip", "title", "status",
                "progress", "speed", "eta", "error")
        return {k: job[k] for k in keys}

    @app.post("/api/downloads")
    def start():
        data = json_body()
        quality = data.get("quality")
        if not isinstance(quality, str):
            raise AppError("Please select a quality.")
        clip = parse_clip(data.get("start"), data.get("end"))
        job_id = jobs.create(parse_link(data.get("url")), quality, clip)
        return jsonify(id=job_id), 202

    @app.get("/api/downloads")
    def listing():
        return jsonify(jobs=[public(j) for j in jobs.all()])

    @app.delete("/api/downloads/<job_id>")
    def cancel(job_id):
        require_own_page()
        jobs.cancel(job_id)
        return "", 204

    @app.get("/api/downloads/<job_id>/file")
    def file(job_id):
        job = jobs.get(job_id)
        if job["status"] != "done":
            raise AppError("The file is not ready yet.", 409)
        try:
            return send_file(job["file"], as_attachment=True)
        except FileNotFoundError:
            raise AppError("The file has been deleted. Please download it again.", 410)

    @app.post("/api/shutdown")
    def stop():
        require_own_page()
        if shutdown is None:
            raise AppError("The app cannot be stopped from here.", 404)
        shutdown()
        return "", 204

    @app.errorhandler(AppError)
    def app_error(exc):
        return jsonify(error=exc.message), exc.status

    @app.errorhandler(Exception)
    def unexpected(exc):
        if isinstance(exc, HTTPException):
            return jsonify(error="The request could not be completed."), exc.code
        app.logger.exception("unhandled error")
        return jsonify(error="An internal error occurred. Check the terminal window or app.log for details."), 500

    @app.after_request
    def security_headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data: https://i.ytimg.com; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        response.headers["X-App"] = "ytd"  # lets the launcher recognise a running copy
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    return app


def stop_process(jobs):
    """Cancel downloads (so FFmpeg stops), delete temp files, then exit."""
    for job in jobs.all():
        if job["status"] in ACTIVE:
            jobs.cancel(job["id"])
    time.sleep(1.5)
    shutil.rmtree(jobs.root, ignore_errors=True)
    os._exit(0)


if __name__ == "__main__":
    from waitress import serve

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    manager = JobManager()
    atexit.register(shutil.rmtree, manager.root, True)
    address = f"http://{HOST}:{PORT}"
    print(f"Running at {address}  (press Ctrl+C to stop)")
    threading.Timer(1.5, webbrowser.open, [address]).start()
    try:
        def shutdown():  # delayed so the browser still gets its response
            threading.Timer(0.5, stop_process, [manager]).start()

        serve(create_app(manager, shutdown), host=HOST, port=PORT, threads=8)
    except OSError as exc:
        raise SystemExit(f"Server failed to start (port {PORT} may be in use): {exc}")

"""Started by the desktop shortcut: runs the app without a visible window."""
import ctypes
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

FOLDER = Path(__file__).resolve().parent
ADDRESS = "http://127.0.0.1:5000"
LOG = FOLDER / "app.log"
STAMP = FOLDER / ".last_update"
# One hidden console, shared by FFmpeg and Deno, so no black windows flash up.
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def already_running():
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(ADDRESS, timeout=2) as response:
            return response.headers.get("X-App") == "ytd"
    except OSError:
        return False


def show_error(text):
    if hasattr(ctypes, "windll"):
        ctypes.windll.user32.MessageBoxW(None, text, "Downloader", 0x10)
    else:
        print(text, file=sys.stderr)


def python_exe():
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    return str(console if console.exists() else exe)


def update_daily(log):
    """Keep yt-dlp current. A failed update must not stop the app."""
    if STAMP.exists() and time.time() - STAMP.stat().st_mtime < 24 * 60 * 60:
        return
    try:
        subprocess.run([python_exe(), "-m", "pip", "install", "-q", "-U", "-r", "requirements.txt"],
                       cwd=FOLDER, stdout=log, stderr=log, creationflags=HIDDEN,
                       timeout=120, check=True)
        STAMP.touch()
    except (OSError, subprocess.SubprocessError) as exc:
        log.write(f"update skipped: {exc}\n")


def main():
    if already_running():
        webbrowser.open(ADDRESS)
        return
    with open(LOG, "w", encoding="utf-8") as log:
        update_daily(log)
        log.flush()
        app = subprocess.Popen([python_exe(), "app.py"], cwd=FOLDER, stdin=subprocess.DEVNULL,
                               stdout=log, stderr=log, creationflags=HIDDEN)
        try:
            code = app.wait(timeout=8)
        except subprocess.TimeoutExpired:
            return  # still running: all good
    if code != 0 and not already_running():
        show_error(f"The app failed to start. Details are in:\n{LOG}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # there is no console, so show every failure
        show_error(f"The app failed to start: {exc}")

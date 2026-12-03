# Local Media Downloader

A local-first web app for saving YouTube videos and public Instagram Reels or video posts. It runs only on your own computer (`127.0.0.1`), queues downloads, shows live progress, and can cut a clip from a video. It is a small, security-conscious wrapper around [yt-dlp](https://github.com/yt-dlp/yt-dlp) and [FFmpeg](https://ffmpeg.org/).

**Live demo:** <https://downloader-demo.netlify.app/>

The demo is a guided click-through simulation of the interface and downloads nothing. Its source is [`index.html`](index.html), which also opens locally in any browser.

## Features

- **YouTube and Instagram:** YouTube videos and Shorts, plus public Instagram Reels and video posts.
- **Quality picker:** 1080p, 720p, 480p, 360p, or MP3 audio. The estimated file size is shown for each option. MP4 output prefers H.264 + AAC so files play on Windows, iPhone and Android.
- **Batch input:** paste up to 20 links, one per line, and download them in one quality.
- **Download queue:** two downloads run at a time, with live progress, speed and time remaining. Any download can be cancelled.
- **Clip cutting:** enter a start and end time (for example `1:30` to `2:45`). The clip is cut locally with FFmpeg, frame accurate, with progress and cancel support.
- **Safe limits:** videos up to 3 hours and 2 GB, no live or upcoming streams, no multi-video posts.
- **Convenience:** persistent local history, light and dark themes, responsive layout, keyboard-accessible controls, and a one-click Quit button.
- **Windows desktop shortcut:** launches the app without a console window and refreshes yt-dlp once a day.

## Tech stack

| Layer | Technology |
| --- | --- |
| Backend | Python 3.11+, Flask 3.1, Waitress |
| Download engine | yt-dlp, FFmpeg, Deno (YouTube extraction) |
| Frontend | Vanilla JavaScript, HTML, CSS (no build step), Inter font (SIL OFL) |
| Tests | `unittest` with mocked yt-dlp |

## Architecture

```
Browser (static/app.js)
   |  JSON over HTTP, localhost only
   v
app.py          HTTP layer: routing, CSRF header check, rate limit, security headers
   |
   v
downloader.py   Business logic: URL validation, video info, JobManager (queue, workers, cleanup)
   |
   v
yt-dlp + FFmpeg
```

`downloader.py` contains no Flask code, so the logic is testable on its own. `JobManager` runs a small pool of daemon worker threads, supports cancellation, removes finished jobs and their temporary files after one hour, and reuses an active job when the same request is submitted twice.

## Security design

The app is meant for a single local user, and it still defends against web-based attacks:

- **SSRF protection:** only YouTube and Instagram hosts are accepted. The URL is parsed, validated and rebuilt from its video ID or shortcode, so user-supplied URLs are never passed to yt-dlp as they are. Credentials, unusual ports and other schemes are rejected.
- **CSRF protection:** every state-changing request must carry a custom `X-Requested-With` header, which other sites cannot send without CORS approval.
- **DNS rebinding protection:** Flask `TRUSTED_HOSTS` only accepts `127.0.0.1` and `localhost` as the Host header.
- **Browser hardening:** a strict Content-Security-Policy, `X-Content-Type-Options`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store` on API responses.
- **Abuse limits:** 8 KB request bodies, a rate limit on the info endpoint, a cap on queued jobs, and 128-bit random job IDs.
- **No information leaks:** user-facing errors are friendly messages, while details go to the log. Temporary files are removed on failure, on cancel, on expiry and on exit.
- **Local only:** the server binds to `127.0.0.1`.

## Getting started

### Prerequisites

- Python 3.11 or newer (on Windows, tick "Add Python to PATH" during installation)
- FFmpeg, used to merge video and audio and to cut clips
- Deno, required by yt-dlp for YouTube

**Windows (PowerShell):**

```powershell
winget install Gyan.FFmpeg
winget install DenoLand.Deno
```

Then reopen your terminal.

**macOS:**

```bash
brew install python ffmpeg deno
```

**Linux:** install Python 3.11+, FFmpeg and Deno with your package manager.

### Run

**Windows:** double-click `start.bat`. It creates a virtual environment, installs the dependencies and starts the app.

**macOS / Linux:**

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -U -r requirements.txt
python app.py
```

Your browser opens at <http://127.0.0.1:5000>. Paste a link, choose a quality and press **Download**. If your browser asks for permission to download multiple files, allow it.

### Windows desktop shortcut

After running `start.bat` once, double-click `create_shortcut.bat`. A **Downloader** icon appears on your Desktop and starts the app without a console window. Use the **Quit** button in the page to stop the app, because closing the tab alone leaves it running. If you move the folder, run `create_shortcut.bat` again. Startup errors are written to `app.log`.

## Usage notes

- **Several links:** put one link per line (up to 20). They are downloaded in the same quality.
- **Clips:** open **Cut only a part** and enter start and end times such as `1:30` or `1:02:03`. The full video is downloaded first and then cut, so clips take longer.
- **Saved files:** finished files can be fetched again with the **Save** button for one hour.
- **History:** stored in your browser's local storage only.

## Configuration

Defaults live at the top of the source files:

| Setting | File | Default |
| --- | --- | --- |
| `HOST`, `PORT` | `app.py` | `127.0.0.1`, `5000` |
| `WORKERS` (parallel downloads) | `downloader.py` | `2` |
| `MAX_PENDING_JOBS` | `downloader.py` | `20` |
| `MAX_DURATION_SECONDS` | `downloader.py` | 3 hours |
| `MAX_FILE_BYTES` | `downloader.py` | 2 GB |
| `JOB_TTL_SECONDS` | `downloader.py` | 1 hour |
| `MP3_KBPS` | `downloader.py` | `192` |

## HTTP API

All `POST` and `DELETE` requests need the header `X-Requested-With: ytd`.

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/` | Web interface |
| `POST` | `/api/info` | Video title, channel, duration and size estimates |
| `POST` | `/api/downloads` | Queue a download (`url`, `quality`, optional `start`, `end`) |
| `GET` | `/api/downloads` | List jobs and their progress |
| `DELETE` | `/api/downloads/<id>` | Cancel an active job or remove a finished one |
| `GET` | `/api/downloads/<id>/file` | Download the finished file |
| `POST` | `/api/shutdown` | Stop the app |

## Tests

```bash
python -m unittest discover
```

The suite covers URL validation (including SSRF attempts), CSRF and Host checks, the download lifecycle, failure cleanup, queue limits, cancellation, shutdown protection and clip-time parsing. yt-dlp is mocked, so no network access is needed.

## Project structure

All files live in one flat folder. The web server only serves an explicit allow-list (`app.js`, `style.css`, `inter.woff2`), so source files are never exposed.

```
app.py                 HTTP layer (Flask + Waitress)
downloader.py          Validation, video info, job queue
app.html               Page template of the app
app.js, style.css      Frontend
inter.woff2            Inter font (see FONT-LICENSE.txt)
launcher.pyw           Windowless launcher with daily yt-dlp update
start.bat              Windows setup and run script
create_shortcut.bat    Creates the Desktop shortcut
test_app.py            Unit tests
index.html             Guided demo (no real downloads)
requirements.txt, app.ico, LICENSE, FONT-LICENSE.txt
```

## Live demo

A guided walkthrough is hosted at <https://downloader-demo.netlify.app/>. It is a single static page (`index.html`) that simulates each step: pasting a link, choosing a quality, cutting a clip, the download queue and the history. It can be hosted on any static host such as Netlify or GitHub Pages. The downloader itself is not hosted online and must not be.

## Troubleshooting

| Message | What to do |
| --- | --- |
| "Download failed. Update yt-dlp..." | Restart the app. It updates yt-dlp on start (`start.bat`) or once a day (shortcut). |
| "FFmpeg is not installed" | Install FFmpeg (see Prerequisites), then reopen the terminal. |
| "YouTube blocked the request" | Wait a while and try again. |
| Server does not start | Port 5000 may be in use. Close the other program or change `PORT` in `app.py`. |

## Legal notice

YouTube's Terms of Service do not permit downloading without permission, and Instagram has similar rules. Use this tool only for your own content, Creative Commons material, or videos you have permission to save. This project is for personal, educational use. Do not host it on the internet: it has no user authentication or abuse protection and is designed to run locally only. The authors are not responsible for misuse.

## License

Released under the MIT License (see [`LICENSE`](LICENSE)). The Inter font (`inter.woff2`) is licensed under the SIL Open Font License 1.1 (see `FONT-LICENSE.txt`).

"""YouTube Audio Studio — Zero-Storage Stateless Conduit for yt-dlp + FFmpeg."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, redirect_stderr, redirect_stdout
from dataclasses import asdict, dataclass, field
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse
import uuid
import zipfile

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from mutagen import File as MutagenFile
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4
from pydantic import BaseModel, Field
import yt_dlp

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

STATIC_DIR = BASE_DIR / "static"
SESSION_SECRET_FILE = BASE_DIR / ".session_secret"
STATIC_DIR.mkdir(parents=True, exist_ok=True)

SESSION_COOKIE_NAME = "ytaudio_session"
SESSION_TTL_SECONDS = max(300, int(os.environ.get("SESSION_TTL_HOURS", "168")) * 3600)
MAX_CONCURRENT_DOWNLOADS = max(1, min(6, int(os.environ.get("MAX_CONCURRENT_DOWNLOADS", "2"))))
MAX_DELIVERY_BYTES = max(10, int(os.environ.get("MAX_FILE_MB", "250"))) * 1024 * 1024
DELIVERY_TTL_SECONDS = max(30, int(os.environ.get("DELIVERY_TTL_SECONDS", "120")))
HISTORY_RETENTION_SECONDS = 300
FORCE_HOSTED_MODE = os.environ.get("HOSTED_MODE", "").strip().lower() in ("1", "true", "yes")
ALLOW_REMOTE_BROWSER_COOKIES = os.environ.get("ALLOW_BROWSER_COOKIES", "").strip().lower() in ("1", "true", "yes")
DEFAULT_COOKIES_FILE = os.environ.get("YTDLP_COOKIES_FILE", "").strip()
DEFAULT_COOKIES_BROWSER = os.environ.get("YTDLP_COOKIES_BROWSER", "").strip().lower()
LOGIN_WINDOW_SECONDS = 300
LOGIN_MAX_FAILURES = 5

_PARSE_OPTIONS_LOCK = threading.Lock()
_INSPECT_CACHE_LOCK = threading.Lock()
_INSPECT_CACHE: dict[tuple[str, bool], tuple[float, dict[str, Any]]] = {}
INSPECT_CACHE_TTL_SECONDS = 300


def get_auth_hint() -> str:
    return os.environ.get("AUTH_HINT", "").strip()


def _load_or_create_session_secret() -> bytes:
    env_secret = os.environ.get("SESSION_SECRET", "").strip()
    if env_secret:
        return env_secret.encode("utf-8")
    if SESSION_SECRET_FILE.exists():
        stored = SESSION_SECRET_FILE.read_text(encoding="utf-8").strip()
        if stored:
            return stored.encode("utf-8")
    generated = secrets.token_hex(32)
    SESSION_SECRET_FILE.write_text(generated, encoding="utf-8")
    try:
        os.chmod(SESSION_SECRET_FILE, 0o600)
    except OSError:
        pass
    return generated.encode("utf-8")


SESSION_SECRET = _load_or_create_session_secret()


def get_dashboard_password() -> str:
    return os.environ.get("DASHBOARD_PASSWORD", "").strip()


def auth_is_enabled() -> bool:
    return bool(get_dashboard_password())


def _password_fingerprint(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()[:16]


def create_session_token(password: str) -> str:
    now = int(time.time())
    exp = now + SESSION_TTL_SECONDS
    nonce = secrets.token_hex(12)
    pw_fp = _password_fingerprint(password)
    payload = f"{now}.{exp}.{nonce}.{pw_fp}"
    sig = hmac.new(SESSION_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session_token(token: str | None) -> bool:
    password = get_dashboard_password()
    if not password:
        return True
    if not token:
        return False
    parts = token.split(".")
    if len(parts) != 5:
        return False
    issued_s, exp_s, nonce, pw_fp, sig = parts
    try:
        exp = int(exp_s)
    except ValueError:
        return False
    if exp < int(time.time()):
        return False
    if not hmac.compare_digest(pw_fp, _password_fingerprint(password)):
        return False
    payload = f"{issued_s}.{exp_s}.{nonce}.{pw_fp}"
    expected_sig = hmac.new(SESSION_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected_sig)


def get_client_ip(request: Request) -> str:
    cf_ip = request.headers.get("cf-connecting-ip", "").strip()
    if cf_ip:
        return cf_ip
    xff = request.headers.get("x-forwarded-for", "").strip()
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def is_https_request(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    if request.headers.get("x-forwarded-proto", "").lower() == "https":
        return True
    cf_visitor = request.headers.get("cf-visitor", "")
    return '"https"' in cf_visitor.lower()


def is_local_request(request: Request) -> bool:
    if FORCE_HOSTED_MODE:
        return False
    if request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for"):
        return False
    client_host = request.client.host if request.client else ""
    return client_host in ("127.0.0.1", "::1", "localhost")


class LoginRateLimiter:
    """Sliding-window brute-force guard for password login."""

    def __init__(self, max_failures: int = LOGIN_MAX_FAILURES, window_seconds: int = LOGIN_WINDOW_SECONDS) -> None:
        self._max_failures = max_failures
        self._window_seconds = window_seconds
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}

    def _prune_locked(self, ip: str, now: float) -> list[float]:
        cutoff = now - self._window_seconds
        entries = [ts for ts in self._failures.get(ip, []) if ts > cutoff]
        if entries:
            self._failures[ip] = entries
        else:
            self._failures.pop(ip, None)
        return entries

    def retry_after(self, ip: str) -> int:
        now = time.monotonic()
        with self._lock:
            entries = self._prune_locked(ip, now)
            if len(entries) >= self._max_failures:
                return max(1, int(self._window_seconds - (now - entries[0])))
            return 0

    def record_failure(self, ip: str) -> None:
        now = time.monotonic()
        with self._lock:
            entries = self._prune_locked(ip, now)
            entries.append(now)
            self._failures[ip] = entries

    def clear(self, ip: str) -> None:
        with self._lock:
            self._failures.pop(ip, None)


login_limiter = LoginRateLimiter()


async def require_auth(request: Request) -> None:
    if not auth_is_enabled():
        return
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not verify_session_token(token):
        raise HTTPException(status_code=401, detail="Authentication required.")


ALLOWED_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}

VALID_FORMATS = {"m4a", "mp3", "opus", "wav", "flac"}
VALID_QUALITIES = {"320", "256", "192", "128", "0"}
ALLOWED_AUDIO_EXTS = {".m4a", ".mp3", ".opus", ".wav", ".flac", ".ogg", ".aac"}
AUDIO_MEDIA_TYPES = {
    ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".opus": "audio/ogg",
    ".ogg": "audio/ogg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".aac": "audio/aac",
    ".zip": "application/zip",
}

BLOCKED_LONG_FLAGS = {
    "--exec",
    "--exec-before-download",
    "--output",
    "--paths",
    "--output-na-placeholder",
    "--batch-file",
    "--config-location",
    "--config-locations",
    "--print-to-file",
    "--print",
    "--dump-json",
    "--dump-single-json",
    "--simulate",
    "--skip-download",
    "--list-formats",
    "--list-subs",
    "--list-thumbnails",
    "--write-info-json",
    "--write-description",
    "--write-comments",
    "--write-link",
    "--write-desktop-link",
    "--write-url-link",
    "--write-webloc-link",
    "--write-playlist-metafiles",
    "--load-info-json",
    "--download-archive",
    "--ffmpeg-location",
    "--plugin-dirs",
    "--cache-dir",
    "--rm-cache-dir",
    "--netrc-location",
    "--cookies",
    "--update",
    "--update-to",
    "--alias",
    "--js-runtimes",
    "--help",
    "--version",
}

BLOCKED_SHORT_FLAGS = {"-o", "-P", "-a", "-U", "-h", "-s", "-j", "-J", "-F"}
VALID_BROWSERS = {"", "chrome", "safari", "firefox", "brave", "edge", "chromium", "opera", "vivaldi"}


class JobCancelledError(Exception):
    """Raised inside yt-dlp hooks when a user cancels a transfer."""


def find_ffmpeg() -> str | None:
    for candidate in (
        shutil.which("ffmpeg"),
        "/opt/homebrew/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
        "/usr/bin/ffmpeg",
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def detect_js_runtimes() -> dict[str, dict[str, str]]:
    """Detect supported JS runtimes for yt-dlp EJS challenge solving."""
    runtimes: dict[str, dict[str, str]] = {}
    extra_paths = {
        "deno": [
            shutil.which("deno"),
            "/opt/homebrew/bin/deno",
            "/usr/local/bin/deno",
            str(Path.home() / ".deno" / "bin" / "deno"),
        ],
        "bun": [
            shutil.which("bun"),
            "/opt/homebrew/bin/bun",
            str(Path.home() / ".bun" / "bin" / "bun"),
        ],
        "quickjs": [
            shutil.which("qjs"),
            "/opt/homebrew/bin/qjs",
            "/usr/local/bin/qjs",
        ],
    }
    for name, candidates in extra_paths.items():
        for path in candidates:
            if path and Path(path).is_file():
                runtimes[name] = {"path": path}
                break

    for node_path in (shutil.which("node"), "/opt/homebrew/bin/node", "/usr/local/bin/node"):
        if node_path and Path(node_path).is_file():
            try:
                res = subprocess.run(
                    [node_path, "--version"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                match = re.match(r"v?(\d+)\.", res.stdout.strip())
                if match and int(match.group(1)) >= 20:
                    runtimes["node"] = {"path": node_path}
                    break
            except Exception:
                pass
    return runtimes


FFMPEG_PATH = find_ffmpeg()
JS_RUNTIMES = detect_js_runtimes()


def normalize_and_validate_url(raw_url: str) -> tuple[str, bool, bool]:
    """Validate a YouTube URL and detect playlist parameters."""
    cleaned = raw_url.strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="Please paste a YouTube link.")

    if not re.match(r"^https?://", cleaned, re.IGNORECASE):
        cleaned = f"https://{cleaned}"

    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_YOUTUBE_HOSTS:
        raise HTTPException(
            status_code=400,
            detail="Only YouTube URLs (youtube.com, youtu.be, music.youtube.com) are supported.",
        )

    query = parse_qs(parsed.query)
    has_list = "list" in query and bool(query["list"][0].strip())
    is_playlist_only = parsed.path.rstrip("/") == "/playlist" and has_list

    if not (
        is_playlist_only
        or "v" in query
        or (host.endswith("youtu.be") and len(parsed.path.strip("/")) >= 6)
        or parsed.path.startswith(("/shorts/", "/live/", "/embed/", "/v/"))
    ):
        raise HTTPException(
            status_code=400,
            detail="That doesn't look like a direct YouTube video or playlist link.",
        )

    return cleaned, is_playlist_only, has_list


def parse_extra_cli_flags(raw_flags: str, allow_browser_cookies: bool) -> list[str]:
    """Tokenize and safety-filter user-supplied yt-dlp CLI flags."""
    cleaned = (raw_flags or "").strip()
    if not cleaned:
        return []
    if len(cleaned) > 1000:
        raise HTTPException(status_code=400, detail="CLI flags string is too long (max 1000 chars).")
    try:
        tokens = shlex.split(cleaned)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid CLI flag quoting: {exc}") from exc

    for tok in tokens:
        if tok == "--":
            raise HTTPException(status_code=400, detail="Positional '--' separator is not allowed in CLI flags.")
        if tok.startswith("--"):
            flag_name = tok.split("=", 1)[0].lower()
            if flag_name in BLOCKED_LONG_FLAGS:
                raise HTTPException(
                    status_code=400,
                    detail=f"Flag '{flag_name}' is disabled for server safety.",
                )
            if flag_name == "--cookies-from-browser" and not allow_browser_cookies:
                raise HTTPException(
                    status_code=403,
                    detail="--cookies-from-browser is only enabled on localhost (or set ALLOW_BROWSER_COOKIES=1).",
                )
        elif tok.startswith("-") and len(tok) >= 2 and not tok[1].isdigit():
            short = tok[:2]
            if short in BLOCKED_SHORT_FLAGS:
                raise HTTPException(
                    status_code=400,
                    detail=f"Flag '{short}' is disabled for server safety.",
                )
    return tokens


def parse_ytdlp_options_safe(argv: list[str]) -> yt_dlp.ParsedOptions:
    """Run yt_dlp.parse_options safely, turning optparse errors into HTTP 400."""
    err_buf = io.StringIO()
    out_buf = io.StringIO()
    with _PARSE_OPTIONS_LOCK:
        try:
            with redirect_stderr(err_buf), redirect_stdout(out_buf):
                parsed = yt_dlp.parse_options(argv)
        except SystemExit as exc:
            err_text = err_buf.getvalue().strip() or out_buf.getvalue().strip()
            clean = err_text.rsplit("error:", 1)[-1].strip() if "error:" in err_text.lower() else err_text
            raise HTTPException(
                status_code=400,
                detail=f"Invalid yt-dlp CLI flag: {clean or f'parser exited ({exc.code})'}",
            ) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid yt-dlp CLI flag: {exc}",
            ) from exc

    if parsed.urls:
        raise HTTPException(
            status_code=400,
            detail=f"Unexpected argument in CLI flags: {' '.join(parsed.urls)} (flags must start with - or --).",
        )
    return parsed


def build_ytdlp_cli_argv(
    audio_format: str,
    quality: str,
    embed_thumbnail: bool,
    embed_metadata: bool,
    allow_playlist: bool,
    sponsorblock_remove: str = "",
    download_sections: str = "",
    playlist_items: str = "",
    cookies_from_browser: str = "",
    limit_rate: str = "",
    embed_chapters: bool = False,
    custom_format: str = "",
    extra_flags: str = "",
    allow_browser_cookies: bool = True,
) -> tuple[list[str], str]:
    """Build validated yt-dlp CLI argv and return (argv, effective_format)."""
    fmt = audio_format.lower().strip()
    if fmt not in VALID_FORMATS:
        raise HTTPException(status_code=400, detail="Unsupported audio format.")
    if quality not in VALID_QUALITIES:
        raise HTTPException(status_code=400, detail="Unsupported audio quality.")

    user_tokens = parse_extra_cli_flags(extra_flags, allow_browser_cookies=allow_browser_cookies)

    has_user_format_spec = any(
        t in ("-f", "--format") or t.startswith("--format=") for t in user_tokens
    )
    has_user_audio_format = any(
        t == "--audio-format" or t.startswith("--audio-format=") for t in user_tokens
    )

    if custom_format.strip():
        yt_format_spec = custom_format.strip()
    elif fmt == "m4a":
        yt_format_spec = (
            "bestaudio[ext=m4a][acodec^=mp4a][audio_channels<=?2]/"
            "bestaudio[ext=m4a][acodec^=mp4a]/"
            "bestaudio[acodec=opus][audio_channels<=?2]/"
            "bestaudio[acodec=opus]/bestaudio/best"
        )
    elif fmt == "opus":
        yt_format_spec = (
            "bestaudio[acodec=opus][audio_channels<=?2]/"
            "bestaudio[acodec=opus]/"
            "bestaudio[acodec^=mp4a][audio_channels<=?2]/bestaudio/best"
        )
    else:
        yt_format_spec = (
            "bestaudio[acodec=opus][audio_channels<=?2]/"
            "bestaudio[acodec^=mp4a][audio_channels<=?2]/"
            "bestaudio[acodec=opus]/bestaudio[acodec^=mp4a]/bestaudio/best"
        )

    argv: list[str] = []
    if not has_user_format_spec:
        argv += ["-f", yt_format_spec]

    argv += ["-x"]
    if not has_user_audio_format:
        argv += ["--audio-format", fmt, "--audio-quality", quality if fmt == "mp3" else "0"]

    argv += ["--yes-playlist" if allow_playlist else "--no-playlist"]

    if embed_metadata:
        argv += ["--embed-metadata"]
    if embed_chapters:
        argv += ["--embed-chapters"]
    if embed_thumbnail:
        argv += ["--embed-thumbnail", "--convert-thumbnails", "jpg"]

    sb = sponsorblock_remove.strip()
    if sb:
        argv += ["--sponsorblock-remove", sb]

    sections = download_sections.strip()
    if sections:
        argv += ["--download-sections", sections]

    pl_items = playlist_items.strip()
    if pl_items:
        argv += ["--playlist-items", pl_items]

    browser = cookies_from_browser.strip().lower()
    if browser:
        if not allow_browser_cookies:
            raise HTTPException(
                status_code=403,
                detail="Browser cookies are only enabled on localhost (or set ALLOW_BROWSER_COOKIES=1).",
            )
        if browser not in VALID_BROWSERS:
            raise HTTPException(status_code=400, detail=f"Unsupported browser: {browser}")
        argv += ["--cookies-from-browser", browser]

    rate = limit_rate.strip()
    if rate:
        argv += ["--limit-rate", rate]

    argv += user_tokens

    parsed = parse_ytdlp_options_safe(argv)
    effective_fmt = fmt
    for pp in parsed.ydl_opts.get("postprocessors") or []:
        if pp.get("key") == "FFmpegExtractAudio" and pp.get("preferredcodec"):
            codec = str(pp["preferredcodec"]).lower()
            if f".{codec}" in ALLOWED_AUDIO_EXTS:
                effective_fmt = codec
            break
    return argv, effective_fmt


def read_audio_specs(path: Path) -> dict[str, Any]:
    """Read duration and bitrate from a temporary audio file before deleting it."""
    ext = path.suffix.lower()
    specs: dict[str, Any] = {
        "format": ext.lstrip("."),
        "duration": None,
        "bitrate_kbps": None,
    }
    try:
        if ext == ".m4a":
            audio = MP4(path)
            if audio.info:
                specs["duration"] = int(round(audio.info.length))
                if getattr(audio.info, "bitrate", None):
                    specs["bitrate_kbps"] = int(round(audio.info.bitrate / 1000))
        elif ext == ".mp3":
            audio = MP3(path)
            if audio.info:
                specs["duration"] = int(round(audio.info.length))
                if getattr(audio.info, "bitrate", None):
                    specs["bitrate_kbps"] = int(round(audio.info.bitrate / 1000))
        else:
            audio = MutagenFile(path)
            if audio and audio.info:
                specs["duration"] = int(round(audio.info.length))
                if getattr(audio.info, "bitrate", None):
                    specs["bitrate_kbps"] = int(round(audio.info.bitrate / 1000))
    except Exception:
        pass
    return specs


def _safe_download_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "_", name).strip()
    return cleaned or "audio.m4a"


@dataclass
class EphemeralPayload:
    token: str
    filename: str
    media_type: str
    data: bytes
    expires_at: float
    in_flight: bool = False


@dataclass
class DownloadJob:
    id: str
    url: str
    audio_format: str = "m4a"
    quality: str = "0"
    embed_thumbnail: bool = True
    embed_metadata: bool = True
    allow_playlist: bool = False
    cli_argv: list[str] = field(default_factory=list)
    status: str = "queued"  # queued | fetching | downloading | converting | ready | delivered | expired | failed | cancelled
    status_text: str = "Queued..."
    title: str = ""
    uploader: str = ""
    duration: int | None = None
    thumbnail: str | None = None
    progress: float = 0.0
    speed: float | None = None
    eta: int | None = None
    downloaded_bytes: int | None = None
    total_bytes: int | None = None
    playlist_index: int | None = None
    playlist_total: int | None = None
    delivery_url: str | None = None
    delivery_filename: str | None = None
    delivery_size_bytes: int | None = None
    bitrate_kbps: int | None = None
    expires_at: float | None = None
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class EventHub:
    """Thread-safe Server-Sent Events pub/sub hub."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: set[asyncio.Queue[str]] = set()
        self._lock = threading.Lock()

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue[str]:
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=100)
        with self._lock:
            self._clients.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[str]) -> None:
        with self._lock:
            self._clients.discard(q)

    def publish(self, event_type: str, payload: Any) -> None:
        message = f"event: {event_type}\ndata: {json.dumps(payload)}\n\n"
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        def _fanout() -> None:
            with self._lock:
                clients = list(self._clients)
            for q in clients:
                try:
                    q.put_nowait(message)
                except asyncio.QueueFull:
                    try:
                        q.get_nowait()
                        q.put_nowait(message)
                    except Exception:
                        pass

        loop.call_soon_threadsafe(_fanout)


class StatelessRelayManager:
    """Zero-storage relay: extracts audio in an ephemeral temp dir, buffers in RAM,
    immediately deletes temp files from disk, and wipes RAM after one-time delivery or TTL."""

    def __init__(self, hub: EventHub, max_workers: int = MAX_CONCURRENT_DOWNLOADS) -> None:
        self._hub = hub
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="ytaudio")
        self._lock = threading.Lock()
        self._jobs: dict[str, DownloadJob] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._payloads: dict[str, EphemeralPayload] = {}

    def shutdown(self) -> None:
        for ev in list(self._cancel_events.values()):
            ev.set()
        with self._lock:
            self._payloads.clear()
        self._executor.shutdown(wait=False, cancel_futures=True)

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda j: j.created_at, reverse=True)
            return [j.to_dict() for j in jobs]

    def get_job(self, job_id: str) -> DownloadJob | None:
        with self._lock:
            return self._jobs.get(job_id)

    def active_count(self) -> int:
        with self._lock:
            return sum(
                1
                for j in self._jobs.values()
                if j.status in ("queued", "fetching", "downloading", "converting", "ready")
            )

    def create_job(
        self,
        url: str,
        audio_format: str = "m4a",
        quality: str = "0",
        embed_thumbnail: bool = True,
        embed_metadata: bool = True,
        allow_playlist: bool = False,
        cli_argv: list[str] | None = None,
        title: str = "",
        uploader: str = "",
        duration: int | None = None,
        thumbnail: str | None = None,
    ) -> DownloadJob:
        if not FFMPEG_PATH:
            raise HTTPException(
                status_code=500,
                detail="FFmpeg was not found on this system. Install ffmpeg to extract audio.",
            )

        if cli_argv is None:
            cli_argv, effective_fmt = build_ytdlp_cli_argv(
                audio_format=audio_format,
                quality=quality,
                embed_thumbnail=embed_thumbnail,
                embed_metadata=embed_metadata,
                allow_playlist=allow_playlist,
            )
        else:
            effective_fmt = audio_format.lower().strip()

        job_id = uuid.uuid4().hex[:10]
        job = DownloadJob(
            id=job_id,
            url=url,
            audio_format=effective_fmt,
            quality=quality if effective_fmt == "mp3" else "0",
            embed_thumbnail=embed_thumbnail,
            embed_metadata=embed_metadata,
            allow_playlist=allow_playlist,
            cli_argv=list(cli_argv),
            title=title or url,
            uploader=uploader,
            duration=duration,
            thumbnail=thumbnail,
            status="queued",
            status_text="Queued for direct relay...",
        )
        cancel_ev = threading.Event()
        with self._lock:
            self._jobs[job_id] = job
            self._cancel_events[job_id] = cancel_ev

        self._broadcast_job(job)
        self._executor.submit(self._run_job, job_id)
        return job

    def cancel_job(self, job_id: str) -> DownloadJob:
        with self._lock:
            job = self._jobs.get(job_id)
            cancel_ev = self._cancel_events.get(job_id)
            if not job:
                raise HTTPException(status_code=404, detail="Job not found.")
            if cancel_ev:
                cancel_ev.set()
            self._payloads.pop(job_id, None)
            if job.status in ("queued", "ready"):
                job.status = "cancelled"
                job.status_text = "Cancelled & wiped"
                job.delivery_url = None
                job.finished_at = time.time()
            elif job.status in ("fetching", "downloading", "converting"):
                job.status_text = "Cancelling..."
        self._broadcast_job(job)
        return job

    def retry_job(self, job_id: str) -> DownloadJob:
        old = self.get_job(job_id)
        if not old:
            raise HTTPException(status_code=404, detail="Job not found.")
        return self.create_job(
            url=old.url,
            audio_format=old.audio_format,
            quality=old.quality,
            embed_thumbnail=old.embed_thumbnail,
            embed_metadata=old.embed_metadata,
            allow_playlist=old.allow_playlist,
            cli_argv=old.cli_argv or None,
            title=old.title,
            uploader=old.uploader,
            duration=old.duration,
            thumbnail=old.thumbnail,
        )

    def delete_job(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise HTTPException(status_code=404, detail="Job not found.")
            ev = self._cancel_events.get(job_id)
            if ev:
                ev.set()
            self._payloads.pop(job_id, None)
            self._jobs.pop(job_id, None)
            self._cancel_events.pop(job_id, None)
        self._hub.publish("jobs_sync", {"jobs": self.list_jobs()})

    def clear_finished(self) -> int:
        removed = 0
        with self._lock:
            to_delete = [
                jid
                for jid, j in self._jobs.items()
                if j.status in ("delivered", "expired", "failed", "cancelled")
            ]
            for jid in to_delete:
                self._payloads.pop(jid, None)
                self._jobs.pop(jid, None)
                self._cancel_events.pop(jid, None)
                removed += 1
        self._hub.publish("jobs_sync", {"jobs": self.list_jobs()})
        return removed

    def claim_payload(self, job_id: str, token: str) -> EphemeralPayload:
        """Validate one-time delivery token and mark payload in-flight."""
        with self._lock:
            payload = self._payloads.get(job_id)
            if not payload or not hmac.compare_digest(payload.token, token):
                raise HTTPException(status_code=404, detail="File has already been delivered or expired.")
            if time.time() > payload.expires_at:
                self._payloads.pop(job_id, None)
                job = self._jobs.get(job_id)
                if job and job.status == "ready":
                    job.status = "expired"
                    job.status_text = "Expired & wiped from server"
                    job.delivery_url = None
                    job.finished_at = time.time()
                    self._broadcast_job(job)
                raise HTTPException(status_code=410, detail="Download link expired and file was wiped.")
            payload.in_flight = True
            return payload

    def finish_delivery(self, job_id: str, completed_ok: bool) -> None:
        """Immediately wipe payload bytes from RAM after delivery."""
        job_to_broadcast: DownloadJob | None = None
        with self._lock:
            self._payloads.pop(job_id, None)
            job = self._jobs.get(job_id)
            if job and job.status == "ready":
                job.delivery_url = None
                job.expires_at = None
                job.finished_at = time.time()
                if completed_ok:
                    job.status = "delivered"
                    job.status_text = "Sent to your device — wiped from server"
                else:
                    job.status = "expired"
                    job.status_text = "Transfer interrupted — wiped from server"
                job_to_broadcast = job
        if job_to_broadcast:
            self._broadcast_job(job_to_broadcast)

    def sweep_expired(self) -> None:
        """Auto-wipe expired payloads and purge stale in-memory job metadata."""
        now = time.time()
        changed = False
        expired_jobs: list[DownloadJob] = []
        with self._lock:
            for jid, payload in list(self._payloads.items()):
                if not payload.in_flight and now > payload.expires_at:
                    self._payloads.pop(jid, None)
                    job = self._jobs.get(jid)
                    if job and job.status == "ready":
                        job.status = "expired"
                        job.status_text = "Expired & wiped from server"
                        job.delivery_url = None
                        job.expires_at = None
                        job.finished_at = now
                        expired_jobs.append(job)

            for jid, job in list(self._jobs.items()):
                if (
                    job.status in ("delivered", "expired", "failed", "cancelled")
                    and job.finished_at
                    and (now - job.finished_at) > HISTORY_RETENTION_SECONDS
                ):
                    self._payloads.pop(jid, None)
                    self._jobs.pop(jid, None)
                    self._cancel_events.pop(jid, None)
                    changed = True

        for job in expired_jobs:
            self._broadcast_job(job)
        if changed:
            self._hub.publish("jobs_sync", {"jobs": self.list_jobs()})

    def _broadcast_job(self, job: DownloadJob) -> None:
        self._hub.publish("job_update", job.to_dict())

    def _run_job(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            cancel_ev = self._cancel_events.get(job_id)
        if not job or not cancel_ev:
            return
        if cancel_ev.is_set() or job.status == "cancelled":
            job.status = "cancelled"
            job.status_text = "Cancelled & wiped"
            job.finished_at = time.time()
            self._broadcast_job(job)
            return

        last_emit = 0.0
        target_ext = f".{job.audio_format}"
        fmt_upper = job.audio_format.upper()

        def emit(force: bool = False) -> None:
            nonlocal last_emit
            now = time.monotonic()
            if force or (now - last_emit) >= 0.12:
                last_emit = now
                self._broadcast_job(job)

        def check_cancelled() -> None:
            if cancel_ev.is_set():
                raise JobCancelledError("Download cancelled by user.")

        def progress_hook(d: dict[str, Any]) -> None:
            check_cancelled()
            info = d.get("info_dict") or {}
            if info.get("title"):
                job.title = info["title"]
            if info.get("uploader") or info.get("channel"):
                job.uploader = info.get("uploader") or info.get("channel") or job.uploader
            if info.get("duration") is not None:
                job.duration = int(info["duration"])
            if info.get("thumbnail"):
                job.thumbnail = info["thumbnail"]
            if info.get("playlist_index") is not None:
                job.playlist_index = int(info["playlist_index"])
            if info.get("n_entries") is not None:
                job.playlist_total = int(info["n_entries"])

            status = d.get("status")
            if status == "downloading":
                job.status = "downloading"
                downloaded = d.get("downloaded_bytes") or 0
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                job.downloaded_bytes = int(downloaded)
                job.total_bytes = int(total) if total else None
                job.speed = float(d["speed"]) if d.get("speed") is not None else None
                job.eta = int(d["eta"]) if d.get("eta") is not None else None
                if total > 0:
                    job.progress = min(99.0, round((downloaded / total) * 100.0, 1))
                prefix = (
                    f"[{job.playlist_index}/{job.playlist_total}] "
                    if job.playlist_index and job.playlist_total and job.playlist_total > 1
                    else ""
                )
                job.status_text = f"{prefix}Fetching {fmt_upper} stream from YouTube..."
                emit(force=False)
            elif status == "finished":
                job.status = "converting"
                job.progress = 99.0
                job.speed = None
                job.eta = 0
                job.status_text = f"Packaging {fmt_upper} for direct delivery..."
                emit(force=True)

        def postprocessor_hook(d: dict[str, Any]) -> None:
            check_cancelled()
            pp_name = d.get("postprocessor", "")
            if d.get("status") == "started":
                job.status = "converting"
                if "ExtractAudio" in pp_name:
                    job.status_text = f"Extracting {fmt_upper} audio..."
                elif "Metadata" in pp_name:
                    job.status_text = "Writing metadata tags..."
                elif "Thumbnail" in pp_name:
                    job.status_text = "Embedding cover art..."
                emit(force=True)

        job.status = "fetching"
        job.status_text = "Connecting to YouTube..."
        job.progress = 2.0
        emit(force=True)

        # Ephemeral OS scratch directory — guaranteed deleted on exit before job becomes ready
        tmp_dir_path = Path(tempfile.mkdtemp(prefix="ytaudio-"))
        try:
            parsed = parse_ytdlp_options_safe(job.cli_argv)
            base_ydl_opts: dict[str, Any] = dict(parsed.ydl_opts)
            base_ydl_opts["outtmpl"] = {"default": str(tmp_dir_path / "%(title).120B.%(ext)s")}
            base_ydl_opts["windowsfilenames"] = True
            base_ydl_opts["ffmpeg_location"] = FFMPEG_PATH
            base_ydl_opts["progress_hooks"] = [progress_hook]
            base_ydl_opts["postprocessor_hooks"] = [postprocessor_hook]
            base_ydl_opts["quiet"] = True
            base_ydl_opts["no_warnings"] = True
            base_ydl_opts["nocolor"] = True
            base_ydl_opts["socket_timeout"] = 20
            base_ydl_opts.setdefault("retries", 5)
            base_ydl_opts.setdefault("fragment_retries", 5)
            if base_ydl_opts.get("concurrent_fragment_downloads", 1) == 1:
                base_ydl_opts["concurrent_fragment_downloads"] = 3
            if not job.allow_playlist:
                base_ydl_opts["ignoreerrors"] = False
            if JS_RUNTIMES:
                base_ydl_opts["js_runtimes"] = JS_RUNTIMES
            if DEFAULT_COOKIES_FILE and Path(DEFAULT_COOKIES_FILE).is_file() and not base_ydl_opts.get("cookiesfrombrowser"):
                base_ydl_opts.setdefault("cookiefile", DEFAULT_COOKIES_FILE)
            elif DEFAULT_COOKIES_BROWSER and not base_ydl_opts.get("cookiesfrombrowser"):
                base_ydl_opts["cookiesfrombrowser"] = (DEFAULT_COOKIES_BROWSER,)

            def _execute_attempt(opts: dict[str, Any]) -> Any:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(job.url, download=True)
                    check_cancelled()
                    if info:
                        if info.get("title") and (not job.title or job.title == job.url):
                            job.title = info["title"]
                        if info.get("thumbnail") and not job.thumbnail:
                            job.thumbnail = info["thumbnail"]
                    return info

            try:
                _execute_attempt(dict(base_ydl_opts))
            except JobCancelledError:
                raise
            except Exception as first_exc:
                err_lower = str(first_exc).lower()
                is_bot_gate = "not a bot" in err_lower or "sign in to confirm" in err_lower
                is_transient = any(
                    marker in err_lower
                    for marker in ("http error 403", "403 forbidden", "ffmpeg exited", "fragment", "timed out", "connection reset")
                )
                if is_bot_gate or not is_transient or cancel_ev.is_set():
                    raise

                for leftover in tmp_dir_path.iterdir():
                    if leftover.is_dir():
                        shutil.rmtree(leftover, ignore_errors=True)
                    else:
                        leftover.unlink(missing_ok=True)

                job.status = "fetching"
                job.progress = 5.0
                job.speed = None
                job.eta = None
                job.status_text = "Stream hiccup (403) — retrying alternate audio stream..."
                emit(force=True)
                time.sleep(1.5)
                check_cancelled()

                retry_opts = dict(base_ydl_opts)
                retry_opts["source_address"] = "0.0.0.0"
                if job.audio_format == "m4a":
                    retry_opts["format"] = (
                        "bestaudio[acodec=opus][audio_channels<=?2]/"
                        "bestaudio[acodec=opus]/"
                        "bestaudio[ext=m4a][acodec^=mp4a]/bestaudio/best"
                    )
                _execute_attempt(retry_opts)

            produced_files = sorted(
                (p for p in tmp_dir_path.glob(f"*{target_ext}") if p.is_file()),
                key=lambda p: p.stat().st_mtime,
            )
            if not produced_files:
                produced_files = sorted(
                    (
                        p
                        for p in tmp_dir_path.iterdir()
                        if p.is_file() and p.suffix.lower() in ALLOWED_AUDIO_EXTS
                    ),
                    key=lambda p: p.stat().st_mtime,
                )
            if not produced_files:
                raise RuntimeError(f"Extraction finished, but no {fmt_upper} output file was produced.")

            total_bytes = sum(p.stat().st_size for p in produced_files)
            if total_bytes > MAX_DELIVERY_BYTES:
                limit_mb = MAX_DELIVERY_BYTES // (1024 * 1024)
                raise RuntimeError(f"Output exceeds max relay size ({limit_mb} MB).")

            if len(produced_files) == 1:
                only = produced_files[0]
                specs = read_audio_specs(only)
                payload_bytes = only.read_bytes()
                delivery_name = _safe_download_filename(only.name)
                media_type = AUDIO_MEDIA_TYPES.get(only.suffix.lower(), "application/octet-stream")
                job.audio_format = specs["format"] or job.audio_format
                job.bitrate_kbps = specs["bitrate_kbps"]
                if specs["duration"]:
                    job.duration = specs["duration"]
            else:
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_STORED) as zf:
                    for item in produced_files:
                        zf.write(item, arcname=_safe_download_filename(item.name))
                payload_bytes = buf.getvalue()
                zip_base = _safe_download_filename(job.title or "playlist")
                delivery_name = f"{zip_base}.zip"
                media_type = "application/zip"

            # Immediately wipe all scratch files from disk BEFORE advertising ready
            shutil.rmtree(tmp_dir_path, ignore_errors=True)

            token = secrets.token_urlsafe(24)
            expires_at = time.time() + DELIVERY_TTL_SECONDS
            payload = EphemeralPayload(
                token=token,
                filename=delivery_name,
                media_type=media_type,
                data=payload_bytes,
                expires_at=expires_at,
            )
            with self._lock:
                self._payloads[job_id] = payload
                job.status = "ready"
                job.progress = 100.0
                job.speed = None
                job.eta = 0
                job.delivery_url = f"/api/delivery/{job_id}/{token}"
                job.delivery_filename = delivery_name
                job.delivery_size_bytes = len(payload_bytes)
                job.expires_at = expires_at
                job.status_text = "Sending straight to your device (auto-wipes on delivery)..."
            self._broadcast_job(job)

        except JobCancelledError:
            job.status = "cancelled"
            job.status_text = "Cancelled & wiped"
            job.speed = None
            job.eta = None
            job.finished_at = time.time()
            self._broadcast_job(job)
        except Exception as exc:
            raw_msg = str(exc).strip()
            clean_msg = re.sub(r"\x1b\[[0-9;]*m", "", raw_msg)
            clean_msg = re.sub(r"^ERROR:\s*(\[youtube\]\s*[^:]+:\s*)?", "", clean_msg)
            job.status = "failed"
            job.error = clean_msg or "Download failed."
            job.status_text = "Transfer failed"
            job.speed = None
            job.eta = None
            job.finished_at = time.time()
            self._broadcast_job(job)
        finally:
            shutil.rmtree(tmp_dir_path, ignore_errors=True)


event_hub = EventHub()
relay_manager = StatelessRelayManager(event_hub, max_workers=MAX_CONCURRENT_DOWNLOADS)


def _cleanup_stray_temp_dirs() -> None:
    tmp_root = Path(tempfile.gettempdir())
    for p in tmp_root.glob("ytaudio-*"):
        shutil.rmtree(p, ignore_errors=True)


async def _janitor_loop() -> None:
    while True:
        await asyncio.sleep(20)
        relay_manager.sweep_expired()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    event_hub.attach_loop(asyncio.get_running_loop())
    _cleanup_stray_temp_dirs()
    janitor = asyncio.create_task(_janitor_loop())
    try:
        yield
    finally:
        janitor.cancel()
        relay_manager.shutdown()
        _cleanup_stray_temp_dirs()


app = FastAPI(title="YouTube Audio Studio", lifespan=lifespan)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response


class LoginRequest(BaseModel):
    password: str


class InspectRequest(BaseModel):
    url: str
    allow_playlist: bool = False


class DownloadRequest(BaseModel):
    url: str
    audio_format: str = Field(default="m4a", description="Output audio format: m4a, opus, mp3, wav, flac")
    quality: str = Field(default="320", description="MP3 bitrate in kbps or '0' for VBR best")
    embed_thumbnail: bool = True
    embed_metadata: bool = True
    allow_playlist: bool = False
    sponsorblock_remove: str = ""
    download_sections: str = ""
    playlist_items: str = ""
    cookies_from_browser: str = ""
    limit_rate: str = ""
    embed_chapters: bool = False
    custom_format: str = ""
    extra_flags: str = ""
    title: str = ""
    uploader: str = ""
    duration: int | None = None
    thumbnail: str | None = None


def _inspect_url_sync(url: str, allow_playlist: bool) -> dict[str, Any]:
    cache_key = (url, allow_playlist)
    now = time.monotonic()
    with _INSPECT_CACHE_LOCK:
        cached = _INSPECT_CACHE.get(cache_key)
        if cached and (now - cached[0]) < INSPECT_CACHE_TTL_SECONDS:
            return dict(cached[1])

    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "nocolor": True,
        "noplaylist": not allow_playlist,
        "extract_flat": "in_playlist" if allow_playlist else False,
        "skip_download": True,
        "socket_timeout": 15,
    }
    if JS_RUNTIMES:
        opts["js_runtimes"] = JS_RUNTIMES
    if DEFAULT_COOKIES_FILE and Path(DEFAULT_COOKIES_FILE).is_file():
        opts["cookiefile"] = DEFAULT_COOKIES_FILE
    elif DEFAULT_COOKIES_BROWSER:
        opts["cookiesfrombrowser"] = (DEFAULT_COOKIES_BROWSER,)

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        raise ValueError("Could not retrieve video metadata.")

    is_playlist = info.get("_type") == "playlist"
    if is_playlist:
        raw_entries = [e for e in (info.get("entries") or []) if e]
        thumb = info.get("thumbnail")
        if not thumb and raw_entries:
            thumbs = raw_entries[0].get("thumbnails") or []
            thumb = raw_entries[0].get("thumbnail") or (thumbs[-1]["url"] if thumbs else None)
        result: dict[str, Any] = {
            "is_playlist": True,
            "id": info.get("id") or "",
            "title": info.get("title") or "YouTube Playlist",
            "uploader": info.get("uploader") or info.get("channel") or "YouTube",
            "duration": None,
            "thumbnail": thumb,
            "webpage_url": info.get("webpage_url") or url,
            "playlist_count": len(raw_entries),
        }
    else:
        result = {
            "is_playlist": False,
            "id": info.get("id") or "",
            "title": info.get("title") or "Untitled Video",
            "uploader": info.get("uploader") or info.get("channel") or "Unknown Channel",
            "duration": int(info["duration"]) if info.get("duration") is not None else None,
            "thumbnail": info.get("thumbnail"),
            "webpage_url": info.get("webpage_url") or url,
            "view_count": info.get("view_count"),
            "playlist_count": 1,
        }

    with _INSPECT_CACHE_LOCK:
        if len(_INSPECT_CACHE) > 100:
            _INSPECT_CACHE.clear()
        _INSPECT_CACHE[cache_key] = (time.monotonic(), dict(result))
    return result


@app.get("/api/auth/status")
async def auth_status(request: Request) -> dict[str, Any]:
    enabled = auth_is_enabled()
    authenticated = True if not enabled else verify_session_token(request.cookies.get(SESSION_COOKIE_NAME))
    return {
        "auth_required": enabled,
        "authenticated": authenticated,
        "hint": get_auth_hint() if enabled else "",
    }


@app.post("/api/auth/login")
async def auth_login(req: LoginRequest, request: Request) -> JSONResponse:
    expected = get_dashboard_password()
    if not expected:
        return JSONResponse({"ok": True, "auth_required": False, "authenticated": True})

    ip = get_client_ip(request)
    wait_s = login_limiter.retry_after(ip)
    if wait_s > 0:
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed attempts. Try again in {wait_s}s.",
        )

    if not hmac.compare_digest(req.password, expected):
        login_limiter.record_failure(ip)
        raise HTTPException(status_code=401, detail="Incorrect passcode.")

    login_limiter.clear(ip)
    token = create_session_token(expected)
    res = JSONResponse({"ok": True, "auth_required": True, "authenticated": True})
    res.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        path="/",
    )
    return res


@app.post("/api/auth/logout")
async def auth_logout() -> JSONResponse:
    res = JSONResponse({"ok": True})
    res.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return res


@app.get("/api/health")
async def health(request: Request) -> dict[str, Any]:
    enabled = auth_is_enabled()
    authenticated = True if not enabled else verify_session_token(request.cookies.get(SESSION_COOKIE_NAME))
    if enabled and not authenticated:
        return {
            "ok": True,
            "auth_required": True,
            "authenticated": False,
        }

    local = is_local_request(request)
    return {
        "ok": True,
        "mode": "stateless",
        "auth_required": enabled,
        "authenticated": True,
        "yt_dlp_version": yt_dlp.version.__version__,
        "ffmpeg_available": bool(FFMPEG_PATH),
        "js_runtimes": list(JS_RUNTIMES.keys()),
        "active_transfers": relay_manager.active_count(),
        "delivery_ttl_seconds": DELIVERY_TTL_SECONDS,
        "can_use_browser_cookies": local or ALLOW_REMOTE_BROWSER_COOKIES,
    }


@app.post("/api/inspect", dependencies=[Depends(require_auth)])
async def inspect_link(req: InspectRequest) -> dict[str, Any]:
    url, is_playlist_only, has_playlist_param = normalize_and_validate_url(req.url)
    effective_allow_playlist = req.allow_playlist or is_playlist_only
    try:
        meta = await asyncio.to_thread(_inspect_url_sync, url, effective_allow_playlist)
        meta["has_playlist_param"] = has_playlist_param
        meta["is_playlist_only"] = is_playlist_only
        meta["normalized_url"] = url
        return meta
    except HTTPException:
        raise
    except Exception as exc:
        msg = re.sub(r"\x1b\[[0-9;]*m", "", str(exc)).strip()
        msg = re.sub(r"^ERROR:\s*(\[youtube\]\s*[^:]+:\s*)?", "", msg)
        raise HTTPException(status_code=422, detail=msg or "Failed to inspect YouTube URL.") from exc


@app.get("/api/downloads", dependencies=[Depends(require_auth)])
async def list_downloads() -> dict[str, Any]:
    return {"jobs": relay_manager.list_jobs()}


@app.post("/api/downloads", dependencies=[Depends(require_auth)])
async def start_download(req: DownloadRequest, request: Request) -> dict[str, Any]:
    url, is_playlist_only, _has_list = normalize_and_validate_url(req.url)
    allow_cookies = is_local_request(request) or ALLOW_REMOTE_BROWSER_COOKIES
    allow_pl = req.allow_playlist or is_playlist_only
    cli_argv, effective_fmt = build_ytdlp_cli_argv(
        audio_format=req.audio_format,
        quality=req.quality,
        embed_thumbnail=req.embed_thumbnail,
        embed_metadata=req.embed_metadata,
        allow_playlist=allow_pl,
        sponsorblock_remove=req.sponsorblock_remove,
        download_sections=req.download_sections,
        playlist_items=req.playlist_items,
        cookies_from_browser=req.cookies_from_browser,
        limit_rate=req.limit_rate,
        embed_chapters=req.embed_chapters,
        custom_format=req.custom_format,
        extra_flags=req.extra_flags,
        allow_browser_cookies=allow_cookies,
    )
    job = relay_manager.create_job(
        url=url,
        audio_format=effective_fmt,
        quality=req.quality,
        embed_thumbnail=req.embed_thumbnail,
        embed_metadata=req.embed_metadata,
        allow_playlist=allow_pl,
        cli_argv=cli_argv,
        title=req.title,
        uploader=req.uploader,
        duration=req.duration,
        thumbnail=req.thumbnail,
    )
    return {"job": job.to_dict()}


@app.get("/api/delivery/{job_id}/{token}", dependencies=[Depends(require_auth)])
async def deliver_once(job_id: str, token: str) -> StreamingResponse:
    """One-time stream straight to the client's device, then wipe from memory immediately."""
    payload = relay_manager.claim_payload(job_id, token)
    data = payload.data
    total_len = len(data)
    filename = payload.filename
    ascii_fallback = re.sub(r"[^\x20-\x7e]", "_", filename).replace('"', "_")
    from urllib.parse import quote as url_quote

    content_disposition = (
        f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{url_quote(filename)}'
    )

    async def stream_and_wipe():
        completed = False
        try:
            chunk_size = 65536
            for offset in range(0, total_len, chunk_size):
                yield data[offset : offset + chunk_size]
            completed = True
        finally:
            relay_manager.finish_delivery(job_id, completed_ok=completed)

    return StreamingResponse(
        stream_and_wipe(),
        media_type=payload.media_type,
        headers={
            "Content-Disposition": content_disposition,
            "Content-Length": str(total_len),
            "Cache-Control": "no-store",
        },
    )


@app.post("/api/downloads/{job_id}/cancel", dependencies=[Depends(require_auth)])
async def cancel_download(job_id: str) -> dict[str, Any]:
    job = relay_manager.cancel_job(job_id)
    return {"job": job.to_dict()}


@app.post("/api/downloads/{job_id}/retry", dependencies=[Depends(require_auth)])
async def retry_download(job_id: str) -> dict[str, Any]:
    job = relay_manager.retry_job(job_id)
    return {"job": job.to_dict()}


@app.delete("/api/downloads/{job_id}", dependencies=[Depends(require_auth)])
async def delete_download_job(job_id: str) -> dict[str, Any]:
    relay_manager.delete_job(job_id)
    return {"ok": True}


@app.post("/api/downloads/clear-finished", dependencies=[Depends(require_auth)])
async def clear_finished_jobs() -> dict[str, Any]:
    removed = relay_manager.clear_finished()
    return {"removed": removed}


@app.get("/api/events", dependencies=[Depends(require_auth)])
async def sse_events() -> StreamingResponse:
    queue = event_hub.subscribe()

    async def stream():
        try:
            initial = {"jobs": relay_manager.list_jobs()}
            yield f"event: snapshot\ndata: {json.dumps(initial)}\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield msg
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            event_hub.unsubscribe(queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon_ico() -> FileResponse:
    ico = STATIC_DIR / "favicon.ico"
    if ico.exists():
        return FileResponse(ico, media_type="image/x-icon", headers={"Cache-Control": "public, max-age=86400"})
    return FileResponse(STATIC_DIR / "favicon.svg", media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/apple-touch-icon.png", include_in_schema=False)
async def apple_touch_icon() -> FileResponse:
    return FileResponse(STATIC_DIR / "apple-touch-icon.png", media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("server:app", host="127.0.0.1", port=8765, reload=False, access_log=False)

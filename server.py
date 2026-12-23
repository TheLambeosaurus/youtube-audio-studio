"""YouTube Audio Studio — FastAPI Backend (Web UI for yt-dlp + FFmpeg)."""

from __future__ import annotations

import asyncio
import base64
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
import threading
import time
from typing import Any
from urllib.parse import parse_qs, quote, urlparse
import uuid

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from mutagen import File as MutagenFile
from mutagen.flac import Picture
from mutagen.id3 import APIC, ID3
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover
from mutagen.oggopus import OggOpus
from pydantic import BaseModel, Field
import yt_dlp

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

STATIC_DIR = BASE_DIR / "static"
DOWNLOADS_DIR = BASE_DIR / "downloads"
WORK_DIR = DOWNLOADS_DIR / ".work"
LIBRARY_META_FILE = DOWNLOADS_DIR / ".library.json"
SESSION_SECRET_FILE = BASE_DIR / ".session_secret"

DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
WORK_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR.mkdir(parents=True, exist_ok=True)

SESSION_COOKIE_NAME = "ytaudio_session"
SESSION_TTL_SECONDS = max(300, int(os.environ.get("SESSION_TTL_HOURS", "168")) * 3600)
MAX_CONCURRENT_DOWNLOADS = max(1, min(6, int(os.environ.get("MAX_CONCURRENT_DOWNLOADS", "2"))))
FORCE_HOSTED_MODE = os.environ.get("HOSTED_MODE", "").strip().lower() in ("1", "true", "yes")
ALLOW_REMOTE_BROWSER_COOKIES = os.environ.get("ALLOW_BROWSER_COOKIES", "").strip().lower() in ("1", "true", "yes")
DEFAULT_COOKIES_FILE = os.environ.get("YTDLP_COOKIES_FILE", "").strip()
DEFAULT_COOKIES_BROWSER = os.environ.get("YTDLP_COOKIES_BROWSER", "").strip().lower()
LOGIN_WINDOW_SECONDS = 300
LOGIN_MAX_FAILURES = 5

_PARSE_OPTIONS_LOCK = threading.Lock()
_INSPECT_CACHE_LOCK = threading.Lock()
_INSPECT_CACHE: dict[tuple[str, bool], tuple[float, dict[str, Any]]] = {}
INSPECT_CACHE_TTL_SECONDS = 600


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

VALID_SPONSORBLOCK_PRESETS = {
    "",
    "sponsor",
    "sponsor,intro,outro",
    "music_offtopic",
    "all",
}

VALID_BROWSERS = {"", "chrome", "safari", "firefox", "brave", "edge", "chromium", "opera", "vivaldi"}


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

    # Check if user explicitly passed -f/--format or --audio-format in extra_flags
    has_user_format_spec = any(
        t in ("-f", "--format") or t.startswith("--format=") for t in user_tokens
    )
    has_user_audio_format = any(
        t == "--audio-format" or t.startswith("--audio-format=") for t in user_tokens
    )

    if custom_format.strip():
        yt_format_spec = custom_format.strip()
    elif fmt == "m4a":
        # Prefer stereo native AAC in M4A; avoid IAMF/AC-3/EC-3 surround codecs that older FFmpeg builds reject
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

    # Validate the entire argv immediately using yt-dlp's official CLI parser
    parsed = parse_ytdlp_options_safe(argv)
    effective_fmt = fmt
    for pp in parsed.ydl_opts.get("postprocessors") or []:
        if pp.get("key") == "FFmpegExtractAudio" and pp.get("preferredcodec"):
            codec = str(pp["preferredcodec"]).lower()
            if f".{codec}" in ALLOWED_AUDIO_EXTS:
                effective_fmt = codec
            break
    return argv, effective_fmt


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


class JobCancelledError(Exception):
    """Raised inside yt-dlp hooks when a user cancels a download."""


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
    """Validate a YouTube URL.

    Returns:
        (normalized_url, is_playlist_only, has_playlist_param)
    """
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

    # Basic check that there is a video/playlist path or query
    if not (
        is_playlist_only
        or "v" in query
        or host.endswith("youtu.be") and len(parsed.path.strip("/")) >= 6
        or parsed.path.startswith(("/shorts/", "/live/", "/embed/", "/v/"))
    ):
        raise HTTPException(
            status_code=400,
            detail="That doesn't look like a direct YouTube video or playlist link.",
        )

    return cleaned, is_playlist_only, has_list


def safe_audio_path(filename: str) -> Path:
    """Resolve an audio filename strictly inside DOWNLOADS_DIR."""
    if not filename or "/" in filename or "\\" in filename or filename in (".", ".."):
        raise HTTPException(status_code=400, detail="Invalid filename.")
    target = (DOWNLOADS_DIR / filename).resolve()
    if target.parent != DOWNLOADS_DIR.resolve():
        raise HTTPException(status_code=400, detail="Invalid file path.")
    if target.suffix.lower() not in ALLOWED_AUDIO_EXTS:
        raise HTTPException(status_code=400, detail="Only M4A, MP3, and Opus files are accessible.")
    return target


def extract_embedded_art(path: Path) -> tuple[bytes, str] | None:
    """Extract embedded cover art bytes and MIME type from M4A, MP3, or Opus."""
    ext = path.suffix.lower()
    try:
        if ext == ".m4a":
            audio = MP4(path)
            covers = audio.tags.get("covr") if audio.tags else None
            if covers:
                cover = covers[0]
                mime = "image/png" if getattr(cover, "imageformat", None) == MP4Cover.FORMAT_PNG else "image/jpeg"
                return bytes(cover), mime
        elif ext == ".mp3":
            tags = ID3(path)
            for frame in tags.values():
                if isinstance(frame, APIC) and frame.data:
                    return frame.data, frame.mime or "image/jpeg"
        elif ext == ".opus":
            audio = OggOpus(path)
            pics = audio.tags.get("metadata_block_picture") if audio.tags else None
            if pics:
                pic = Picture(base64.b64decode(pics[0]))
                if pic.data:
                    return pic.data, pic.mime or "image/jpeg"
    except Exception:
        pass
    return None


def read_audio_specs(path: Path) -> dict[str, Any]:
    """Inspect an M4A, MP3, or Opus file's duration, bitrate, tags, and cover art."""
    ext = path.suffix.lower()
    specs: dict[str, Any] = {
        "format": ext.lstrip("."),
        "duration": None,
        "bitrate_kbps": None,
        "title": path.stem,
        "artist": "",
        "has_art": False,
    }
    try:
        if ext == ".m4a":
            audio = MP4(path)
            if audio.info:
                specs["duration"] = int(round(audio.info.length))
                if getattr(audio.info, "bitrate", None):
                    specs["bitrate_kbps"] = int(round(audio.info.bitrate / 1000))
            if audio.tags:
                t = audio.tags.get("\xa9nam")
                a = audio.tags.get("\xa9ART")
                if t and str(t[0]).strip():
                    specs["title"] = str(t[0]).strip()
                if a and str(a[0]).strip():
                    specs["artist"] = str(a[0]).strip()
                specs["has_art"] = bool(audio.tags.get("covr"))
        elif ext == ".mp3":
            audio = MP3(path)
            if audio.info:
                specs["duration"] = int(round(audio.info.length))
                if getattr(audio.info, "bitrate", None):
                    specs["bitrate_kbps"] = int(round(audio.info.bitrate / 1000))
            if audio.tags:
                tit2 = audio.tags.get("TIT2")
                tpe1 = audio.tags.get("TPE1")
                if tit2 and str(tit2).strip():
                    specs["title"] = str(tit2).strip()
                if tpe1 and str(tpe1).strip():
                    specs["artist"] = str(tpe1).strip()
                specs["has_art"] = any(
                    isinstance(frame, APIC) for frame in audio.tags.values()
                )
        else:
            audio = MutagenFile(path)
            if audio and audio.info:
                specs["duration"] = int(round(audio.info.length))
                if getattr(audio.info, "bitrate", None):
                    specs["bitrate_kbps"] = int(round(audio.info.bitrate / 1000))
                elif specs["duration"] and specs["duration"] > 0:
                    specs["bitrate_kbps"] = int(round((path.stat().st_size * 8) / (specs["duration"] * 1000)))
            if audio and audio.tags:
                t = audio.tags.get("title")
                a = audio.tags.get("artist")
                if t and str(t[0]).strip():
                    specs["title"] = str(t[0]).strip()
                if a and str(a[0]).strip():
                    specs["artist"] = str(a[0]).strip()
                specs["has_art"] = bool(audio.tags.get("metadata_block_picture"))
    except Exception:
        pass
    return specs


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
    cli_command: str = ""
    status: str = "queued"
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
    output_files: list[str] = field(default_factory=list)
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class LibraryStore:
    """Persists metadata for downloaded MP3 files alongside disk discovery."""

    def __init__(self, meta_file: Path, downloads_dir: Path) -> None:
        self._meta_file = meta_file
        self._downloads_dir = downloads_dir
        self._lock = threading.Lock()
        self._records: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        if self._meta_file.exists():
            try:
                data = json.loads(self._meta_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._records = data
            except Exception:
                self._records = {}

    def _save_locked(self) -> None:
        tmp = self._meta_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._records, indent=2), encoding="utf-8")
        tmp.replace(self._meta_file)

    def upsert(self, filename: str, record: dict[str, Any]) -> None:
        with self._lock:
            existing = self._records.get(filename, {})
            existing.update(record)
            self._records[filename] = existing
            self._save_locked()

    def remove(self, filename: str) -> None:
        with self._lock:
            if filename in self._records:
                del self._records[filename]
                self._save_locked()

    def list_files(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        audio_files = sorted(
            (
                p
                for p in self._downloads_dir.iterdir()
                if p.is_file() and p.suffix.lower() in ALLOWED_AUDIO_EXTS
            ),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        with self._lock:
            records_snapshot = dict(self._records)

        for path in audio_files:
            stat = path.stat()
            meta = records_snapshot.get(path.name, {})
            specs = read_audio_specs(path)

            title = meta.get("title") or specs["title"] or path.stem
            uploader = meta.get("uploader") or specs["artist"] or "Unknown Channel"
            duration = meta.get("duration") or specs["duration"]
            bitrate_kbps = specs["bitrate_kbps"] or meta.get("requested_bitrate")
            has_art = specs["has_art"]

            items.append(
                {
                    "filename": path.name,
                    "format": specs["format"],
                    "title": title,
                    "uploader": uploader,
                    "duration": duration,
                    "size_bytes": stat.st_size,
                    "bitrate_kbps": bitrate_kbps,
                    "quality": meta.get("quality", str(bitrate_kbps or "")),
                    "source_url": meta.get("source_url", ""),
                    "video_id": meta.get("video_id", ""),
                    "thumbnail_url": f"/api/thumbs/{quote(path.name, safe='')}" if has_art else meta.get("thumbnail"),
                    "has_embedded_art": has_art,
                    "downloaded_at": meta.get("downloaded_at", stat.st_mtime),
                }
            )
        return items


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


class DownloadManager:
    """Manages queued & active yt-dlp MP3 extraction jobs."""

    def __init__(self, library: LibraryStore, hub: EventHub, max_workers: int = 2) -> None:
        self._library = library
        self._hub = hub
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="ytaudio")
        self._lock = threading.Lock()
        self._jobs: dict[str, DownloadJob] = {}
        self._cancel_events: dict[str, threading.Event] = {}

    def shutdown(self) -> None:
        for ev in list(self._cancel_events.values()):
            ev.set()
        self._executor.shutdown(wait=False, cancel_futures=True)

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = sorted(
                self._jobs.values(),
                key=lambda j: j.created_at,
                reverse=True,
            )
            return [j.to_dict() for j in jobs]

    def get_job(self, job_id: str) -> DownloadJob | None:
        with self._lock:
            return self._jobs.get(job_id)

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

        cli_command = "yt-dlp " + " ".join(shlex.quote(a) for a in [*cli_argv, url])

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
            cli_command=cli_command,
            title=title or url,
            uploader=uploader,
            duration=duration,
            thumbnail=thumbnail,
            status="queued",
            status_text="Queued for download...",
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
            if job.status == "queued":
                job.status = "cancelled"
                job.status_text = "Cancelled"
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
            if job.status in ("queued", "fetching", "downloading", "converting"):
                ev = self._cancel_events.get(job_id)
                if ev:
                    ev.set()
            self._jobs.pop(job_id, None)
            self._cancel_events.pop(job_id, None)
        self._hub.publish("jobs_sync", {"jobs": self.list_jobs()})

    def clear_finished(self) -> int:
        removed = 0
        with self._lock:
            to_delete = [
                jid
                for jid, j in self._jobs.items()
                if j.status in ("completed", "failed", "cancelled")
            ]
            for jid in to_delete:
                self._jobs.pop(jid, None)
                self._cancel_events.pop(jid, None)
                removed += 1
        self._hub.publish("jobs_sync", {"jobs": self.list_jobs()})
        return removed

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
            job.status_text = "Cancelled"
            job.finished_at = time.time()
            self._broadcast_job(job)
            return

        last_emit = 0.0
        target_ext = f".{job.audio_format}"
        fmt_upper = job.audio_format.upper()
        job_work_dir = WORK_DIR / job_id
        job_work_dir.mkdir(parents=True, exist_ok=True)
        recorded_info_by_name: dict[str, dict[str, Any]] = {}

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
                job.status_text = f"{prefix}Downloading {fmt_upper} audio stream..."
                emit(force=False)
            elif status == "finished":
                job.status = "converting"
                job.progress = 99.0
                job.speed = None
                job.eta = 0
                if job.audio_format == "mp3":
                    quality_label = "VBR Best" if job.quality == "0" else f"{job.quality} kbps"
                    job.status_text = f"Converting to {quality_label} MP3..."
                else:
                    job.status_text = f"Packaging {fmt_upper} audio..."
                emit(force=True)

        def postprocessor_hook(d: dict[str, Any]) -> None:
            check_cancelled()
            pp_name = d.get("postprocessor", "")
            status = d.get("status")
            info = d.get("info_dict") or {}

            if status == "started":
                job.status = "converting"
                if "ExtractAudio" in pp_name:
                    if job.audio_format == "mp3":
                        quality_label = "VBR Best" if job.quality == "0" else f"{job.quality} kbps"
                        job.status_text = f"Transcoding to {quality_label} MP3..."
                    else:
                        job.status_text = f"Extracting native {fmt_upper} stream..."
                elif "Metadata" in pp_name:
                    job.status_text = "Writing metadata tags..."
                elif "Thumbnail" in pp_name:
                    job.status_text = "Embedding album cover art..."
                emit(force=True)
            elif status == "finished":
                filepath = info.get("filepath") or info.get("_filename")
                if filepath:
                    p = Path(filepath)
                    recorded_info_by_name[p.with_suffix(target_ext).name] = dict(info)

        job.status = "fetching"
        job.status_text = "Fetching video info from YouTube..."
        job.progress = 2.0
        emit(force=True)

        parsed = parse_ytdlp_options_safe(job.cli_argv)
        base_ydl_opts: dict[str, Any] = dict(parsed.ydl_opts)

        # Enforce server-owned paths, hooks, and safe runtime defaults on top of parsed CLI flags
        base_ydl_opts["outtmpl"] = {"default": str(job_work_dir / "%(title).120B [%(id)s].%(ext)s")}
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
                    entries = info.get("entries") if info.get("_type") == "playlist" else [info]
                    for entry in entries or []:
                        if not entry:
                            continue
                        if entry.get("title") and (not job.title or job.title == job.url):
                            job.title = entry["title"]
                        if entry.get("thumbnail") and not job.thumbnail:
                            job.thumbnail = entry["thumbnail"]
                        prepared_name = Path(ydl.prepare_filename(entry)).with_suffix(target_ext).name
                        recorded_info_by_name.setdefault(prepared_name, dict(entry))
                return info

        try:
            try:
                _execute_attempt(dict(base_ydl_opts))
            except JobCancelledError:
                raise
            except Exception as first_exc:
                err_lower = str(first_exc).lower()
                is_bot_gate = "not a bot" in err_lower or "sign in to confirm" in err_lower
                is_transient_stream_err = any(
                    marker in err_lower
                    for marker in ("http error 403", "403 forbidden", "ffmpeg exited", "fragment", "timed out", "connection reset")
                )
                if is_bot_gate or not is_transient_stream_err or cancel_ev.is_set():
                    raise

                # Clean partial files in staging dir and retry once with an alternate stream codec/IPv4
                for leftover in job_work_dir.iterdir():
                    if leftover.is_dir():
                        shutil.rmtree(leftover, ignore_errors=True)
                    else:
                        leftover.unlink(missing_ok=True)
                recorded_info_by_name.clear()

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
                # If native M4A stream 140 returned 403, fall back to Opus/HLS and remux/convert cleanly
                if job.audio_format == "m4a":
                    retry_opts["format"] = (
                        "bestaudio[acodec=opus][audio_channels<=?2]/"
                        "bestaudio[acodec=opus]/"
                        "bestaudio[ext=m4a][acodec^=mp4a]/bestaudio/best"
                    )
                _execute_attempt(retry_opts)

            produced_files = sorted(
                (p for p in job_work_dir.glob(f"*{target_ext}") if p.is_file()),
                key=lambda p: p.stat().st_mtime,
            )
            if not produced_files:
                produced_files = sorted(
                    (
                        p
                        for p in job_work_dir.iterdir()
                        if p.is_file() and p.suffix.lower() in ALLOWED_AUDIO_EXTS
                    ),
                    key=lambda p: p.stat().st_mtime,
                )
            if not produced_files:
                raise RuntimeError(f"Extraction finished, but no {fmt_upper} output file was produced.")

            output_names: list[str] = []
            for staged_file in produced_files:
                dest_file = DOWNLOADS_DIR / staged_file.name
                shutil.move(str(staged_file), str(dest_file))
                item_info = recorded_info_by_name.get(staged_file.name, {})
                output_names.append(dest_file.name)
                dest_ext = dest_file.suffix.lstrip(".").lower() or job.audio_format
                self._library.upsert(
                    dest_file.name,
                    {
                        "format": dest_ext,
                        "title": item_info.get("title") or job.title or dest_file.stem,
                        "uploader": item_info.get("uploader")
                        or item_info.get("channel")
                        or job.uploader
                        or "Unknown Channel",
                        "duration": item_info.get("duration") or job.duration,
                        "quality": job.quality,
                        "requested_bitrate": int(job.quality) if job.audio_format == "mp3" and job.quality != "0" else None,
                        "source_url": item_info.get("webpage_url") or job.url,
                        "video_id": item_info.get("id") or "",
                        "thumbnail": item_info.get("thumbnail") or job.thumbnail,
                        "downloaded_at": time.time(),
                    },
                )

            job.output_files = output_names
            job.status = "completed"
            job.progress = 100.0
            job.speed = None
            job.eta = 0
            count = len(output_names)
            job.status_text = (
                f"{fmt_upper} ready!" if count == 1 else f"Completed {count} {fmt_upper} tracks!"
            )
            job.finished_at = time.time()
            self._broadcast_job(job)
            self._hub.publish("library_update", {"files": self._library.list_files()})

        except JobCancelledError:
            job.status = "cancelled"
            job.status_text = "Cancelled"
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
            job.status_text = "Download failed"
            job.speed = None
            job.eta = None
            job.finished_at = time.time()
            self._broadcast_job(job)
        finally:
            shutil.rmtree(job_work_dir, ignore_errors=True)


library_store = LibraryStore(LIBRARY_META_FILE, DOWNLOADS_DIR)
event_hub = EventHub()
download_manager = DownloadManager(library_store, event_hub, max_workers=MAX_CONCURRENT_DOWNLOADS)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    event_hub.attach_loop(asyncio.get_running_loop())
    for stale in WORK_DIR.iterdir():
        shutil.rmtree(stale, ignore_errors=True)
    yield
    download_manager.shutdown()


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


class OpenFolderRequest(BaseModel):
    filename: str | None = None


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
        preview_entries = []
        for e in raw_entries[:20]:
            preview_entries.append(
                {
                    "id": e.get("id") or "",
                    "title": e.get("title") or "Untitled track",
                    "duration": e.get("duration"),
                    "uploader": e.get("uploader") or e.get("channel") or "",
                }
            )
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
            "entries": preview_entries,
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
            "upload_date": info.get("upload_date"),
            "playlist_count": 1,
            "entries": [],
        }

    with _INSPECT_CACHE_LOCK:
        if len(_INSPECT_CACHE) > 200:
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

    files = library_store.list_files()
    total_size = sum(f["size_bytes"] for f in files)
    local = is_local_request(request)
    return {
        "ok": True,
        "auth_required": enabled,
        "authenticated": True,
        "yt_dlp_version": yt_dlp.version.__version__,
        "ffmpeg_available": bool(FFMPEG_PATH),
        "js_runtimes": list(JS_RUNTIMES.keys()),
        "downloads_dir": str(DOWNLOADS_DIR) if local else "Server library (downloads/)",
        "library_count": len(files),
        "library_size_bytes": total_size,
        "can_open_folder": local and sys.platform in ("darwin", "win32"),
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
    return {"jobs": download_manager.list_jobs()}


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
    job = download_manager.create_job(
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


@app.post("/api/downloads/{job_id}/cancel", dependencies=[Depends(require_auth)])
async def cancel_download(job_id: str) -> dict[str, Any]:
    job = download_manager.cancel_job(job_id)
    return {"job": job.to_dict()}


@app.post("/api/downloads/{job_id}/retry", dependencies=[Depends(require_auth)])
async def retry_download(job_id: str) -> dict[str, Any]:
    job = download_manager.retry_job(job_id)
    return {"job": job.to_dict()}


@app.delete("/api/downloads/{job_id}", dependencies=[Depends(require_auth)])
async def delete_download_job(job_id: str) -> dict[str, Any]:
    download_manager.delete_job(job_id)
    return {"ok": True}


@app.post("/api/downloads/clear-finished", dependencies=[Depends(require_auth)])
async def clear_finished_jobs() -> dict[str, Any]:
    removed = download_manager.clear_finished()
    return {"removed": removed}


@app.get("/api/library", dependencies=[Depends(require_auth)])
async def get_library(request: Request) -> dict[str, Any]:
    files = library_store.list_files()
    local = is_local_request(request)
    return {
        "files": files,
        "downloads_dir": str(DOWNLOADS_DIR) if local else "Server library (downloads/)",
        "total_size_bytes": sum(f["size_bytes"] for f in files),
    }


@app.get("/api/files/{filename}", dependencies=[Depends(require_auth)])
async def serve_audio(filename: str, download: int = Query(default=0)) -> FileResponse:
    path = safe_audio_path(filename)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Audio file not found.")
    media_type = AUDIO_MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")
    if download:
        return FileResponse(
            path=path,
            media_type=media_type,
            filename=path.name,
            content_disposition_type="attachment",
        )
    return FileResponse(path=path, media_type=media_type)


@app.get("/api/thumbs/{filename}", dependencies=[Depends(require_auth)])
async def serve_embedded_thumb(filename: str) -> Response:
    path = safe_audio_path(filename)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Audio file not found.")
    art = extract_embedded_art(path)
    if art:
        data, mime = art
        return Response(
            content=data,
            media_type=mime,
            headers={"Cache-Control": "private, max-age=86400"},
        )
    raise HTTPException(status_code=404, detail="No embedded cover art.")


@app.delete("/api/files/{filename}", dependencies=[Depends(require_auth)])
async def delete_audio(filename: str) -> dict[str, Any]:
    path = safe_audio_path(filename)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Audio file not found.")
    path.unlink()
    library_store.remove(path.name)
    event_hub.publish("library_update", {"files": library_store.list_files()})
    return {"ok": True}


@app.post("/api/open-folder", dependencies=[Depends(require_auth)])
async def open_folder(request: Request, req: OpenFolderRequest | None = None) -> dict[str, Any]:
    if not is_local_request(request):
        raise HTTPException(status_code=403, detail="Open folder is only available on localhost.")

    target: Path = DOWNLOADS_DIR
    reveal = False
    if req and req.filename:
        candidate = safe_audio_path(req.filename)
        if candidate.exists():
            target = candidate
            reveal = True

    if sys.platform == "darwin":
        cmd = ["open", "-R", str(target)] if reveal else ["open", str(target)]
        subprocess.Popen(cmd)
        return {"ok": True, "path": str(target)}
    if sys.platform == "win32":
        cmd = ["explorer", f"/select,{target}"] if reveal else ["explorer", str(target)]
        subprocess.Popen(cmd)
        return {"ok": True, "path": str(target)}
    raise HTTPException(status_code=501, detail="Folder reveal is not supported on this OS.")


@app.get("/api/events", dependencies=[Depends(require_auth)])
async def sse_events() -> StreamingResponse:
    queue = event_hub.subscribe()

    async def stream():
        try:
            initial = {
                "jobs": download_manager.list_jobs(),
                "files": library_store.list_files(),
            }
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

    uvicorn.run("server:app", host="127.0.0.1", port=8765, reload=False)

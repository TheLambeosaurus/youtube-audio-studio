# YouTube → Audio Studio

A clean, **zero-storage** web UI on top of **[`yt-dlp`](https://github.com/yt-dlp/yt-dlp)** and **FFmpeg**.

Instead of remembering `yt-dlp` command-line flags every time you want an audio file, paste a YouTube link into a clean dark dashboard, pick **M4A**, **Opus**, or **MP3** (or customize any `yt-dlp` CLI flags), and watch the audio relay straight to your device's Downloads folder. **Nothing is stored on the server**—temporary scratch files are wiped before delivery, and the one-time in-memory delivery link self-destructs immediately after download (or after 2 minutes).

Run it **locally on your computer in 30 seconds**, or put it on **your own domain** (`yt.yourdomain.com`) with built-in passcode protection so you can use it from your phone or anywhere.

---

## Why Use This?

- **Zero server storage & no download logs**: No persistent `downloads/` library, no history database, and `--no-access-log` enabled by default. Every file is handed to the requesting browser once and wiped immediately.
- **Built directly on `yt-dlp`**: Uses the real `yt-dlp` Python engine and its official CLI flag parser—not a flaky third-party scraping site full of popups.
- **Native M4A by default (zero quality loss)**: Remuxes YouTube's original AAC stream directly into `.m4a` with embedded album art and metadata—no lossy re-encoding, faster downloads, and smaller files than MP3.
- **Full `yt-dlp` CLI flag support**: Expand **yt-dlp Flags** to toggle SponsorBlock, clip ranges (`--download-sections`), playlist slices (`--playlist-items`), rate limits, browser cookies, custom `-f` format selectors, chapters, or paste almost any standard `yt-dlp` CLI flag—with complete flag examples, clickable presets, and a live copyable CLI command preview.
- **Ready for your own website**: Optional passcode login screen, signed `HttpOnly` cookies, brute-force rate limiting, and one-command Cloudflare Tunnel or Docker deployment.

---

## Option 1: Run Standalone on Your Computer (30 Seconds)

**Prerequisites:** [FFmpeg](https://ffmpeg.org/) (`brew install ffmpeg` on macOS, `sudo apt install ffmpeg` on Ubuntu/Debian), Python 3.10+ (or [`uv`](https://docs.astral.sh/uv/)), and **[Deno](https://deno.com/)** (`brew install deno`) so `yt-dlp` can solve YouTube's JS challenges and avoid `HTTP 403 Forbidden` errors.

```bash
git clone https://github.com/TheLambeosaurus/youtube-audio-studio.git
cd youtube-audio-studio
./start.sh
```

Open **http://127.0.0.1:8765** in your browser. Paste a YouTube link and click **Download M4A**!

- No `.env` file or login is needed for local-only use.
- Files download straight to your browser's `Downloads` folder and are immediately wiped from the server.
- To run on a different port: `PORT=3000 ./start.sh`.

---

## Option 2: Host on Your Own Website (Free via Cloudflare Tunnel)

If your domain's DNS is on Cloudflare (even if your main site is static on GitHub Pages, Cloudflare Workers/Pages, Vercel, or Netlify), you can attach this dashboard to a subdomain like **`https://yt.yourdomain.com`**:

- **\$0 hosting cost** and **0% of your existing website host's bandwidth** (subdomain traffic routes straight to your tunnel and never touches your main site).
- **Automatic HTTPS** and no router port-forwarding.
- **Fewer YouTube bot blocks** because downloads run from your home IP instead of a cloud datacenter.

### 1. Install `cloudflared`
```bash
# macOS
brew install cloudflared
```
*(Linux/Windows downloads: [Cloudflare Tunnel docs](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/).)*

### 2. Start the dashboard and set up your subdomain
```bash
# Configure your domain (auto-creates a login passcode in .env if you haven't set one)
./setup-cloudflare.sh yt.yourdomain.com

# Terminal 1: start the dashboard server (reloads your .env passcode)
./start.sh

# Terminal 2: start the Cloudflare Tunnel
./setup-cloudflare.sh --run
```

Visit **`https://yt.yourdomain.com`** from your phone or any browser and sign in with the passcode in `.env`.

> **Just want a quick temporary public link to test?** Run `./setup-cloudflare.sh --quick` for an instant `https://*.trycloudflare.com` URL.

### Optional: Keep It Running Automatically on macOS
Install background LaunchAgents so both the server and tunnel start automatically when you log in:
```bash
./install-macos-services.sh
```
Remove them anytime with `./install-macos-services.sh --uninstall`.

---

## Option 3: Host on Any Server / VPS with Docker

Want it always online even when your laptop is asleep? Run it on a Linux VPS, Raspberry Pi, or home server with Docker (includes FFmpeg + Deno JS runtime for `yt-dlp`):

```bash
git clone https://github.com/TheLambeosaurus/youtube-audio-studio.git
cd youtube-audio-studio
cp .env.example .env
# Edit .env and set DASHBOARD_PASSWORD to a strong passcode
docker compose up -d --build
```

Then put Caddy, Nginx, or a Cloudflare Tunnel (see the commented `cloudflared` service in `docker-compose.yml`) in front of `127.0.0.1:8765`.

---

## Using `yt-dlp` CLI Flags in the UI

Click **yt-dlp Flags** beneath the URL bar to reveal common CLI controls and a raw flags box, along with a live copyable `yt-dlp` command preview.

### Built-in Controls
| UI Control | Complete `yt-dlp` Flag Example | What It Does |
|---|---|---|
| Format (`M4A` / `Opus` / `MP3`) | `-x --audio-format m4a --audio-quality 0` | Extracts audio as native M4A, Opus, or MP3 (`--audio-quality 320` for 320k MP3) |
| Cover Art & Tags | `--embed-metadata --embed-thumbnail --convert-thumbnails jpg` | Embeds title, channel, and album cover art into the file |
| SponsorBlock | `--sponsorblock-remove sponsor,intro,outro` | Automatically cuts sponsor segments, intros/outros, or `music_offtopic` |
| Clip Range | `--download-sections "*0:30-1:45"` | Downloads only a specific timestamp clip |
| Playlist Items | `--playlist-items 1-5,8` | Downloads specific tracks from a playlist |
| Rate Limit | `--limit-rate 2M` | Caps download bandwidth (e.g. `500K`, `2M`) |
| Format Override | `-f "bestaudio[abr<=160]"` | Overrides the `yt-dlp` stream selector |
| Browser Cookies *(localhost)* | `--cookies-from-browser chrome` | Uses cookies from `chrome`, `safari`, `firefox`, `brave`, or `edge` |
| Chapters | `--embed-chapters` | Embeds YouTube chapter markers into the audio file |

### Extra `yt-dlp` CLI Flags Examples
Almost any standard `yt-dlp` flag works directly in the **Extra `yt-dlp` CLI Flags** field (parsed via `yt-dlp`'s own CLI option parser):

```text
--audio-format flac
--audio-format wav
--sleep-interval 2 --force-ipv4
--sponsorblock-remove sponsor,selfpromo --embed-chapters
--extractor-args "youtube:player_client=web"
--parse-metadata "title:%(artist)s - %(title)s"
```

*For server safety, arbitrary command-execution and filesystem-escape flags (`--exec`, `-o/--output`, `-P/--paths`, `--batch-file`, `--config-locations`, `--cookies`, etc.) are blocked automatically.*

---

## Configuration (`.env`)

Copy `.env.example` to `.env` to customize settings:

| Variable | Default | Description |
|---|---|---|
| `DASHBOARD_PASSWORD` | *(empty)* | Set a passcode to require login. Leave empty for local use without login. |
| `PORT` | `8765` | Local port for the FastAPI server. |
| `SESSION_TTL_HOURS` | `168` | Login cookie duration in hours (default 7 days). |
| `MAX_CONCURRENT_DOWNLOADS` | `2` | Maximum simultaneous downloads/extractions (`1`–`6`). |
| `DELIVERY_TTL_SECONDS` | `120` | Seconds before an unclaimed one-time download link auto-wipes from RAM. |
| `MAX_FILE_MB` | `250` | Safety cap on single relay size in MB. |
| `ALLOW_BROWSER_COOKIES` | `0` | Set to `1` to allow `--cookies-from-browser` over remote connections (localhost-only by default). |
| `HOSTED_MODE` | `0` | Set to `1` to force remote mode (hides local Finder/Explorer button). |
| `AUTH_HINT` | *(empty)* | Optional subtle footer hint shown on the login screen. |

---

## Disclaimer & License

This tool is a personal web frontend for `yt-dlp` and FFmpeg. Please respect copyright laws, YouTube's Terms of Service, and creators' rights—only download audio you have permission to save (such as your own uploads, Creative Commons content, or public domain works).

MIT License — see [LICENSE](LICENSE).

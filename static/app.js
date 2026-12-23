(() => {
  const state = {
    format: "m4a",
    quality: "320",
    sortBy: "newest",
    authRequired: false,
    authenticated: false,
    eventSource: null,
    jobs: [],
    files: [],
    preview: null,
    inspectTimer: null,
    inspectController: null,
    lastInspectedUrl: "",
    autoDownloadedJobs: new Set(),
    activeFilename: null,
    isPlaying: false,
    canOpenFolder: false,
    canUseBrowserCookies: false,
    downloadsDir: "",
    confirmDeleteFile: null,
  };

  // Elements
  const $ = (id) => document.getElementById(id);
  const authGate = $("authGate");
  const authForm = $("authForm");
  const authPassword = $("authPassword");
  const authError = $("authError");
  const authSubmitBtn = $("authSubmitBtn");
  const authSerial = $("authSerial");
  const togglePassBtn = $("togglePassBtn");
  const appShell = $("appShell");
  const logoutBtn = $("logoutBtn");

  const urlInput = $("urlInput");
  const clearUrlBtn = $("clearUrlBtn");
  const pasteBtn = $("pasteBtn");
  const downloadForm = $("downloadForm");
  const downloadBtn = $("downloadBtn");
  const downloadBtnLabel = $("downloadBtnLabel");
  const formatGroup = $("formatGroup");
  const formatHint = $("formatHint");
  const qualityWrap = $("qualityWrap");
  const qualityGroup = $("qualityGroup");
  const embedMetaToggle = $("embedMetaToggle");
  const autoSaveToggle = $("autoSaveToggle");
  const playlistToggleWrap = $("playlistToggleWrap");
  const playlistToggle = $("playlistToggle");
  const playlistToggleLabel = $("playlistToggleLabel");
  const advancedToggleBtn = $("advancedToggleBtn");
  const advancedToggleLabel = $("advancedToggleLabel");
  const advancedDrawer = $("advancedDrawer");
  const sponsorblockInput = $("sponsorblockInput");
  const sectionsInput = $("sectionsInput");
  const playlistItemsInput = $("playlistItemsInput");
  const limitRateInput = $("limitRateInput");
  const customFormatInput = $("customFormatInput");
  const cookiesBrowserField = $("cookiesBrowserField");
  const cookiesBrowserInput = $("cookiesBrowserInput");
  const extraFlagsInput = $("extraFlagsInput");
  const flagExamples = $("flagExamples");
  const embedChaptersToggle = $("embedChaptersToggle");
  const cliPreviewCode = $("cliPreviewCode");
  const copyCliBtn = $("copyCliBtn");
  const resetFlagsBtn = $("resetFlagsBtn");
  const formError = $("formError");

  const previewCard = $("previewCard");
  const previewThumb = $("previewThumb");
  const previewDuration = $("previewDuration");
  const previewKicker = $("previewKicker");
  const previewTitle = $("previewTitle");
  const previewMeta = $("previewMeta");
  const previewSpinner = $("previewSpinner").querySelector(".spinner");

  const statusPill = $("statusPill");
  const statusText = $("statusText");
  const openFolderBtn = $("openFolderBtn");

  const statTracks = $("statTracks");
  const statSize = $("statSize");
  const statActive = $("statActive");
  const statPath = $("statPath");

  const queueSection = $("queueSection");
  const queueList = $("queueList");
  const queueCountBadge = $("queueCountBadge");
  const clearFinishedBtn = $("clearFinishedBtn");

  const libraryList = $("libraryList");
  const libraryCountBadge = $("libraryCountBadge");
  const emptyLibrary = $("emptyLibrary");
  const searchInput = $("searchInput");
  const sortGroup = $("sortGroup");

  const playerDeck = $("playerDeck");
  const audioEl = $("audioEl");
  const playerArt = $("playerArt");
  const playerArtFallback = $("playerArtFallback");
  const playerTitle = $("playerTitle");
  const playerArtist = $("playerArtist");
  const playPauseBtn = $("playPauseBtn");
  const playIcon = $("playIcon");
  const pauseIcon = $("pauseIcon");
  const prevTrackBtn = $("prevTrackBtn");
  const nextTrackBtn = $("nextTrackBtn");
  const playerSeek = $("playerSeek");
  const playerCurrentTime = $("playerCurrentTime");
  const playerDuration = $("playerDuration");
  const playerVolume = $("playerVolume");
  const playerDownloadLink = $("playerDownloadLink");
  const playerDownloadExt = $("playerDownloadExt");
  const closePlayerBtn = $("closePlayerBtn");

  const toastStack = $("toastStack");

  // Helpers
  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatDuration(seconds) {
    if (seconds == null || Number.isNaN(Number(seconds))) return "--:--";
    const s = Math.max(0, Math.floor(Number(seconds)));
    const hrs = Math.floor(s / 3600);
    const mins = Math.floor((s % 3600) / 60);
    const secs = s % 60;
    if (hrs > 0) {
      return `${hrs}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
    }
    return `${mins}:${String(secs).padStart(2, "0")}`;
  }

  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "0 B";
    const units = ["B", "KB", "MB", "GB"];
    let i = 0;
    let val = Number(bytes);
    while (val >= 1024 && i < units.length - 1) {
      val /= 1024;
      i++;
    }
    return `${val.toFixed(i === 0 ? 0 : val >= 100 ? 0 : 1)} ${units[i]}`;
  }

  function formatSpeed(bps) {
    if (!bps || bps <= 0) return "";
    return `${formatBytes(bps)}/s`;
  }

  function formatRelativeTime(ts) {
    if (!ts) return "";
    const diff = Math.max(0, Math.floor(Date.now() / 1000 - ts));
    if (diff < 60) return "Just now";
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    return new Date(ts * 1000).toLocaleDateString();
  }

  function isLikelyYouTubeUrl(value) {
    const v = value.trim();
    if (!v) return false;
    return /(?:youtube\.com|youtu\.be|music\.youtube\.com)/i.test(v);
  }

  function showToast(message, type = "info") {
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    toastStack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 0.25s ease";
      setTimeout(() => el.remove(), 260);
    }, 3400);
  }

  function showError(msg) {
    if (!msg) {
      formError.classList.add("hidden");
      formError.textContent = "";
      return;
    }
    formError.textContent = msg;
    formError.classList.remove("hidden");
  }

  function triggerBrowserDownload(filename) {
    const a = document.createElement("a");
    a.href = `/api/files/${encodeURIComponent(filename)}?download=1`;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  // API
  async function api(path, options = {}) {
    const res = await fetch(path, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const data = await res.json().catch(() => ({}));
    if (res.status === 401 && !path.startsWith("/api/auth/")) {
      lockDashboard("Session expired — please enter your passcode again.");
      throw new Error(data.detail || "Authentication required.");
    }
    if (!res.ok) {
      throw new Error(data.detail || `Request failed (${res.status})`);
    }
    return data;
  }

  function showAuthError(msg) {
    if (!msg) {
      authError.classList.add("hidden");
      authError.textContent = "";
      return;
    }
    authError.textContent = msg;
    authError.classList.remove("hidden");
  }

  function lockDashboard(message = "", hintText = null) {
    state.authenticated = false;
    if (state.eventSource) {
      state.eventSource.close();
      state.eventSource = null;
    }
    audioEl.pause();
    audioEl.removeAttribute("src");
    state.activeFilename = null;
    playerDeck.classList.add("hidden");
    document.body.classList.remove("has-player");
    appShell.classList.add("hidden");
    authGate.classList.remove("hidden");
    authPassword.value = "";
    showAuthError(message);
    if (hintText !== null) {
      renderAuthHint(hintText);
    } else if (!authSerial.textContent.trim()) {
      api("/api/auth/status")
        .then((st) => renderAuthHint(st.hint || ""))
        .catch(() => {});
    }
    setTimeout(() => authPassword.focus(), 30);
  }

  function unlockDashboard() {
    state.authenticated = true;
    authGate.classList.add("hidden");
    appShell.classList.remove("hidden");
    logoutBtn.classList.toggle("hidden", !state.authRequired);
    fetchHealth();
    connectEvents();
    setTimeout(() => urlInput.focus(), 30);
  }

  function renderAuthHint(hintText) {
    const h = (hintText || "").trim();
    if (!h) {
      authSerial.classList.add("hidden");
      authSerial.textContent = "";
      return;
    }
    const idx = h.indexOf("//");
    if (idx !== -1) {
      const prefix = h.slice(0, idx + 2);
      const code = h.slice(idx + 2).trim();
      authSerial.innerHTML = `${escapeHtml(prefix)} <span class="auth-serial-code">${escapeHtml(code)}</span>`;
    } else {
      authSerial.innerHTML = `<span class="auth-serial-code">${escapeHtml(h)}</span>`;
    }
    authSerial.classList.remove("hidden");
  }

  function quoteArg(arg) {
    const s = String(arg);
    if (/^[A-Za-z0-9_@%+=:,./*-]+$/.test(s)) return s;
    return `"${s.replace(/(["\\])/g, "\\$1")}"`;
  }

  function buildCliPreview() {
    const fmt = state.format;
    const args = [];
    const customFmt = customFormatInput.value.trim();
    const extra = extraFlagsInput.value.trim();

    if (customFmt) {
      args.push("-f", customFmt);
    } else if (fmt === "m4a") {
      args.push("-f", "bestaudio[ext=m4a][acodec^=mp4a][audio_channels<=?2]/bestaudio[ext=m4a][acodec^=mp4a]/bestaudio[acodec=opus]/bestaudio/best");
    } else if (fmt === "opus") {
      args.push("-f", "bestaudio[acodec=opus][audio_channels<=?2]/bestaudio[acodec=opus]/bestaudio/best");
    } else {
      args.push("-f", "bestaudio[acodec=opus][audio_channels<=?2]/bestaudio[acodec^=mp4a][audio_channels<=?2]/bestaudio/best");
    }

    args.push("-x", "--audio-format", fmt, "--audio-quality", fmt === "mp3" ? state.quality : "0");
    args.push(playlistToggle.checked ? "--yes-playlist" : "--no-playlist");

    if (embedMetaToggle.checked) {
      args.push("--embed-metadata", "--embed-thumbnail", "--convert-thumbnails", "jpg");
    }
    if (embedChaptersToggle.checked) {
      args.push("--embed-chapters");
    }
    if (sponsorblockInput.value) {
      args.push("--sponsorblock-remove", sponsorblockInput.value);
    }
    if (sectionsInput.value.trim()) {
      args.push("--download-sections", sectionsInput.value.trim());
    }
    if (playlistItemsInput.value.trim()) {
      args.push("--playlist-items", playlistItemsInput.value.trim());
    }
    if (state.canUseBrowserCookies && cookiesBrowserInput.value) {
      args.push("--cookies-from-browser", cookiesBrowserInput.value);
    }
    if (limitRateInput.value.trim()) {
      args.push("--limit-rate", limitRateInput.value.trim());
    }

    const urlDisplay = urlInput.value.trim() || "<YOUTUBE_URL>";
    const parts = ["yt-dlp", ...args.map(quoteArg)];
    if (extra) parts.push(extra);
    parts.push(quoteArg(urlDisplay));
    cliPreviewCode.textContent = parts.join(" ");

    const activeCount = [
      sponsorblockInput.value,
      sectionsInput.value.trim(),
      playlistItemsInput.value.trim(),
      limitRateInput.value.trim(),
      customFmt,
      state.canUseBrowserCookies ? cookiesBrowserInput.value : "",
      embedChaptersToggle.checked ? "1" : "",
      extra,
    ].filter(Boolean).length;

    advancedToggleLabel.textContent =
      activeCount > 0 ? `yt-dlp Flags (${activeCount})` : "yt-dlp Flags";
    advancedToggleBtn.classList.toggle(
      "active",
      activeCount > 0 || !advancedDrawer.classList.contains("hidden")
    );
  }

  async function fetchHealth() {
    try {
      const data = await api("/api/health");
      state.canOpenFolder = Boolean(data.can_open_folder);
      state.canUseBrowserCookies = Boolean(data.can_use_browser_cookies);
      state.downloadsDir = data.downloads_dir || "";
      statPath.textContent = state.downloadsDir;
      statPath.title = state.downloadsDir;
      openFolderBtn.classList.toggle("hidden", !state.canOpenFolder);
      cookiesBrowserField.classList.toggle("hidden", !state.canUseBrowserCookies);
      buildCliPreview();

      statusPill.classList.remove("offline");
      statusPill.classList.add("online");
      const ff = data.ffmpeg_available ? "FFmpeg Ready" : "FFmpeg Missing";
      statusText.textContent = `yt-dlp ${data.yt_dlp_version} • ${ff}`;
    } catch {
      statusPill.classList.remove("online");
      statusPill.classList.add("offline");
      statusText.textContent = "Server offline";
    }
  }

  async function inspectUrl(rawUrl, allowPlaylist = false) {
    const url = rawUrl.trim();
    if (!isLikelyYouTubeUrl(url)) {
      clearPreview();
      return;
    }

    if (state.inspectController) {
      state.inspectController.abort();
    }
    state.inspectController = new AbortController();
    state.lastInspectedUrl = `${url}|${allowPlaylist}`;

    showError("");
    previewCard.classList.remove("hidden");
    previewKicker.textContent = "Inspecting YouTube link...";
    previewTitle.textContent = url;
    previewMeta.textContent = "Fetching title, channel, and duration";
    previewDuration.textContent = "...";
    previewThumb.removeAttribute("src");
    previewSpinner.classList.remove("hidden");

    try {
      const data = await api("/api/inspect", {
        method: "POST",
        body: JSON.stringify({ url, allow_playlist: allowPlaylist }),
        signal: state.inspectController.signal,
      });
      state.preview = data;
      renderPreview(data);
    } catch (err) {
      if (err.name === "AbortError") return;
      clearPreview();
      showError(err.message);
    }
  }

  function formatUpper(fmt) {
    return String(fmt || "m4a").toUpperCase();
  }

  function updateFormatUI() {
    const fmt = state.format;
    const upper = formatUpper(fmt);
    qualityWrap.classList.toggle("hidden", fmt !== "mp3");
    if (fmt === "m4a") {
      formatHint.textContent = "Original AAC";
      formatHint.classList.remove("hidden");
    } else if (fmt === "opus") {
      formatHint.textContent = "Original Opus";
      formatHint.classList.remove("hidden");
    } else {
      formatHint.classList.add("hidden");
    }

    if (state.preview) {
      renderPreview(state.preview);
    } else {
      downloadBtnLabel.textContent = `Download ${upper}`;
    }
    buildCliPreview();
  }

  function clearPreview() {
    state.preview = null;
    state.lastInspectedUrl = "";
    previewCard.classList.add("hidden");
    previewSpinner.classList.add("hidden");
    playlistToggleWrap.classList.add("hidden");
    playlistToggle.checked = false;
    downloadBtnLabel.textContent = `Download ${formatUpper(state.format)}`;
  }

  function renderPreview(meta) {
    const upper = formatUpper(state.format);
    previewSpinner.classList.add("hidden");
    previewCard.classList.remove("hidden");
    if (meta.thumbnail) {
      previewThumb.src = meta.thumbnail;
    }
    previewTitle.textContent = meta.title || "Untitled Video";

    if (meta.has_playlist_param && !meta.is_playlist_only) {
      playlistToggleWrap.classList.remove("hidden");
      playlistToggleLabel.textContent = meta.is_playlist
        ? `Entire Playlist (${meta.playlist_count})`
        : "Entire Playlist";
    } else if (meta.is_playlist_only) {
      playlistToggleWrap.classList.add("hidden");
    } else {
      playlistToggleWrap.classList.add("hidden");
    }

    if (meta.is_playlist) {
      previewKicker.textContent = `Playlist • ${meta.playlist_count} tracks`;
      previewDuration.textContent = `${meta.playlist_count} tracks`;
      const desc =
        state.format === "mp3"
          ? `${state.quality === "0" ? "VBR" : state.quality + " kbps"} MP3`
          : `original ${upper}`;
      previewMeta.textContent = `${meta.uploader || "YouTube"} • Saves all tracks as ${desc}`;
      downloadBtnLabel.textContent = `Download ${meta.playlist_count} ${upper}s`;
    } else {
      previewKicker.textContent = `Ready to save ${upper}`;
      previewDuration.textContent = formatDuration(meta.duration);
      const views = meta.view_count ? ` • ${Number(meta.view_count).toLocaleString()} views` : "";
      previewMeta.textContent = `${meta.uploader || "YouTube"}${views}`;
      downloadBtnLabel.textContent = `Download ${upper}`;
    }
  }

  function scheduleInspect() {
    const val = urlInput.value.trim();
    clearUrlBtn.classList.toggle("hidden", !val);
    showError("");

    if (!val) {
      clearPreview();
      return;
    }
    if (!isLikelyYouTubeUrl(val)) {
      clearPreview();
      return;
    }

    clearTimeout(state.inspectTimer);
    state.inspectTimer = setTimeout(() => {
      const key = `${val}|${playlistToggle.checked}`;
      if (key !== state.lastInspectedUrl) {
        inspectUrl(val, playlistToggle.checked);
      }
    }, 350);
  }

  // Rendering
  function updateStats() {
    statTracks.textContent = String(state.files.length);
    const totalBytes = state.files.reduce((acc, f) => acc + (f.size_bytes || 0), 0);
    statSize.textContent = formatBytes(totalBytes);
    const activeCount = state.jobs.filter((j) =>
      ["queued", "fetching", "downloading", "converting"].includes(j.status)
    ).length;
    statActive.textContent = String(activeCount);
  }

  function renderQueue() {
    const jobs = state.jobs;
    queueCountBadge.textContent = String(jobs.length);
    queueSection.classList.toggle("hidden", jobs.length === 0);

    const hasFinished = jobs.some((j) =>
      ["completed", "failed", "cancelled"].includes(j.status)
    );
    clearFinishedBtn.classList.toggle("hidden", !hasFinished);

    if (jobs.length === 0) {
      queueList.innerHTML = "";
      return;
    }

    queueList.innerHTML = jobs
      .map((job) => {
        const isActive = ["queued", "fetching", "downloading", "converting"].includes(job.status);
        const pct = Math.max(0, Math.min(100, Number(job.progress || 0)));
        const speedStr = formatSpeed(job.speed);
        const etaStr = job.eta && job.status === "downloading" ? `ETA ${formatDuration(job.eta)}` : "";
        const jobFmt = formatUpper(job.audio_format || "m4a");
        const qLabel =
          jobFmt === "MP3" ? (job.quality === "0" ? "MP3 VBR" : `MP3 ${job.quality}k`) : jobFmt;
        const metricsParts = [
          job.status === "downloading" ? `${pct.toFixed(1)}%` : "",
          speedStr,
          etaStr,
          qLabel,
        ].filter(Boolean);

        const thumbHtml = job.thumbnail
          ? `<img src="${escapeHtml(job.thumbnail)}" alt="" loading="lazy" />`
          : `<span>♪</span>`;

        let actionsHtml = "";
        if (isActive) {
          actionsHtml = `
            <button class="btn btn-ghost btn-xs" data-action="cancel" data-id="${escapeHtml(job.id)}" type="button">Cancel</button>
          `;
        } else if (job.status === "completed" && job.output_files && job.output_files.length > 0) {
          const firstFile = job.output_files[0];
          actionsHtml = `
            <button class="btn btn-subtle btn-xs" data-action="play-file" data-file="${escapeHtml(firstFile)}" type="button">Play</button>
            <a class="btn btn-primary btn-xs" href="/api/files/${encodeURIComponent(firstFile)}?download=1" download>Save ${escapeHtml(jobFmt)}</a>
            <button class="icon-btn" data-action="dismiss-job" data-id="${escapeHtml(job.id)}" type="button" title="Dismiss">
              <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M5 5l10 10M15 5L5 15" stroke-linecap="round"/></svg>
            </button>
          `;
        } else {
          actionsHtml = `
            <button class="btn btn-subtle btn-xs" data-action="retry" data-id="${escapeHtml(job.id)}" type="button">Retry</button>
            <button class="icon-btn" data-action="dismiss-job" data-id="${escapeHtml(job.id)}" type="button" title="Dismiss">
              <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M5 5l10 10M15 5L5 15" stroke-linecap="round"/></svg>
            </button>
          `;
        }

        const subLeft = job.error
          ? `<span class="job-error">${escapeHtml(job.error)}</span>`
          : `<span>${escapeHtml(job.status_text || job.status)}</span>`;

        return `
          <div class="job-card" data-job-id="${escapeHtml(job.id)}">
            <div class="job-thumb">${thumbHtml}</div>
            <div class="job-body">
              <div class="job-top">
                <div class="job-title" title="${escapeHtml(job.title || job.url)}">${escapeHtml(job.title || job.url)}</div>
                <span class="badge badge-${escapeHtml(job.status)}">${escapeHtml(job.status)}</span>
              </div>
              <div class="progress-track">
                <div class="progress-fill ${escapeHtml(job.status)}" style="width: ${pct}%"></div>
              </div>
              <div class="job-sub">
                ${subLeft}
                <span class="mono">${escapeHtml(metricsParts.join(" • "))}</span>
              </div>
            </div>
            <div class="job-actions">${actionsHtml}</div>
          </div>
        `;
      })
      .join("");
  }

  function getFilteredFiles() {
    const q = searchInput.value.trim().toLowerCase();
    let list = state.files.slice();
    if (q) {
      list = list.filter(
        (f) =>
          (f.title || "").toLowerCase().includes(q) ||
          (f.uploader || "").toLowerCase().includes(q) ||
          (f.filename || "").toLowerCase().includes(q)
      );
    }
    const sortBy = state.sortBy;
    if (sortBy === "title") {
      list.sort((a, b) => (a.title || "").localeCompare(b.title || ""));
    } else if (sortBy === "size") {
      list.sort((a, b) => (b.size_bytes || 0) - (a.size_bytes || 0));
    } else {
      list.sort((a, b) => (b.downloaded_at || 0) - (a.downloaded_at || 0));
    }
    return list;
  }

  function renderLibrary() {
    const files = getFilteredFiles();
    libraryCountBadge.textContent = String(state.files.length);
    emptyLibrary.classList.toggle("hidden", state.files.length > 0);

    if (state.files.length > 0 && files.length === 0) {
      libraryList.innerHTML = `<div class="empty-state"><p>No tracks match "<strong>${escapeHtml(searchInput.value)}</strong>".</p></div>`;
      return;
    }

    libraryList.innerHTML = files
      .map((file) => {
        const isCurrent = state.activeFilename === file.filename;
        const isCurrentPlaying = isCurrent && state.isPlaying;
        const artHtml = file.thumbnail_url
          ? `<img src="${escapeHtml(file.thumbnail_url)}" alt="" loading="lazy" />`
          : `<span>♪</span>`;

        const overlayHtml = isCurrentPlaying
          ? `<div class="eq-bars"><span></span><span></span><span></span></div>`
          : `<svg class="icon" viewBox="0 0 20 20" fill="currentColor"><path d="M6.5 4.5 16 10l-9.5 5.5v-11Z"/></svg>`;

        const fmtExt = formatUpper(file.format || (file.filename.split(".").pop() || "m4a"));
        const formatBadge = `<span class="meta-pill meta-pill-format mono">${escapeHtml(fmtExt)}</span>`;
        const bitrateBadge = file.bitrate_kbps
          ? `<span class="meta-pill mono">${escapeHtml(file.bitrate_kbps)} kbps</span>`
          : "";

        const confirmDelete = state.confirmDeleteFile === file.filename;

        return `
          <div class="track-row ${isCurrent ? "playing" : ""}" data-filename="${escapeHtml(file.filename)}">
            <button class="track-art-btn" data-action="toggle-play" data-file="${escapeHtml(file.filename)}" type="button" title="${isCurrentPlaying ? "Pause" : "Play"}">
              ${artHtml}
              <span class="track-art-overlay">${overlayHtml}</span>
            </button>
            <div class="track-main">
              <div class="track-title" title="${escapeHtml(file.title)}">${escapeHtml(file.title)}</div>
              <div class="track-meta">
                <span>${escapeHtml(file.uploader || "Unknown Channel")}</span>
                <span>•</span>
                <span class="mono">${formatDuration(file.duration)}</span>
                <span>•</span>
                <span class="mono">${formatBytes(file.size_bytes)}</span>
                ${formatBadge}
                ${bitrateBadge}
                <span>•</span>
                <span>${formatRelativeTime(file.downloaded_at)}</span>
              </div>
            </div>
            <div class="track-actions">
              <a class="btn btn-subtle btn-xs" href="/api/files/${encodeURIComponent(file.filename)}?download=1" download title="Download ${escapeHtml(fmtExt)} file">
                <svg class="icon" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8">
                  <path d="M10 3v10m0 0-3.5-3.5M10 13l3.5-3.5M4 16.5h12" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
                <span>Save ${escapeHtml(fmtExt)}</span>
              </a>
              ${
                state.canOpenFolder
                  ? `<button class="icon-btn" data-action="reveal" data-file="${escapeHtml(file.filename)}" type="button" title="Reveal in Finder">
                      <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6">
                        <path d="M2.5 5.5A1.5 1.5 0 0 1 4 4h3.6l1.6 1.8H16a1.5 1.5 0 0 1 1.5 1.5v7.2A1.5 1.5 0 0 1 16 16H4a1.5 1.5 0 0 1-1.5-1.5v-9Z" />
                      </svg>
                    </button>`
                  : ""
              }
              ${
                confirmDelete
                  ? `<button class="btn btn-xs" style="background:var(--red);color:#fff" data-action="confirm-delete" data-file="${escapeHtml(file.filename)}" type="button">Delete?</button>`
                  : `<button class="icon-btn btn-danger-ghost" data-action="ask-delete" data-file="${escapeHtml(file.filename)}" type="button" title="Delete track">
                      <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6">
                        <path d="M4.5 5.5h11M8 5.5V4h4v1.5M6 5.5l.7 10a1.3 1.3 0 0 0 1.3 1.2h4a1.3 1.3 0 0 0 1.3-1.2l.7-10" stroke-linecap="round" stroke-linejoin="round" />
                      </svg>
                    </button>`
              }
            </div>
          </div>
        `;
      })
      .join("");
  }

  // Audio Player
  function loadTrack(filename, autoplay = true) {
    const file = state.files.find((f) => f.filename === filename);
    if (!file) return;

    const isSame = state.activeFilename === filename;
    state.activeFilename = filename;

    playerDeck.classList.remove("hidden");
    document.body.classList.add("has-player");
    playerTitle.textContent = file.title || file.filename;
    playerArtist.textContent = file.uploader || "YouTube Audio";
    playerDownloadLink.href = `/api/files/${encodeURIComponent(file.filename)}?download=1`;
    playerDownloadLink.setAttribute("download", file.filename);
    playerDownloadExt.textContent = formatUpper(file.format || (file.filename.split(".").pop() || "m4a"));

    if (file.thumbnail_url) {
      playerArt.src = file.thumbnail_url;
      playerArt.classList.remove("hidden");
      playerArtFallback.classList.add("hidden");
    } else {
      playerArt.classList.add("hidden");
      playerArtFallback.classList.remove("hidden");
    }

    if (!isSame) {
      audioEl.src = `/api/files/${encodeURIComponent(file.filename)}`;
      audioEl.load();
    }

    if (autoplay) {
      audioEl.play().catch(() => {});
    }
    renderLibrary();
  }

  function togglePlayFile(filename) {
    if (state.activeFilename === filename) {
      if (audioEl.paused) {
        audioEl.play().catch(() => {});
      } else {
        audioEl.pause();
      }
      return;
    }
    loadTrack(filename, true);
  }

  function playOffset(delta) {
    const list = getFilteredFiles();
    if (list.length === 0) return;
    const idx = list.findIndex((f) => f.filename === state.activeFilename);
    const nextIdx = idx === -1 ? 0 : (idx + delta + list.length) % list.length;
    loadTrack(list[nextIdx].filename, true);
  }

  function updatePlayButtonUI() {
    state.isPlaying = !audioEl.paused && !audioEl.ended;
    playIcon.classList.toggle("hidden", state.isPlaying);
    pauseIcon.classList.toggle("hidden", !state.isPlaying);
    renderLibrary();
  }

  // SSE Live Updates
  function connectEvents() {
    if (state.eventSource) {
      state.eventSource.close();
    }
    const es = new EventSource("/api/events");
    state.eventSource = es;

    es.addEventListener("snapshot", (ev) => {
      const data = JSON.parse(ev.data);
      state.jobs = data.jobs || [];
      state.files = data.files || [];
      // Mark already-completed jobs so page refresh doesn't re-trigger auto-save
      for (const j of state.jobs) {
        if (j.status === "completed") state.autoDownloadedJobs.add(j.id);
      }
      renderQueue();
      renderLibrary();
      updateStats();
    });

    es.addEventListener("job_update", (ev) => {
      const job = JSON.parse(ev.data);
      const idx = state.jobs.findIndex((j) => j.id === job.id);
      if (idx >= 0) {
        state.jobs[idx] = job;
      } else {
        state.jobs.unshift(job);
      }
      renderQueue();
      updateStats();

      if (
        job.status === "completed" &&
        !state.autoDownloadedJobs.has(job.id)
      ) {
        state.autoDownloadedJobs.add(job.id);
        const count = (job.output_files || []).length;
        const fmt = formatUpper(job.audio_format || "m4a");
        showToast(
          count > 1 ? `Saved ${count} ${fmt} tracks!` : `${fmt} ready: ${job.title}`,
          "success"
        );
        if (autoSaveToggle.checked && count === 1) {
          triggerBrowserDownload(job.output_files[0]);
        }
      } else if (job.status === "failed") {
        showToast(job.error || "Download failed", "error");
      }
    });

    es.addEventListener("jobs_sync", (ev) => {
      const data = JSON.parse(ev.data);
      state.jobs = data.jobs || [];
      renderQueue();
      updateStats();
    });

    es.addEventListener("library_update", (ev) => {
      const data = JSON.parse(ev.data);
      state.files = data.files || [];
      renderLibrary();
      updateStats();
    });

    es.onerror = async () => {
      if (state.authRequired) {
        try {
          const st = await api("/api/auth/status");
          if (!st.authenticated) {
            lockDashboard("Session expired — please enter your passcode again.", st.hint || "");
            return;
          }
        } catch {
          // Server truly unreachable
        }
      }
      statusPill.classList.remove("online");
      statusPill.classList.add("offline");
      statusText.textContent = "Reconnecting...";
    };

    es.onopen = () => {
      fetchHealth();
    };
  }

  // Event Listeners
  urlInput.addEventListener("input", () => {
    scheduleInspect();
    buildCliPreview();
  });
  urlInput.addEventListener("paste", () => {
    setTimeout(() => {
      scheduleInspect();
      buildCliPreview();
    }, 20);
  });

  advancedToggleBtn.addEventListener("click", () => {
    const willOpen = advancedDrawer.classList.contains("hidden");
    advancedDrawer.classList.toggle("hidden", !willOpen);
    advancedToggleBtn.setAttribute("aria-expanded", String(willOpen));
    buildCliPreview();
  });

  [
    sponsorblockInput,
    sectionsInput,
    playlistItemsInput,
    limitRateInput,
    customFormatInput,
    cookiesBrowserInput,
    extraFlagsInput,
    embedChaptersToggle,
    embedMetaToggle,
    playlistToggle,
  ].forEach((el) => {
    el.addEventListener("input", buildCliPreview);
    el.addEventListener("change", buildCliPreview);
  });

  flagExamples.addEventListener("click", (e) => {
    const chip = e.target.closest("[data-flag]");
    if (!chip) return;
    const snippet = chip.dataset.flag;
    const current = extraFlagsInput.value.trim();
    if (!current.includes(snippet)) {
      extraFlagsInput.value = current ? `${current} ${snippet}` : snippet;
      buildCliPreview();
    }
    extraFlagsInput.focus();
  });

  resetFlagsBtn.addEventListener("click", () => {
    sponsorblockInput.value = "";
    sectionsInput.value = "";
    playlistItemsInput.value = "";
    limitRateInput.value = "";
    customFormatInput.value = "";
    cookiesBrowserInput.value = "";
    extraFlagsInput.value = "";
    embedChaptersToggle.checked = false;
    buildCliPreview();
    showToast("Reset yt-dlp CLI flags", "info");
  });

  copyCliBtn.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(cliPreviewCode.textContent);
      showToast("Copied yt-dlp command!", "success");
    } catch {
      showToast("Could not copy to clipboard", "error");
    }
  });

  clearUrlBtn.addEventListener("click", () => {
    urlInput.value = "";
    clearUrlBtn.classList.add("hidden");
    clearPreview();
    showError("");
    urlInput.focus();
  });

  pasteBtn.addEventListener("click", async () => {
    try {
      const text = await navigator.clipboard.readText();
      if (text && text.trim()) {
        urlInput.value = text.trim();
        urlInput.focus();
        scheduleInspect();
      } else {
        showToast("Clipboard is empty", "info");
      }
    } catch {
      urlInput.focus();
      showToast("Press Cmd+V / Ctrl+V to paste your link", "info");
    }
  });

  formatGroup.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-format]");
    if (!btn) return;
    state.format = btn.dataset.format;
    formatGroup.querySelectorAll(".seg-btn").forEach((b) =>
      b.classList.toggle("active", b === btn)
    );
    updateFormatUI();
  });

  qualityGroup.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-quality]");
    if (!btn) return;
    state.quality = btn.dataset.quality;
    qualityGroup.querySelectorAll(".seg-btn").forEach((b) =>
      b.classList.toggle("active", b === btn)
    );
    if (state.preview && state.preview.is_playlist) {
      renderPreview(state.preview);
    }
    buildCliPreview();
  });

  playlistToggle.addEventListener("change", () => {
    const val = urlInput.value.trim();
    if (val && isLikelyYouTubeUrl(val)) {
      inspectUrl(val, playlistToggle.checked);
    }
  });

  downloadForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const url = urlInput.value.trim();
    if (!url) {
      showError("Please paste a YouTube link first.");
      urlInput.focus();
      return;
    }

    showError("");
    downloadBtn.disabled = true;
    try {
      const payload = {
        url,
        audio_format: state.format,
        quality: state.quality,
        embed_thumbnail: embedMetaToggle.checked,
        embed_metadata: embedMetaToggle.checked,
        allow_playlist: playlistToggle.checked,
        sponsorblock_remove: sponsorblockInput.value,
        download_sections: sectionsInput.value.trim(),
        playlist_items: playlistItemsInput.value.trim(),
        cookies_from_browser: state.canUseBrowserCookies ? cookiesBrowserInput.value : "",
        limit_rate: limitRateInput.value.trim(),
        embed_chapters: embedChaptersToggle.checked,
        custom_format: customFormatInput.value.trim(),
        extra_flags: extraFlagsInput.value.trim(),
        title: state.preview?.title || "",
        uploader: state.preview?.uploader || "",
        duration: state.preview?.duration ?? null,
        thumbnail: state.preview?.thumbnail || null,
      };
      await api("/api/downloads", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      showToast(`Started ${formatUpper(state.format)} download!`, "info");
      urlInput.value = "";
      clearUrlBtn.classList.add("hidden");
      clearPreview();
      buildCliPreview();
    } catch (err) {
      showError(err.message);
    } finally {
      downloadBtn.disabled = false;
      urlInput.focus();
    }
  });

  clearFinishedBtn.addEventListener("click", async () => {
    try {
      await api("/api/downloads/clear-finished", { method: "POST" });
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  openFolderBtn.addEventListener("click", async () => {
    try {
      await api("/api/open-folder", { method: "POST", body: JSON.stringify({}) });
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  queueList.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-action]");
    if (!btn) return;
    const action = btn.dataset.action;
    try {
      if (action === "cancel") {
        await api(`/api/downloads/${encodeURIComponent(btn.dataset.id)}/cancel`, { method: "POST" });
      } else if (action === "retry") {
        await api(`/api/downloads/${encodeURIComponent(btn.dataset.id)}/retry`, { method: "POST" });
      } else if (action === "dismiss-job") {
        await api(`/api/downloads/${encodeURIComponent(btn.dataset.id)}`, { method: "DELETE" });
      } else if (action === "play-file") {
        togglePlayFile(btn.dataset.file);
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  libraryList.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-action]");
    if (!btn) return;
    const action = btn.dataset.action;
    const filename = btn.dataset.file;

    try {
      if (action === "toggle-play") {
        togglePlayFile(filename);
      } else if (action === "reveal") {
        await api("/api/open-folder", {
          method: "POST",
          body: JSON.stringify({ filename }),
        });
      } else if (action === "ask-delete") {
        state.confirmDeleteFile = filename;
        renderLibrary();
        setTimeout(() => {
          if (state.confirmDeleteFile === filename) {
            state.confirmDeleteFile = null;
            renderLibrary();
          }
        }, 4000);
      } else if (action === "confirm-delete") {
        state.confirmDeleteFile = null;
        if (state.activeFilename === filename) {
          audioEl.pause();
          audioEl.removeAttribute("src");
          state.activeFilename = null;
          playerDeck.classList.add("hidden");
          document.body.classList.remove("has-player");
        }
        await api(`/api/files/${encodeURIComponent(filename)}`, { method: "DELETE" });
        showToast("Deleted track", "info");
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  searchInput.addEventListener("input", renderLibrary);
  sortGroup.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-sort]");
    if (!btn) return;
    state.sortBy = btn.dataset.sort;
    sortGroup.querySelectorAll(".seg-btn").forEach((b) =>
      b.classList.toggle("active", b === btn)
    );
    renderLibrary();
  });

  // Audio events
  audioEl.volume = Number(playerVolume.value);
  playPauseBtn.addEventListener("click", () => {
    if (!state.activeFilename) return;
    if (audioEl.paused) {
      audioEl.play().catch(() => {});
    } else {
      audioEl.pause();
    }
  });
  prevTrackBtn.addEventListener("click", () => playOffset(-1));
  nextTrackBtn.addEventListener("click", () => playOffset(1));
  closePlayerBtn.addEventListener("click", () => {
    audioEl.pause();
    state.activeFilename = null;
    playerDeck.classList.add("hidden");
    document.body.classList.remove("has-player");
    renderLibrary();
  });

  audioEl.addEventListener("play", updatePlayButtonUI);
  audioEl.addEventListener("pause", updatePlayButtonUI);
  audioEl.addEventListener("ended", () => {
    updatePlayButtonUI();
    playOffset(1);
  });
  audioEl.addEventListener("loadedmetadata", () => {
    playerDuration.textContent = formatDuration(audioEl.duration);
    playerSeek.max = Number.isFinite(audioEl.duration) ? audioEl.duration : 100;
  });
  audioEl.addEventListener("timeupdate", () => {
    if (!Number.isFinite(audioEl.currentTime)) return;
    playerCurrentTime.textContent = formatDuration(audioEl.currentTime);
    playerSeek.value = audioEl.currentTime;
  });
  playerSeek.addEventListener("input", () => {
    audioEl.currentTime = Number(playerSeek.value);
  });
  playerVolume.addEventListener("input", () => {
    audioEl.volume = Number(playerVolume.value);
  });

  // Auth Listeners
  togglePassBtn.addEventListener("click", () => {
    const show = authPassword.type === "password";
    authPassword.type = show ? "text" : "password";
    authPassword.focus();
  });

  authForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const password = authPassword.value;
    if (!password) {
      showAuthError("Please enter your passcode.");
      return;
    }
    showAuthError("");
    authSubmitBtn.disabled = true;
    try {
      await api("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ password }),
      });
      authPassword.value = "";
      unlockDashboard();
    } catch (err) {
      showAuthError(err.message);
      authPassword.select();
    } finally {
      authSubmitBtn.disabled = false;
    }
  });

  logoutBtn.addEventListener("click", async () => {
    try {
      await api("/api/auth/logout", { method: "POST" });
    } catch {
      // ignore
    }
    lockDashboard("");
  });

  // Boot
  async function boot() {
    buildCliPreview();
    try {
      const status = await api("/api/auth/status");
      state.authRequired = Boolean(status.auth_required);
      renderAuthHint(status.hint || "");
      if (status.auth_required && !status.authenticated) {
        lockDashboard("");
      } else {
        unlockDashboard();
      }
    } catch {
      appShell.classList.remove("hidden");
      statusPill.classList.add("offline");
      statusText.textContent = "Server offline";
    }
  }

  boot();
})();

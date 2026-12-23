(() => {
  const state = {
    format: "m4a",
    quality: "320",
    authRequired: false,
    authenticated: false,
    eventSource: null,
    jobs: [],
    preview: null,
    inspectTimer: null,
    inspectController: null,
    lastInspectedUrl: "",
    triggeredDeliveries: new Set(),
    canUseBrowserCookies: false,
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
  const statActive = $("statActive");

  const queueList = $("queueList");
  const queueCountBadge = $("queueCountBadge");
  const clearFinishedBtn = $("clearFinishedBtn");
  const emptyQueue = $("emptyQueue");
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

  function isLikelyYouTubeUrl(value) {
    const v = value.trim();
    if (!v) return false;
    return /(?:youtube\.com|youtu\.be|music\.youtube\.com)/i.test(v);
  }

  function formatUpper(fmt) {
    return String(fmt || "m4a").toUpperCase();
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

  function triggerDirectDelivery(deliveryUrl, filename) {
    const a = document.createElement("a");
    a.href = deliveryUrl;
    if (filename) a.download = filename;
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

  function lockDashboard(message = "", hintText = null) {
    state.authenticated = false;
    if (state.eventSource) {
      state.eventSource.close();
      state.eventSource = null;
    }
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
      args.push(
        "-f",
        "bestaudio[ext=m4a][acodec^=mp4a][audio_channels<=?2]/bestaudio[ext=m4a][acodec^=mp4a]/bestaudio[acodec=opus]/bestaudio/best"
      );
    } else if (fmt === "opus") {
      args.push(
        "-f",
        "bestaudio[acodec=opus][audio_channels<=?2]/bestaudio[acodec=opus]/bestaudio/best"
      );
    } else {
      args.push(
        "-f",
        "bestaudio[acodec=opus][audio_channels<=?2]/bestaudio[acodec^=mp4a][audio_channels<=?2]/bestaudio/best"
      );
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
      state.canUseBrowserCookies = Boolean(data.can_use_browser_cookies);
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
    } else {
      playlistToggleWrap.classList.add("hidden");
    }

    if (meta.is_playlist) {
      previewKicker.textContent = `Playlist • ${meta.playlist_count} tracks (ZIP)`;
      previewDuration.textContent = `${meta.playlist_count} tracks`;
      previewMeta.textContent = `${meta.uploader || "YouTube"} • Delivered directly as a one-time ZIP`;
      downloadBtnLabel.textContent = `Download ${meta.playlist_count} ${upper}s`;
    } else {
      previewKicker.textContent = `Ready to relay ${upper}`;
      previewDuration.textContent = formatDuration(meta.duration);
      const views = meta.view_count ? ` • ${Number(meta.view_count).toLocaleString()} views` : "";
      previewMeta.textContent = `${meta.uploader || "YouTube"}${views}`;
      downloadBtnLabel.textContent = `Download ${upper}`;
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

  function scheduleInspect() {
    const val = urlInput.value.trim();
    clearUrlBtn.classList.toggle("hidden", !val);
    showError("");

    if (!val || !isLikelyYouTubeUrl(val)) {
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
    const activeCount = state.jobs.filter((j) =>
      ["queued", "fetching", "downloading", "converting", "ready"].includes(j.status)
    ).length;
    statActive.textContent = String(activeCount);
  }

  function renderQueue() {
    const jobs = state.jobs;
    queueCountBadge.textContent = String(jobs.length);
    emptyQueue.classList.toggle("hidden", jobs.length > 0);

    const hasFinished = jobs.some((j) =>
      ["delivered", "expired", "failed", "cancelled"].includes(j.status)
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
        const sizeStr = job.delivery_size_bytes ? formatBytes(job.delivery_size_bytes) : "";
        const jobFmt = formatUpper(job.audio_format || "m4a");
        const qLabel =
          jobFmt === "MP3" ? (job.quality === "0" ? "MP3 VBR" : `MP3 ${job.quality}k`) : jobFmt;
        const metricsParts = [
          job.status === "downloading" ? `${pct.toFixed(1)}%` : "",
          speedStr,
          etaStr,
          sizeStr,
          qLabel,
        ].filter(Boolean);

        const thumbHtml = job.thumbnail
          ? `<img src="${escapeHtml(job.thumbnail)}" alt="" loading="lazy" referrerpolicy="no-referrer" />`
          : `<span>♪</span>`;

        let actionsHtml = "";
        if (isActive) {
          actionsHtml = `
            <button class="btn btn-ghost btn-xs" data-action="cancel" data-id="${escapeHtml(job.id)}" type="button">Cancel</button>
          `;
        } else if (job.status === "ready" && job.delivery_url) {
          actionsHtml = `
            <a class="btn btn-primary btn-xs" href="${escapeHtml(job.delivery_url)}" download="${escapeHtml(job.delivery_filename || "")}">Save ${escapeHtml(jobFmt)}</a>
            <button class="btn btn-ghost btn-xs" data-action="cancel" data-id="${escapeHtml(job.id)}" type="button" title="Wipe immediately">Wipe</button>
          `;
        } else if (job.status === "delivered") {
          actionsHtml = `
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
      renderQueue();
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
        job.status === "ready" &&
        job.delivery_url &&
        !state.triggeredDeliveries.has(job.id)
      ) {
        state.triggeredDeliveries.add(job.id);
        triggerDirectDelivery(job.delivery_url, job.delivery_filename);
      } else if (job.status === "delivered") {
        showToast(`Delivered & wiped from server: ${job.title}`, "success");
      } else if (job.status === "failed") {
        showToast(job.error || "Transfer failed", "error");
      }
    });

    es.addEventListener("jobs_sync", (ev) => {
      const data = JSON.parse(ev.data);
      state.jobs = data.jobs || [];
      renderQueue();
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
          // Server unreachable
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
    buildCliPreview();
    urlInput.focus();
  });

  pasteBtn.addEventListener("click", async () => {
    try {
      const text = await navigator.clipboard.readText();
      if (text && text.trim()) {
        urlInput.value = text.trim();
        urlInput.focus();
        scheduleInspect();
        buildCliPreview();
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
    buildCliPreview();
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
      showToast(`Relaying ${formatUpper(state.format)} directly to your device...`, "info");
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
      }
    } catch (err) {
      showToast(err.message, "error");
    }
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

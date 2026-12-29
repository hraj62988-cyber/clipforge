(() => {
  "use strict";

  const LAST_PROJECT_KEY = "clipforge_last_project_id";

  const state = {
    project: null,
    projects: [],
    presets: [],
    settings: {},
    activeClipId: null,
    selectedClipIds: new Set(),
    scheduleItems: [],
    activeTone: "hype",
    overlayMode: "youtube",
    rafId: null,
    lastChunkKey: "",
    wmStartTs: performance.now(),
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(text) {
    return String(text ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtTime(sec) {
    const s = Math.max(0, Number(sec) || 0);
    const m = Math.floor(s / 60);
    const rem = s % 60;
    return `${String(m).padStart(2, "0")}:${rem.toFixed(1).padStart(4, "0")}`;
  }

  function toast(msg, kind = "info") {
    const wrap = $("toast-container");
    const el = document.createElement("div");
    el.className = `toast ${kind === "ok" ? "ok" : ""}`;
    el.textContent = msg;
    wrap.appendChild(el);
    setTimeout(() => el.remove(), 3400);
  }

  function activeClip() {
    if (!state.project) return null;
    return state.project.clips.find((c) => c.id === state.activeClipId) || state.project.clips[0] || null;
  }

  function applyCasing(text, casing) {
    if (casing === "upper") return text.toUpperCase();
    if (casing === "lower") return text.toLowerCase();
    if (casing === "title") return text.replace(/\b\w/g, (ch) => ch.toUpperCase());
    return text;
  }

  function groupChunks(words, wpl) {
    if (!words || !words.length) return [];
    const chunks = [];
    let cur = [];
    for (const w of words) {
      cur.push(w);
      const endSent = /[.!?]$/.test(w.word);
      if (cur.length >= wpl || (endSent && cur.length >= 2)) {
        chunks.push(cur);
        cur = [];
      }
    }
    if (cur.length) chunks.push(cur);
    return chunks;
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, opts);
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        const j = await res.json();
        detail = j.detail || detail;
      } catch (_) {}
      throw new Error(detail);
    }
    return res.json();
  }

  /* ── Initialization ───────────────────────────────────────── */
  async function init() {
    bindEvents();
    try {
      const [presetResp, settingsResp, projectsResp] = await Promise.all([
        api("/api/presets"),
        api("/api/settings"),
        api("/api/projects").catch(() => ({ projects: [] })),
      ]);
      state.presets = presetResp.presets || [];
      state.settings = settingsResp || {};
      state.projects = projectsResp.projects || [];
      updateSettingsBadges();
      renderPresetGrid();
      renderProjectsSection();
      renderProjectsModal();

      // Restore last opened project (or most recent saved project) after shutdown/restart
      const savedId = localStorage.getItem(LAST_PROJECT_KEY);
      const validIds = new Set(state.projects.map((p) => p.project_id));
      let proj = null;

      if (savedId && validIds.has(savedId)) {
        try {
          proj = await api(`/api/projects/${encodeURIComponent(savedId)}`);
        } catch (_) {
          proj = null;
        }
      }

      if (!proj && state.projects.length > 0) {
        const preferred = state.projects.find((p) => p.source_type !== "demo") || state.projects[0];
        try {
          proj = await api(`/api/projects/${encodeURIComponent(preferred.project_id)}`);
        } catch (_) {
          proj = null;
        }
      }

      if (!proj) {
        proj = await api("/api/ingest/demo", { method: "POST" });
      }

      loadProject(proj);
      await refreshProjectsList();
      initScheduleDefaultTime();
      loadSchedule();
      refreshAccountStatuses();
      refreshWhisperStatus();
      startPreviewLoop();
    } catch (err) {
      toast(`Startup error: ${err.message}`);
    }
  }

  function updateSettingsBadges() {
    const s = state.settings;
    const aiLabel =
      s.ai_provider === "gemini"
        ? "Gemini 2.0 AI"
        : s.ai_provider === "openai"
        ? "OpenAI GPT-4o mini"
        : "Local Signal AI";
    $("ai-mode-badge").textContent = aiLabel;

    const ytBadge = $("yt-api-badge");
    ytBadge.textContent = s.youtube_configured ? "API Connected" : "Manual Ready";
    ytBadge.className = `status-badge ${s.youtube_configured ? "" : "warn"}`;

    const igBadge = $("ig-api-badge");
    igBadge.textContent = s.instagram_configured ? "API Connected" : "Manual Ready";
    igBadge.className = `status-badge ${s.instagram_configured ? "" : "warn"}`;

    const engBadge = $("ingest-engine-badge");
    if (engBadge) {
      engBadge.textContent = s.download_engine || "yt-dlp 16× chunked";
      engBadge.title = s.aria2_installed
        ? "aria2c 16-connection multi-thread downloader active"
        : "Install aria2 (e.g. winget install aria2.aria2) for even faster multi-connection downloads";
    }
    const wmField = $("set-wm-channel");
    if (wmField && s.watermark_channel_name && !wmField.value) {
      wmField.value = s.watermark_channel_name;
    }
  }

  function loadProject(project) {
    state.project = project;
    state.activeClipId = project.clips[0]?.id || null;
    state.selectedClipIds.clear();
    try {
      const pid = project.source.project_id;
      const hasRealProjects = (state.projects || []).some((p) => p.source_type !== "demo");
      if (project.source.source_type !== "demo" || !hasRealProjects) {
        localStorage.setItem(LAST_PROJECT_KEY, pid);
      }
    } catch (_) {}

    $("source-title").textContent = project.source.title;
    $("source-sub").textContent = `${project.source.streamer_name} · ${project.source.platform} · ${fmtTime(project.source.duration)} · ${project.source.width}×${project.source.height}`;
    $("clips-count-label").textContent = `${project.clips.length} moments ranked`;
    const langBadge = $("detected-lang-badge");
    if (langBadge) langBadge.textContent = `Auto: ${(project.source.detected_language || "en").toUpperCase()}`;

    const video = $("source-video");
    video.src = project.source.video_url;
    video.load();
    $("phone-stage").classList.add("paused");

    renderClipsList();
    renderWaveform();
    updateSelectionLabels();
    renderProjectsSection();
    renderProjectsModal();
    if (activeClip()) {
      selectClip(activeClip().id, true);
    }
  }

  /* ── Saved Projects Section & Modal ───────────────────────── */
  function fmtDateShort(isoStr) {
    if (!isoStr) return "";
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return "";
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }

  async function refreshProjectsList() {
    try {
      const resp = await api("/api/projects");
      state.projects = resp.projects || [];
      const noteEl = $("projects-storage-note");
      if (noteEl && resp.videos_dir) {
        noteEl.textContent = `Saved folder: ${resp.videos_dir}`;
      }
      renderProjectsSection();
      renderProjectsModal();
    } catch (_) {}
  }

  function renderProjectsSection() {
    const count = state.projects.length;
    const pill = $("projects-count-pill");
    if (pill) pill.textContent = String(count);
    const railCount = $("rail-projects-count");
    if (railCount) railCount.textContent = String(count);

    const wrap = $("projects-rail-list");
    if (!wrap) return;
    wrap.innerHTML = "";
    if (!count) {
      wrap.innerHTML = `<div class="muted-xs" style="padding:4px 2px;">No saved projects yet.</div>`;
      return;
    }

    const activeId = state.project?.source?.project_id;
    state.projects.forEach((p) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `proj-rail-item ${p.project_id === activeId ? "active" : ""}`;
      btn.title = `${p.title} (${p.streamer_name})`;
      btn.innerHTML = `
        <div class="proj-rail-title">${escapeHtml(p.title)}</div>
        <div class="proj-rail-meta">
          <span>${escapeHtml(p.platform)} · ${p.clip_count} clips</span>
          <span>${fmtDateShort(p.updated_at || p.created_at)}</span>
        </div>
      `;
      btn.addEventListener("click", () => {
        if (p.project_id !== activeId) {
          openProjectById(p.project_id);
        }
      });
      wrap.appendChild(btn);
    });
  }

  function renderProjectsModal() {
    const wrap = $("projects-modal-list");
    if (!wrap) return;
    wrap.innerHTML = "";

    if (!state.projects.length) {
      wrap.innerHTML = `<div class="muted-sm">No saved projects yet. Click <strong>+ New Project</strong> to clip a stream or upload a video.</div>`;
      return;
    }

    const activeId = state.project?.source?.project_id;
    state.projects.forEach((p) => {
      const isActive = p.project_id === activeId;
      const card = document.createElement("div");
      card.className = `proj-modal-card ${isActive ? "active" : ""}`;
      const dateStr = p.updated_at || p.created_at ? new Date(p.updated_at || p.created_at).toLocaleString() : "";
      const renderedLabel = p.rendered_count ? ` · ${p.rendered_count} rendered` : "";
      card.innerHTML = `
        <div class="proj-modal-info">
          <div class="proj-modal-title-row">
            <span class="proj-modal-title">${escapeHtml(p.title)}</span>
            ${isActive ? `<span class="status-badge">Active</span>` : ""}
          </div>
          <div class="proj-modal-sub">
            ${escapeHtml(p.streamer_name)} · ${escapeHtml(p.platform)} · ${fmtTime(p.duration)} · ${p.clip_count} clips${renderedLabel}${dateStr ? ` · ${escapeHtml(dateStr)}` : ""}
          </div>
        </div>
        <div class="proj-modal-actions">
          ${isActive ? "" : `<button class="btn btn-xs btn-primary-subtle" data-open-proj="${escapeHtml(p.project_id)}" type="button">Open</button>`}
          <button class="btn btn-xs btn-danger-ghost" data-del-proj="${escapeHtml(p.project_id)}" type="button">Delete</button>
        </div>
      `;
      card.querySelector("[data-open-proj]")?.addEventListener("click", () => {
        openProjectById(p.project_id, true);
      });
      card.querySelector("[data-del-proj]")?.addEventListener("click", () => {
        deleteProjectById(p.project_id, p.title);
      });
      wrap.appendChild(card);
    });
  }

  async function openProjectById(projectId, closeModal = false) {
    try {
      const proj = await api(`/api/projects/${encodeURIComponent(projectId)}`);
      loadProject(proj);
      if (closeModal) $("modal-projects")?.classList.add("hidden");
      toast(`Opened "${proj.source.title}"`, "ok");
    } catch (err) {
      toast(`Could not open project: ${err.message}`);
    }
  }

  async function deleteProjectById(projectId, title) {
    if (!window.confirm(`Delete saved project "${title}" and its exported clips?`)) return;
    const wasActive = state.project?.source?.project_id === projectId;
    try {
      await api(`/api/projects/${encodeURIComponent(projectId)}`, { method: "DELETE" });
      if (localStorage.getItem(LAST_PROJECT_KEY) === projectId) {
        localStorage.removeItem(LAST_PROJECT_KEY);
      }
      await refreshProjectsList();
      if (wasActive) {
        if (state.projects.length > 0) {
          await openProjectById(state.projects[0].project_id);
        } else {
          const demo = await api("/api/ingest/demo", { method: "POST" });
          loadProject(demo);
          await refreshProjectsList();
        }
      }
      toast(`Deleted "${title}"`, "ok");
    } catch (err) {
      toast(`Delete failed: ${err.message}`);
    }
  }

  /* ── Clips Rail & Waveform ────────────────────────────────── */
  function updateSelectionLabels() {
    const count = state.selectedClipIds.size;
    const total = state.project?.clips?.length || 0;
    const lbl = $("selected-clips-label");
    if (lbl) lbl.textContent = `${count} selected`;
    const allChk = $("chk-select-all-clips");
    if (allChk) allChk.checked = total > 0 && count === total;
    const target = $("sched-target-label");
    if (target) {
      target.textContent = count > 0
        ? `Ready to schedule ${count} selected clip${count === 1 ? "" : "s"}.`
        : "No checkboxes ticked — will schedule the currently active clip.";
    }
  }

  function renderClipsList() {
    const wrap = $("clips-list");
    wrap.innerHTML = "";
    if (!state.project) return;

    state.project.clips.forEach((clip) => {
      const card = document.createElement("div");
      card.className = `clip-card ${clip.id === state.activeClipId ? "active" : ""}`;
      card.setAttribute("role", "button");
      card.tabIndex = 0;
      const checked = state.selectedClipIds.has(clip.id) ? "checked" : "";
      const hookTag = clip.hook?.enabled ? ` · 🎣${(clip.hook.duration || 3).toFixed(0)}s` : "";
      card.innerHTML = `
        <div class="clip-card-head">
          <div style="display:flex;align-items:center;gap:6px;">
            <input type="checkbox" class="clip-select-chk" data-clip-id="${escapeHtml(clip.id)}" ${checked} aria-label="Select clip for scheduling" />
            <span class="clip-cat">${escapeHtml(clip.category)}</span>
          </div>
          <span class="clip-score ${clip.virality_score < 82 ? "mid" : ""}">VIRAL ${clip.virality_score}</span>
        </div>
        <div class="clip-title">${escapeHtml(clip.title)}</div>
        <div class="clip-meta-row">
          <span>${fmtTime(clip.start)} → ${fmtTime(clip.end)}</span>
          <span>${clip.duration.toFixed(1)}s${hookTag}</span>
        </div>
        <div class="clip-reason">${escapeHtml(clip.reason)}</div>
      `;
      const chk = card.querySelector(".clip-select-chk");
      chk.addEventListener("click", (ev) => {
        ev.stopPropagation();
        if (chk.checked) state.selectedClipIds.add(clip.id);
        else state.selectedClipIds.delete(clip.id);
        updateSelectionLabels();
      });
      card.addEventListener("click", () => selectClip(clip.id, true));
      card.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          selectClip(clip.id, true);
        }
      });
      wrap.appendChild(card);
    });
    updateSelectionLabels();
  }

  function renderWaveform() {
    const canvas = $("waveform-canvas");
    const ctx = canvas.getContext("2d");
    const wf = state.project?.source?.waveform || [];
    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);

    if (!wf.length) return;
    const barW = w / wf.length;
    wf.forEach((val, idx) => {
      const bh = Math.max(4, val * (h - 10));
      const x = idx * barW;
      const y = (h - bh) / 2;
      ctx.fillStyle = val > 0.72 ? "rgba(244,63,94,0.85)" : "rgba(148,163,184,0.42)";
      ctx.fillRect(x + 0.5, y, Math.max(1.5, barW - 1.5), bh);
    });

    const markers = $("waveform-markers");
    markers.innerHTML = "";
    const dur = Math.max(1, state.project.source.duration);
    state.project.clips.forEach((clip) => {
      const band = document.createElement("div");
      band.className = `wf-clip-band ${clip.id === state.activeClipId ? "active" : ""}`;
      band.style.left = `${(clip.start / dur) * 100}%`;
      band.style.width = `${Math.max(1.2, ((clip.end - clip.start) / dur) * 100)}%`;
      markers.appendChild(band);
    });
  }

  function populateHookWmTab(clip) {
    const h = clip.hook || { enabled: true, start_offset: 0, duration: 3, label: "", flash_transition: true };
    const maxOff = Math.max(0.5, clip.duration - (h.duration || 3));
    $("hook-enabled").checked = h.enabled !== false;
    $("hook-offset").max = maxOff.toFixed(1);
    $("hook-offset").value = Math.min(maxOff, h.start_offset || 0).toFixed(1);
    $("hook-offset-val").textContent = `${Number($("hook-offset").value).toFixed(1)}s`;
    $("hook-duration").value = (h.duration || 3).toFixed(1);
    $("hook-label").value = h.label || "";
    $("hook-flash").checked = h.flash_transition !== false;

    const wm = clip.watermark || { enabled: true, text: "", opacity: 0.65, font_size: 36, speed: 1.0, color: "#FFFFFF" };
    $("wm-enabled").checked = wm.enabled !== false;
    $("wm-text").value = wm.text || "";
    $("wm-color").value = wm.color || "#FFFFFF";
    $("wm-font-size").value = wm.font_size || 36;
    $("wm-size-val").textContent = `${$("wm-font-size").value}px`;
    $("wm-opacity").value = wm.opacity ?? 0.65;
    $("wm-opacity-val").textContent = `${Math.round(Number($("wm-opacity").value) * 100)}%`;
    $("wm-speed").value = wm.speed ?? 1.0;
    $("wm-speed-val").textContent = `${Number($("wm-speed").value).toFixed(1)}×`;
  }

  const CAM_CROP_PRESETS = {
    top_left: { preset: "top_left", x: 0.0, y: 0.0, w: 0.36, h: 0.40 },
    center_top: { preset: "center_top", x: 0.32, y: 0.0, w: 0.36, h: 0.40 },
    top_right: { preset: "top_right", x: 0.64, y: 0.0, w: 0.36, h: 0.40 },
    bottom_left: { preset: "bottom_left", x: 0.0, y: 0.60, w: 0.36, h: 0.40 },
    bottom_right: { preset: "bottom_right", x: 0.64, y: 0.60, w: 0.36, h: 0.40 },
  };

  function getCamCrop(clip) {
    const c = clip?.cam_crop || CAM_CROP_PRESETS.top_right;
    const w = Math.max(0.10, Math.min(1.0, Number(c.w ?? 0.36)));
    const h = Math.max(0.10, Math.min(1.0, Number(c.h ?? 0.40)));
    const x = Math.max(0.0, Math.min(1.0 - w, Number(c.x ?? 0.64)));
    const y = Math.max(0.0, Math.min(1.0 - h, Number(c.y ?? 0.0)));
    return { preset: c.preset || "top_right", x, y, w, h };
  }

  function populateCamCropControls(clip) {
    const bar = $("split-cam-bar");
    if (!bar) return;
    bar.classList.toggle("hidden", clip.layout !== "split");
    const c = getCamCrop(clip);
    document.querySelectorAll("#cam-preset-switcher .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.cam === c.preset);
    });
    const setSlider = (id, valId, frac) => {
      const pct = Math.round(frac * 100);
      if ($(id)) $(id).value = String(pct);
      if ($(valId)) $(valId).textContent = `${pct}%`;
    };
    setSlider("cam-x", "cam-x-val", c.x);
    setSlider("cam-y", "cam-y-val", c.y);
    setSlider("cam-w", "cam-w-val", c.w);
    setSlider("cam-h", "cam-h-val", c.h);
  }

  function selectClip(clipId, seekVideo = false) {
    state.activeClipId = clipId;
    const clip = activeClip();
    if (!clip) return;

    renderClipsList();
    renderWaveform();

    // Update layout buttons
    document.querySelectorAll("#layout-switcher .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.layout === clip.layout);
    });
    populateCamCropControls(clip);

    // Update trim readouts
    $("trim-start-val").textContent = `${clip.start.toFixed(1)}s`;
    $("trim-end-val").textContent = `${clip.end.toFixed(1)}s`;
    $("timeline-active-range").textContent = `Active: ${fmtTime(clip.start)} – ${fmtTime(clip.end)} (${clip.duration.toFixed(1)}s)`;

    // Update Captions Tab
    const st = clip.style;
    $("style-prompt-input").value = st.style_prompt || "";
    $("ctrl-font").value = st.font_family;
    $("ctrl-animation").value = st.animation;
    $("ctrl-casing").value = st.casing;
    $("ctrl-wpl").value = st.words_per_line;
    $("ctrl-accent-color").value = st.accent_color;
    $("ctrl-primary-color").value = st.primary_color;
    $("ctrl-pos-y").value = st.position_y_pct;
    $("ctrl-pos-y-val").textContent = `${st.position_y_pct}%`;
    $("ctrl-font-size").value = st.font_size;
    $("ctrl-font-size-val").textContent = `${st.font_size}px`;
    $("ctrl-box-bg").checked = !!st.box_bg;
    $("transcript-editor").value = clip.transcript || "";

    document.querySelectorAll(".preset-card").forEach((el) => {
      el.classList.toggle("active", el.dataset.presetId === st.preset_id);
    });

    // Update Hook & Watermark Tab
    populateHookWmTab(clip);

    // Update Copy Tab
    populateCopyTab(clip);

    // Update Compliance Tab
    renderCompliance(clip.compliance);

    // Update Export Tab
    $("export-layout-label").textContent = clip.layout;
    const pid = state.project.source.project_id;
    $("dl-mp4").href = `/api/projects/${pid}/clips/${clip.id}/download/mp4`;
    $("dl-srt").href = `/api/projects/${pid}/clips/${clip.id}/download/srt`;
    $("dl-ass").href = `/api/projects/${pid}/clips/${clip.id}/download/ass`;
    $("dl-json").href = `/api/projects/${pid}/clips/${clip.id}/download/json`;

    const rStatus = $("render-status");
    if (clip.rendered_url) {
      rStatus.className = "render-status";
      rStatus.textContent = `Rendered 1080×1920 MP4 ready (${clip.rendered_size_mb || "?"} MB) — click Video (.mp4) to download.`;
    } else {
      rStatus.className = "render-status hidden";
    }

    // Update safe zone mock labels
    $("sz-yt-title").textContent = clip.copy_pack.youtube_title || clip.title;
    $("sz-ig-caption").textContent = clip.copy_pack.hook_text || clip.title;

    if (seekVideo) {
      const video = $("source-video");
      const doSeek = () => {
        try {
          video.currentTime = clip.start;
        } catch (_) {}
      };
      if (video.readyState >= 1) doSeek();
      else video.addEventListener("loadedmetadata", doSeek, { once: true });
    }
    state.lastChunkKey = "";
    updateCaptionOverlay(clip.start);
  }

  function populateCopyTab(clip) {
    const cp = clip.copy_pack;
    state.activeTone = cp.tone || "hype";
    document.querySelectorAll("#tone-chips .chip").forEach((c) => {
      c.classList.toggle("active", c.dataset.tone === state.activeTone);
    });
    $("yt-title-input").value = cp.youtube_title || "";
    $("yt-desc-input").value = cp.youtube_description || "";
    $("ig-caption-input").value = cp.instagram_caption || "";
    updateCopyCounters();

    const hookList = $("hook-list");
    hookList.innerHTML = "";
    (cp.hook_options || []).forEach((hook) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = `hook-option ${hook === cp.hook_text ? "active" : ""}`;
      b.textContent = hook;
      b.addEventListener("click", () => {
        clip.copy_pack.hook_text = hook;
        // Replace first line of description & IG caption cleanly
        const ytLines = $("yt-desc-input").value.split("\n");
        ytLines[0] = hook;
        $("yt-desc-input").value = ytLines.join("\n");
        const igLines = $("ig-caption-input").value.split("\n");
        igLines[0] = hook;
        $("ig-caption-input").value = igLines.join("\n");
        $("sz-ig-caption").textContent = hook;
        document.querySelectorAll(".hook-option").forEach((h) => h.classList.remove("active"));
        b.classList.add("active");
        saveCopyPack();
      });
      hookList.appendChild(b);
    });
  }

  function updateCopyCounters() {
    const ytLen = $("yt-title-input").value.length;
    $("yt-title-count").textContent = `${ytLen} / 100`;
    $("yt-title-count").style.color = ytLen > 100 ? "var(--red)" : "var(--text-secondary)";

    const igText = $("ig-caption-input").value;
    $("ig-cap-count").textContent = `${igText.length} / 2200`;
    const tags = igText.match(/#[A-Za-z0-9_]+/g) || [];
    $("ig-tag-count").textContent = `${tags.length} hashtags (≤5 ideal)`;
    $("ig-tag-count").style.color = tags.length > 5 ? "var(--amber)" : "var(--text-muted)";
  }

  /* ── Presets ──────────────────────────────────────────────── */
  function renderPresetGrid() {
    const grid = $("preset-grid");
    grid.innerHTML = "";
    state.presets.forEach((p) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "preset-card";
      btn.dataset.presetId = p.id;
      btn.innerHTML = `
        <div class="preset-swatch" style="font-family:'${escapeHtml(p.style.font_family)}', sans-serif; color:${escapeHtml(p.style.primary_color)}; text-shadow:0 2px 4px rgba(0,0,0,.9);">
          GO <span style="color:${escapeHtml(p.style.accent_color)};">VIRAL</span>
        </div>
        <div class="preset-name">${escapeHtml(p.name)}</div>
      `;
      btn.addEventListener("click", () => applyStylePrompt(p.style.style_prompt, p.id));
      grid.appendChild(btn);
    });
  }

  /* ── Compliance Renderer ──────────────────────────────────── */
  function renderCompliance(report) {
    if (!report) return;
    const ytS = report.youtube_score;
    const igS = report.instagram_score;

    $("yt-comp-score").textContent = `${ytS}`;
    $("ig-comp-score").textContent = `${igS}`;
    $("yt-comp-bar").style.width = `${ytS}%`;
    $("ig-comp-bar").style.width = `${igS}%`;
    $("yt-comp-bar").style.background = ytS >= 85 ? "var(--green)" : ytS >= 70 ? "var(--amber)" : "var(--red)";
    $("ig-comp-bar").style.background = igS >= 85 ? "var(--green)" : igS >= 70 ? "var(--amber)" : "var(--red)";

    const ytSt = $("yt-comp-status");
    ytSt.textContent = report.youtube_ready ? "Compliant" : "Needs Fix";
    ytSt.className = `status-badge ${report.youtube_ready ? "" : "warn"}`;

    const igSt = $("ig-comp-status");
    igSt.textContent = report.instagram_ready ? "Compliant" : "Needs Fix";
    igSt.className = `status-badge ${report.instagram_ready ? "" : "warn"}`;

    const avg = Math.round((ytS + igS) / 2);
    const tabDot = $("tab-compliance-dot");
    tabDot.textContent = `${avg}`;
    tabDot.style.background = avg >= 85 ? "var(--green-soft)" : "var(--amber-soft)";
    tabDot.style.color = avg >= 85 ? "var(--green)" : "var(--amber)";

    const list = $("compliance-list");
    list.innerHTML = "";
    (report.checks || []).forEach((chk) => {
      const item = document.createElement("div");
      item.className = "comp-item";
      const badgeLabel = chk.status === "pass" ? "Pass" : chk.status === "warn" ? "Review" : "Fix";
      const platTag = chk.platform === "both" ? "YT + IG" : chk.platform === "youtube" ? "YouTube" : "Instagram";
      item.innerHTML = `
        <div class="comp-item-top">
          <span class="comp-label">${escapeHtml(chk.label)}</span>
          <span class="status-badge ${chk.status === "pass" ? "" : escapeHtml(chk.status)}">${badgeLabel}</span>
        </div>
        <div class="comp-detail">${platTag} · ${escapeHtml(chk.detail)}</div>
      `;
      list.appendChild(item);
    });
  }

  /* ── Real-Time 9:16 Canvas Video + Viral Caption Loop ─────── */
  function startPreviewLoop() {
    const canvas = $("preview-canvas");
    const ctx = canvas.getContext("2d");
    const video = $("source-video");

    const tick = () => {
      const clip = activeClip();
      const cw = canvas.width;
      const ch = canvas.height;

      if (clip && video.readyState >= 2) {
        const vw = video.videoWidth || 1280;
        const vh = video.videoHeight || 720;

        // Loop smoothly within active clip bounds during playback
        if (!video.paused) {
          if (video.currentTime < clip.start - 0.1 || video.currentTime >= clip.end) {
            video.currentTime = clip.start;
          }
        }

        ctx.fillStyle = "#06080b";
        ctx.fillRect(0, 0, cw, ch);

        if (clip.layout === "split") {
          // Upper 30%: streamer camera POV | Lower 70%: centered gameplay POV
          const cc = getCamCrop(clip);
          const camW = vw * cc.w;
          const camH = vh * cc.h;
          const camX = vw * cc.x;
          const camY = vh * cc.y;
          const topH = Math.round(ch * 0.30);
          drawCover(ctx, video, camX, camY, camW, camH, 0, 0, cw, topH);

          const botY = topH;
          const botH = ch - topH;
          const gameW = Math.min(vw, vh * 0.8036);
          const gameX = (vw - gameW) / 2;
          drawCover(ctx, video, gameX, 0, gameW, vh, 0, botY, cw, botH);

          ctx.fillStyle = "rgba(15, 23, 42, 0.95)";
          ctx.fillRect(0, topH - 2, cw, 4);
        } else if (clip.layout === "blur") {
          // Blurred full-height backdrop + crisp centered 16:9 foreground
          ctx.save();
          ctx.filter = "blur(18px) brightness(0.65)";
          drawCover(ctx, video, 0, 0, vw, vh, 0, 0, cw, ch);
          ctx.restore();

          const fgH = cw * (vh / vw);
          const fgY = (ch - fgH) / 2 - 42;
          ctx.drawImage(video, 0, 0, vw, vh, 0, fgY, cw, fgH);
        } else {
          // Center punch-in 9:16 crop
          drawCover(ctx, video, 0, 0, vw, vh, 0, 0, cw, ch);
        }

        // Live bouncing channel name watermark (matches FFmpeg triangle-wave bounce)
        const wm = clip.watermark;
        const wmText = ((wm?.text || "") || (state.settings?.watermark_channel_name || "")).trim();
        if (wm?.enabled !== false && wmText) {
          const spd = Math.max(0.2, Math.min(4.0, Number(wm?.speed) || 1.0));
          const vx = Math.max(12, 72 * spd);
          const vy = Math.max(10, 49 * spd);
          const tSec = (performance.now() - state.wmStartTs) / 1000;
          const fs = Math.max(10, Math.round((Number(wm?.font_size) || 36) * 0.5));
          ctx.save();
          ctx.font = `700 ${fs}px "Plus Jakarta Sans", sans-serif`;
          const tw = ctx.measureText(wmText).width;
          const th = fs + 6;
          const maxX = Math.max(10, cw - tw - 24);
          const maxY = Math.max(10, ch - th - 24);
          const mx = (tSec * vx + 20) % (2 * maxX);
          const my = (tSec * vy + 80) % (2 * maxY);
          const wx = Math.abs(mx - maxX) + 12;
          const wy = Math.abs(my - maxY) + 12;
          const op = Math.max(0.15, Math.min(1.0, Number(wm?.opacity) || 0.65));

          ctx.globalAlpha = op * 0.42;
          ctx.fillStyle = "#000000";
          ctx.fillRect(wx - 6, wy - 4, tw + 12, th + 2);
          ctx.globalAlpha = op;
          ctx.fillStyle = wm?.color || "#FFFFFF";
          ctx.shadowColor = "rgba(0,0,0,0.85)";
          ctx.shadowBlur = 4;
          ctx.textBaseline = "top";
          ctx.fillText(wmText, wx, wy);
          ctx.restore();
        }

        // Subtle live badge when inside the selected 3s front-hook window
        if (clip.hook?.enabled) {
          const hs = clip.start + (Number(clip.hook.start_offset) || 0);
          const he = hs + (Number(clip.hook.duration) || 3.0);
          if (video.currentTime >= hs && video.currentTime <= he) {
            ctx.save();
            ctx.fillStyle = "rgba(0,0,0,0.72)";
            ctx.fillRect(cw / 2 - 115, 76, 230, 30);
            ctx.font = '800 13px "Plus Jakarta Sans", sans-serif';
            ctx.fillStyle = "#FACC15";
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            ctx.fillText("3s FRONT HOOK SOURCE", cw / 2, 91);
            ctx.restore();
          }
        }

        // Update timecode & waveform playhead
        const rel = Math.max(0, Math.min(clip.duration, video.currentTime - clip.start));
        $("timecode-display").textContent = `${fmtTime(rel)} / ${fmtTime(clip.duration)}`;
        const dur = Math.max(1, state.project?.source?.duration || 1);
        $("waveform-playhead").style.left = `${(video.currentTime / dur) * 100}%`;

        updateCaptionOverlay(video.currentTime);
      }

      state.rafId = requestAnimationFrame(tick);
    };
    state.rafId = requestAnimationFrame(tick);
  }

  function drawCover(ctx, img, sx, sy, sw, sh, dx, dy, dw, dh) {
    const srcRatio = sw / sh;
    const dstRatio = dw / dh;
    let rx = sx, ry = sy, rw = sw, rh = sh;
    if (srcRatio > dstRatio) {
      rw = sh * dstRatio;
      rx = sx + (sw - rw) / 2;
    } else {
      rh = sw / dstRatio;
      ry = sy + (sh - rh) / 2;
    }
    ctx.drawImage(img, rx, ry, rw, rh, dx, dy, dw, dh);
  }

  function updateCaptionOverlay(videoTime) {
    const clip = activeClip();
    const box = $("caption-box");
    if (!clip || !clip.words?.length) {
      box.innerHTML = "";
      return;
    }
    const st = clip.style;
    const rel = Math.max(0, videoTime - clip.start);
    const chunks = groupChunks(clip.words, st.words_per_line);

    let activeChunk = chunks[0];
    let activeIdx = 0;
    for (let i = 0; i < chunks.length; i++) {
      const chunk = chunks[i];
      const nextStart = i + 1 < chunks.length ? chunks[i + 1][0].start : Infinity;
      const chunkEnd = Math.min(chunk[chunk.length - 1].end + 0.15, nextStart);
      if (rel >= chunk[0].start && rel < chunkEnd) {
        activeChunk = chunk;
        const found = chunk.findIndex((w, wi) => {
          const wEnd = wi + 1 < chunk.length ? chunk[wi + 1].start : chunkEnd;
          return rel >= w.start && rel < wEnd;
        });
        activeIdx = found >= 0 ? found : chunk.length - 1;
        break;
      }
      if (rel >= chunkEnd) {
        activeChunk = chunk;
        activeIdx = chunk.length - 1;
      }
    }

    // Apply style properties live
    const scaledPx = Math.max(17, Math.round(st.font_size * 0.36));
    box.style.top = `${st.position_y_pct}%`;
    box.style.fontFamily = `'${st.font_family}', 'Anton', sans-serif`;
    box.style.fontSize = `${scaledPx}px`;
    const strokePx = Math.max(0, Math.round(st.outline_width * 0.45));
    box.style.webkitTextStroke = strokePx > 0 ? `${strokePx}px ${st.outline_color}` : "0px";
    box.style.paintOrder = "stroke fill";
    box.style.textShadow = `0 ${Math.max(1, st.shadow_depth)}px 8px rgba(0,0,0,0.85)`;
    if (st.box_bg) {
      box.style.background = `rgba(9, 9, 11, ${st.box_opacity ?? 0.7})`;
      box.style.padding = "7px 12px";
      box.style.borderRadius = "10px";
    } else {
      box.style.background = "transparent";
      box.style.padding = "0";
    }

    const key = `${clip.id}|${activeChunk.map((w) => w.word).join("_")}|${activeIdx}|${st.casing}|${st.accent_color}|${st.primary_color}|${st.animation}`;
    if (key === state.lastChunkKey) return;
    state.lastChunkKey = key;

    box.innerHTML = activeChunk
      .map((tok, i) => {
        const text = applyCasing(tok.word, st.casing);
        const isActive = i === activeIdx && st.animation !== "static";
        const cls = isActive
          ? st.animation === "pop"
            ? "cap-word active-pop"
            : st.animation === "bounce"
            ? "cap-word active-bounce"
            : "cap-word"
          : "cap-word";
        const color = isActive ? st.accent_color : st.primary_color;
        return `<span class="${cls}" style="color:${escapeHtml(color)};">${escapeHtml(text)}</span>`;
      })
      .join(" ");
  }

  /* ── Backend Persistence Helpers ──────────────────────────── */
  function replaceClipInState(updated) {
    const idx = state.project.clips.findIndex((c) => c.id === updated.id);
    if (idx >= 0) state.project.clips[idx] = updated;
    renderClipsList();
    renderWaveform();
    renderCompliance(updated.compliance);
    $("sz-yt-title").textContent = updated.copy_pack.youtube_title || updated.title;
    $("sz-ig-caption").textContent = updated.copy_pack.hook_text || updated.title;
    $("export-layout-label").textContent = updated.layout;
    state.lastChunkKey = "";
  }

  async function patchActiveClip(body, msg) {
    const clip = activeClip();
    if (!clip) return;
    try {
      const updated = await api(
        `/api/projects/${state.project.source.project_id}/clips/${clip.id}`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
      );
      replaceClipInState(updated);
      if (msg) toast(msg, "ok");
      return updated;
    } catch (err) {
      toast(err.message);
    }
  }

  async function applyStylePrompt(promptText, presetId = null) {
    const clip = activeClip();
    if (!clip) return;
    try {
      const updated = await api(
        `/api/projects/${state.project.source.project_id}/clips/${clip.id}/apply-style-prompt`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ prompt: promptText, preset_id: presetId }),
        }
      );
      replaceClipInState(updated);
      selectClip(updated.id, false);
      toast("Subtitle style prompt applied", "ok");
    } catch (err) {
      toast(err.message);
    }
  }

  function pushManualStyleChange() {
    const clip = activeClip();
    if (!clip) return;
    const style = {
      ...clip.style,
      preset_id: "custom",
      font_family: $("ctrl-font").value,
      animation: $("ctrl-animation").value,
      casing: $("ctrl-casing").value,
      words_per_line: Math.max(1, Math.min(7, Number($("ctrl-wpl").value) || 3)),
      accent_color: $("ctrl-accent-color").value.toUpperCase(),
      primary_color: $("ctrl-primary-color").value.toUpperCase(),
      position_y_pct: Number($("ctrl-pos-y").value),
      font_size: Number($("ctrl-font-size").value),
      box_bg: $("ctrl-box-bg").checked,
    };
    clip.style = style;
    $("ctrl-pos-y-val").textContent = `${style.position_y_pct}%`;
    $("ctrl-font-size-val").textContent = `${style.font_size}px`;
    state.lastChunkKey = "";
    updateCaptionOverlay($("source-video").currentTime);
    patchActiveClip({ style });
  }

  async function saveCopyPack() {
    const clip = activeClip();
    if (!clip) return;
    const copy_pack = {
      ...clip.copy_pack,
      tone: state.activeTone,
      youtube_title: $("yt-title-input").value,
      youtube_description: $("yt-desc-input").value,
      instagram_caption: $("ig-caption-input").value,
    };
    await patchActiveClip({ copy_pack }, "Metadata saved & compliance updated");
  }

  async function renderActiveClip() {
    const clip = activeClip();
    if (!clip) return;
    switchTab("export");
    const box = $("render-status");
    box.className = "render-status";
    box.textContent = "Rendering 1080×1920 MP4 with burned-in viral ASS captions via FFmpeg...";
    $("btn-render-clip").disabled = true;
    $("btn-quick-render").disabled = true;
    try {
      const resp = await api(
        `/api/projects/${state.project.source.project_id}/clips/${clip.id}/render`,
        { method: "POST" }
      );
      replaceClipInState(resp.clip);
      refreshProjectsList();
      box.textContent = `Ready! 1080×1920 MP4 rendered (${resp.render.rendered_size_mb} MB). Download below.`;
      toast("Vertical 9:16 MP4 rendered!", "ok");
    } catch (err) {
      box.className = "render-status error";
      box.textContent = `Render error: ${err.message}`;
      toast(`Render failed: ${err.message}`);
    } finally {
      $("btn-render-clip").disabled = false;
      $("btn-quick-render").disabled = false;
    }
  }

  /* ── Free Local Whisper Auto-Captions ─────────────────────── */
  async function refreshWhisperStatus() {
    const badge = $("whisper-status-badge");
    const installBtn = $("btn-install-whisper");
    const clipBtn = $("btn-whisper-clip");
    const allBtn = $("btn-whisper-all");
    const textEl = $("whisper-status-text");
    const modelSel = $("whisper-model");
    if (!badge) return;

    try {
      const st = await api("/api/captions/whisper/status");
      state.whisper = st;
      if (modelSel && st.default_model) modelSel.value = st.default_model;
      const ingestModelSel = $("ingest-whisper-model");
      if (ingestModelSel && st.default_model) ingestModelSel.value = st.default_model;

      if (st.installed) {
        badge.textContent = "Ready · Free";
        badge.style.background = "rgba(34, 197, 94, 0.18)";
        badge.style.color = "#4ade80";
        if (installBtn) installBtn.style.display = "none";
        if (clipBtn) clipBtn.disabled = false;
        if (allBtn) allBtn.disabled = false;
        if (textEl) {
          textEl.textContent = "Local faster-whisper is installed. Click below to listen to audio and generate accurate, non-overlapping captions.";
        }
      } else {
        badge.textContent = st.installing ? "Installing…" : "Not Installed";
        badge.style.background = "rgba(250, 204, 21, 0.15)";
        badge.style.color = "#facc15";
        if (installBtn) {
          installBtn.style.display = "";
          installBtn.disabled = !!st.installing;
          installBtn.textContent = st.installing ? "Installing faster-whisper…" : "Install Free Whisper";
        }
        if (clipBtn) clipBtn.disabled = true;
        if (allBtn) allBtn.disabled = true;
      }
    } catch (_) {
      badge.textContent = "Offline";
    }
  }

  async function installWhisper() {
    const installBtn = $("btn-install-whisper");
    const statusEl = $("whisper-run-status");
    if (installBtn) {
      installBtn.disabled = true;
      installBtn.textContent = "Installing faster-whisper… (may take ~1 min)";
    }
    if (statusEl) statusEl.textContent = "Downloading free local Whisper package via pip…";
    try {
      const res = await api("/api/captions/whisper/install", { method: "POST" });
      if (res.ok) {
        toast("Whisper installed! Auto-captions are ready.", "ok");
        if (statusEl) statusEl.textContent = res.message || "Whisper installed successfully!";
      } else {
        toast(res.message || "Whisper install failed");
        if (statusEl) statusEl.textContent = res.message || "Install failed.";
      }
    } catch (err) {
      toast(`Install failed: ${err.message}`);
      if (statusEl) statusEl.textContent = `Install error: ${err.message}`;
    } finally {
      await refreshWhisperStatus();
    }
  }

  async function transcribeActiveClip() {
    const clip = activeClip();
    if (!clip || !state.project) return;
    const statusEl = $("whisper-run-status");
    const clipBtn = $("btn-whisper-clip");
    const allBtn = $("btn-whisper-all");
    const model_size = $("whisper-model")?.value || "base";
    const language = $("whisper-lang")?.value || "auto";

    if (clipBtn) clipBtn.disabled = true;
    if (allBtn) allBtn.disabled = true;
    if (statusEl) {
      statusEl.textContent = `Listening to clip audio with Whisper (${model_size})… first run downloads the model.`;
    }
    try {
      const res = await api(
        `/api/projects/${state.project.source.project_id}/clips/${clip.id}/transcribe`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model_size, language }),
        }
      );
      replaceClipInState(res.clip);
      $("transcript-editor").value = res.clip.transcript || "";
      state.lastChunkKey = "";
      const m = res.meta || {};
      if (m.detected_language) {
        const langBadge = $("detected-lang-badge");
        if (langBadge) langBadge.textContent = `Auto: ${String(m.detected_language).toUpperCase()}`;
      }
      if (statusEl) {
        statusEl.textContent = `Done! ${m.word_count || 0} words · lang: ${m.detected_language || "auto"} · ${m.elapsed_sec || 0}s (non-overlapping)`;
      }
      toast(`Auto-captioned ${m.word_count || 0} words!`, "ok");
    } catch (err) {
      if (statusEl) statusEl.textContent = `Error: ${err.message}`;
      toast(`Auto-caption failed: ${err.message}`);
    } finally {
      if (clipBtn) clipBtn.disabled = false;
      if (allBtn) allBtn.disabled = false;
    }
  }

  async function transcribeAllClips() {
    if (!state.project || !state.project.clips?.length) return;
    const statusEl = $("whisper-run-status");
    const clipBtn = $("btn-whisper-clip");
    const allBtn = $("btn-whisper-all");
    const model_size = $("whisper-model")?.value || "base";
    const language = $("whisper-lang")?.value || "auto";

    if (clipBtn) clipBtn.disabled = true;
    if (allBtn) allBtn.disabled = true;
    if (statusEl) {
      statusEl.textContent = `Auto-captioning all ${state.project.clips.length} clips with Whisper (${model_size})…`;
    }
    try {
      const res = await api(
        `/api/projects/${state.project.source.project_id}/transcribe-all`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model_size, language }),
        }
      );
      state.project = res.project;
      const cur = activeClip();
      if (cur) $("transcript-editor").value = cur.transcript || "";
      const langBadge = $("detected-lang-badge");
      if (langBadge && res.project?.source?.detected_language) {
        langBadge.textContent = `Auto: ${String(res.project.source.detected_language).toUpperCase()}`;
      }
      state.lastChunkKey = "";
      renderClipsList();
      if (statusEl) {
        const errNote = res.errors?.length ? ` (${res.errors.length} failed)` : "";
        statusEl.textContent = `Captioned ${res.transcribed_count}/${res.total_clips} clips${errNote} — zero overlaps!`;
      }
      toast(`Captioned ${res.transcribed_count} clips!`, "ok");
    } catch (err) {
      if (statusEl) statusEl.textContent = `Error: ${err.message}`;
      toast(`Batch caption failed: ${err.message}`);
    } finally {
      if (clipBtn) clipBtn.disabled = false;
      if (allBtn) allBtn.disabled = false;
    }
  }

  function switchTab(tabName) {
    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-pane").forEach((p) => {
      p.classList.toggle("active", p.id === `pane-${tabName}`);
    });
    const body = document.querySelector(".inspector-body");
    if (body) body.scrollTop = 0;
  }

  /* ── Events ───────────────────────────────────────────────── */
  function bindEvents() {
    // Tabs
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    // Layout switcher
    document.querySelectorAll("#layout-switcher .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("#layout-switcher .seg-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        const bar = $("split-cam-bar");
        if (bar) bar.classList.toggle("hidden", btn.dataset.layout !== "split");
        patchActiveClip({ layout: btn.dataset.layout }, `Switched framing to ${btn.dataset.layout}`);
      });
    });

    // Split Cam streamer facecam position controls (upper 30%)
    const collectCamCrop = (preset = "custom") => {
      const w = Math.max(0.10, Math.min(1.0, (Number($("cam-w")?.value) || 36) / 100));
      const h = Math.max(0.10, Math.min(1.0, (Number($("cam-h")?.value) || 40) / 100));
      const x = Math.max(0.0, Math.min(1.0 - w, (Number($("cam-x")?.value) || 0) / 100));
      const y = Math.max(0.0, Math.min(1.0 - h, (Number($("cam-y")?.value) || 0) / 100));
      return { preset, x: Number(x.toFixed(3)), y: Number(y.toFixed(3)), w: Number(w.toFixed(3)), h: Number(h.toFixed(3)) };
    };
    document.querySelectorAll("#cam-preset-switcher .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const presetKey = btn.dataset.cam;
        const cfg = CAM_CROP_PRESETS[presetKey];
        const clip = activeClip();
        if (!cfg || !clip) return;
        clip.cam_crop = { ...cfg };
        populateCamCropControls(clip);
        patchActiveClip({ cam_crop: { ...cfg } }, `Streamer cam moved to ${btn.textContent}`);
      });
    });
    $("btn-toggle-cam-tune")?.addEventListener("click", () => {
      $("split-cam-sliders")?.classList.toggle("hidden");
    });
    ["cam-x", "cam-y", "cam-w", "cam-h"].forEach((id) => {
      $(id)?.addEventListener("input", () => {
        const clip = activeClip();
        if (!clip) return;
        const cfg = collectCamCrop("custom");
        clip.cam_crop = cfg;
        $("cam-x-val").textContent = `${Math.round(cfg.x * 100)}%`;
        $("cam-y-val").textContent = `${Math.round(cfg.y * 100)}%`;
        $("cam-w-val").textContent = `${Math.round(cfg.w * 100)}%`;
        $("cam-h-val").textContent = `${Math.round(cfg.h * 100)}%`;
        document.querySelectorAll("#cam-preset-switcher .seg-btn").forEach((b) => b.classList.remove("active"));
      });
      $(id)?.addEventListener("change", () => {
        const clip = activeClip();
        if (!clip) return;
        const cfg = collectCamCrop("custom");
        clip.cam_crop = cfg;
        patchActiveClip({ cam_crop: cfg });
      });
    });
    $("btn-cam-apply-all")?.addEventListener("click", async () => {
      const clip = activeClip();
      if (!clip || !state.project) return;
      const cfg = getCamCrop(clip);
      try {
        const proj = await api(
          `/api/projects/${state.project.source.project_id}/apply-cam-crop-all`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(cfg),
          }
        );
        state.project = proj;
        toast("Streamer cam position applied to all clips!", "ok");
      } catch (err) {
        toast(err.message);
      }
    });

    // Safe zone overlay toggle
    document.querySelectorAll("#safezone-switcher .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mode = btn.dataset.overlay;
        state.overlayMode = mode;
        document.querySelectorAll("#safezone-switcher .seg-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        $("safezone-youtube").classList.toggle("hidden", mode !== "youtube");
        $("safezone-instagram").classList.toggle("hidden", mode !== "instagram");
      });
    });

    // Video play/pause
    const video = $("source-video");
    const togglePlay = () => {
      const clip = activeClip();
      if (video.paused) {
        if (clip && (video.currentTime < clip.start || video.currentTime >= clip.end)) {
          video.currentTime = clip.start;
        }
        video.play().catch(() => {});
      } else {
        video.pause();
      }
    };
    $("btn-play-pause").addEventListener("click", togglePlay);
    $("stage-play-overlay").addEventListener("click", togglePlay);
    video.addEventListener("play", () => {
      $("phone-stage").classList.remove("paused");
      $("icon-play").classList.add("hidden");
      $("icon-pause").classList.remove("hidden");
    });
    video.addEventListener("pause", () => {
      $("phone-stage").classList.add("paused");
      $("icon-play").classList.remove("hidden");
      $("icon-pause").classList.add("hidden");
    });
    $("btn-mute").addEventListener("click", () => {
      video.muted = !video.muted;
      toast(video.muted ? "Preview muted" : "Preview unmuted");
    });

    // Waveform click-to-seek
    $("waveform-wrap").addEventListener("click", (ev) => {
      if (!state.project) return;
      const rect = ev.currentTarget.getBoundingClientRect();
      const ratio = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
      const targetTime = ratio * state.project.source.duration;
      video.currentTime = targetTime;
      // Switch active clip if clicked inside another clip band
      const hit = state.project.clips.find((c) => targetTime >= c.start && targetTime <= c.end);
      if (hit && hit.id !== state.activeClipId) selectClip(hit.id, false);
    });

    // Trim controls
    $("trim-start-minus").addEventListener("click", () => nudgeTrim("start", -1));
    $("trim-start-plus").addEventListener("click", () => nudgeTrim("start", 1));
    $("trim-end-minus").addEventListener("click", () => nudgeTrim("end", -1));
    $("trim-end-plus").addEventListener("click", () => nudgeTrim("end", 1));

    // Captions & style prompt
    $("btn-apply-prompt").addEventListener("click", () => {
      applyStylePrompt($("style-prompt-input").value.trim());
    });
    [
      "ctrl-font",
      "ctrl-animation",
      "ctrl-casing",
      "ctrl-wpl",
      "ctrl-accent-color",
      "ctrl-primary-color",
      "ctrl-pos-y",
      "ctrl-font-size",
      "ctrl-box-bg",
    ].forEach((id) => {
      $(id).addEventListener("change", pushManualStyleChange);
    });
    $("ctrl-pos-y").addEventListener("input", () => {
      $("ctrl-pos-y-val").textContent = `${$("ctrl-pos-y").value}%`;
      $("caption-box").style.top = `${$("ctrl-pos-y").value}%`;
    });
    $("ctrl-font-size").addEventListener("input", () => {
      $("ctrl-font-size-val").textContent = `${$("ctrl-font-size").value}px`;
    });
    $("btn-save-transcript").addEventListener("click", () => {
      patchActiveClip({ transcript: $("transcript-editor").value.trim() }, "Captions synced to transcript");
    });

    // Free local Whisper auto-captions
    $("btn-install-whisper")?.addEventListener("click", installWhisper);
    $("btn-whisper-clip")?.addEventListener("click", transcribeActiveClip);
    $("btn-whisper-all")?.addEventListener("click", transcribeAllClips);

    // Viral Copy
    document.querySelectorAll("#tone-chips .chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        state.activeTone = chip.dataset.tone;
        document.querySelectorAll("#tone-chips .chip").forEach((c) => c.classList.remove("active"));
        chip.classList.add("active");
      });
    });
    $("btn-regen-copy").addEventListener("click", async () => {
      const clip = activeClip();
      if (!clip) return;
      try {
        const langChoice = $("copy-language-select")?.value || "auto";
        const updated = await api(
          `/api/projects/${state.project.source.project_id}/clips/${clip.id}/regenerate-copy`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              tone: state.activeTone,
              custom_angle: $("custom-angle-input").value.trim() || null,
              language: langChoice === "auto" ? null : langChoice,
            }),
          }
        );
        replaceClipInState(updated);
        populateCopyTab(updated);
        toast("Generated fresh algorithm-optimized copy!", "ok");
      } catch (err) {
        toast(err.message);
      }
    });
    $("yt-title-input").addEventListener("input", updateCopyCounters);
    $("ig-caption-input").addEventListener("input", updateCopyCounters);
    $("btn-save-copy").addEventListener("click", saveCopyPack);

    // Copy buttons
    document.querySelectorAll("[data-copy]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const el = $(btn.dataset.copy);
        try {
          await navigator.clipboard.writeText(el.value);
          toast("Copied to clipboard", "ok");
        } catch (_) {
          toast("Select & copy manually");
        }
      });
    });

    // Compliance Auto-Fix
    $("btn-autofix").addEventListener("click", async () => {
      const clip = activeClip();
      if (!clip) return;
      try {
        const updated = await api(
          `/api/projects/${state.project.source.project_id}/clips/${clip.id}/auto-fix`,
          { method: "POST" }
        );
        replaceClipInState(updated);
        selectClip(updated.id, false);
        toast("Compliance issues auto-fixed!", "ok");
      } catch (err) {
        toast(err.message);
      }
    });

    // Render & Export All
    $("btn-render-clip").addEventListener("click", renderActiveClip);
    $("btn-quick-render").addEventListener("click", renderActiveClip);
    $("btn-export-all").addEventListener("click", () => {
      if (!state.project) return;
      toast("Preparing ZIP bundle of all vertical clips...");
      window.location.href = `/api/projects/${state.project.source.project_id}/export-all`;
    });

    // Direct Publishing
    $("btn-pub-yt").addEventListener("click", async () => {
      const clip = activeClip();
      if (!clip) return;
      const btn = $("btn-pub-yt");
      const fb = $("publish-feedback");
      btn.disabled = true;
      fb.className = "publish-feedback";
      fb.textContent = "Checking YouTube Shorts API...";
      try {
        const res = await api(`/api/projects/${state.project.source.project_id}/clips/${clip.id}/publish`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ platform: "youtube", privacy: $("yt-privacy").value }),
        });
        fb.className = `publish-feedback ${res.status === "published" ? "" : "error"}`;
        fb.textContent = res.url ? `Published! ${res.url}` : res.message || JSON.stringify(res);
      } catch (err) {
        fb.className = "publish-feedback error";
        fb.textContent = err.message;
      } finally {
        btn.disabled = false;
      }
    });
    $("btn-pub-ig").addEventListener("click", async () => {
      const clip = activeClip();
      if (!clip) return;
      const btn = $("btn-pub-ig");
      const fb = $("publish-feedback");
      btn.disabled = true;
      fb.className = "publish-feedback";
      fb.textContent = "Checking Instagram Graph API...";
      try {
        const res = await api(`/api/projects/${state.project.source.project_id}/clips/${clip.id}/publish`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            platform: "instagram",
            public_video_url: $("ig-public-url").value.trim() || null,
          }),
        });
        fb.className = `publish-feedback ${res.status === "published" ? "" : "error"}`;
        fb.textContent = res.message || JSON.stringify(res);
      } catch (err) {
        fb.className = "publish-feedback error";
        fb.textContent = err.message;
      } finally {
        btn.disabled = false;
      }
    });

    // Modals
    $("btn-open-ingest").addEventListener("click", () => $("modal-ingest").classList.remove("hidden"));
    $("close-ingest").addEventListener("click", () => $("modal-ingest").classList.add("hidden"));
    $("btn-open-settings").addEventListener("click", () => $("modal-settings").classList.remove("hidden"));
    $("close-settings").addEventListener("click", () => $("modal-settings").classList.add("hidden"));
    const openProjectsModal = () => {
      refreshProjectsList();
      $("modal-projects")?.classList.remove("hidden");
    };
    $("btn-open-projects")?.addEventListener("click", openProjectsModal);
    $("btn-manage-projects")?.addEventListener("click", openProjectsModal);
    $("close-projects")?.addEventListener("click", () => $("modal-projects")?.classList.add("hidden"));
    $("btn-projects-recover")?.addEventListener("click", async () => {
      const btn = $("btn-projects-recover");
      if (btn) btn.disabled = true;
      try {
        const resp = await api("/api/projects/recover", { method: "POST" });
        state.projects = resp.projects || [];
        renderProjectsSection();
        renderProjectsModal();
        toast(
          resp.recovered > 0
            ? `Recovered ${resp.recovered} saved video(s)!`
            : `All ${state.projects.length} saved project(s) are already loaded.`,
          "ok"
        );
      } catch (err) {
        toast(err.message);
      } finally {
        if (btn) btn.disabled = false;
      }
    });
    $("btn-projects-new")?.addEventListener("click", () => {
      $("modal-projects")?.classList.add("hidden");
      $("modal-ingest")?.classList.remove("hidden");
    });

    // Ingest URL (turbo background job with live speed & progress)
    $("btn-ingest-url").addEventListener("click", async () => {
      const url = $("ingest-url-input").value.trim();
      const status = $("ingest-status");
      const progressBox = $("ingest-progress");
      const speedEl = $("ingest-progress-speed");
      const pctEl = $("ingest-progress-pct");
      const fillEl = $("ingest-progress-fill");
      const msgEl = $("ingest-progress-msg");
      const metaEl = $("ingest-progress-meta");
      const captionsEl = $("ingest-progress-captions");
      const btn = $("btn-ingest-url");
      const autoCaption = $("ingest-auto-caption") ? $("ingest-auto-caption").checked : true;
      const whisperModel = $("ingest-whisper-model")?.value || "small";

      if (!url) {
        status.className = "ingest-status error";
        status.textContent = "Please paste a valid Twitch, YouTube, or Kick URL.";
        return;
      }

      status.className = "ingest-status hidden";
      progressBox.classList.remove("hidden");
      speedEl.textContent = "Starting...";
      pctEl.textContent = "1%";
      fillEl.style.width = "1%";
      msgEl.textContent = "Resolving >720p stream...";
      metaEl.textContent = "";
      if (captionsEl) {
        captionsEl.textContent = autoCaption
          ? `Captions: checking subtitles & preparing Whisper (${whisperModel}) in parallel...`
          : "";
      }
      btn.disabled = true;

      try {
        const startResp = await api("/api/ingest/url/start", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            url,
            streamer_name: $("ingest-streamer-input").value.trim() || null,
            quality_mode: $("ingest-quality-mode")?.value || "1080p",
            auto_caption: autoCaption,
            prefer_subtitles: autoCaption,
            whisper_model: whisperModel,
          }),
        });
        const jobId = startResp.job_id;
        msgEl.textContent = `Connecting (${startResp.engine})...`;

        while (true) {
          await new Promise((r) => setTimeout(r, 400));
          const job = await api(`/api/ingest/jobs/${jobId}`);
          const pct = Math.max(0, Math.min(100, Number(job.percent) || 0));
          pctEl.textContent = `${pct.toFixed(0)}%`;
          fillEl.style.width = `${pct}%`;

          if (job.speed_mb_s > 0) {
            speedEl.textContent = `${Number(job.speed_mb_s).toFixed(2)} MB/s · ${Number(job.speed_mbps).toFixed(1)} Mbps`;
          } else if (job.phase === "merging" || job.phase === "remuxing") {
            speedEl.textContent = "Processing video...";
          } else if (job.phase === "analyzing") {
            speedEl.textContent = "AI clipping...";
          } else if (job.phase === "captioning") {
            speedEl.textContent = "Captioning...";
          } else {
            speedEl.textContent = job.engine || "Turbo download";
          }

          msgEl.textContent = job.message || "Working...";
          const parts = [];
          if (job.total_mb > 0) {
            parts.push(`${Number(job.downloaded_mb).toFixed(1)} / ${Number(job.total_mb).toFixed(1)} MB`);
          }
          if (typeof job.eta_sec === "number" && job.eta_sec >= 0) {
            parts.push(`ETA ${job.eta_sec}s`);
          }
          metaEl.textContent = parts.join(" · ");

          if (captionsEl && autoCaption) {
            const vPct = Math.round(Number(job.video_percent) || 0);
            const sPct = Math.round(Number(job.subs_percent) || 0);
            const wPct = Math.round(Number(job.whisper_percent) || 0);
            const wModel = job.whisper_model || whisperModel;
            const cParts = [`Video ${vPct}%`];
            if (job.subs_status && job.subs_status !== "skipped") {
              const sLabel = job.subs_status === "found" ? "found" : job.subs_status === "none" ? "none" : `${sPct}%`;
              cParts.push(`Subs ${sLabel}`);
            }
            if (job.whisper_phase && job.whisper_phase !== "disabled") {
              const wMb = Number(job.whisper_total_mb) > 0 && Number(job.whisper_downloaded_mb) >= 1 && wPct < 100
                ? ` (${Math.round(Number(job.whisper_downloaded_mb))}/${Math.round(Number(job.whisper_total_mb))} MB)`
                : "";
              let wLabel = `${wPct}%${wMb}`;
              if (job.whisper_phase === "ready" || job.whisper_phase === "done") {
                wLabel = "ready";
              } else if (job.whisper_phase === "installing" && job.whisper_message) {
                wLabel = job.whisper_message;
              } else if (job.whisper_phase === "error" && job.whisper_message) {
                wLabel = `error: ${String(job.whisper_message).slice(0, 90)}`;
              }
              cParts.push(job.whisper_phase === "installing" ? wLabel : `Whisper ${wModel} ${wLabel}`);
            }
            captionsEl.textContent = cParts.join(" · ");
          }

          if (job.status === "done" && job.project) {
            loadProject(job.project);
            await refreshProjectsList();
            if (autoCaption) refreshWhisperStatus();
            $("modal-ingest").classList.add("hidden");
            progressBox.classList.add("hidden");
            status.classList.add("hidden");
            const resLabel = job.resolution ? ` (${job.resolution})` : "";
            const capParts = [];
            if (job.captioned_subtitles > 0) capParts.push(`${job.captioned_subtitles} subs`);
            if (job.captioned_whisper > 0) capParts.push(`${job.captioned_whisper} Whisper`);
            const capNote = capParts.length ? ` · Captions: ${capParts.join(", ")}` : "";
            toast(`Auto-cut ${job.project.clips?.length || 0} clips${resLabel}${capNote}!`, "ok");
            break;
          }
          if (job.status === "error") {
            throw new Error(job.error || job.message || "Download failed");
          }
        }
      } catch (err) {
        progressBox.classList.add("hidden");
        status.className = "ingest-status error";
        status.textContent = err.message;
      } finally {
        btn.disabled = false;
      }
    });

    // Ingest Upload
    $("btn-ingest-upload").addEventListener("click", async () => {
      const btn = $("btn-ingest-upload");
      const file = $("ingest-file-input").files[0];
      const status = $("ingest-status");
      if (!file) {
        status.className = "ingest-status error";
        status.textContent = "Select a local video file first.";
        return;
      }
      btn.disabled = true;
      status.className = "ingest-status";
      status.textContent = "Uploading video & auto-detecting all viral clips...";
      const fd = new FormData();
      fd.append("file", file);
      fd.append("streamer_name", $("ingest-upload-streamer").value.trim() || "Featured Streamer");
      try {
        const proj = await api("/api/ingest/upload", { method: "POST", body: fd });
        loadProject(proj);
        await refreshProjectsList();
        $("modal-ingest").classList.add("hidden");
        status.classList.add("hidden");
        toast(`Auto-cut ${proj.clips?.length || 0} viral clips!`, "ok");
      } catch (err) {
        status.className = "ingest-status error";
        status.textContent = err.message;
      } finally {
        btn.disabled = false;
      }
    });

    // Load Demo
    $("btn-load-demo").addEventListener("click", async () => {
      try {
        const proj = await api("/api/ingest/demo", { method: "POST" });
        loadProject(proj);
        await refreshProjectsList();
        $("modal-ingest").classList.add("hidden");
        toast("Loaded built-in demo stream VOD", "ok");
      } catch (err) {
        toast(err.message);
      }
    });

    // Save API Settings
    $("btn-save-settings").addEventListener("click", async () => {
      const wmVal = $("set-wm-channel")?.value.trim();
      const payload = {
        GEMINI_API_KEY: $("set-gemini").value.trim() || "__KEEP__",
        OPENAI_API_KEY: $("set-openai").value.trim() || "__KEEP__",
        YOUTUBE_CLIENT_ID: $("set-yt-id").value.trim() || "__KEEP__",
        YOUTUBE_CLIENT_SECRET: $("set-yt-secret").value.trim() || "__KEEP__",
        YOUTUBE_REFRESH_TOKEN: $("set-yt-refresh").value.trim() || "__KEEP__",
        INSTAGRAM_ACCESS_TOKEN: $("set-ig-token").value.trim() || "__KEEP__",
        INSTAGRAM_USER_ID: $("set-ig-user").value.trim() || "__KEEP__",
        WATERMARK_CHANNEL_NAME: wmVal !== undefined ? (wmVal || "") : "__KEEP__",
      };
      try {
        const resp = await api("/api/settings", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        state.settings = resp.settings;
        updateSettingsBadges();
        refreshAccountStatuses();
        $("modal-settings").classList.add("hidden");
        toast("Settings saved locally to .env", "ok");
      } catch (err) {
        toast(err.message);
      }
    });

    // 1-Click YouTube OAuth connect
    $("btn-connect-yt")?.addEventListener("click", async () => {
      const id = $("set-yt-id").value.trim();
      const secret = $("set-yt-secret").value.trim();
      if (id || secret) {
        try {
          const resp = await api("/api/settings", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              YOUTUBE_CLIENT_ID: id || "__KEEP__",
              YOUTUBE_CLIENT_SECRET: secret || "__KEEP__",
            }),
          });
          state.settings = resp.settings;
        } catch (err) {
          toast(err.message);
          return;
        }
      }
      if (!state.settings.youtube_oauth_ready) {
        toast("Enter & save YouTube Client ID and Client Secret first.");
        return;
      }
      window.open("/api/oauth/youtube/start", "_blank", "width=540,height=680");
      toast("Complete Google sign-in in the new tab to link YouTube.");
    });

    // Scheduler shortcut to open Connect Accounts modal
    $("btn-sched-open-connect")?.addEventListener("click", () => {
      $("modal-settings")?.classList.remove("hidden");
      refreshAccountStatuses();
    });

    // One-time browser plugin install button
    $("btn-install-browser-plugin")?.addEventListener("click", async () => {
      const btn = $("btn-install-browser-plugin");
      if (!btn) return;
      btn.disabled = true;
      btn.textContent = "Installing browser plugin (1–2 min)...";
      try {
        const res = await api("/api/accounts/browser/install", { method: "POST" });
        if (res.ok) {
          toast("Browser plugin installed! Click Connect YouTube or Instagram.", "ok");
        } else {
          toast(res.message || "Plugin install failed.");
        }
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = "Install Browser Plugin (1-time setup)";
        refreshAccountStatuses();
      }
    });

    // Quick Connect & Disconnect handlers (no Client ID / Secret needed)
    const _qcPollTimers = {};
    const startBrowserConnect = async (platform) => {
      const label = platform === "youtube" ? "YouTube" : "Instagram";
      try {
        const res = await api(`/api/accounts/browser/${platform}/connect`, { method: "POST" });
        if (!res.started) {
          toast(res.error || `Could not start ${label} login.`);
          refreshAccountStatuses();
          return;
        }
        toast(`Browser window opened — sign in to ${label} once to connect!`, "ok");
        refreshAccountStatuses();
        if (_qcPollTimers[platform]) clearInterval(_qcPollTimers[platform]);
        let polls = 0;
        _qcPollTimers[platform] = setInterval(async () => {
          polls += 1;
          await refreshAccountStatuses();
          try {
            const st = await api("/api/accounts/browser/status");
            const plat = st[platform] || {};
            if (plat.connected) {
              clearInterval(_qcPollTimers[platform]);
              delete _qcPollTimers[platform];
              toast(`${label} connected (${plat.name || "Ready"})!`, "ok");
            } else if (!plat.connecting || polls > 120) {
              clearInterval(_qcPollTimers[platform]);
              delete _qcPollTimers[platform];
              if (plat.error) toast(plat.error);
            }
          } catch (_) {}
        }, 2500);
      } catch (err) {
        toast(err.message);
      }
    };

    const disconnectBrowser = async (platform) => {
      const label = platform === "youtube" ? "YouTube" : "Instagram";
      try {
        await api(`/api/accounts/browser/${platform}/disconnect`, { method: "POST" });
        toast(`${label} disconnected.`, "ok");
        refreshAccountStatuses();
      } catch (err) {
        toast(err.message);
      }
    };

    $("btn-qc-yt-connect")?.addEventListener("click", () => startBrowserConnect("youtube"));
    $("btn-qc-ig-connect")?.addEventListener("click", () => startBrowserConnect("instagram"));
    $("btn-qc-yt-disconnect")?.addEventListener("click", () => disconnectBrowser("youtube"));
    $("btn-qc-ig-disconnect")?.addEventListener("click", () => disconnectBrowser("instagram"));

    // Batch clip selection bar
    $("chk-select-all-clips")?.addEventListener("change", (ev) => {
      state.selectedClipIds.clear();
      if (ev.target.checked && state.project?.clips) {
        state.project.clips.forEach((c) => state.selectedClipIds.add(c.id));
      }
      renderClipsList();
    });
    $("btn-jump-schedule")?.addEventListener("click", () => {
      switchTab("export");
      $("scheduler-card")?.scrollIntoView({ behavior: "smooth", block: "start" });
    });

    // 3s Front Hook controls
    $("hook-offset")?.addEventListener("input", () => {
      const v = Number($("hook-offset").value);
      $("hook-offset-val").textContent = `${v.toFixed(1)}s`;
      const clip = activeClip();
      if (clip) {
        clip.hook = { ...(clip.hook || {}), start_offset: v };
        $("source-video").currentTime = clip.start + v;
      }
    });
    const collectHookForm = () => ({
      enabled: $("hook-enabled").checked,
      start_offset: Number($("hook-offset").value) || 0,
      duration: Math.max(1, Math.min(6, Number($("hook-duration").value) || 3)),
      label: $("hook-label").value.trim(),
      flash_transition: $("hook-flash").checked,
    });
    $("btn-save-hook")?.addEventListener("click", () => {
      patchActiveClip({ hook: collectHookForm() }, "3s front hook saved!");
    });
    $("btn-auto-hook")?.addEventListener("click", async () => {
      const clip = activeClip();
      if (!clip) return;
      try {
        const updated = await api(
          `/api/projects/${state.project.source.project_id}/clips/${clip.id}/auto-hook`,
          { method: "POST" }
        );
        replaceClipInState(updated);
        populateHookWmTab(updated);
        $("source-video").currentTime = updated.start + (updated.hook?.start_offset || 0);
        toast("Snapped hook to most engaging 3s peak!", "ok");
      } catch (err) {
        toast(err.message);
      }
    });
    $("btn-hook-all")?.addEventListener("click", async () => {
      if (!state.project) return;
      try {
        const proj = await api(
          `/api/projects/${state.project.source.project_id}/apply-hook-all`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(collectHookForm()),
          }
        );
        state.project = proj;
        renderClipsList();
        toast("Hook settings applied to every clip!", "ok");
      } catch (err) {
        toast(err.message);
      }
    });

    // Bouncing Channel Watermark controls (live preview updates immediately!)
    const collectWmForm = () => ({
      enabled: $("wm-enabled").checked,
      text: $("wm-text").value.trim(),
      color: $("wm-color").value || "#FFFFFF",
      font_size: Number($("wm-font-size").value) || 36,
      opacity: Number($("wm-opacity").value) || 0.65,
      speed: Number($("wm-speed").value) || 1.0,
    });
    const syncLiveWm = () => {
      $("wm-size-val").textContent = `${$("wm-font-size").value}px`;
      $("wm-opacity-val").textContent = `${Math.round(Number($("wm-opacity").value) * 100)}%`;
      $("wm-speed-val").textContent = `${Number($("wm-speed").value).toFixed(1)}×`;
      const clip = activeClip();
      if (clip) clip.watermark = collectWmForm();
    };
    ["wm-enabled", "wm-text", "wm-color", "wm-font-size", "wm-opacity", "wm-speed"].forEach((id) => {
      $(id)?.addEventListener("input", syncLiveWm);
      $(id)?.addEventListener("change", syncLiveWm);
    });
    $("btn-save-wm")?.addEventListener("click", () => {
      patchActiveClip({ watermark: collectWmForm() }, "Bouncing watermark saved!");
    });
    $("btn-wm-all")?.addEventListener("click", async () => {
      if (!state.project) return;
      try {
        const proj = await api(
          `/api/projects/${state.project.source.project_id}/apply-watermark-all`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(collectWmForm()),
          }
        );
        state.project = proj;
        toast("Bouncing watermark applied to all clips!", "ok");
      } catch (err) {
        toast(err.message);
      }
    });

    // Auto-Upload Scheduler Queue
    $("btn-refresh-schedule")?.addEventListener("click", loadSchedule);
    $("btn-create-schedule")?.addEventListener("click", async () => {
      if (!state.project) return;
      const clipIds = state.selectedClipIds.size > 0
        ? Array.from(state.selectedClipIds)
        : (activeClip() ? [activeClip().id] : []);
      const platforms = [];
      if ($("sched-plat-yt").checked) platforms.push("youtube");
      if ($("sched-plat-ig").checked) platforms.push("instagram");
      if (!clipIds.length) {
        toast("Select at least one clip first.");
        return;
      }
      if (!platforms.length) {
        toast("Tick YouTube, Instagram, or both.");
        return;
      }
      const startVal = $("sched-start").value;
      const startIso = startVal ? new Date(startVal).toISOString() : null;
      const btn = $("btn-create-schedule");
      btn.disabled = true;
      try {
        const resp = await api("/api/schedule", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            project_id: state.project.source.project_id,
            clip_ids: clipIds,
            platforms,
            mode: "interval",
            start_at: startIso,
            interval_hours: Number($("sched-interval").value) || 4,
            privacy: $("yt-privacy").value || "public",
            use_native_yt_schedule: $("sched-yt-native").checked,
            public_video_url: $("ig-public-url").value.trim() || null,
            auto_generate_copy: $("sched-auto-copy").checked,
          }),
        });
        state.scheduleItems = resp.items || [];
        renderSchedule();
        toast(`Scheduled ${(resp.created || []).length} upload job(s)!`, "ok");
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
      }
    });
  }

  function initScheduleDefaultTime() {
    const el = $("sched-start");
    if (!el || el.value) return;
    const d = new Date(Date.now() + 60 * 60 * 1000);
    d.setMinutes(0, 0, 0);
    const pad = (n) => String(n).padStart(2, "0");
    el.value = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  async function refreshAccountStatuses() {
    try {
      const data = await api("/api/accounts/status");
      const ytEl = $("acct-yt-status");
      if (ytEl) {
        ytEl.textContent = data.youtube?.connected ? `✓ ${data.youtube.name}` : "";
        ytEl.style.color = data.youtube?.connected ? "var(--green)" : "var(--text-muted)";
      }
      const igEl = $("acct-ig-status");
      if (igEl) {
        igEl.textContent = data.instagram?.connected ? `✓ ${data.instagram.name}` : "";
        igEl.style.color = data.instagram?.connected ? "var(--green)" : "var(--text-muted)";
      }

      const pwInstalled = Boolean(data.playwright_installed);
      const installRow = $("browser-install-row");
      if (installRow) installRow.classList.toggle("hidden", pwInstalled);
      const badge = $("browser-plugin-badge");
      if (badge) {
        badge.textContent = pwInstalled ? "Plugin ready" : "Plugin not installed";
        badge.style.color = pwInstalled ? "var(--green)" : "var(--text-muted)";
      }

      const br = data.browser || {};
      const applyQC = (plat, prefix, label) => {
        const info = data[plat] || {};
        const brInfo = br[plat] || {};
        const statusEl = $(`qc-${prefix}-status`);
        const connBtn = $(`btn-qc-${prefix}-connect`);
        const discBtn = $(`btn-qc-${prefix}-disconnect`);
        const schedEl = $(`sched-conn-${prefix}`);
        const viaTag = info.via === "api" ? " (API)" : "";

        if (statusEl) {
          if (brInfo.connecting) {
            statusEl.textContent = "Waiting for sign-in in browser window...";
            statusEl.style.color = "var(--accent, #fb7185)";
          } else if (info.connected) {
            statusEl.textContent = `✓ Connected: ${info.name || label}${viaTag}`;
            statusEl.style.color = "var(--green)";
          } else if (brInfo.error) {
            statusEl.textContent = brInfo.error;
            statusEl.style.color = "#f87171";
          } else {
            statusEl.textContent = "Not connected";
            statusEl.style.color = "var(--text-muted)";
          }
        }
        if (connBtn) {
          connBtn.disabled = Boolean(brInfo.connecting);
          connBtn.textContent = brInfo.connecting
            ? "Connecting..."
            : info.connected
            ? `Reconnect ${label}`
            : `Connect ${label}`;
        }
        if (discBtn) {
          discBtn.classList.toggle("hidden", !brInfo.connected);
        }
        if (schedEl) {
          const shortLbl = prefix.toUpperCase();
          schedEl.textContent = info.connected ? `✓ ${shortLbl}: ${info.name || "Ready"}` : `${shortLbl}: Not connected`;
          schedEl.style.color = info.connected ? "var(--green)" : "var(--text-muted)";
        }
      };

      applyQC("youtube", "yt", "YouTube");
      applyQC("instagram", "ig", "Instagram");
    } catch (_) {}
  }

  async function loadSchedule() {
    try {
      const resp = await api("/api/schedule");
      state.scheduleItems = resp.items || [];
      renderSchedule();
    } catch (_) {}
  }

  function renderSchedule() {
    const wrap = $("schedule-list");
    if (!wrap) return;
    wrap.innerHTML = "";
    const items = state.scheduleItems || [];
    if (!items.length) {
      wrap.innerHTML = `<div class="muted-xs" style="padding:4px 0;">No scheduled uploads yet.</div>`;
      return;
    }
    items.slice(0, 20).forEach((item) => {
      const card = document.createElement("div");
      card.className = "sched-item";
      const badgeCls =
        item.status === "published"
          ? ""
          : item.status === "failed" || item.status === "cancelled"
          ? "fail"
          : "warn";
      const when = new Date(item.scheduled_at).toLocaleString();
      const platLabel = item.platform === "youtube" ? "YT Shorts" : "IG Reels";
      card.innerHTML = `
        <div class="sched-item-top">
          <strong>${platLabel} · ${escapeHtml(item.clip_title || item.clip_id)}</strong>
          <span class="status-badge ${badgeCls}">${escapeHtml(item.status)}</span>
        </div>
        <div class="muted-xs">${escapeHtml(when)}${item.use_native_yt_schedule && item.platform === "youtube" ? " (YT native)" : ""}</div>
        ${item.error ? `<div class="muted-xs" style="color:#fecaca;margin-top:3px;">${escapeHtml(item.error)}</div>` : ""}
        ${item.result_url ? `<a class="link-btn" href="${escapeHtml(item.result_url)}" target="_blank" rel="noopener">Open post ↗</a>` : ""}
        <div class="sched-actions">
          ${item.status !== "published" && item.status !== "cancelled" ? `<button class="btn btn-xs btn-primary-subtle" data-retry="${escapeHtml(item.id)}" type="button">Upload Now</button>` : ""}
          ${item.status === "scheduled" || item.status === "failed" ? `<button class="btn btn-xs btn-ghost" data-cancel="${escapeHtml(item.id)}" type="button">Cancel</button>` : ""}
        </div>
      `;
      card.querySelector("[data-retry]")?.addEventListener("click", async () => {
        try {
          await api(`/api/schedule/${item.id}/retry`, { method: "POST" });
          loadSchedule();
          toast("Triggered upload job", "ok");
        } catch (err) {
          toast(err.message);
        }
      });
      card.querySelector("[data-cancel]")?.addEventListener("click", async () => {
        try {
          await api(`/api/schedule/${item.id}`, { method: "DELETE" });
          loadSchedule();
          toast("Cancelled scheduled post");
        } catch (err) {
          toast(err.message);
        }
      });
      wrap.appendChild(card);
    });
  }

  async function nudgeTrim(edge, delta) {
    const clip = activeClip();
    if (!clip) return;
    const dur = state.project.source.duration;
    let start = clip.start;
    let end = clip.end;
    if (edge === "start") start = Math.max(0, Math.min(end - 3, start + delta));
    else end = Math.max(start + 3, Math.min(dur, end + delta));
    const updated = await patchActiveClip({ start, end });
    if (updated) {
      $("trim-start-val").textContent = `${updated.start.toFixed(1)}s`;
      $("trim-end-val").textContent = `${updated.end.toFixed(1)}s`;
      $("timeline-active-range").textContent = `Active: ${fmtTime(updated.start)} – ${fmtTime(updated.end)} (${updated.duration.toFixed(1)}s)`;
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();

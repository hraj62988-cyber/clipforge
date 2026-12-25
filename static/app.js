(() => {
  "use strict";

  const state = {
    project: null,
    presets: [],
    settings: {},
    activeClipId: null,
    activeTone: "hype",
    overlayMode: "youtube",
    rafId: null,
    lastChunkKey: "",
  };

  const $ = (id) => document.getElementById(id);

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
      const [presetResp, settingsResp] = await Promise.all([
        api("/api/presets"),
        api("/api/settings"),
      ]);
      state.presets = presetResp.presets || [];
      state.settings = settingsResp || {};
      updateSettingsBadges();
      renderPresetGrid();

      // Auto-load demo stream so studio opens alive & ready
      const proj = await api("/api/ingest/demo", { method: "POST" });
      loadProject(proj);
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
  }

  function loadProject(project) {
    state.project = project;
    state.activeClipId = project.clips[0]?.id || null;

    $("source-title").textContent = project.source.title;
    $("source-sub").textContent = `${project.source.streamer_name} · ${project.source.platform} · ${fmtTime(project.source.duration)} · ${project.source.width}×${project.source.height}`;
    $("clips-count-label").textContent = `${project.clips.length} moments ranked`;

    const video = $("source-video");
    video.src = project.source.video_url;
    video.load();
    $("phone-stage").classList.add("paused");

    renderClipsList();
    renderWaveform();
    if (activeClip()) {
      selectClip(activeClip().id, true);
    }
  }

  /* ── Clips Rail & Waveform ────────────────────────────────── */
  function renderClipsList() {
    const wrap = $("clips-list");
    wrap.innerHTML = "";
    if (!state.project) return;

    state.project.clips.forEach((clip) => {
      const card = document.createElement("button");
      card.type = "button";
      card.className = `clip-card ${clip.id === state.activeClipId ? "active" : ""}`;
      card.innerHTML = `
        <div class="clip-card-top">
          <span class="clip-cat">${clip.category}</span>
          <span class="clip-score ${clip.virality_score < 82 ? "mid" : ""}">VIRAL ${clip.virality_score}</span>
        </div>
        <div class="clip-title">${clip.title}</div>
        <div class="clip-meta-row">
          <span>${fmtTime(clip.start)} → ${fmtTime(clip.end)}</span>
          <span>${clip.duration.toFixed(1)}s</span>
        </div>
        <div class="clip-reason">${clip.reason}</div>
      `;
      card.addEventListener("click", () => selectClip(clip.id, true));
      wrap.appendChild(card);
    });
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
        <div class="preset-swatch" style="font-family:'${p.style.font_family}', sans-serif; color:${p.style.primary_color}; text-shadow:0 2px 4px rgba(0,0,0,.9);">
          GO <span style="color:${p.style.accent_color};">VIRAL</span>
        </div>
        <div class="preset-name">${p.name}</div>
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
          <span class="comp-label">${chk.label}</span>
          <span class="status-badge ${chk.status === "pass" ? "" : chk.status}">${badgeLabel}</span>
        </div>
        <div class="comp-detail">${platTag} · ${chk.detail}</div>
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
          // Top panel: facecam region (top-right crop)
          const camW = vw * 0.36;
          const camH = vh * 0.42;
          const camX = vw * 0.64;
          const topH = Math.round(ch * 0.354);
          drawCover(ctx, video, camX, 0, camW, camH, 0, 0, cw, topH);

          // Bottom panel: centered gameplay action
          const botY = topH;
          const botH = ch - topH;
          const gameW = Math.min(vw, vh * 0.87);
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
    for (const chunk of chunks) {
      if (rel >= chunk[0].start && rel <= chunk[chunk.length - 1].end + 0.15) {
        activeChunk = chunk;
        const found = chunk.findIndex((w) => rel >= w.start && rel <= w.end + 0.08);
        activeIdx = found >= 0 ? found : chunk.length - 1;
        break;
      }
      if (rel > chunk[chunk.length - 1].end) {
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
        return `<span class="${cls}" style="color:${color};">${text}</span>`;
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

  function switchTab(tabName) {
    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-pane").forEach((p) => {
      p.classList.toggle("active", p.id === `pane-${tabName}`);
    });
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
        patchActiveClip({ layout: btn.dataset.layout }, `Switched framing to ${btn.dataset.layout}`);
      });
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
        const updated = await api(
          `/api/projects/${state.project.source.project_id}/clips/${clip.id}/regenerate-copy`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              tone: state.activeTone,
              custom_angle: $("custom-angle-input").value.trim() || null,
            }),
          }
        );
        replaceClipInState(updated);
        populateCopyTab(updated);
        toast("Generated fresh viral title & caption pack", "ok");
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
      const fb = $("publish-feedback");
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
      }
    });
    $("btn-pub-ig").addEventListener("click", async () => {
      const clip = activeClip();
      if (!clip) return;
      const fb = $("publish-feedback");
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
      }
    });

    // Modals
    $("btn-open-ingest").addEventListener("click", () => $("modal-ingest").classList.remove("hidden"));
    $("close-ingest").addEventListener("click", () => $("modal-ingest").classList.add("hidden"));
    $("btn-open-settings").addEventListener("click", () => $("modal-settings").classList.remove("hidden"));
    $("close-settings").addEventListener("click", () => $("modal-settings").classList.add("hidden"));

    // Ingest URL
    $("btn-ingest-url").addEventListener("click", async () => {
      const url = $("ingest-url-input").value.trim();
      const status = $("ingest-status");
      if (!url) {
        status.className = "ingest-status error";
        status.textContent = "Please paste a valid Twitch, YouTube, or Kick URL.";
        return;
      }
      status.className = "ingest-status";
      status.textContent = "Downloading stream segment via yt-dlp & analyzing audio peaks...";
      try {
        const proj = await api("/api/ingest/url", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            url,
            streamer_name: $("ingest-streamer-input").value.trim() || null,
            clip_count: Number($("ingest-clip-count").value) || 4,
          }),
        });
        loadProject(proj);
        $("modal-ingest").classList.add("hidden");
        status.classList.add("hidden");
        toast("Stream clipped into ranked highlights!", "ok");
      } catch (err) {
        status.className = "ingest-status error";
        status.textContent = err.message;
      }
    });

    // Ingest Upload
    $("btn-ingest-upload").addEventListener("click", async () => {
      const file = $("ingest-file-input").files[0];
      const status = $("ingest-status");
      if (!file) {
        status.className = "ingest-status error";
        status.textContent = "Select a local video file first.";
        return;
      }
      status.className = "ingest-status";
      status.textContent = "Uploading video & running highlight detection...";
      const fd = new FormData();
      fd.append("file", file);
      fd.append("streamer_name", $("ingest-upload-streamer").value.trim() || "Featured Streamer");
      fd.append("clip_count", "4");
      try {
        const proj = await api("/api/ingest/upload", { method: "POST", body: fd });
        loadProject(proj);
        $("modal-ingest").classList.add("hidden");
        status.classList.add("hidden");
        toast("Uploaded video clipped successfully!", "ok");
      } catch (err) {
        status.className = "ingest-status error";
        status.textContent = err.message;
      }
    });

    // Load Demo
    $("btn-load-demo").addEventListener("click", async () => {
      try {
        const proj = await api("/api/ingest/demo", { method: "POST" });
        loadProject(proj);
        $("modal-ingest").classList.add("hidden");
        toast("Loaded built-in demo stream VOD", "ok");
      } catch (err) {
        toast(err.message);
      }
    });

    // Save API Settings
    $("btn-save-settings").addEventListener("click", async () => {
      const payload = {
        GEMINI_API_KEY: $("set-gemini").value.trim() || "__KEEP__",
        OPENAI_API_KEY: $("set-openai").value.trim() || "__KEEP__",
        YOUTUBE_CLIENT_ID: $("set-yt-id").value.trim() || "__KEEP__",
        YOUTUBE_CLIENT_SECRET: $("set-yt-secret").value.trim() || "__KEEP__",
        YOUTUBE_REFRESH_TOKEN: $("set-yt-refresh").value.trim() || "__KEEP__",
        INSTAGRAM_ACCESS_TOKEN: $("set-ig-token").value.trim() || "__KEEP__",
        INSTAGRAM_USER_ID: $("set-ig-user").value.trim() || "__KEEP__",
      };
      try {
        const resp = await api("/api/settings", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        state.settings = resp.settings;
        updateSettingsBadges();
        $("modal-settings").classList.add("hidden");
        toast("Settings saved locally to .env", "ok");
      } catch (err) {
        toast(err.message);
      }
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

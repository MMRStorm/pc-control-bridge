(() => {
  "use strict";

  // Remove startup ?token= from URL bar once cookie is set by server
  const urlParams = new URLSearchParams(window.location.search);
  if (urlParams.has("token")) {
    window.history.replaceState({}, document.title, window.location.pathname);
  }

  // ── State ────────────────────────────────────────────────────────────────
  const state = {
    monitors: [],
    selectedMonitorId: 1,
    hasAutoSelectedMonitor: false,
    vdd: null,
    fps: 12,
    quality: 75,
    showGrid: false,
    showCoords: true,
    clickMode: "left",
    safety: {
      paused: true,
      pause_reason: "",
      failsafe_enabled: true,
      corner_failsafe_enabled: true,
      hotkeys_registered: [],
    },
    hoverPos: null,       // { x, y } in native monitor physical pixels
    remoteCursor: null,   // { x, y } in virtual desktop physical pixels
    dragStart: null,      // { x, y } during interactive canvas drag
    dragCurrent: null,
    eventSource: null,
    cursorTimer: null,
  };

  // ── DOM References ───────────────────────────────────────────────────────
  const els = {
    authModal: document.getElementById("auth-modal"),
    authForm: document.getElementById("auth-form"),
    authTokenInput: document.getElementById("auth-token-input"),
    authError: document.getElementById("auth-error"),
    connDot: document.getElementById("conn-dot"),
    monitorSelect: document.getElementById("monitor-select"),
    refreshMonitorsBtn: document.getElementById("refresh-monitors-btn"),
    fpsSelect: document.getElementById("fps-select"),
    qualitySelect: document.getElementById("quality-select"),
    toggleGrid: document.getElementById("toggle-grid"),
    toggleCoords: document.getElementById("toggle-coords"),
    killSwitchBtn: document.getElementById("kill-switch-btn"),
    ksLabel: document.getElementById("ks-label"),
    ksSublabel: document.getElementById("ks-sublabel"),
    pausedBanner: document.getElementById("paused-banner"),
    pausedBannerText: document.getElementById("paused-banner-text"),
    bannerResumeBtn: document.getElementById("banner-resume-btn"),
    stageMedia: document.getElementById("stage-media"),
    streamImg: document.getElementById("screen-stream"),
    overlayCanvas: document.getElementById("overlay-canvas"),
    streamPlaceholder: document.getElementById("stream-placeholder"),
    snapshotBtn: document.getElementById("snapshot-btn"),
    hoverCoords: document.getElementById("hover-coords"),
    lastCoords: document.getElementById("last-coords"),
    monitorMeta: document.getElementById("monitor-meta"),
    remoteCursor: document.getElementById("remote-cursor"),
    mouseX: document.getElementById("mouse-x"),
    mouseY: document.getElementById("mouse-y"),
    mouseHoldMs: document.getElementById("mouse-hold-ms"),
    btnMouseMove: document.getElementById("btn-mouse-move"),
    btnMouseLeft: document.getElementById("btn-mouse-left"),
    btnMouseRight: document.getElementById("btn-mouse-right"),
    btnMouseDouble: document.getElementById("btn-mouse-double"),
    dragX1: document.getElementById("drag-x1"),
    dragY1: document.getElementById("drag-y1"),
    dragX2: document.getElementById("drag-x2"),
    dragY2: document.getElementById("drag-y2"),
    btnMouseDrag: document.getElementById("btn-mouse-drag"),
    scrollAmount: document.getElementById("scroll-amount"),
    btnScrollUp: document.getElementById("btn-scroll-up"),
    btnScrollDown: document.getElementById("btn-scroll-down"),
    typeTextInput: document.getElementById("type-text-input"),
    btnTypeText: document.getElementById("btn-type-text"),
    btnTypeEnter: document.getElementById("btn-type-enter"),
    btnTypeClear: document.getElementById("btn-type-clear"),
    hotkeyInput: document.getElementById("hotkey-input"),
    keyHoldMs: document.getElementById("key-hold-ms"),
    btnSendHotkey: document.getElementById("btn-send-hotkey"),
    hotkeysBadge: document.getElementById("hotkeys-badge"),
    vddBadge: document.getElementById("vdd-badge"),
    vddSummary: document.getElementById("vdd-summary"),
    btnSelectVdd: document.getElementById("btn-select-vdd"),
    vddControlRow: document.getElementById("vdd-control-row"),
    btnVddToggle: document.getElementById("btn-vdd-toggle"),
    vddResSelect: document.getElementById("vdd-res-select"),
    btnVddRes: document.getElementById("btn-vdd-res"),
    toggleFailsafe: document.getElementById("toggle-failsafe"),
    toggleCornerFailsafe: document.getElementById("toggle-corner-failsafe"),
    toggleMonitorLock: document.getElementById("toggle-monitor-lock"),
    toggleTurbo: document.getElementById("toggle-turbo"),
    selectActionBackend: document.getElementById("select-action-backend"),
    toggleOverlay: document.getElementById("toggle-overlay"),
    togglePrivacyShield: document.getElementById("toggle-privacy-shield"),
    toggleClipboard: document.getElementById("toggle-clipboard"),
    lockBadge: document.getElementById("lock-badge"),
    windowsDetails: document.getElementById("windows-details"),
    launchAppInput: document.getElementById("launch-app-input"),
    btnLaunchApp: document.getElementById("btn-launch-app"),
    btnRefreshWindows: document.getElementById("btn-refresh-windows"),
    windowsList: document.getElementById("windows-list"),
    rulesDetails: document.getElementById("rules-details"),
    rulesBadge: document.getElementById("rules-badge"),
    rulesList: document.getElementById("rules-list"),
    btnRulesRefresh: document.getElementById("btn-rules-refresh"),
    btnRulesReset: document.getElementById("btn-rules-reset"),
    ruleTitleInput: document.getElementById("rule-title-input"),
    ruleTextInput: document.getElementById("rule-text-input"),
    btnRuleAdd: document.getElementById("btn-rule-add"),
    actionLog: document.getElementById("action-log"),
    clearLogsBtn: document.getElementById("clear-logs-btn"),
    toast: document.getElementById("toast"),
  };

  let toastTimer = null;
  function showToast(message, isError = false) {
    els.toast.textContent = message;
    els.toast.classList.toggle("error", isError);
    els.toast.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => els.toast.classList.add("hidden"), 2800);
  }

  function getSelectedMonitor() {
    return state.monitors.find((m) => m.id === state.selectedMonitorId) || state.monitors[0] || null;
  }

  // ── API Helper ───────────────────────────────────────────────────────────
  async function api(path, options = {}) {
    const resp = await fetch(path, {
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        ...(options.headers || {}),
      },
      ...options,
    });

    if (resp.status === 401) {
      showAuthModal();
      throw new Error("Session authentication required");
    }

    const contentType = resp.headers.get("content-type") || "";
    const data = contentType.includes("application/json") ? await resp.json() : await resp.text();

    if (!resp.ok) {
      const detail = typeof data === "object" && data.detail ? data.detail : `HTTP ${resp.status}`;
      showToast(detail, true);
      throw new Error(detail);
    }
    return data;
  }

  function showAuthModal() {
    els.authModal.classList.remove("hidden");
    els.authTokenInput.focus();
  }

  function hideAuthModal() {
    els.authModal.classList.add("hidden");
    els.authError.classList.add("hidden");
  }

  // ── Safety UI Sync ───────────────────────────────────────────────────────
  function renderSafety(safety) {
    state.safety = safety;
    const paused = Boolean(safety.paused);

    els.killSwitchBtn.classList.toggle("is-paused", paused);
    els.killSwitchBtn.classList.toggle("is-active", !paused);
    els.killSwitchBtn.setAttribute("aria-pressed", String(paused));

    if (paused) {
      els.ksLabel.textContent = "PAUSED — CLICK TO RESUME";
      els.ksSublabel.textContent = safety.pause_reason || "Input blocked (Safe Mode)";
      els.pausedBanner.classList.remove("hidden");
      els.pausedBannerText.textContent = `Control PAUSED — ${safety.pause_reason || "all mouse & keyboard input is blocked."}`;
    } else {
      els.ksLabel.textContent = "STOP / PAUSE CONTROL";
      const hkText = safety.hotkeys_registered?.length
        ? safety.hotkeys_registered.join(" / ")
        : "Ctrl+Alt+F12 / Pause";
      els.ksSublabel.textContent = `ACTIVE · Emergency Stop: ${hkText}`;
      els.pausedBanner.classList.add("hidden");
    }

    if (safety.hotkeys_registered?.length) {
      els.hotkeysBadge.textContent = safety.hotkeys_registered.join(" · ");
    }
    els.toggleFailsafe.checked = Boolean(safety.failsafe_enabled);
    els.toggleCornerFailsafe.checked = Boolean(safety.corner_failsafe_enabled);
    els.toggleClipboard.checked = Boolean(safety.clipboard_enabled);
    if (els.toggleOverlay) els.toggleOverlay.checked = Boolean(safety.overlay_enabled);
    if (els.toggleTurbo) els.toggleTurbo.checked = Boolean(safety.turbo_mode);
    if (els.selectActionBackend) els.selectActionBackend.value = safety.action_backend || "auto";
    if (els.togglePrivacyShield) els.togglePrivacyShield.checked = safety.privacy_shield_enabled !== false;
    const lockedId = safety.locked_monitor_id ?? null;
    els.toggleMonitorLock.checked = lockedId !== null;
    els.lockBadge.textContent = lockedId !== null ? `#${lockedId}` : "Off";
  }

  async function toggleKillSwitch() {
    if (state.safety.paused) {
      const s = await api("/api/safety/resume", { method: "POST" });
      renderSafety(s);
      showToast("Control ACTIVE — input unlocked");
    } else {
      const s = await api("/api/safety/pause?reason=" + encodeURIComponent("Paused via UI Kill Switch"), {
        method: "POST",
      });
      renderSafety(s);
      showToast("Control PAUSED — all input blocked");
    }
  }

  // ── Monitors & Video Stream ──────────────────────────────────────────────
  async function loadMonitors() {
    const data = await api("/api/monitors");
    state.monitors = data.monitors || [];

    els.monitorSelect.replaceChildren();
    for (const m of state.monitors) {
      const opt = document.createElement("option");
      opt.value = String(m.id);
      const vtag = m.is_virtual ? " [Virtual]" : "";
      opt.textContent = `${m.name}${vtag} (${m.width}×${m.height} · ${m.scale_percent}% DPI)`;
      els.monitorSelect.appendChild(opt);
    }

    // On initial load, automatically prefer a dedicated Virtual Display if present (avoids mirror loops)
    if (!state.hasAutoSelectedMonitor && state.monitors.length > 1) {
      const virtualMon = state.monitors.find((m) => m.is_virtual && !m.is_primary) || state.monitors.find((m) => m.is_virtual);
      if (virtualMon) {
        state.selectedMonitorId = virtualMon.id;
      }
    }
    state.hasAutoSelectedMonitor = true;

    if (!state.monitors.some((m) => m.id === state.selectedMonitorId) && state.monitors.length > 0) {
      state.selectedMonitorId = state.monitors[0].id;
    }

    els.monitorSelect.value = String(state.selectedMonitorId);
    updateMonitorMeta();
    restartStream();
  }

  async function loadVddStatus() {
    try {
      const vdd = await api("/api/vdd");
      state.vdd = vdd;
      els.vddBadge.className = "vdd-badge";
      const primary = vdd.primary_device || vdd.devices?.[0] || null;
      const activeId = vdd.active_virtual_monitor_ids?.[0] || null;

      if (activeId) {
        els.vddBadge.classList.add("vdd-active");
        els.vddBadge.textContent = `Active (#${activeId})`;
        const devName = primary?.friendly_name || "Virtual Display";
        els.vddSummary.textContent = `${devName} ready — dedicated screen active.`;
        els.btnSelectVdd.classList.remove("hidden");
        els.btnSelectVdd.dataset.monitorId = String(activeId);
      } else if (vdd.installed && !vdd.enabled) {
        els.vddBadge.classList.add("vdd-disabled");
        els.vddBadge.textContent = "Installed (Off)";
        els.vddSummary.textContent = `${primary?.friendly_name || "VDD"} is disabled.`;
        els.btnSelectVdd.classList.add("hidden");
      } else if (vdd.installed && vdd.enabled) {
        els.vddBadge.classList.add("vdd-disabled");
        els.vddBadge.textContent = "Enabled (No display)";
        els.vddSummary.textContent = "Set Windows Display Settings to 'Extend these displays'.";
        els.btnSelectVdd.classList.add("hidden");
      } else {
        els.vddBadge.classList.add("vdd-none");
        els.vddBadge.textContent = "Optional";
        els.vddSummary.textContent = "No virtual display installed (physical monitors work as-is).";
        els.btnSelectVdd.classList.add("hidden");
      }

      if (primary) {
        els.vddControlRow.classList.remove("hidden");
        els.btnVddToggle.textContent = primary.enabled ? "Disable Virtual Screen" : "Enable Virtual Screen";
        const resList = vdd.virtual_resolutions || [];
        if (activeId && resList.length > 0) {
          els.vddResSelect.replaceChildren();
          for (const r of resList) {
            const opt = document.createElement("option");
            opt.value = r;
            opt.textContent = r;
            els.vddResSelect.appendChild(opt);
          }
          const activeMon = state.monitors.find((m) => m.id === activeId);
          const cur = activeMon ? `${activeMon.width}x${activeMon.height}` : "";
          if (cur && resList.includes(cur)) els.vddResSelect.value = cur;
          els.vddResSelect.classList.remove("hidden");
          els.btnVddRes.classList.remove("hidden");
        } else {
          els.vddResSelect.classList.add("hidden");
          els.btnVddRes.classList.add("hidden");
        }
      } else {
        els.vddControlRow.classList.add("hidden");
      }
    } catch {
      els.vddBadge.className = "vdd-badge vdd-none";
      els.vddBadge.textContent = "Optional";
      els.vddControlRow.classList.add("hidden");
    }
  }

  function updateMonitorMeta() {
    const mon = getSelectedMonitor();
    if (!mon) {
      els.monitorMeta.textContent = "—";
      return;
    }
    els.monitorMeta.textContent = `#${mon.id} ${mon.width}×${mon.height} (${mon.scale_percent}% DPI, offset ${mon.left},${mon.top})`;
    els.mouseX.max = String(mon.width - 1);
    els.mouseY.max = String(mon.height - 1);
    els.dragX1.max = String(mon.width - 1);
    els.dragY1.max = String(mon.height - 1);
    els.dragX2.max = String(mon.width - 1);
    els.dragY2.max = String(mon.height - 1);
    drawOverlay();
  }

  function restartStream() {
    const mon = getSelectedMonitor();
    if (!mon) return;
    els.streamPlaceholder.classList.remove("hidden");
    const ts = Date.now();
    els.streamImg.src = `/api/stream?monitor_id=${mon.id}&fps=${state.fps}&quality=${state.quality}&_=${ts}`;
  }

  els.streamImg.addEventListener("load", () => {
    els.streamPlaceholder.classList.add("hidden");
    syncCanvasSize();
  });

  // ── Exact Coordinate Mapping & Canvas Overlay ────────────────────────────
  function clientToMonitorCoords(clientX, clientY) {
    const mon = getSelectedMonitor();
    if (!mon) return null;
    const rect = els.streamImg.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;

    const relX = (clientX - rect.left) / rect.width;
    const relY = (clientY - rect.top) / rect.height;
    if (relX < 0 || relX > 1 || relY < 0 || relY > 1) return null;

    const x = Math.min(mon.width - 1, Math.max(0, Math.floor(relX * mon.width)));
    const y = Math.min(mon.height - 1, Math.max(0, Math.floor(relY * mon.height)));
    return { x, y };
  }

  function syncCanvasSize() {
    const rect = els.streamImg.getBoundingClientRect();
    const w = Math.max(1, Math.round(rect.width));
    const h = Math.max(1, Math.round(rect.height));
    if (els.overlayCanvas.width !== w || els.overlayCanvas.height !== h) {
      els.overlayCanvas.width = w;
      els.overlayCanvas.height = h;
    }
    drawOverlay();
  }

  const resizeObserver = new ResizeObserver(() => syncCanvasSize());
  resizeObserver.observe(els.streamImg);

  function drawOverlay() {
    const canvas = els.overlayCanvas;
    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);

    const mon = getSelectedMonitor();
    if (!mon || w <= 1 || h <= 1) return;

    const sx = w / mon.width;
    const sy = h / mon.height;

    // 1. Optional Coordinate Grid
    if (state.showGrid) {
      const step = mon.width >= 2400 ? 300 : 200;
      ctx.save();
      ctx.strokeStyle = "rgba(56, 189, 248, 0.42)";
      ctx.lineWidth = 1;
      ctx.font = "10px ui-monospace, Consolas, monospace";

      for (let x = step; x < mon.width; x += step) {
        const px = Math.round(x * sx) + 0.5;
        ctx.beginPath();
        ctx.moveTo(px, 0);
        ctx.lineTo(px, h);
        ctx.stroke();

        ctx.fillStyle = "rgba(15, 23, 42, 0.78)";
        ctx.fillRect(px + 2, 2, 34, 14);
        ctx.fillStyle = "#e2e8f0";
        ctx.fillText(String(x), px + 5, 12);
      }

      for (let y = step; y < mon.height; y += step) {
        const py = Math.round(y * sy) + 0.5;
        ctx.beginPath();
        ctx.moveTo(0, py);
        ctx.lineTo(w, py);
        ctx.stroke();

        ctx.fillStyle = "rgba(15, 23, 42, 0.78)";
        ctx.fillRect(2, py + 2, 34, 14);
        ctx.fillStyle = "#e2e8f0";
        ctx.fillText(String(y), 5, py + 12);
      }
      ctx.restore();
    }

    // 2. Real OS Cursor projection on this monitor
    if (state.remoteCursor) {
      const lx = state.remoteCursor.x - mon.left;
      const ly = state.remoteCursor.y - mon.top;
      if (lx >= 0 && lx < mon.width && ly >= 0 && ly < mon.height) {
        const cx = lx * sx;
        const cy = ly * sy;
        ctx.save();
        ctx.strokeStyle = "#10b981";
        ctx.fillStyle = "rgba(16, 185, 129, 0.25)";
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.arc(cx, cy, 6, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
        ctx.restore();
      }
    }

    // 3. Active Drag Preview Line
    if (state.dragStart && state.dragCurrent) {
      const x1 = state.dragStart.x * sx;
      const y1 = state.dragStart.y * sy;
      const x2 = state.dragCurrent.x * sx;
      const y2 = state.dragCurrent.y * sy;
      ctx.save();
      ctx.strokeStyle = "#f59e0b";
      ctx.lineWidth = 2;
      ctx.setLineDash([5, 4]);
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
      ctx.fillStyle = "#f59e0b";
      ctx.beginPath();
      ctx.arc(x1, y1, 4, 0, Math.PI * 2);
      ctx.arc(x2, y2, 4, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }

    // 4. Hover Crosshair + Coordinate Pill
    if (state.showCoords && state.hoverPos) {
      const px = Math.round(state.hoverPos.x * sx) + 0.5;
      const py = Math.round(state.hoverPos.y * sy) + 0.5;
      ctx.save();
      ctx.strokeStyle = "rgba(56, 189, 248, 0.7)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(px, 0);
      ctx.lineTo(px, h);
      ctx.moveTo(0, py);
      ctx.lineTo(w, py);
      ctx.stroke();

      const label = `(${state.hoverPos.x}, ${state.hoverPos.y})`;
      ctx.font = "bold 11px ui-monospace, Consolas, monospace";
      const tw = ctx.measureText(label).width + 12;
      const bx = px + 10 + tw > w ? px - tw - 10 : px + 10;
      const by = py - 24 < 4 ? py + 10 : py - 24;

      ctx.fillStyle = "rgba(15, 23, 42, 0.88)";
      ctx.strokeStyle = "#38bdf8";
      ctx.fillRect(bx, by, tw, 20);
      ctx.strokeRect(bx, by, tw, 20);
      ctx.fillStyle = "#f8fafc";
      ctx.fillText(label, bx + 6, by + 14);
      ctx.restore();
    }
  }

  // ── Preview Mouse Events ─────────────────────────────────────────────────
  function populateCoords(pos) {
    els.mouseX.value = String(pos.x);
    els.mouseY.value = String(pos.y);
    els.lastCoords.textContent = `(${pos.x}, ${pos.y})`;
  }

  els.stageMedia.addEventListener("mousemove", (e) => {
    const pos = clientToMonitorCoords(e.clientX, e.clientY);
    state.hoverPos = pos;
    els.hoverCoords.textContent = pos ? `(${pos.x}, ${pos.y})` : "—";
    if (state.dragStart && pos) {
      state.dragCurrent = pos;
    }
    drawOverlay();
  });

  els.stageMedia.addEventListener("mouseleave", () => {
    state.hoverPos = null;
    els.hoverCoords.textContent = "—";
    drawOverlay();
  });

  const readMouseHoldMs = () => Math.min(10000, Math.max(0, parseInt(els.mouseHoldMs.value, 10) || 15));
  const readKeyHoldMs = () => Math.min(10000, Math.max(0, parseInt(els.keyHoldMs.value, 10) || 20));

  els.stageMedia.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    const pos = clientToMonitorCoords(e.clientX, e.clientY);
    if (!pos) return;
    populateCoords(pos);
    api("/api/mouse/click", {
      method: "POST",
      body: JSON.stringify({
        monitor_id: state.selectedMonitorId,
        x: pos.x,
        y: pos.y,
        button: "right",
        clicks: 1,
        hold_ms: readMouseHoldMs(),
      }),
    }).catch(() => {});
  });

  els.stageMedia.addEventListener("mousedown", (e) => {
    if (e.button !== 0) return;
    const pos = clientToMonitorCoords(e.clientX, e.clientY);
    if (!pos) return;
    state.dragStart = pos;
    state.dragCurrent = pos;
    drawOverlay();
  });

  window.addEventListener("mouseup", (e) => {
    if (!state.dragStart) return;
    const start = state.dragStart;
    const end = clientToMonitorCoords(e.clientX, e.clientY) || state.dragCurrent || start;
    state.dragStart = null;
    state.dragCurrent = null;
    drawOverlay();

    const dist = Math.hypot(end.x - start.x, end.y - start.y);
    populateCoords(end);

    if (state.clickMode === "drag" || (state.clickMode === "left" && dist >= 12)) {
      els.dragX1.value = String(start.x);
      els.dragY1.value = String(start.y);
      els.dragX2.value = String(end.x);
      els.dragY2.value = String(end.y);
      api("/api/mouse/drag", {
        method: "POST",
        body: JSON.stringify({
          monitor_id: state.selectedMonitorId,
          start_x: start.x,
          start_y: start.y,
          end_x: end.x,
          end_y: end.y,
          button: "left",
          duration_ms: 250,
        }),
      }).catch(() => {});
      return;
    }

    if (state.clickMode === "move") {
      api("/api/mouse/move", {
        method: "POST",
        body: JSON.stringify({ monitor_id: state.selectedMonitorId, x: end.x, y: end.y }),
      }).catch(() => {});
    } else if (state.clickMode === "right") {
      api("/api/mouse/click", {
        method: "POST",
        body: JSON.stringify({ monitor_id: state.selectedMonitorId, x: end.x, y: end.y, button: "right", clicks: 1, hold_ms: readMouseHoldMs() }),
      }).catch(() => {});
    } else if (state.clickMode === "double") {
      api("/api/mouse/click", {
        method: "POST",
        body: JSON.stringify({ monitor_id: state.selectedMonitorId, x: end.x, y: end.y, button: "left", clicks: 2, hold_ms: readMouseHoldMs() }),
      }).catch(() => {});
    } else {
      api("/api/mouse/click", {
        method: "POST",
        body: JSON.stringify({ monitor_id: state.selectedMonitorId, x: end.x, y: end.y, button: "left", clicks: 1, hold_ms: readMouseHoldMs() }),
      }).catch(() => {});
    }
  });

  els.stageMedia.addEventListener("dblclick", (e) => {
    e.preventDefault();
    if (state.clickMode !== "left") return;
    const pos = clientToMonitorCoords(e.clientX, e.clientY);
    if (!pos) return;
    api("/api/mouse/click", {
      method: "POST",
      body: JSON.stringify({ monitor_id: state.selectedMonitorId, x: pos.x, y: pos.y, button: "left", clicks: 2 }),
    }).catch(() => {});
  });

  let wheelThrottle = 0;
  els.stageMedia.addEventListener(
    "wheel",
    (e) => {
      e.preventDefault();
      const now = Date.now();
      if (now - wheelThrottle < 90) return;
      wheelThrottle = now;
      const pos = clientToMonitorCoords(e.clientX, e.clientY);
      const deltaY = e.deltaY < 0 ? 3 : -3;
      api("/api/mouse/scroll", {
        method: "POST",
        body: JSON.stringify({
          monitor_id: state.selectedMonitorId,
          x: pos ? pos.x : null,
          y: pos ? pos.y : null,
          delta_y: deltaY,
          delta_x: 0,
        }),
      }).catch(() => {});
    },
    { passive: false }
  );

  // ── Live Action Log & SSE ────────────────────────────────────────────────
  function appendLogItem(entry) {
    const row = document.createElement("div");
    row.className = `log-item cat-${entry.category} status-${entry.status}`;

    const timeSpan = document.createElement("span");
    timeSpan.className = "log-time";
    timeSpan.textContent = entry.timestamp;

    const catSpan = document.createElement("span");
    catSpan.className = "log-cat";
    catSpan.textContent = entry.category;

    const detailsSpan = document.createElement("span");
    detailsSpan.className = "log-details";
    detailsSpan.textContent = entry.details;

    row.append(timeSpan, catSpan, detailsSpan);
    els.actionLog.appendChild(row);
    while (els.actionLog.children.length > 200) {
      els.actionLog.removeChild(els.actionLog.firstChild);
    }
    els.actionLog.scrollTop = els.actionLog.scrollHeight;
  }

  function connectEvents() {
    if (state.eventSource) {
      state.eventSource.close();
    }
    const es = new EventSource("/api/events");
    state.eventSource = es;

    es.onopen = () => {
      els.connDot.classList.add("connected");
    };

    es.onerror = () => {
      els.connDot.classList.remove("connected");
    };

    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "init") {
          renderSafety(msg.data.safety);
          els.actionLog.replaceChildren();
          for (const entry of msg.data.logs || []) {
            appendLogItem(entry);
          }
        } else if (msg.type === "safety") {
          renderSafety(msg.data);
        } else if (msg.type === "log") {
          appendLogItem(msg.data);
        } else if (msg.type === "logs_cleared") {
          els.actionLog.replaceChildren();
        }
      } catch {
        // Ignore malformed heartbeat
      }
    };
  }

  async function pollCursor() {
    try {
      const data = await api("/api/status");
      if (data.cursor) {
        state.remoteCursor = data.cursor;
        els.remoteCursor.textContent = `(${data.cursor.x}, ${data.cursor.y})`;
        drawOverlay();
      }
    } catch {
      // Handled by api()
    }
  }

  // ── UI Event Bindings ────────────────────────────────────────────────────
  els.authForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const token = els.authTokenInput.value.trim();
    if (!token) return;
    try {
      await fetch("/api/auth/login", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      }).then(async (r) => {
        if (!r.ok) {
          const err = await r.json().catch(() => ({}));
          throw new Error(err.detail || "Invalid token");
        }
      });
      els.authTokenInput.value = "";
      hideAuthModal();
      await bootstrapAuthenticated();
    } catch (err) {
      els.authError.textContent = err.message;
      els.authError.classList.remove("hidden");
    }
  });

  els.monitorSelect.addEventListener("change", () => {
    state.selectedMonitorId = Number(els.monitorSelect.value);
    updateMonitorMeta();
    restartStream();
  });

  els.refreshMonitorsBtn.addEventListener("click", () => {
    Promise.all([loadMonitors(), loadVddStatus()])
      .then(() => showToast("Monitors & Virtual Display refreshed"))
      .catch(() => {});
  });

  els.btnSelectVdd.addEventListener("click", () => {
    const vid = Number(els.btnSelectVdd.dataset.monitorId);
    if (!vid) return;
    state.selectedMonitorId = vid;
    els.monitorSelect.value = String(vid);
    updateMonitorMeta();
    restartStream();
    showToast(`Switched to Virtual Display #${vid}`);
  });

  els.btnVddToggle.addEventListener("click", async () => {
    const primary = state.vdd?.primary_device || state.vdd?.devices?.[0];
    if (!primary) return;
    const nextEnabled = !primary.enabled;
    els.btnVddToggle.disabled = true;
    showToast(nextEnabled ? "Enabling Virtual Screen (approve UAC)…" : "Disabling Virtual Screen (approve UAC)…");
    try {
      await api("/api/vdd/toggle", {
        method: "POST",
        body: JSON.stringify({ enabled: nextEnabled, instance_id: primary.instance_id }),
      });
      await loadMonitors();
      await loadVddStatus();
      showToast(nextEnabled ? "Virtual Screen enabled" : "Virtual Screen disabled");
    } catch {
      // Handled by api()
    } finally {
      els.btnVddToggle.disabled = false;
    }
  });

  els.btnVddRes.addEventListener("click", async () => {
    const activeId = state.vdd?.active_virtual_monitor_ids?.[0];
    const val = els.vddResSelect.value;
    if (!activeId || !val.includes("x")) return;
    const [wStr, hStr] = val.split("x");
    const width = parseInt(wStr, 10);
    const height = parseInt(hStr, 10);
    if (!width || !height) return;
    try {
      await api("/api/vdd/resolution", {
        method: "POST",
        body: JSON.stringify({ monitor_id: activeId, width, height }),
      });
      await loadMonitors();
      await loadVddStatus();
      showToast(`Virtual Monitor #${activeId} set to ${width}×${height}`);
    } catch {
      // Handled by api()
    }
  });

  els.fpsSelect.addEventListener("change", () => {
    state.fps = Number(els.fpsSelect.value);
    restartStream();
  });

  els.qualitySelect.addEventListener("change", () => {
    state.quality = Number(els.qualitySelect.value);
    restartStream();
  });

  els.toggleGrid.addEventListener("change", () => {
    state.showGrid = els.toggleGrid.checked;
    drawOverlay();
  });

  els.toggleCoords.addEventListener("change", () => {
    state.showCoords = els.toggleCoords.checked;
    drawOverlay();
  });

  els.killSwitchBtn.addEventListener("click", () => toggleKillSwitch().catch(() => {}));
  els.bannerResumeBtn.addEventListener("click", () => toggleKillSwitch().catch(() => {}));

  els.snapshotBtn.addEventListener("click", () => {
    const grid = state.showGrid ? "true" : "false";
    window.open(`/api/screenshot?monitor_id=${state.selectedMonitorId}&format=png&grid=${grid}`, "_blank", "noopener");
  });

  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".mode-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.clickMode = btn.dataset.mode;
    });
  });

  // Explicit Mouse buttons
  const readXY = () => ({
    monitor_id: state.selectedMonitorId,
    x: Math.max(0, parseInt(els.mouseX.value, 10) || 0),
    y: Math.max(0, parseInt(els.mouseY.value, 10) || 0),
  });

  els.btnMouseMove.addEventListener("click", () => {
    api("/api/mouse/move", { method: "POST", body: JSON.stringify(readXY()) }).catch(() => {});
  });
  els.btnMouseLeft.addEventListener("click", () => {
    api("/api/mouse/click", { method: "POST", body: JSON.stringify({ ...readXY(), button: "left", clicks: 1, hold_ms: readMouseHoldMs() }) }).catch(() => {});
  });
  els.btnMouseRight.addEventListener("click", () => {
    api("/api/mouse/click", { method: "POST", body: JSON.stringify({ ...readXY(), button: "right", clicks: 1, hold_ms: readMouseHoldMs() }) }).catch(() => {});
  });
  els.btnMouseDouble.addEventListener("click", () => {
    api("/api/mouse/click", { method: "POST", body: JSON.stringify({ ...readXY(), button: "left", clicks: 2, hold_ms: readMouseHoldMs() }) }).catch(() => {});
  });

  els.btnMouseDrag.addEventListener("click", () => {
    api("/api/mouse/drag", {
      method: "POST",
      body: JSON.stringify({
        monitor_id: state.selectedMonitorId,
        start_x: parseInt(els.dragX1.value, 10) || 0,
        start_y: parseInt(els.dragY1.value, 10) || 0,
        end_x: parseInt(els.dragX2.value, 10) || 0,
        end_y: parseInt(els.dragY2.value, 10) || 0,
        button: "left",
        duration_ms: 250,
      }),
    }).catch(() => {});
  });

  els.btnScrollUp.addEventListener("click", () => {
    const amt = Math.max(1, parseInt(els.scrollAmount.value, 10) || 3);
    api("/api/mouse/scroll", { method: "POST", body: JSON.stringify({ monitor_id: state.selectedMonitorId, delta_y: amt }) }).catch(() => {});
  });
  els.btnScrollDown.addEventListener("click", () => {
    const amt = Math.max(1, parseInt(els.scrollAmount.value, 10) || 3);
    api("/api/mouse/scroll", { method: "POST", body: JSON.stringify({ monitor_id: state.selectedMonitorId, delta_y: -amt }) }).catch(() => {});
  });

  // Explicit Keyboard buttons
  async function sendTypedText(pressEnter) {
    const text = els.typeTextInput.value;
    if (!text) return;
    await api("/api/keyboard/type", {
      method: "POST",
      body: JSON.stringify({ text, interval_ms: 8, press_enter: pressEnter }),
    });
  }

  els.btnTypeText.addEventListener("click", () => sendTypedText(false).catch(() => {}));
  els.btnTypeEnter.addEventListener("click", () => sendTypedText(true).catch(() => {}));
  els.btnTypeClear.addEventListener("click", () => {
    els.typeTextInput.value = "";
    els.typeTextInput.focus();
  });

  function sendHotkeyCombo(comboStr) {
    const keys = comboStr
      .split("+")
      .map((k) => k.trim().toLowerCase())
      .filter(Boolean);
    if (!keys.length) return;
    api("/api/keyboard/hotkey", {
      method: "POST",
      body: JSON.stringify({ keys, hold_ms: readKeyHoldMs() }),
    }).catch(() => {});
  }

  document.querySelectorAll("[data-hotkey]").forEach((btn) => {
    btn.addEventListener("click", () => sendHotkeyCombo(btn.dataset.hotkey));
  });

  els.btnSendHotkey.addEventListener("click", () => sendHotkeyCombo(els.hotkeyInput.value));
  els.hotkeyInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      sendHotkeyCombo(els.hotkeyInput.value);
    }
  });

  // Safety toggles
  els.toggleFailsafe.addEventListener("change", () => {
    api("/api/safety/config", {
      method: "POST",
      body: JSON.stringify({ failsafe_enabled: els.toggleFailsafe.checked }),
    }).catch(() => {});
  });
  els.toggleCornerFailsafe.addEventListener("change", () => {
    api("/api/safety/config", {
      method: "POST",
      body: JSON.stringify({ corner_failsafe_enabled: els.toggleCornerFailsafe.checked }),
    }).catch(() => {});
  });
  els.toggleMonitorLock.addEventListener("change", () => {
    const target = els.toggleMonitorLock.checked ? state.selectedMonitorId : 0;
    api("/api/safety/config", {
      method: "POST",
      body: JSON.stringify({ locked_monitor_id: target }),
    })
      .then(() => showToast(target > 0 ? `Agent locked to Monitor #${target}` : "Monitor lock off"))
      .catch(() => {});
  });
  els.toggleClipboard.addEventListener("change", () => {
    api("/api/safety/config", {
      method: "POST",
      body: JSON.stringify({ clipboard_enabled: els.toggleClipboard.checked }),
    }).catch(() => {});
  });
  if (els.toggleOverlay) {
    els.toggleOverlay.addEventListener("change", () => {
      api("/api/safety/config", {
        method: "POST",
        body: JSON.stringify({ overlay_enabled: els.toggleOverlay.checked }),
      }).catch(() => {});
    });
  }
  if (els.toggleTurbo) {
    els.toggleTurbo.addEventListener("change", () => {
      api("/api/safety/config", {
        method: "POST",
        body: JSON.stringify({ turbo_mode: els.toggleTurbo.checked }),
      }).catch(() => {});
    });
  }
  if (els.selectActionBackend) {
    els.selectActionBackend.addEventListener("change", () => {
      api("/api/safety/config", {
        method: "POST",
        body: JSON.stringify({ action_backend: els.selectActionBackend.value }),
      }).catch(() => {});
    });
  }
  if (els.togglePrivacyShield) {
    els.togglePrivacyShield.addEventListener("change", () => {
      api("/api/safety/config", {
        method: "POST",
        body: JSON.stringify({ privacy_shield_enabled: els.togglePrivacyShield.checked }),
      }).catch(() => {});
    });
  }
  if (els.btnLaunchApp && els.launchAppInput) {
    els.btnLaunchApp.addEventListener("click", () => {
      const target = els.launchAppInput.value.trim();
      if (!target) return;
      api("/api/apps/launch", {
        method: "POST",
        body: JSON.stringify({ target, monitor_id: state.selectedMonitorId, maximize: true }),
      })
        .then(() => {
          els.launchAppInput.value = "";
          showToast(`Launched "${target}" → #${state.selectedMonitorId}`);
          refreshWindows();
        })
        .catch(() => {});
    });
  }

  async function refreshWindows() {
    try {
      const data = await api("/api/windows");
      els.windowsList.replaceChildren();
      for (const w of data.windows || []) {
        const row = document.createElement("div");
        row.style.display = "flex";
        row.style.justifyContent = "space-between";
        row.style.alignItems = "center";
        row.style.gap = "6px";
        row.style.padding = "3px 5px";
        const label = document.createElement("span");
        label.style.overflow = "hidden";
        label.style.textOverflow = "ellipsis";
        label.style.whiteSpace = "nowrap";
        label.textContent = `${w.title} [${w.monitor_id ? "#" + w.monitor_id : "min"}]`;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn btn-primary btn-xs";
        btn.textContent = `→ #${state.selectedMonitorId}`;
        btn.addEventListener("click", () => {
          api("/api/windows/move", {
            method: "POST",
            body: JSON.stringify({ hwnd: w.hwnd, monitor_id: state.selectedMonitorId, maximize: true }),
          })
            .then(() => showToast(`Moved window → #${state.selectedMonitorId}`))
            .catch(() => {});
        });
        row.append(label, btn);
        els.windowsList.appendChild(row);
      }
    } catch {
      // Handled by api()
    }
  }

  els.btnRefreshWindows.addEventListener("click", refreshWindows);
  els.windowsDetails.addEventListener("toggle", () => {
    if (els.windowsDetails.open) refreshWindows();
  });

  function renderWebRules(rules) {
    if (!els.rulesList || !els.rulesBadge) return;
    const active = rules.filter((r) => r.enabled).length;
    els.rulesBadge.textContent = `${active}/${rules.length}`;
    els.rulesList.replaceChildren();
    for (const r of rules) {
      const item = document.createElement("div");
      item.className = r.enabled ? "rule-item-web" : "rule-item-web is-disabled";

      const head = document.createElement("div");
      head.className = "rule-head-web";

      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = Boolean(r.enabled);
      cb.addEventListener("change", () => {
        api(`/api/rules/${encodeURIComponent(r.id)}`, {
          method: "PUT",
          body: JSON.stringify({ enabled: cb.checked }),
        })
          .then((d) => renderWebRules(d.rules || []))
          .catch(() => {});
      });

      const title = document.createElement("span");
      title.className = "rule-title-web";
      title.textContent = r.title;

      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "btn btn-ghost btn-xs";
      editBtn.textContent = "✎";
      editBtn.addEventListener("click", () => {
        const nextTitle = window.prompt("Edit rule title:", r.title);
        if (nextTitle === null || !nextTitle.trim()) return;
        const nextText = window.prompt("Edit rule instruction:", r.text);
        if (nextText === null || !nextText.trim()) return;
        api(`/api/rules/${encodeURIComponent(r.id)}`, {
          method: "PUT",
          body: JSON.stringify({ title: nextTitle.trim(), text: nextText.trim() }),
        })
          .then((d) => {
            renderWebRules(d.rules || []);
            showToast(`Updated "${nextTitle.trim()}"`);
          })
          .catch(() => {});
      });

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-ghost btn-xs";
      delBtn.textContent = "✕";
      delBtn.addEventListener("click", () => {
        api(`/api/rules/${encodeURIComponent(r.id)}`, { method: "DELETE" })
          .then((d) => renderWebRules(d.rules || []))
          .catch(() => {});
      });

      head.append(cb, title, editBtn, delBtn);

      const desc = document.createElement("div");
      desc.className = "rule-desc-web";
      desc.textContent = r.text;

      item.append(head, desc);
      els.rulesList.appendChild(item);
    }
  }

  async function loadRules() {
    try {
      const data = await api("/api/rules");
      renderWebRules(data.rules || []);
    } catch {
      // Handled by api()
    }
  }

  if (els.btnRulesRefresh) els.btnRulesRefresh.addEventListener("click", loadRules);
  if (els.rulesDetails) {
    els.rulesDetails.addEventListener("toggle", () => {
      if (els.rulesDetails.open) loadRules();
    });
  }
  if (els.btnRulesReset) {
    els.btnRulesReset.addEventListener("click", () => {
      api("/api/rules/reset", { method: "POST" })
        .then((d) => {
          renderWebRules(d.rules || []);
          showToast("Default rules restored");
        })
        .catch(() => {});
    });
  }
  if (els.btnRuleAdd && els.ruleTitleInput && els.ruleTextInput) {
    els.btnRuleAdd.addEventListener("click", () => {
      const title = els.ruleTitleInput.value.trim();
      const text = els.ruleTextInput.value.trim();
      if (!title || !text) return;
      api("/api/rules", {
        method: "POST",
        body: JSON.stringify({ title, text, enabled: true }),
      })
        .then((d) => {
          els.ruleTitleInput.value = "";
          els.ruleTextInput.value = "";
          renderWebRules(d.rules || []);
          showToast(`Added rule "${title}"`);
        })
        .catch(() => {});
    });
  }

  els.clearLogsBtn.addEventListener("click", () => {
    api("/api/logs", { method: "DELETE" }).catch(() => {});
  });

  // ── Bootstrap ────────────────────────────────────────────────────────────
  async function bootstrapAuthenticated() {
    await loadMonitors();
    loadVddStatus();
    loadRules();
    connectEvents();
    await pollCursor();
    clearInterval(state.cursorTimer);
    state.cursorTimer = setInterval(pollCursor, 700);
  }

  async function init() {
    try {
      const check = await fetch("/api/auth/check", { credentials: "same-origin" }).then((r) => r.json());
      if (!check.authenticated) {
        showAuthModal();
        return;
      }
      hideAuthModal();
      await bootstrapAuthenticated();
    } catch {
      showAuthModal();
    }
  }

  init();
})();

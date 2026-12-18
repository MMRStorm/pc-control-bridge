import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";

interface MonitorInfo {
  id: number;
  name: string;
  is_primary: boolean;
  is_virtual: boolean;
  left: number;
  top: number;
  width: number;
  height: number;
  dpi: number;
  scale_percent: number;
}

interface SafetyStatus {
  paused: boolean;
  pause_reason: string;
  failsafe_enabled: boolean;
  corner_failsafe_enabled: boolean;
  locked_monitor_id?: number | null;
  clipboard_enabled?: boolean;
  privacy_shield_enabled?: boolean;
  blocked_apps?: string[];
  overlay_enabled?: boolean;
  turbo_mode?: boolean;
  turbo_diff_crop?: boolean;
  action_backend?: "auto" | "pc_control_bridge" | "deskdive";
  hotkeys_registered: string[];
}

interface MacroItem {
  name: string;
  description: string;
  default_monitor_id: number;
  steps: unknown[];
}

interface RecorderState {
  recording: boolean;
  recorded_steps: unknown[];
}

interface AgentRuleItem {
  id: string;
  title: string;
  text: string;
  enabled: boolean;
  builtin?: boolean;
}

interface WindowItem {
  hwnd: number;
  title: string;
  process_name: string;
  monitor_id: number | null;
}

interface LogEntry {
  id: number;
  timestamp: string;
  category: string;
  action: string;
  details: string;
  status: string;
}

interface VddDevice {
  friendly_name: string;
  instance_id: string;
  status: string;
  enabled: boolean;
}

interface PanelSnapshot {
  selected_monitor_id?: number;
  monitors?: MonitorInfo[];
  vdd?: {
    installed: boolean;
    enabled: boolean;
    devices?: VddDevice[];
    primary_device?: VddDevice | null;
    active_virtual_monitor_ids: number[];
    virtual_resolutions?: string[];
  };
  safety?: SafetyStatus;
  rules?: AgentRuleItem[];
  macros?: MacroItem[];
  recorder?: RecorderState;
  cursor?: { x: number; y: number };
  logs?: LogEntry[];
  frame_jpeg_b64?: string;
  content?: string;
  format?: string;
}

const app = new App({ name: "PC Control Bridge", version: "1.0.0" }, {});

const state = {
  monitors: [] as MonitorInfo[],
  selectedMonitorId: 1,
  safety: {
    paused: true,
    pause_reason: "Safe Mode",
    failsafe_enabled: true,
    corner_failsafe_enabled: true,
    locked_monitor_id: null as number | null,
    clipboard_enabled: false,
    privacy_shield_enabled: true,
    blocked_apps: [] as string[],
    overlay_enabled: false,
    turbo_mode: false,
    turbo_diff_crop: false,
    action_backend: "auto" as "auto" | "pc_control_bridge" | "deskdive",
    hotkeys_registered: [] as string[],
  },
  macros: [] as MacroItem[],
  recorder: { recording: false, recorded_steps: [] as unknown[] },
  rules: [] as AgentRuleItem[],
  editingRuleId: null as string | null,
  lastRulesKey: "",
  cursor: null as { x: number; y: number } | null,
  hover: null as { x: number; y: number } | null,
  showGrid: true,
  showCoords: true,
  clickMode: "left" as "left" | "right" | "double" | "move",
  fps: 2,
  polling: false,
  vddBusy: false,
  vdd: null as PanelSnapshot["vdd"] | null,
  timer: null as ReturnType<typeof setTimeout> | null,
};

const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;

const els = {
  liveDot: $<HTMLSpanElement>("live-dot"),
  vddPill: $<HTMLSpanElement>("vdd-pill"),
  turboPill: $<HTMLSpanElement>("turbo-pill"),
  ksBtn: $<HTMLButtonElement>("kill-switch-btn"),
  ksTitle: $<HTMLElement>("ks-title"),
  ksSub: $<HTMLElement>("ks-sub"),
  monitorSelect: $<HTMLSelectElement>("monitor-select"),
  fpsSelect: $<HTMLSelectElement>("fps-select"),
  toggleGrid: $<HTMLInputElement>("toggle-grid"),
  toggleCoords: $<HTMLInputElement>("toggle-coords"),
  refreshBtn: $<HTMLButtonElement>("refresh-btn"),
  pausedBanner: $<HTMLDivElement>("paused-banner"),
  pausedReason: $<HTMLSpanElement>("paused-reason"),
  stageMedia: $<HTMLDivElement>("stage-media"),
  previewImg: $<HTMLImageElement>("preview-img"),
  canvas: $<HTMLCanvasElement>("overlay-canvas"),
  hoverXY: $<HTMLElement>("hover-xy"),
  monMeta: $<HTMLElement>("mon-meta"),
  osCursor: $<HTMLElement>("os-cursor"),
  inX: $<HTMLInputElement>("in-x"),
  inY: $<HTMLInputElement>("in-y"),
  inMouseHold: $<HTMLInputElement>("in-mouse-hold"),
  btnMove: $<HTMLButtonElement>("btn-move"),
  btnLeft: $<HTMLButtonElement>("btn-left"),
  btnRight: $<HTMLButtonElement>("btn-right"),
  btnDouble: $<HTMLButtonElement>("btn-double"),
  inText: $<HTMLInputElement>("in-text"),
  btnType: $<HTMLButtonElement>("btn-type"),
  btnTypeEnter: $<HTMLButtonElement>("btn-type-enter"),
  inHotkey: $<HTMLInputElement>("in-hotkey"),
  inKeyHold: $<HTMLInputElement>("in-key-hold"),
  btnHotkey: $<HTMLButtonElement>("btn-hotkey"),
  toggleFailsafe: $<HTMLInputElement>("toggle-failsafe"),
  toggleCorner: $<HTMLInputElement>("toggle-corner"),
  toggleMonitorLock: $<HTMLInputElement>("toggle-monitor-lock"),
  toggleTurbo: $<HTMLInputElement>("toggle-turbo"),
  toggleTurboDiff: $<HTMLInputElement>("toggle-turbo-diff"),
  selectActionBackend: $<HTMLSelectElement>("select-action-backend"),
  toggleOverlay: $<HTMLInputElement>("toggle-overlay"),
  togglePrivacyShield: $<HTMLInputElement>("toggle-privacy-shield"),
  inBlockedApps: $<HTMLInputElement>("in-blocked-apps"),
  btnSaveBlocklist: $<HTMLButtonElement>("btn-save-blocklist"),
  toggleClipboard: $<HTMLInputElement>("toggle-clipboard"),
  lockBadge: $<HTMLElement>("lock-badge"),
  windowsCard: $<HTMLDetailsElement>("windows-card"),
  inLaunchTarget: $<HTMLInputElement>("in-launch-target"),
  btnLaunchApp: $<HTMLButtonElement>("btn-launch-app"),
  launchTargetId: $<HTMLSpanElement>("launch-target-id"),
  btnRefreshWindows: $<HTMLButtonElement>("btn-refresh-windows"),
  winTargetId: $<HTMLSpanElement>("win-target-id"),
  windowsList: $<HTMLDivElement>("windows-list"),
  recBadge: $<HTMLElement>("rec-badge"),
  btnRecToggle: $<HTMLButtonElement>("btn-rec-toggle"),
  btnRecClear: $<HTMLButtonElement>("btn-rec-clear"),
  recCount: $<HTMLSpanElement>("rec-count"),
  inMacroName: $<HTMLInputElement>("in-macro-name"),
  btnMacroSave: $<HTMLButtonElement>("btn-macro-save"),
  macrosList: $<HTMLDivElement>("macros-list"),
  rulesBadge: $<HTMLElement>("rules-badge"),
  rulesList: $<HTMLDivElement>("rules-list"),
  btnRulesReset: $<HTMLButtonElement>("btn-rules-reset"),
  inRuleTitle: $<HTMLInputElement>("in-rule-title"),
  inRuleText: $<HTMLInputElement>("in-rule-text"),
  btnRuleAdd: $<HTMLButtonElement>("btn-rule-add"),
  hotkeysInfo: $<HTMLDivElement>("hotkeys-info"),
  vddDevName: $<HTMLSpanElement>("vdd-dev-name"),
  btnVddToggle: $<HTMLButtonElement>("btn-vdd-toggle"),
  vddResWrap: $<HTMLDivElement>("vdd-res-wrap"),
  vddResSelect: $<HTMLSelectElement>("vdd-res-select"),
  btnVddRes: $<HTMLButtonElement>("btn-vdd-res"),
  logList: $<HTMLDivElement>("log-list"),
  exportMdBtn: $<HTMLButtonElement>("export-md-btn"),
  exportJsonBtn: $<HTMLButtonElement>("export-json-btn"),
  clearLogsBtn: $<HTMLButtonElement>("clear-logs-btn"),
  toast: $<HTMLDivElement>("toast"),
};

let toastTimer: ReturnType<typeof setTimeout> | null = null;
function showToast(msg: string, isError = false): void {
  els.toast.textContent = msg;
  els.toast.classList.toggle("error", isError);
  els.toast.classList.remove("hidden");
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => els.toast.classList.add("hidden"), 2500);
}

function getSelectedMonitor(): MonitorInfo | null {
  return state.monitors.find((m) => m.id === state.selectedMonitorId) || state.monitors[0] || null;
}

function renderSafety(safety: SafetyStatus): void {
  state.safety = safety;
  const paused = Boolean(safety.paused);
  els.ksBtn.classList.toggle("is-paused", paused);
  els.ksBtn.classList.toggle("is-active", !paused);
  els.ksBtn.setAttribute("aria-pressed", String(paused));

  if (paused) {
    els.ksTitle.textContent = "PAUSED — CLICK TO ARM";
    els.ksSub.textContent = safety.pause_reason || "Safe Mode (human-only unlock)";
    els.pausedBanner.classList.remove("hidden");
    els.pausedReason.textContent = `Control PAUSED — ${safety.pause_reason || "click above to arm."}`;
  } else {
    els.ksTitle.textContent = "STOP / PAUSE CONTROL";
    const hk = safety.hotkeys_registered?.length ? safety.hotkeys_registered.join(" / ") : "Ctrl+Alt+F12 / Pause";
    els.ksSub.textContent = `ACTIVE · Emergency stop: ${hk}`;
    els.pausedBanner.classList.add("hidden");
  }

  els.toggleFailsafe.checked = Boolean(safety.failsafe_enabled);
  els.toggleCorner.checked = Boolean(safety.corner_failsafe_enabled);
  els.toggleClipboard.checked = Boolean(safety.clipboard_enabled);
  els.toggleOverlay.checked = Boolean(safety.overlay_enabled);
  els.toggleTurbo.checked = Boolean(safety.turbo_mode);
  els.toggleTurboDiff.checked = Boolean(safety.turbo_diff_crop);
  els.selectActionBackend.value = safety.action_backend || "auto";
  els.turboPill.classList.toggle("hidden", !safety.turbo_mode);
  els.togglePrivacyShield.checked = safety.privacy_shield_enabled !== false;
  if (document.activeElement !== els.inBlockedApps && Array.isArray(safety.blocked_apps)) {
    els.inBlockedApps.value = safety.blocked_apps.join(", ");
  }
  const lockedId = safety.locked_monitor_id ?? null;
  els.toggleMonitorLock.checked = lockedId !== null;
  els.lockBadge.className = lockedId !== null ? "pill pill-ok" : "pill pill-muted";
  els.lockBadge.textContent = lockedId !== null ? `#${lockedId}` : "Off";
  if (safety.hotkeys_registered?.length) {
    els.hotkeysInfo.textContent = `Global emergency stop: ${safety.hotkeys_registered.join(" · ")}`;
  }
}

function renderMacros(macros: MacroItem[], recorder: RecorderState): void {
  state.macros = macros;
  state.recorder = recorder;
  els.recBadge.className = recorder.recording ? "pill pill-warn" : "pill pill-muted";
  els.recBadge.textContent = recorder.recording ? "REC" : "Idle";
  els.btnRecToggle.textContent = recorder.recording ? "■ Stop" : "● Record";
  els.recCount.textContent = `${recorder.recorded_steps.length} step(s) recorded`;

  els.macrosList.replaceChildren();
  if (macros.length === 0) {
    const empty = document.createElement("div");
    empty.className = "hint";
    empty.textContent = "No saved macros yet. Click Record, perform actions, then Save.";
    els.macrosList.appendChild(empty);
    return;
  }
  for (const m of macros) {
    const row = document.createElement("div");
    row.className = "win-row";

    const meta = document.createElement("span");
    meta.className = "win-meta";
    meta.textContent = m.name;
    const sub = document.createElement("span");
    sub.className = "win-proc";
    sub.textContent = `(${m.steps.length} steps)`;
    meta.appendChild(sub);

    const actions = document.createElement("div");
    actions.className = "btn-row";

    const runBtn = document.createElement("button");
    runBtn.type = "button";
    runBtn.className = "btn btn-pri btn-xs";
    runBtn.textContent = "▶ Run";
    runBtn.addEventListener("click", async () => {
      const snap = await callTool("app_panel_action", {
        action: "recorder",
        recorder_op: "run",
        name: m.name,
        monitor_id: state.selectedMonitorId,
      });
      if (snap) {
        applySnapshot(snap);
        showToast(`Macro "${m.name}" executed`);
      }
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn btn-ghost btn-xs";
    delBtn.textContent = "✕";
    delBtn.addEventListener("click", async () => {
      const snap = await callTool("app_panel_action", {
        action: "recorder",
        recorder_op: "delete",
        name: m.name,
      });
      if (snap) {
        applySnapshot(snap);
        showToast(`Deleted "${m.name}"`);
      }
    });

    actions.append(runBtn, delBtn);
    row.append(meta, actions);
    els.macrosList.appendChild(row);
  }
}

function renderRules(rules: AgentRuleItem[], force = false): void {
  state.rules = rules;
  const activeCount = rules.filter((r) => r.enabled).length;
  els.rulesBadge.className = activeCount > 0 ? "pill pill-ok" : "pill pill-muted";
  els.rulesBadge.textContent = `${activeCount}/${rules.length}`;

  const key = JSON.stringify(rules) + "|" + (state.editingRuleId || "");
  if (!force && key === state.lastRulesKey) return;
  if (!force && state.editingRuleId !== null) return;
  state.lastRulesKey = key;

  els.rulesList.replaceChildren();
  if (rules.length === 0) {
    const empty = document.createElement("div");
    empty.className = "hint";
    empty.textContent = "No rules configured. Add one below or click Reset.";
    els.rulesList.appendChild(empty);
    return;
  }

  for (const r of rules) {
    const item = document.createElement("div");
    item.className = r.enabled ? "rule-item" : "rule-item is-disabled";

    if (state.editingRuleId === r.id) {
      const box = document.createElement("div");
      box.className = "rule-edit-box";

      const titleIn = document.createElement("input");
      titleIn.type = "text";
      titleIn.className = "input";
      titleIn.value = r.title;

      const textIn = document.createElement("input");
      textIn.type = "text";
      textIn.className = "input";
      textIn.value = r.text;

      const rowBtns = document.createElement("div");
      rowBtns.className = "btn-row";

      const saveBtn = document.createElement("button");
      saveBtn.type = "button";
      saveBtn.className = "btn btn-pri btn-xs";
      saveBtn.textContent = "Save";
      saveBtn.addEventListener("click", async () => {
        const nextTitle = titleIn.value.trim();
        const nextText = textIn.value.trim();
        if (!nextTitle || !nextText) {
          showToast("Title and instruction required", true);
          return;
        }
        state.editingRuleId = null;
        const snap = await callTool("app_panel_action", {
          action: "rules",
          rules_op: "update",
          rule_id: r.id,
          title: nextTitle,
          text: nextText,
          enabled: r.enabled,
        });
        if (snap) {
          if (snap.rules) renderRules(snap.rules, true);
          applySnapshot(snap);
          showToast(`Saved rule "${nextTitle}"`);
        }
      });

      const cancelBtn = document.createElement("button");
      cancelBtn.type = "button";
      cancelBtn.className = "btn btn-ghost btn-xs";
      cancelBtn.textContent = "Cancel";
      cancelBtn.addEventListener("click", () => {
        state.editingRuleId = null;
        renderRules(state.rules, true);
      });

      rowBtns.append(saveBtn, cancelBtn);
      box.append(titleIn, textIn, rowBtns);
      item.appendChild(box);
      els.rulesList.appendChild(item);
      continue;
    }

    const head = document.createElement("div");
    head.className = "rule-head";

    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = Boolean(r.enabled);
    cb.title = "Enable / disable rule";
    cb.addEventListener("change", async () => {
      const snap = await callTool("app_panel_action", {
        action: "rules",
        rules_op: "toggle",
        rule_id: r.id,
        enabled: cb.checked,
      });
      if (snap) {
        if (snap.rules) renderRules(snap.rules, true);
        applySnapshot(snap);
        showToast(`${r.title}: ${cb.checked ? "ON" : "OFF"}`);
      }
    });

    const titleSpan = document.createElement("span");
    titleSpan.className = "rule-title";
    titleSpan.title = r.title;
    titleSpan.textContent = r.title;

    const editBtn = document.createElement("button");
    editBtn.type = "button";
    editBtn.className = "btn btn-ghost btn-xs";
    editBtn.textContent = "✎";
    editBtn.title = "Edit rule";
    editBtn.addEventListener("click", () => {
      state.editingRuleId = r.id;
      renderRules(state.rules, true);
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn btn-ghost btn-xs";
    delBtn.textContent = "✕";
    delBtn.title = "Delete rule";
    delBtn.addEventListener("click", async () => {
      const snap = await callTool("app_panel_action", {
        action: "rules",
        rules_op: "delete",
        rule_id: r.id,
      });
      if (snap) {
        if (snap.rules) renderRules(snap.rules, true);
        applySnapshot(snap);
        showToast(`Removed rule "${r.title}"`);
      }
    });

    head.append(cb, titleSpan, editBtn, delBtn);

    const desc = document.createElement("div");
    desc.className = "rule-desc";
    desc.textContent = r.text;

    item.append(head, desc);
    els.rulesList.appendChild(item);
  }
}

function renderMonitors(monitors: MonitorInfo[], selectedId?: number): void {
  const prevKey = state.monitors.map((m) => `${m.id}:${m.name}:${m.width}x${m.height}`).join("|");
  const nextKey = monitors.map((m) => `${m.id}:${m.name}:${m.width}x${m.height}`).join("|");
  state.monitors = monitors;

  if (selectedId && monitors.some((m) => m.id === selectedId)) {
    state.selectedMonitorId = selectedId;
  }

  if (prevKey !== nextKey) {
    els.monitorSelect.replaceChildren();
    for (const m of monitors) {
      const opt = document.createElement("option");
      opt.value = String(m.id);
      const tag = m.is_virtual ? " [Virtual]" : "";
      opt.textContent = `${m.name}${tag} (${m.width}×${m.height} · ${m.scale_percent}%)`;
      els.monitorSelect.appendChild(opt);
    }
  }
  els.monitorSelect.value = String(state.selectedMonitorId);
  els.winTargetId.textContent = String(state.selectedMonitorId);
  els.launchTargetId.textContent = String(state.selectedMonitorId);
  const mon = getSelectedMonitor();
  els.monMeta.textContent = mon ? `#${mon.id} ${mon.width}×${mon.height} (${mon.scale_percent}%)` : "—";
}

function renderVdd(vdd: PanelSnapshot["vdd"]): void {
  if (!vdd) return;
  state.vdd = vdd;
  els.vddPill.className = "pill";
  const primary = vdd.primary_device || vdd.devices?.[0] || null;
  const activeId = vdd.active_virtual_monitor_ids?.[0] || null;

  if (activeId) {
    els.vddPill.classList.add("pill-ok");
    els.vddPill.textContent = `VDD #${activeId}`;
  } else if (vdd.installed) {
    els.vddPill.classList.add("pill-warn");
    els.vddPill.textContent = vdd.enabled ? "VDD Ready" : "VDD Off";
  } else {
    els.vddPill.classList.add("pill-muted");
    els.vddPill.textContent = "VDD Optional";
  }

  // Mini VDD Control card
  if (!primary) {
    els.vddDevName.textContent = "Not installed (run setup-vdd.bat)";
    els.btnVddToggle.disabled = true;
    els.btnVddToggle.className = "btn btn-sec btn-sm";
    els.btnVddToggle.textContent = "No VDD Driver";
    els.vddResWrap.classList.add("hidden");
    return;
  }

  els.vddDevName.textContent = primary.friendly_name;
  els.btnVddToggle.disabled = state.vddBusy;
  if (primary.enabled) {
    els.btnVddToggle.className = "btn btn-sm btn-danger-soft";
    els.btnVddToggle.textContent = state.vddBusy ? "Working…" : "Disable Virtual Screen";
  } else {
    els.btnVddToggle.className = "btn btn-sm btn-ok-soft";
    els.btnVddToggle.textContent = state.vddBusy ? "Working…" : "Enable Virtual Screen";
  }

  const resolutions = vdd.virtual_resolutions || [];
  if (activeId && resolutions.length > 0) {
    const activeMon = state.monitors.find((m) => m.id === activeId);
    const curRes = activeMon ? `${activeMon.width}x${activeMon.height}` : "";
    const prevOpts = Array.from(els.vddResSelect.options).map((o) => o.value).join(",");
    const nextOpts = resolutions.join(",");
    if (prevOpts !== nextOpts) {
      els.vddResSelect.replaceChildren();
      for (const r of resolutions) {
        const opt = document.createElement("option");
        opt.value = r;
        opt.textContent = r;
        els.vddResSelect.appendChild(opt);
      }
      if (curRes && resolutions.includes(curRes)) {
        els.vddResSelect.value = curRes;
      }
    }
    els.vddResWrap.classList.remove("hidden");
  } else {
    els.vddResWrap.classList.add("hidden");
  }
}

function renderLogs(logs: LogEntry[]): void {
  els.logList.replaceChildren();
  for (const entry of logs) {
    const row = document.createElement("div");
    row.className = `log-item cat-${entry.category} status-${entry.status}`;

    const t = document.createElement("span");
    t.className = "log-time";
    t.textContent = entry.timestamp;

    const c = document.createElement("span");
    c.className = "log-cat";
    c.textContent = entry.category;

    const d = document.createElement("span");
    d.className = "log-details";
    d.textContent = entry.details;

    row.append(t, c, d);
    els.logList.appendChild(row);
  }
  els.logList.scrollTop = els.logList.scrollHeight;
}

function applySnapshot(snap: PanelSnapshot): void {
  if (!snap) return;
  if (snap.monitors) renderMonitors(snap.monitors, snap.selected_monitor_id);
  if (snap.vdd) renderVdd(snap.vdd);
  if (snap.safety) renderSafety(snap.safety);
  if (snap.rules) renderRules(snap.rules);
  if (snap.macros || snap.recorder) {
    renderMacros(snap.macros || state.macros, snap.recorder || state.recorder);
  }
  if (snap.cursor) {
    state.cursor = snap.cursor;
    els.osCursor.textContent = `(${snap.cursor.x}, ${snap.cursor.y})`;
  }
  if (snap.logs) renderLogs(snap.logs);
  if (snap.frame_jpeg_b64) {
    els.previewImg.src = `data:image/jpeg;base64,${snap.frame_jpeg_b64}`;
  }
  els.liveDot.classList.add("ok");
  drawOverlay();
}

function syncCanvas(): void {
  const rect = els.previewImg.getBoundingClientRect();
  const w = Math.max(1, Math.round(rect.width));
  const h = Math.max(1, Math.round(rect.height));
  if (els.canvas.width !== w || els.canvas.height !== h) {
    els.canvas.width = w;
    els.canvas.height = h;
  }
  drawOverlay();
}

function drawOverlay(): void {
  const ctx = els.canvas.getContext("2d");
  if (!ctx) return;
  const w = els.canvas.width;
  const h = els.canvas.height;
  ctx.clearRect(0, 0, w, h);

  const mon = getSelectedMonitor();
  if (!mon || w <= 1 || h <= 1) return;

  const sx = w / mon.width;
  const sy = h / mon.height;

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
      ctx.fillStyle = "rgba(15, 23, 42, 0.8)";
      ctx.fillRect(px + 2, 2, 32, 13);
      ctx.fillStyle = "#e2e8f0";
      ctx.fillText(String(x), px + 4, 12);
    }
    for (let y = step; y < mon.height; y += step) {
      const py = Math.round(y * sy) + 0.5;
      ctx.beginPath();
      ctx.moveTo(0, py);
      ctx.lineTo(w, py);
      ctx.stroke();
      ctx.fillStyle = "rgba(15, 23, 42, 0.8)";
      ctx.fillRect(2, py + 2, 32, 13);
      ctx.fillStyle = "#e2e8f0";
      ctx.fillText(String(y), 4, py + 12);
    }
    ctx.restore();
  }

  if (state.cursor) {
    const lx = state.cursor.x - mon.left;
    const ly = state.cursor.y - mon.top;
    if (lx >= 0 && lx < mon.width && ly >= 0 && ly < mon.height) {
      ctx.save();
      ctx.strokeStyle = "#10b981";
      ctx.fillStyle = "rgba(16, 185, 129, 0.25)";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(lx * sx, ly * sy, 5, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      ctx.restore();
    }
  }

  if (state.showCoords && state.hover) {
    const px = Math.round(state.hover.x * sx) + 0.5;
    const py = Math.round(state.hover.y * sy) + 0.5;
    ctx.save();
    ctx.strokeStyle = "rgba(56, 189, 248, 0.7)";
    ctx.beginPath();
    ctx.moveTo(px, 0);
    ctx.lineTo(px, h);
    ctx.moveTo(0, py);
    ctx.lineTo(w, py);
    ctx.stroke();
    ctx.restore();
  }
}

function clientToMonitor(clientX: number, clientY: number): { x: number; y: number } | null {
  const mon = getSelectedMonitor();
  if (!mon) return null;
  const rect = els.previewImg.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return null;
  const rx = (clientX - rect.left) / rect.width;
  const ry = (clientY - rect.top) / rect.height;
  if (rx < 0 || rx > 1 || ry < 0 || ry > 1) return null;
  return {
    x: Math.min(mon.width - 1, Math.max(0, Math.floor(rx * mon.width))),
    y: Math.min(mon.height - 1, Math.max(0, Math.floor(ry * mon.height))),
  };
}

async function callTool(name: string, args: Record<string, unknown> = {}): Promise<PanelSnapshot | null> {
  try {
    const res = await app.callServerTool({ name, arguments: args });
    if (res.isError) {
      const text = res.content?.find((c) => c.type === "text") as { text?: string } | undefined;
      showToast(text?.text || `Error running ${name}`, true);
      return null;
    }
    return (res.structuredContent as PanelSnapshot) || null;
  } catch (err) {
    showToast(err instanceof Error ? err.message : String(err), true);
    return null;
  }
}

async function fetchLiveFrame(): Promise<void> {
  if (state.polling) return;
  state.polling = true;
  try {
    const snap = await callTool("app_get_live_frame", {
      monitor_id: state.selectedMonitorId,
      quality: 65,
      max_width: 960,
    });
    if (snap) applySnapshot(snap);
  } finally {
    state.polling = false;
  }
}

function scheduleNextPoll(): void {
  if (state.timer) clearTimeout(state.timer);
  if (state.fps <= 0) return;
  const delayMs = Math.max(160, Math.round(1000 / state.fps));
  state.timer = setTimeout(async () => {
    if (!document.hidden) {
      await fetchLiveFrame();
    }
    scheduleNextPoll();
  }, delayMs);
}

// ── Register MCP App Handlers BEFORE connect() ──────────────────────────────
app.ontoolinput = ({ arguments: args }) => {
  if (args && typeof args.monitor_id === "number") {
    state.selectedMonitorId = args.monitor_id;
  }
};

app.ontoolresult = (result) => {
  if (result?.structuredContent) {
    applySnapshot(result.structuredContent as PanelSnapshot);
  }
};

app.onhostcontextchanged = (ctx) => {
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
};

// ── UI Event Listeners ──────────────────────────────────────────────────────
els.previewImg.addEventListener("load", syncCanvas);
new ResizeObserver(syncCanvas).observe(els.previewImg);

els.ksBtn.addEventListener("click", async () => {
  if (state.safety.paused) {
    const res = await callTool("app_resume_control");
    if (res?.safety) {
      renderSafety(res.safety);
      showToast("Control ACTIVE — armed by user");
    }
  } else {
    const res = await callTool("safety_pause", { reason: "Paused via Antigravity side pane" });
    if (res?.safety) {
      renderSafety(res.safety);
      showToast("Control PAUSED");
    }
  }
  await fetchLiveFrame();
});

els.monitorSelect.addEventListener("change", () => {
  state.selectedMonitorId = Number(els.monitorSelect.value);
  fetchLiveFrame();
});

els.fpsSelect.addEventListener("change", () => {
  state.fps = Number(els.fpsSelect.value);
  scheduleNextPoll();
});

els.toggleGrid.addEventListener("change", () => {
  state.showGrid = els.toggleGrid.checked;
  drawOverlay();
});

els.toggleCoords.addEventListener("change", () => {
  state.showCoords = els.toggleCoords.checked;
  drawOverlay();
});

els.refreshBtn.addEventListener("click", () => fetchLiveFrame());

els.stageMedia.addEventListener("mousemove", (e) => {
  const pos = clientToMonitor(e.clientX, e.clientY);
  state.hover = pos;
  els.hoverXY.textContent = pos ? `(${pos.x}, ${pos.y})` : "—";
  drawOverlay();
});

els.stageMedia.addEventListener("mouseleave", () => {
  state.hover = null;
  els.hoverXY.textContent = "—";
  drawOverlay();
});

els.stageMedia.addEventListener("click", async (e) => {
  const pos = clientToMonitor(e.clientX, e.clientY);
  if (!pos) return;
  els.inX.value = String(pos.x);
  els.inY.value = String(pos.y);
  const holdMs = Math.min(10000, Math.max(0, parseInt(els.inMouseHold.value, 10) || 15));

  if (state.clickMode === "move") {
    await callTool("mouse_move", { monitor_id: state.selectedMonitorId, x: pos.x, y: pos.y });
  } else if (state.clickMode === "right") {
    await callTool("mouse_click", { monitor_id: state.selectedMonitorId, x: pos.x, y: pos.y, button: "right", clicks: 1, hold_ms: holdMs });
  } else if (state.clickMode === "double") {
    await callTool("mouse_click", { monitor_id: state.selectedMonitorId, x: pos.x, y: pos.y, button: "left", clicks: 2, hold_ms: holdMs });
  } else {
    await callTool("mouse_click", { monitor_id: state.selectedMonitorId, x: pos.x, y: pos.y, button: "left", clicks: 1, hold_ms: holdMs });
  }
  await fetchLiveFrame();
});

document.querySelectorAll<HTMLButtonElement>(".mode-btn").forEach((b) => {
  b.addEventListener("click", () => {
    document.querySelectorAll(".mode-btn").forEach((x) => x.classList.remove("active"));
    b.classList.add("active");
    state.clickMode = (b.dataset.mode as typeof state.clickMode) || "left";
  });
});

const readMouse = () => ({
  monitor_id: state.selectedMonitorId,
  x: Math.max(0, parseInt(els.inX.value, 10) || 0),
  y: Math.max(0, parseInt(els.inY.value, 10) || 0),
  hold_ms: Math.min(10000, Math.max(0, parseInt(els.inMouseHold.value, 10) || 15)),
});

els.btnMove.addEventListener("click", async () => {
  const { monitor_id, x, y } = readMouse();
  await callTool("mouse_move", { monitor_id, x, y });
  await fetchLiveFrame();
});
els.btnLeft.addEventListener("click", async () => {
  await callTool("mouse_click", { ...readMouse(), button: "left", clicks: 1 });
  await fetchLiveFrame();
});
els.btnRight.addEventListener("click", async () => {
  await callTool("mouse_click", { ...readMouse(), button: "right", clicks: 1 });
  await fetchLiveFrame();
});
els.btnDouble.addEventListener("click", async () => {
  await callTool("mouse_click", { ...readMouse(), button: "left", clicks: 2 });
  await fetchLiveFrame();
});

async function sendText(pressEnter: boolean): Promise<void> {
  const text = els.inText.value;
  if (!text) return;
  await callTool("keyboard_type", { text, interval_ms: 8, press_enter: pressEnter });
  await fetchLiveFrame();
}

els.btnType.addEventListener("click", () => sendText(false));
els.btnTypeEnter.addEventListener("click", () => sendText(true));

async function sendHk(combo: string): Promise<void> {
  const keys = combo.split("+").map((k) => k.trim().toLowerCase()).filter(Boolean);
  if (!keys.length) return;
  const holdMs = Math.min(10000, Math.max(0, parseInt(els.inKeyHold.value, 10) || 20));
  await callTool("keyboard_hotkey", { keys, hold_ms: holdMs });
  await fetchLiveFrame();
}

els.btnHotkey.addEventListener("click", () => sendHk(els.inHotkey.value));
document.querySelectorAll<HTMLButtonElement>("[data-hk]").forEach((btn) => {
  btn.addEventListener("click", () => sendHk(btn.dataset.hk || ""));
});

els.toggleFailsafe.addEventListener("change", async () => {
  const res = await callTool("app_panel_action", { action: "update_safety_config", failsafe_enabled: els.toggleFailsafe.checked });
  if (res?.safety) renderSafety(res.safety);
});

els.toggleCorner.addEventListener("change", async () => {
  const res = await callTool("app_panel_action", { action: "update_safety_config", corner_failsafe_enabled: els.toggleCorner.checked });
  if (res?.safety) renderSafety(res.safety);
});

els.toggleMonitorLock.addEventListener("change", async () => {
  const target = els.toggleMonitorLock.checked ? state.selectedMonitorId : 0;
  const res = await callTool("app_panel_action", { action: "update_safety_config", locked_monitor_id: target });
  if (res?.safety) {
    renderSafety(res.safety);
    showToast(target > 0 ? `Agent locked to Monitor #${target} only` : "Monitor lock disabled");
  }
});

els.toggleTurbo.addEventListener("change", async () => {
  const res = await callTool("app_panel_action", {
    action: "update_safety_config",
    turbo_mode: els.toggleTurbo.checked,
  });
  if (res?.safety) {
    renderSafety(res.safety);
    showToast(els.toggleTurbo.checked ? "⚡ Turbo Mode ON (768px / q=55)" : "Turbo Mode OFF");
  }
});

els.toggleTurboDiff.addEventListener("change", async () => {
  const res = await callTool("app_panel_action", {
    action: "update_safety_config",
    turbo_diff_crop: els.toggleTurboDiff.checked,
  });
  if (res?.safety) {
    renderSafety(res.safety);
    showToast(els.toggleTurboDiff.checked ? "Auto Diff-Crop ON" : "Auto Diff-Crop OFF");
  }
});

els.selectActionBackend.addEventListener("change", async () => {
  const backend = els.selectActionBackend.value;
  const res = await callTool("app_panel_action", {
    action: "update_safety_config",
    action_backend: backend,
  });
  if (res?.safety) {
    renderSafety(res.safety);
    const labels: Record<string, string> = {
      auto: "Backend: Auto (PCB + DeskDive overlay)",
      pc_control_bridge: "Backend: PC Control Bridge only",
      deskdive: "Backend: DeskDive preferred",
    };
    showToast(labels[backend] || `Backend: ${backend}`);
  }
});

els.toggleClipboard.addEventListener("change", async () => {
  const res = await callTool("app_panel_action", { action: "update_safety_config", clipboard_enabled: els.toggleClipboard.checked });
  if (res?.safety) {
    renderSafety(res.safety);
    showToast(els.toggleClipboard.checked ? "Clipboard opt-in enabled" : "Clipboard access disabled");
  }
});

els.toggleOverlay.addEventListener("change", async () => {
  const res = await callTool("app_panel_action", {
    action: "update_safety_config",
    overlay_enabled: els.toggleOverlay.checked,
    overlay_monitor_id: state.selectedMonitorId,
  });
  if (res?.safety) {
    renderSafety(res.safety);
    showToast(els.toggleOverlay.checked ? `Visual Overlay active on #${state.selectedMonitorId}` : "Visual Overlay off");
  }
});

els.togglePrivacyShield.addEventListener("change", async () => {
  const res = await callTool("app_panel_action", {
    action: "update_safety_config",
    privacy_shield_enabled: els.togglePrivacyShield.checked,
  });
  if (res?.safety) {
    renderSafety(res.safety);
    showToast(els.togglePrivacyShield.checked ? "Privacy Shield enabled" : "Privacy Shield disabled");
  }
});

els.btnSaveBlocklist.addEventListener("click", async () => {
  const list = els.inBlockedApps.value
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  const res = await callTool("app_panel_action", { action: "update_safety_config", blocked_apps: list });
  if (res?.safety) {
    renderSafety(res.safety);
    showToast(`Saved ${list.length} protected app rule(s)`);
  }
});

els.btnLaunchApp.addEventListener("click", async () => {
  const target = els.inLaunchTarget.value.trim();
  if (!target) return;
  showToast(`Launching "${target}" → #${state.selectedMonitorId}…`);
  const res = await callTool("launch_app_on_monitor", {
    target,
    monitor_id: state.selectedMonitorId,
    maximize: true,
  });
  if (res) {
    els.inLaunchTarget.value = "";
    showToast(`Launched on #${state.selectedMonitorId}`);
    await fetchLiveFrame();
    if (els.windowsCard.open) await refreshWindowsList();
  }
});

els.btnRecToggle.addEventListener("click", async () => {
  const act = state.recorder.recording ? "stop" : "start";
  const snap = await callTool("app_panel_action", { action: "recorder", recorder_op: act, monitor_id: state.selectedMonitorId });
  if (snap) {
    applySnapshot(snap);
    showToast(act === "start" ? "Recording actions…" : "Recording stopped");
  }
});

els.btnRecClear.addEventListener("click", async () => {
  const snap = await callTool("app_panel_action", { action: "recorder", recorder_op: "clear" });
  if (snap) applySnapshot(snap);
});

els.btnMacroSave.addEventListener("click", async () => {
  const name = els.inMacroName.value.trim();
  if (!name) {
    showToast("Enter a macro name first", true);
    return;
  }
  const snap = await callTool("app_panel_action", {
    action: "recorder",
    recorder_op: "save",
    name,
    monitor_id: state.selectedMonitorId,
  });
  if (snap) {
    els.inMacroName.value = "";
    applySnapshot(snap);
    showToast(`Saved macro "${name}"`);
  }
});

async function exportAuditLogs(format: "markdown" | "json"): Promise<void> {
  const res = await callTool("app_panel_action", { action: "export_logs", format });
  if (!res?.content) return;
  const blob = new Blob([res.content], {
    type: format === "json" ? "application/json;charset=utf-8" : "text/markdown;charset=utf-8",
  });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = format === "json" ? "pc-control-bridge-audit.json" : "pc-control-bridge-audit.md";
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  showToast(`Exported audit log (${format.toUpperCase()})`);
}

els.exportMdBtn.addEventListener("click", () => exportAuditLogs("markdown"));
els.exportJsonBtn.addEventListener("click", () => exportAuditLogs("json"));

els.btnRuleAdd.addEventListener("click", async () => {
  const title = els.inRuleTitle.value.trim();
  const text = els.inRuleText.value.trim();
  if (!title || !text) {
    showToast("Enter both rule title and instruction", true);
    return;
  }
  const snap = await callTool("app_panel_action", {
    action: "rules",
    rules_op: "add",
    title,
    text,
    enabled: true,
  });
  if (snap) {
    els.inRuleTitle.value = "";
    els.inRuleText.value = "";
    if (snap.rules) renderRules(snap.rules, true);
    applySnapshot(snap);
    showToast(`Added rule "${title}"`);
  }
});

els.btnRulesReset.addEventListener("click", async () => {
  state.editingRuleId = null;
  const snap = await callTool("app_panel_action", { action: "rules", rules_op: "reset" });
  if (snap) {
    if (snap.rules) renderRules(snap.rules, true);
    applySnapshot(snap);
    showToast("Default agent rules restored");
  }
});

async function refreshWindowsList(): Promise<void> {
  const res = (await callTool("list_windows")) as ({ windows?: WindowItem[] } & PanelSnapshot) | null;
  const wins = res?.windows || [];
  els.windowsList.replaceChildren();
  if (wins.length === 0) {
    const empty = document.createElement("div");
    empty.className = "hint";
    empty.textContent = "No open windows found.";
    els.windowsList.appendChild(empty);
    return;
  }
  for (const w of wins) {
    const row = document.createElement("div");
    row.className = "win-row";

    const meta = document.createElement("span");
    meta.className = "win-meta";
    meta.title = `${w.title} (${w.process_name})`;
    meta.textContent = w.title;

    const proc = document.createElement("span");
    proc.className = "win-proc";
    proc.textContent = w.monitor_id ? `[#${w.monitor_id}]` : "[min]";
    meta.appendChild(proc);

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn btn-pri btn-xs";
    btn.textContent = `→ #${state.selectedMonitorId}`;
    btn.addEventListener("click", async () => {
      const moved = await callTool("app_panel_action", {
        action: "move_window",
        hwnd: w.hwnd,
        monitor_id: state.selectedMonitorId,
        maximize: true,
      });
      if (moved) {
        applySnapshot(moved);
        showToast(`Moved "${w.title.slice(0, 28)}" → #${state.selectedMonitorId}`);
        await fetchLiveFrame();
      }
    });

    row.append(meta, btn);
    els.windowsList.appendChild(row);
  }
}

els.btnRefreshWindows.addEventListener("click", () => refreshWindowsList());
els.windowsCard.addEventListener("toggle", () => {
  if (els.windowsCard.open) refreshWindowsList();
});

els.clearLogsBtn.addEventListener("click", async () => {
  await callTool("app_panel_action", { action: "clear_logs" });
  renderLogs([]);
});

els.btnVddToggle.addEventListener("click", async () => {
  const primary = state.vdd?.primary_device || state.vdd?.devices?.[0];
  if (!primary || state.vddBusy) return;
  const targetEnabled = !primary.enabled;
  state.vddBusy = true;
  renderVdd(state.vdd);
  showToast(targetEnabled ? "Enabling Virtual Screen (approve UAC)…" : "Disabling Virtual Screen (approve UAC)…");
  try {
    const snap = await callTool("app_panel_action", {
      action: "toggle_vdd",
      enabled: targetEnabled,
      instance_id: primary.instance_id,
    });
    if (snap) {
      applySnapshot(snap);
      showToast(targetEnabled ? "Virtual Screen enabled" : "Virtual Screen disabled");
    }
  } finally {
    state.vddBusy = false;
    await fetchLiveFrame();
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
  const snap = await callTool("app_panel_action", {
    action: "set_virtual_resolution",
    monitor_id: activeId,
    width,
    height,
  });
  if (snap) {
    applySnapshot(snap);
    showToast(`Virtual Monitor #${activeId} set to ${width}×${height}`);
    await fetchLiveFrame();
  }
});

// ── Connect & Bootstrap ─────────────────────────────────────────────────────
(async () => {
  await app.connect();
  const ctx = app.getHostContext();
  if (ctx?.theme) applyDocumentTheme(ctx.theme);
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
  await fetchLiveFrame();
  scheduleNextPoll();
})();

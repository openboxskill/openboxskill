const $ = (selector) => document.querySelector(selector);
const elements = {
  form: $("#command-form"), command: $("#command"), submit: $("#submit-button"),
  conversation: $("#conversation"), runState: $("#run-state"), historyList: $("#history-list"),
  historyLoadMore: $("#history-load-more"),
  search: $("#session-search"), modelPanel: $("#model-panel"), backdrop: $("#panel-backdrop"),
  archivedTasksToggle: $("#archived-tasks-toggle"),
  modelForm: $("#model-form"), modelProvider: $("#model-provider"), modelId: $("#model-id"),
  decisionModelId: $("#decision-model-id"),
  modelRoutingMode: $("#model-routing-mode"),
  modelLongContextRatio: $("#model-long-context-ratio"),
  modelKey: $("#model-api-key"), reasoning: $("#reasoning-effort"),
  temperature: $("#model-temperature"), modelFeedback: $("#model-feedback"),
  integrationForm: $("#integration-form"), integrationFeedback: $("#integration-feedback"),
  attachmentInput: $("#attachment-input"), attachmentRail: $("#attachment-rail"),
  quotePreview: $("#quote-preview"), quotePreviewText: $("#quote-preview-text"),
  quotePreviewClose: $("#quote-preview-close"),
  dropZone: $("#drop-zone"), skillList: $("#skill-list"), mcpList: $("#mcp-list"),
  pluginForm: $("#plugin-install-form"), pluginList: $("#plugin-list"),
  pluginMarketplaceList: $("#plugin-marketplace-list"),
  pluginPublisherForm: $("#plugin-publisher-form"),
  mcpForm: $("#mcp-form"), permissionForm: $("#permission-form"),
  taskPermissionForm: $("#task-permission-form"),
  stopRun: $("#stop-run"),
  goalProgress: $("#goal-progress"), goalStatus: $("#goal-status"),
  goalObjective: $("#goal-objective"), goalPauseResume: $("#goal-pause-resume"),
  goalHandoffExport: $("#goal-handoff-export"),
  goalHandoffImport: $("#goal-handoff-import"),
  goalHandoffInput: $("#goal-handoff-input"),
  goalBindingDialog: $("#goal-binding-dialog"),
  goalBindingCandidates: $("#goal-binding-candidates"),
  taskProjectMoveDialog: $("#task-project-move-dialog"),
  taskProjectMoveCandidates: $("#task-project-move-candidates"),
  automationForm: $("#automation-form"), automationList: $("#automation-list"),
  notificationList: $("#notification-list"),
  collaborationMode: $("#collaboration-mode"),
  projectPanel: $("#project-panel"), projectBackdrop: $("#project-backdrop"),
  projectList: $("#project-list"), projectTree: $("#project-tree"),
  projectBrowser: $("#project-browser"), projectSearch: $("#project-search"),
  greenBottleStage: $("#green-bottle-stage"), greenBottleTrigger: $("#green-bottle-trigger"),
  greenBottleMenuToggle: $("#green-bottle-menu-toggle"), greenBottleMenu: $("#green-bottle-menu"),
  greenBottleSlip: $("#green-bottle-slip"), greenBottleAnnouncer: $("#green-bottle-announcer"),
};
let historyItems = [];
let conversationMessages = [];
let pendingAttachments = [];
let activeQuote = null;
let profileRevision = 0;
let attachmentUploads = 0;
let capabilityState = {skills: [], apps: [], plugins: [], hooks: [], hook_events: [], marketplaces: [], plugin_publishers: [], plugin_events: [], mcp_servers: [], inventory: [], summary: {}};
let activeRunId = null;
let activeGoal = null;
let activeCollaborationMode = "build";
let activeCollaborationModeSource = "system";
let activeTaskPermissions = null;
let permissionTemplates = [];
let showArchivedTasks = false;
const HISTORY_PAGE_SIZE = 50;
let historyHasMore = false;
let historySearchTimer = null;
const approvalCards = new Map();
const subagentProgressCards = new Map();
let projects = [];
let projectContext = JSON.parse(localStorage.getItem("bigbox-project-context") || "{}");
let draftProjectContext = {...projectContext, selected_files: [...(projectContext.selected_files || [])]};
let guidanceEditorDirectory = ".";
let guidanceExpectedSha256 = null;
let guidancePreviewSha256 = null;
let guidancePreviewToken = null;
let currentPullRequest = null;
let managedPullRequestBatch = [];
let managedPullRequestConflict = null;
let managedPullRequestStackPlan = null;
const REMOTE_THREAD_ID = "remote-mobile";
let renderedSessionUpdatedAt = null;
const GREEN_BOTTLE_RITUAL_MS = 2500;
let greenBottleDiagnosis = null;
let greenBottleBusy = false;
let greenBottleLongPressTimer = null;
let suppressNextBottleClick = false;
let finishGreenBottleAnimation = null;
let greenBottleAudioContext = null;
let greenBottleSoundEnabled = localStorage.getItem("green-bottle-sound-enabled") !== "false";
const VIEW_SYNC_KEY = "bigbox-view-sync";
const TASK_DRAG_MIME = "application/x-bigbox-task+json";
const GOAL_SYNC_KINDS = new Set(window.BigboxGoalSync.KINDS);
const goalSyncSequences = new window.BigboxGoalSync.SequenceTracker();
let lastGoalSyncSignature = "";
const viewSyncSenderId = crypto.randomUUID();
const viewSyncChannel = "BroadcastChannel" in window
  ? new BroadcastChannel(VIEW_SYNC_KEY) : null;
let viewSyncRefreshTimer = null;
let historyRefreshTimer = null;
let historyRefreshPromise = null;
let remoteSyncTimer = null;

const launchToken = new URLSearchParams(window.location.search).get("token");
if (launchToken) {
  sessionStorage.setItem("bigbox-session-token", launchToken);
  window.history.replaceState({}, document.title, window.location.pathname);
}

async function apiFetch(input, init = {}) {
  const headers = new Headers(init.headers || {});
  const token = sessionStorage.getItem("bigbox-session-token");
  if (token && String(input).startsWith("/api/")) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const response = await window.fetch(input, {...init, headers});
  if (response.status === 401) {
    elements.runState.textContent = "会话凭证失效，请重启桌面应用";
  }
  const method = String(init.method || "GET").toUpperCase();
  if (response.ok && ["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
    publishViewChange("mutation", threadIdFromApiPath(input));
  }
  return response;
}

function threadIdFromApiPath(input) {
  try {
    const path = new URL(String(input), window.location.origin).pathname;
    const match = path.match(/^\/api\/(?:sessions|threads)\/([^/]+)/);
    return match ? decodeURIComponent(match[1]) : null;
  } catch {
    return null;
  }
}

function publishViewChange(kind = "mutation", threadId = null, extra = {}) {
  const event = {
    version: 1,
    sender_id: viewSyncSenderId,
    kind,
    thread_id: threadId || null,
    changed_at: Date.now(),
    ...extra,
  };
  viewSyncChannel?.postMessage(event);
  try {
    localStorage.setItem(VIEW_SYNC_KEY, JSON.stringify(event));
  } catch {
    // BroadcastChannel is sufficient when storage is unavailable.
  }
}

function goalSyncSignal(goal) {
  return window.BigboxGoalSync.signal(goal);
}

function publishGoalSync(goal) {
  if (!goal || !goal.goal_id) {
    lastGoalSyncSignature = "";
    return;
  }
  const signal = goalSyncSignal(goal);
  const signature = [
    goal.goal_id,
    goal.revision || 0,
    goal.continuation_round || 0,
    signal.status,
    signal.continuation,
    signal.decision,
    signal.criteria,
    signal.next,
  ].join("|");
  if (signature === lastGoalSyncSignature) return;
  const hadBaseline = lastGoalSyncSignature !== "";
  lastGoalSyncSignature = signature;
  if (!hadBaseline) return; // first render only establishes this window's baseline
  const kinds = window.BigboxGoalSync.kinds(signal);
  if (!kinds.length) return;
  publishViewChange(kinds[0], goal.thread_id || null, {
    goal_id: goal.goal_id,
    revision: goal.revision || 0,
    sequence: goal.continuation_round || 0,
    goal_kinds: kinds,
  });
}

function isStaleGoalSync(event) {
  // Drop out-of-order replays: only newer (revision, sequence) pairs apply.
  return !goalSyncSequences.accept(event);
}

function receiveGoalSync(event) {
  window.clearTimeout(viewSyncRefreshTimer);
  viewSyncRefreshTimer = window.setTimeout(async () => {
    await refreshHistoryHead();
    const activeThreadId = sessionStorage.getItem("bigbox-thread-id");
    if (!event.thread_id || event.thread_id !== activeThreadId) return;
    // Rebuild from the persisted goal + goal_events journal, never from the
    // sender window's in-memory state; hidden windows keep the 30s polling
    // fallback so a final goal_complete is never missed.
    try {
      const response = await apiFetch(
        `/api/threads/${encodeURIComponent(activeThreadId)}/goal`,
      );
      if (response.ok) {
        renderGoal(await response.json());
      } else if (response.status === 404) {
        renderGoal(null);
      }
    } catch {
      // The throttled session poll below remains the fallback.
    }
    if (!activeRunId) await restoreThread(activeThreadId, true);
  }, 120);
}

function receiveViewChange(event) {
  if (!event || event.version !== 1 || event.sender_id === viewSyncSenderId) return;
  if (GOAL_SYNC_KINDS.has(event.kind)) {
    if (isStaleGoalSync(event)) return;
    receiveGoalSync(event);
    return;
  }
  window.clearTimeout(viewSyncRefreshTimer);
  viewSyncRefreshTimer = window.setTimeout(async () => {
    await refreshHistoryHead();
    const activeThreadId = sessionStorage.getItem("bigbox-thread-id");
    if (!activeRunId && event.thread_id && event.thread_id === activeThreadId) {
      await restoreThread(activeThreadId, true);
    }
  }, 120);
}

viewSyncChannel?.addEventListener("message", (event) => receiveViewChange(event.data));
window.addEventListener("storage", (event) => {
  if (event.key !== VIEW_SYNC_KEY || !event.newValue) return;
  try {
    receiveViewChange(JSON.parse(event.newValue));
  } catch {
    // Ignore malformed state written by older versions or browser extensions.
  }
});
window.addEventListener("beforeunload", () => viewSyncChannel?.close());

const goalStatusLabels = {
  active: "长期目标 · 进行中",
  paused: "长期目标 · 已暂停",
  blocked: "长期目标 · 需要处理",
  complete: "长期目标 · 已完成",
};

function renderGoal(goal) {
  activeGoal = goal && goal.goal_id ? goal : null;
  publishGoalSync(activeGoal);
  const visible = activeGoal && !["cleared"].includes(activeGoal.status);
  elements.goalProgress.hidden = !visible;
  if (!visible) return;
  elements.goalProgress.dataset.status = activeGoal.status;
  let statusLabel = goalStatusLabels[activeGoal.status] || "长期目标";
  if (activeGoal.status === "active") {
    if (!activeGoal.auto_continue) statusLabel = "长期目标 · 手动推进";
    else if (activeGoal.continuation_status === "running") {
      statusLabel = `长期目标 · 自动续跑第 ${activeGoal.continuation_round || 1} 轮`;
    } else if (activeGoal.continuation_status === "deferred") {
      statusLabel = "长期目标 · 等待任务空闲";
    } else {
      statusLabel = "长期目标 · 等待自动续跑";
    }
  }
  elements.goalStatus.textContent = statusLabel;
  elements.goalObjective.textContent = activeGoal.objective;
  elements.goalPauseResume.textContent = activeGoal.status === "active" ? "暂停" : "恢复";
  elements.goalPauseResume.hidden = activeGoal.status === "complete";
  $("#goal-edit").hidden = activeGoal.status === "complete";
  elements.goalHandoffExport.hidden = activeGoal.status === "complete";
  $("#goal-clear").textContent = activeGoal.status === "complete" ? "收起" : "清除";
}

async function loadGoal(threadId) {
  const response = await apiFetch(`/api/threads/${encodeURIComponent(threadId)}/goal`);
  if (response.status === 404) {
    renderGoal(null);
    return null;
  }
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "目标读取失败");
  renderGoal(payload);
  return payload;
}

async function updateGoal(action, fields = {}) {
  const threadId = sessionStorage.getItem("bigbox-thread-id");
  if (!threadId || !activeGoal) return null;
  const response = await apiFetch(`/api/threads/${encodeURIComponent(threadId)}/goal`, {
    method: "PATCH",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({action, ...fields}),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "目标更新失败");
  renderGoal(payload);
  await loadHistory();
  return payload;
}

async function startGoal(objective) {
  const threadId = sessionStorage.getItem("bigbox-thread-id") || crypto.randomUUID();
  sessionStorage.setItem("bigbox-thread-id", threadId);
  const response = await apiFetch(`/api/threads/${encodeURIComponent(threadId)}/goal`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({objective}),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "长期目标创建失败");
  renderGoal(payload);
  return payload;
}

function downloadGoalHandoff(bundle) {
  const blob = new Blob([JSON.stringify(bundle, null, 2)], {type: "application/json"});
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${bundle.transfer_id || "goal-handoff"}.json`;
  document.body.append(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

async function exportGoalHandoff() {
  const threadId = sessionStorage.getItem("bigbox-thread-id");
  if (!threadId || !activeGoal) throw new Error("当前任务没有可移交的长期目标");
  if (!window.confirm("准备移交后，当前电脑上的长期目标会暂停。继续吗？")) return;
  elements.goalHandoffExport.disabled = true;
  try {
    const response = await apiFetch(
      `/api/threads/${encodeURIComponent(threadId)}/goal/handoff`,
      {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({confirmed: true}),
      },
    );
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || "目标移交包生成失败");
    downloadGoalHandoff(payload.bundle);
    renderGoal(payload.source_goal);
    elements.runState.textContent = "移交包已下载 · 源目标已暂停";
    await loadHistory();
  } finally {
    elements.goalHandoffExport.disabled = false;
  }
}

async function importGoalHandoffFile(file) {
  if (!file) return;
  let bundle;
  try {
    bundle = JSON.parse(await file.text());
  } catch {
    throw new Error("移交文件不是有效 JSON");
  }
  if (!window.confirm("导入后会创建 Plan 模式任务，长期目标保持暂停，确认导入吗？")) return;
  elements.goalHandoffImport.disabled = true;
  try {
    let response = await apiFetch("/api/goal-handoffs/import", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({bundle, confirmed: true}),
    });
    let payload = await response.json();
    if (
      response.status === 409
      && String(payload.detail || "").includes("explicit local binding")
    ) {
      await bindGoalHandoffProject(bundle);
      response = await apiFetch("/api/goal-handoffs/import", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({bundle, confirmed: true}),
      });
      payload = await response.json();
    }
    if (!response.ok) throw new Error(payload.detail || "目标移交导入失败");
    const threadId = payload.task.thread_id;
    sessionStorage.setItem("bigbox-thread-id", threadId);
    await restoreThread(threadId, true);
    renderGoal(payload.goal);
    elements.runState.textContent = payload.goal_created
      ? "目标已安全导入 · 检查后可手动恢复" : "该目标已经导入";
    await loadHistory();
  } finally {
    elements.goalHandoffImport.disabled = false;
    elements.goalHandoffInput.value = "";
  }
}

function chooseGoalBindingCandidate(items) {
  elements.goalBindingCandidates.innerHTML = "";
  return new Promise((resolve) => {
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      elements.goalBindingDialog.close();
      resolve(value);
    };
    items.forEach((item) => {
      const button = document.createElement("button");
      button.type = "button";
      const name = document.createElement("strong");
      name.textContent = item.name || "本机项目";
      const detail = document.createElement("small");
      detail.textContent = item.current ? "当前工作区" : (item.kind || "Git 项目");
      button.append(name, detail);
      button.addEventListener("click", () => finish(item));
      elements.goalBindingCandidates.append(button);
    });
    elements.goalBindingDialog.onclose = () => finish(null);
    elements.goalBindingDialog.showModal();
  });
}

async function bindGoalHandoffProject(bundle) {
  const session = bundle.session_bundle;
  const reference = session.project;
  const response = await apiFetch(
    `/api/projects/binding-candidates?portable_key=${encodeURIComponent(reference.portable_key)}`,
  );
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "无法读取本机同源项目");
  if (!payload.items?.length) throw new Error("本机没有同源 Git checkout，请先打开或授权项目目录");
  const selected = await chooseGoalBindingCandidate(payload.items);
  if (!selected) throw new Error("已取消项目绑定和目标导入");
  const binding = await apiFetch("/api/projects/bindings", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      source_host_id: session.source_host_id,
      source_project_id: reference.project_id,
      portable_key: reference.portable_key,
      local_project_id: selected.project_id,
      confirmed: true,
    }),
  });
  const result = await binding.json();
  if (!binding.ok) throw new Error(result.detail || "项目绑定失败");
}

function setGreenBottleState(state, announcement = "") {
  elements.greenBottleStage.dataset.state = state;
  if (announcement) elements.greenBottleAnnouncer.textContent = announcement;
}

function currentGreenBottleThreadId() {
  return sessionStorage.getItem("bigbox-thread-id") || "desktop";
}

function setGreenBottleMenu(open) {
  elements.greenBottleMenu.hidden = !open;
  elements.greenBottleMenuToggle.setAttribute("aria-expanded", String(open));
  if (open) {
    elements.greenBottleSlip.hidden = true;
    elements.greenBottleTrigger.setAttribute("aria-expanded", "true");
    elements.greenBottleMenu.querySelector("[data-bottle-effect]")?.focus();
  } else if (elements.greenBottleSlip.hidden) {
    elements.greenBottleTrigger.setAttribute("aria-expanded", "false");
  }
}

function closeGreenBottleSlip() {
  elements.greenBottleSlip.hidden = true;
  elements.greenBottleTrigger.setAttribute("aria-expanded", "false");
  $("#green-bottle-memory-preview").hidden = true;
}

function updateGreenBottleSoundControl() {
  const button = $("#green-bottle-sound-toggle");
  button.textContent = greenBottleSoundEnabled ? "音效 · 开" : "音效 · 关";
  button.setAttribute("aria-pressed", String(greenBottleSoundEnabled));
}

function playGreenBottleSound(kind) {
  if (!greenBottleSoundEnabled) return;
  const AudioContextClass = window.AudioContext || window.webkitAudioContext;
  if (!AudioContextClass) return;
  try {
    greenBottleAudioContext ||= new AudioContextClass();
    if (greenBottleAudioContext.state === "suspended") greenBottleAudioContext.resume();
    const now = greenBottleAudioContext.currentTime;
    const patterns = {
      jade: [[784, 0, .26, "sine"], [1174, .08, .34, "triangle"]],
      liquid: [[246, 0, .36, "sine"], [329, .12, .42, "sine"]],
      seal: [[659, 0, .2, "triangle"], [988, .07, .28, "sine"]],
      warning: [[196, 0, .25, "sine"], [174, .12, .32, "triangle"]],
    };
    (patterns[kind] || patterns.jade).forEach(([frequency, delay, duration, type]) => {
      const oscillator = greenBottleAudioContext.createOscillator();
      const gain = greenBottleAudioContext.createGain();
      oscillator.type = type;
      oscillator.frequency.setValueAtTime(frequency, now + delay);
      if (kind === "liquid") {
        oscillator.frequency.exponentialRampToValueAtTime(
          frequency * 1.22,
          now + delay + duration,
        );
      }
      gain.gain.setValueAtTime(.0001, now + delay);
      gain.gain.exponentialRampToValueAtTime(.025, now + delay + .035);
      gain.gain.exponentialRampToValueAtTime(.0001, now + delay + duration);
      oscillator.connect(gain).connect(greenBottleAudioContext.destination);
      oscillator.start(now + delay);
      oscillator.stop(now + delay + duration + .02);
    });
  } catch {
    // Audio is ornamental. Browser audio restrictions must never block diagnostics.
  }
}

function waitForGreenBottleRitual(duration = GREEN_BOTTLE_RITUAL_MS) {
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    duration = Math.min(duration, 240);
  }
  return new Promise((resolve) => {
    let settled = false;
    const complete = () => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timer);
      finishGreenBottleAnimation = null;
      resolve();
    };
    const timer = window.setTimeout(complete, duration);
    finishGreenBottleAnimation = complete;
  });
}

async function diagnoseGreenBottle() {
  const response = await apiFetch("/api/green-bottle/diagnose", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({thread_id: currentGreenBottleThreadId()}),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "小绿瓶探查失败");
  return payload;
}

async function applyGreenBottleEffect(effect, diagnosis, confirmed) {
  setGreenBottleState("applying", `${diagnosis.effects[effect].label}正在施效`);
  playGreenBottleSound("liquid");
  const response = await apiFetch("/api/green-bottle/apply", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      diagnosis_id: diagnosis.diagnosis_id,
      effect,
      confirmed,
    }),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "药效施展失败");
  playGreenBottleSound("seal");
  return payload;
}

const greenBottleCheckLabels = {
  provider: "灵脉",
  memory: "忆海",
  tasks: "任务",
  disk: "洞府",
};

function renderGreenBottleChecks(diagnosis) {
  const container = $("#green-bottle-slip-checks");
  container.innerHTML = "";
  Object.entries(diagnosis.checks || {}).forEach(([name, item]) => {
    const card = document.createElement("div");
    card.className = "green-bottle-check";
    const label = document.createElement("span");
    label.textContent = greenBottleCheckLabels[name] || name;
    const value = document.createElement("strong");
    value.textContent = item.message || item.status || "已探查";
    card.append(label, value);
    container.append(card);
  });
}

function greenBottleActionButton(label, effect, diagnosis) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "primary";
  button.textContent = label;
  button.addEventListener("click", () => confirmGreenBottleEffect(effect, diagnosis));
  return button;
}

function renderGreenBottleSlip(diagnosis, action = null, preferredEffect = null) {
  greenBottleDiagnosis = diagnosis;
  const actionResult = action?.result || {};
  const preferredCandidate = preferredEffect ? diagnosis.effects?.[preferredEffect] : null;
  $("#green-bottle-slip-title").textContent = action ? "药效已成" : "药效玉简";
  $("#green-bottle-slip-summary").textContent =
    actionResult.summary
    || (preferredCandidate && !preferredCandidate.enabled ? preferredCandidate.summary : "")
    || diagnosis.message
    || "月华已凝，诸脉正常。";
  renderGreenBottleChecks(diagnosis);

  const previewBox = $("#green-bottle-memory-preview");
  const memoryPreview = diagnosis.effects?.memory?.preview;
  const showPreview = Boolean(memoryPreview)
    && (!preferredEffect || preferredEffect === "memory" || !action);
  previewBox.hidden = !showPreview;
  if (showPreview) {
    $("#green-bottle-memory-title").textContent = memoryPreview.title;
    $("#green-bottle-memory-content").textContent = memoryPreview.content;
  }

  const actions = $("#green-bottle-slip-actions");
  actions.innerHTML = "";
  const appliedEffect = action?.effect;
  const candidates = preferredEffect
    ? [preferredEffect]
    : ["boost", "memory"];
  candidates.forEach((effect) => {
    const candidate = diagnosis.effects?.[effect];
    if (!candidate?.enabled || effect === appliedEffect) return;
    if (!candidate.requires_confirmation) return;
    const label = effect === "boost"
      ? `确认聚灵 · ${Math.round(candidate.duration_seconds / 60)} 分钟`
      : "确认炼入知识库";
    actions.append(greenBottleActionButton(label, effect, diagnosis));
  });
  if (preferredEffect && !diagnosis.effects?.[preferredEffect]?.enabled) {
    const unavailable = document.createElement("button");
    unavailable.type = "button";
    unavailable.disabled = true;
    unavailable.textContent = diagnosis.effects?.[preferredEffect]?.summary || "本次药效不可用";
    actions.append(unavailable);
  }
  const again = document.createElement("button");
  again.type = "button";
  again.textContent = action ? "再次凝露" : "收起玉简";
  again.addEventListener("click", () => {
    if (action) runGreenBottle();
    else closeGreenBottleSlip();
  });
  actions.prepend(again);

  elements.greenBottleSlip.hidden = false;
  elements.greenBottleTrigger.setAttribute("aria-expanded", "true");
}

function renderGreenBottleError(message) {
  $("#green-bottle-slip-title").textContent = "灵机受阻";
  $("#green-bottle-slip-summary").textContent = message;
  $("#green-bottle-slip-checks").innerHTML = "";
  $("#green-bottle-memory-preview").hidden = true;
  const actions = $("#green-bottle-slip-actions");
  actions.innerHTML = "";
  const retry = document.createElement("button");
  retry.type = "button";
  retry.className = "primary";
  retry.textContent = "重新凝露";
  retry.addEventListener("click", () => runGreenBottle());
  actions.append(retry);
  elements.greenBottleSlip.hidden = false;
  elements.greenBottleTrigger.setAttribute("aria-expanded", "true");
}

async function confirmGreenBottleEffect(effect, diagnosis = greenBottleDiagnosis) {
  if (greenBottleBusy || !diagnosis) return;
  greenBottleBusy = true;
  $("#green-bottle-slip-actions").querySelectorAll("button").forEach((button) => {
    button.disabled = true;
  });
  try {
    const candidate = diagnosis.effects?.[effect];
    if (!candidate?.requires_confirmation) throw new Error("该药效不需要确认");
    const action = await applyGreenBottleEffect(effect, diagnosis, true);
    setGreenBottleState(
      effect === "boost" ? "boosted" : "healthy",
      action.result?.summary || "药效已成",
    );
    renderGreenBottleSlip(diagnosis, action, effect);
  } catch (error) {
    setGreenBottleState("critical", "药效未能施展，本次未改动其他数据");
    playGreenBottleSound("warning");
    renderGreenBottleError(`${error.message}。本次未改动其他数据。`);
  } finally {
    greenBottleBusy = false;
  }
}

async function runGreenBottle(preferredEffect = null) {
  if (greenBottleBusy) return;
  greenBottleBusy = true;
  setGreenBottleMenu(false);
  closeGreenBottleSlip();
  playGreenBottleSound("jade");
  document.body.classList.add("green-bottle-ritual");
  setGreenBottleState("diagnosing", "小绿瓶正在凝露探查");
  try {
    const [diagnosis] = await Promise.all([
      diagnoseGreenBottle(),
      waitForGreenBottleRitual(GREEN_BOTTLE_RITUAL_MS),
    ]);
    greenBottleDiagnosis = diagnosis;
    document.body.classList.remove("green-bottle-ritual");
    setGreenBottleState(diagnosis.visual_state, diagnosis.message);

    const effect = preferredEffect || (diagnosis.effects.heal.enabled ? "heal" : null);
    if (effect === "heal" && diagnosis.effects.heal.enabled) {
      const action = await applyGreenBottleEffect("heal", diagnosis, false);
      const refreshed = await diagnoseGreenBottle();
      greenBottleDiagnosis = refreshed;
      setGreenBottleState(refreshed.visual_state, action.result?.summary || refreshed.message);
      renderGreenBottleSlip(refreshed, action, "heal");
    } else {
      renderGreenBottleSlip(diagnosis, null, preferredEffect);
    }
  } catch (error) {
    document.body.classList.remove("green-bottle-ritual");
    setGreenBottleState("critical", "探查失败，本次未改动任何数据");
    playGreenBottleSound("warning");
    renderGreenBottleError(`${error.message}。本次未改动任何数据。`);
  } finally {
    greenBottleBusy = false;
    finishGreenBottleAnimation = null;
  }
}

const timestamp = () => new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
}).format(new Date());

const displayAgentName = (name) => !name
  ? "待分配"
  : name === "manager_agent" ? "知知" : name;
const displayToolName = (name) => ({
  delegate_to_codex: "Codex 正在执行",
  delegate_to_kimi_code: "Kimi Code 正在执行",
  delegate_to_factory_droid: "Factory Droid 正在执行",
  delegate_to_cursor_cloud: "Cursor Cloud 正在执行",
  run_project_command: "正在运行项目命令",
  list_workspace_files: "正在列出目录文件",
  read_workspace_file: "正在读取工作区文件",
  read_web_page: "正在读取网页",
  read_tool_output: "正在读取工具输出",
}[name] || `正在调用 ${name}`);

function updateProjectIndicators() {
  const selected = projectContext.project_name;
  const path = projectContext.relative_path && projectContext.relative_path !== "."
    ? projectContext.relative_path : "项目根目录";
  const card = $("#current-project-card");
  card.querySelector("strong").textContent = selected || "选择项目";
  card.querySelector("small").textContent = selected
    ? `${path} · ${(projectContext.selected_files || []).length} 个关键文件`
    : "让知知准确定位工作目录";
  $("#mobile-project-open span").textContent = selected ? `${selected} / ${path}` : "未选择项目";
  $("#project-tree-inline").textContent = selected
    ? `⌂ ${projectContext.project_path}\n↳ ${path}${projectContext.worktree_id ? " · 隔离副本" : ""}`
    : "";
}

function updateWorktreeControls(context = draftProjectContext) {
  $("#project-worktree-create").hidden = !context.project_path || Boolean(context.worktree_id);
  $("#project-worktree-remove").hidden = !context.worktree_id;
  $("#worktree-delivery").hidden = !context.worktree_id;
}

function openProjectPanel() {
  draftProjectContext = {
    ...projectContext,
    selected_files: [...(projectContext.selected_files || [])],
  };
  elements.projectPanel.classList.add("open");
  elements.projectBackdrop.classList.add("open");
  renderProjectList();
  if (draftProjectContext.project_path) {
    openProjectDirectory(draftProjectContext.relative_path || ".");
  }
  updateWorktreeControls();
  if (draftProjectContext.worktree_id) {
    loadWorktreeDelivery().catch((error) => {
      $("#worktree-git-feedback").textContent = error.message;
    });
  }
}

function closeProjectPanel() {
  elements.projectPanel.classList.remove("open");
  elements.projectBackdrop.classList.remove("open");
}

function renderProjectList(filter = "") {
  const query = filter.trim().toLocaleLowerCase();
  elements.projectList.innerHTML = "";
  projects.filter((item) => !query || `${item.name} ${item.path}`.toLocaleLowerCase().includes(query))
    .forEach((item) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = item.path === draftProjectContext.project_path ? "active" : "";
      button.innerHTML = "<i>▱</i><span><strong></strong><small></small></span><b></b>";
      button.querySelector("strong").textContent = item.name;
      button.querySelector("small").textContent = item.path;
      button.querySelector("b").textContent = item.kind;
      button.addEventListener("click", () => {
        draftProjectContext = {
          project_name: item.name,
          project_path: item.path,
          project_id: item.project_id,
          project_host_id: item.project_host_id,
          portable_key: item.portable_key,
          relative_path: ".",
          selected_files: [],
        };
        renderProjectList(elements.projectSearch.value);
        updateWorktreeControls();
        openProjectDirectory(".");
      });
      elements.projectList.append(button);
    });
}

async function openProjectDirectory(relativePath) {
  if (!draftProjectContext.project_path) return;
  const params = new URLSearchParams({
    project_path: draftProjectContext.project_path,
    relative_path: relativePath,
  });
  const response = await apiFetch(`/api/projects/tree?${params}`);
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "无法读取项目目录");
  draftProjectContext.relative_path = payload.relative_path;
  elements.projectBrowser.hidden = false;
  const crumbs = $("#project-breadcrumbs");
  crumbs.innerHTML = "";
  const parts = payload.relative_path === "." ? [] : payload.relative_path.split("/");
  [{label: payload.project.name, path: "."}, ...parts.map((part, index) => ({
    label: part, path: parts.slice(0, index + 1).join("/"),
  }))].forEach((item) => {
    const button = document.createElement("button");
    button.type = "button"; button.textContent = item.label;
    button.addEventListener("click", () => openProjectDirectory(item.path));
    crumbs.append(button);
  });
  elements.projectTree.innerHTML = "";
  payload.entries.forEach((item) => {
    const row = document.createElement("div");
    row.className = `project-tree-row ${item.type}`;
    if (item.type === "directory") {
      row.innerHTML = "<button type=\"button\"><i>▸</i><span></span></button>";
      row.querySelector("span").textContent = item.name;
      row.querySelector("button").addEventListener("click", () => openProjectDirectory(item.path));
    } else {
      row.innerHTML = "<label><input type=\"checkbox\"><i>·</i><span></span></label>";
      row.querySelector("span").textContent = item.name;
      const checkbox = row.querySelector("input");
      checkbox.checked = draftProjectContext.selected_files.includes(item.path);
      checkbox.addEventListener("change", () => {
        const selected = new Set(draftProjectContext.selected_files);
        checkbox.checked ? selected.add(item.path) : selected.delete(item.path);
        draftProjectContext.selected_files = [...selected].slice(0, 20);
        updateProjectSummary();
      });
    }
    elements.projectTree.append(row);
  });
  updateProjectSummary();
  await loadProjectProfile();
}

async function loadProjectProfile() {
  const host = $("#project-profile");
  if (!draftProjectContext.project_path) {
    host.hidden = true;
    return;
  }
  host.hidden = false;
  $("#project-profile-summary").textContent = "正在读取本机默认值和 AGENTS 规则…";
  const params = new URLSearchParams({
    project_path: draftProjectContext.project_path,
    relative_path: draftProjectContext.relative_path || ".",
  });
  if (draftProjectContext.source_project_path) {
    params.set("source_project_path", draftProjectContext.source_project_path);
  }
  try {
    const response = await apiFetch(`/api/projects/profile?${params}`);
    const profile = await response.json();
    if (!response.ok) throw new Error(profile.detail || "项目配置读取失败");
    $("#project-default-mode").value = profile.default_mode || "";
    $("#project-profile-summary").textContent = profile.configured
      ? `已配置默认 ${profile.default_mode === "plan" ? "Plan" : "Build"}`
      : "未单独配置，跟随系统 Build";
    const rules = $("#project-rule-list");
    rules.innerHTML = "";
    if (!profile.rules.length) {
      rules.innerHTML = '<p class="empty-realm">当前目录没有 AGENTS 规则。</p>';
    }
    profile.rules.forEach((rule) => {
      const details = document.createElement("details");
      details.innerHTML = "<summary><span></span><small></small></summary><pre></pre><button class=\"rule-edit\" type=\"button\">在编辑器中打开</button>";
      details.querySelector("span").textContent = `${rule.precedence}. ${rule.path}`;
      details.querySelector("small").textContent =
        `${rule.scope === "global" ? "全局" : "项目"}${rule.truncated ? " · 已截断" : ""} · ${rule.sha256.slice(0, 8)}`;
      details.querySelector("pre").textContent = rule.content;
      const edit = details.querySelector(".rule-edit");
      edit.hidden = rule.scope !== "project";
      if (!edit.hidden) {
        edit.addEventListener("click", () => loadGuidanceFile(
          rule.editable_relative_path || ".",
          rule.path.split(/[\\/]/).pop(),
        ));
      }
      rules.append(details);
    });
    if (activeCollaborationModeSource !== "user") {
      renderCollaborationMode(
        profile.effective_default_mode,
        profile.configured ? "project" : "system",
      );
    }
  } catch (error) {
    $("#project-profile-summary").textContent = error.message;
  }
}

async function loadGuidanceFile(
  relativePath = draftProjectContext.relative_path || ".",
  filename = $("#project-rule-filename").value,
) {
  if (!draftProjectContext.project_path) return;
  const feedback = $("#project-rule-feedback");
  feedback.textContent = "正在读取规则文件…";
  const params = new URLSearchParams({
    project_path: draftProjectContext.project_path,
    relative_path: relativePath,
    filename,
  });
  const response = await apiFetch(`/api/projects/guidance/file?${params}`);
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "规则文件读取失败");
  guidanceEditorDirectory = relativePath;
  guidanceExpectedSha256 = result.sha256;
  guidancePreviewSha256 = null;
  guidancePreviewToken = null;
  $("#project-rule-filename").value = filename;
  $("#project-rule-content").value = result.content;
  $("#project-rule-editor-path").textContent = `${relativePath} / ${filename}`;
  $("#project-rule-diff").textContent = "修改前必须先预览 diff。";
  $("#project-rule-apply").disabled = true;
  feedback.textContent = result.exists ? `已读取 · ${result.sha256.slice(0, 8)}` : "文件尚不存在；可预览新建 diff";
  await loadGuidanceHistory();
}

async function loadGuidanceHistory() {
  const list = $("#project-rule-history-list");
  if (!draftProjectContext.project_path) return;
  const params = new URLSearchParams({
    project_path: draftProjectContext.project_path,
    relative_path: guidanceEditorDirectory,
    filename: $("#project-rule-filename").value,
  });
  const response = await apiFetch(`/api/projects/guidance/history?${params}`);
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "规则历史读取失败");
  list.innerHTML = "";
  if (!result.items.length) {
    list.innerHTML = '<p class="empty-realm">尚无本机版本记录。</p>';
    return;
  }
  result.items.forEach((item) => {
    const row = document.createElement("div");
    row.className = "project-rule-version";
    row.innerHTML = "<span><code></code><small></small></span><div><button class=\"load-version\" type=\"button\">载入此版</button><button class=\"delete-version\" type=\"button\">删除</button></div>";
    row.querySelector("code").textContent = item.sha256.slice(0, 12);
    row.querySelector("small").textContent = `${new Date(item.created_at).toLocaleString()} · ${item.size} B`;
    row.querySelector(".load-version").addEventListener("click", async () => {
      const versionResponse = await apiFetch(
        `/api/projects/guidance/history/${encodeURIComponent(item.version_id)}?${params}`,
      );
      const version = await versionResponse.json();
      if (!versionResponse.ok) throw new Error(version.detail || "规则版本读取失败");
      $("#project-rule-content").value = version.content;
      guidancePreviewSha256 = null;
      guidancePreviewToken = null;
      $("#project-rule-apply").disabled = true;
      $("#project-rule-feedback").textContent = `已载入历史版本 ${version.sha256.slice(0, 8)}；必须重新预览 diff 才能恢复`;
    });
    row.querySelector(".delete-version").addEventListener("click", () => {
      deleteGuidanceHistory(item.version_id).catch((error) => {
        $("#project-rule-feedback").textContent = error.message;
      });
    });
    list.append(row);
  });
}

async function deleteGuidanceHistory(versionId = null) {
  const scope = versionId ? "这一条本机规则版本" : "当前规则文件的全部本机版本历史";
  if (!confirm(`确认删除${scope}？当前生效的 AGENTS 文件不会改变。`)) return;
  const endpoint = versionId
    ? `/api/projects/guidance/history/${encodeURIComponent(versionId)}`
    : "/api/projects/guidance/history";
  const response = await apiFetch(endpoint, {
    method: "DELETE",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      project_path: draftProjectContext.project_path,
      relative_path: guidanceEditorDirectory,
      filename: $("#project-rule-filename").value,
      confirmed: true,
    }),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "规则历史删除失败");
  $("#project-rule-feedback").textContent = `已删除 ${result.event.deleted_count} 条本机规则版本；当前规则未改动`;
  await loadGuidanceHistory();
}

function guidancePayload() {
  const threadId = sessionStorage.getItem("bigbox-thread-id") || crypto.randomUUID();
  sessionStorage.setItem("bigbox-thread-id", threadId);
  return {
    project_path: draftProjectContext.project_path,
    project_id: draftProjectContext.project_id || null,
    project_host_id: draftProjectContext.project_host_id || null,
    portable_key: draftProjectContext.portable_key || null,
    relative_path: guidanceEditorDirectory,
    source_project_path: draftProjectContext.source_project_path || null,
    source_project_id: draftProjectContext.source_project_id || null,
    source_project_host_id: draftProjectContext.source_project_host_id || null,
    source_portable_key: draftProjectContext.source_portable_key || null,
    filename: $("#project-rule-filename").value,
    content: $("#project-rule-content").value,
    expected_sha256: guidanceExpectedSha256,
    thread_id: threadId,
  };
}

async function previewGuidanceEdit() {
  const feedback = $("#project-rule-feedback");
  feedback.textContent = "正在生成确定性 diff…";
  const response = await apiFetch("/api/projects/guidance/preview", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify(guidancePayload()),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "规则 diff 生成失败");
  guidancePreviewSha256 = result.after_sha256;
  guidancePreviewToken = result.preview_token;
  $("#project-rule-diff").textContent = result.diff || "内容没有变化。";
  $("#project-rule-apply").disabled = !result.changed;
  feedback.textContent = result.changed ? "diff 已生成；确认后才会写入" : "内容没有变化";
}

async function applyGuidanceEdit() {
  const payload = guidancePayload();
  const normalizedPreview = guidancePreviewSha256;
  if (!normalizedPreview || !guidancePreviewToken) throw new Error("请先预览 diff");
  if (!confirm("确认按上方 diff 写入项目规则？此操作会修改项目文件。")) return;
  const feedback = $("#project-rule-feedback");
  feedback.textContent = "正在通过权限链写入规则…";
  const response = await apiFetch("/api/projects/guidance/apply", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({...payload, confirmed: true, preview_token: guidancePreviewToken}),
  });
  const result = await response.json();
  if (!response.ok) {
    const detail = typeof result.detail === "string" ? result.detail : result.detail?.code;
    throw new Error(detail || "规则写入失败");
  }
  guidanceExpectedSha256 = result.after_sha256;
  guidancePreviewSha256 = null;
  guidancePreviewToken = null;
  $("#project-rule-apply").disabled = true;
  feedback.textContent = `规则已原子写入并重新加载 · ${result.after_sha256.slice(0, 8)}`;
  await loadProjectProfile();
  await loadGuidanceHistory();
}

async function saveProjectProfile() {
  if (!draftProjectContext.project_path) return;
  const feedback = $("#project-profile-feedback");
  feedback.textContent = "正在保存本机项目默认值…";
  try {
    const value = $("#project-default-mode").value;
    const response = await apiFetch("/api/projects/profile", {
      method: "PUT", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        project_path: draftProjectContext.source_project_path || draftProjectContext.project_path,
        default_mode: value || null,
      }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "项目默认值保存失败");
    feedback.textContent = "项目默认值已保存；不会写入项目仓库";
    await loadProjectProfile();
  } catch (error) {
    feedback.textContent = error.message;
  }
}

function updateProjectSummary() {
  $("#project-selection-summary").textContent = draftProjectContext.project_name
    ? `${draftProjectContext.project_name} / ${draftProjectContext.relative_path || "."} · ${(draftProjectContext.selected_files || []).length} 个文件${draftProjectContext.worktree_id ? " · 隔离副本" : ""}`
    : "尚未选择项目";
  updateWorktreeControls();
}

async function createProjectWorktree() {
  if (!draftProjectContext.project_path) return;
  const threadId = sessionStorage.getItem("bigbox-thread-id") || crypto.randomUUID();
  sessionStorage.setItem("bigbox-thread-id", threadId);
  const response = await apiFetch("/api/worktrees", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      thread_id: threadId,
      execution_id: `task-${threadId}-${crypto.randomUUID()}`,
      project_context: draftProjectContext,
      base_ref: "HEAD",
    }),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "隔离副本创建失败");
  const sourceContext = draftProjectContext;
  draftProjectContext = {
    project_name: payload.worktree_path.split(/[\\/]/).pop(),
    project_path: payload.worktree_path,
    relative_path: ".",
    selected_files: [...(sourceContext.selected_files || [])],
    worktree_id: payload.worktree_id,
    source_project_path: sourceContext.project_path,
    source_project_id: sourceContext.project_id,
    source_project_host_id: sourceContext.project_host_id,
    source_portable_key: sourceContext.portable_key,
  };
  await loadProjects();
  await openProjectDirectory(".");
  updateProjectSummary();
  await loadWorktreeDelivery();
}

async function removeProjectWorktree() {
  if (!draftProjectContext.worktree_id) return;
  const response = await apiFetch(`/api/worktrees/${draftProjectContext.worktree_id}`, {
    method: "DELETE",
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "隔离副本清理失败");
  const sourcePath = draftProjectContext.source_project_path;
  const source = projects.find((item) => item.path === sourcePath);
  draftProjectContext = source ? {
    project_name: source.name,
    project_path: source.path,
    project_id: source.project_id,
    project_host_id: source.project_host_id,
    portable_key: source.portable_key,
    relative_path: ".",
    selected_files: [],
  } : {};
  await loadProjects();
  if (source) await openProjectDirectory(".");
  updateProjectSummary();
}

function selectedWorktreePaths() {
  return [...document.querySelectorAll("#worktree-git-files input:checked")]
    .map((input) => input.value);
}

async function loadWorktreeDelivery() {
  const id = draftProjectContext.worktree_id;
  if (!id) return;
  const feedback = $("#worktree-git-feedback");
  feedback.textContent = "正在核验隔离副本…";
  const [statusResponse, workingResponse, stagedResponse] = await Promise.all([
    apiFetch(`/api/worktrees/${id}/status`),
    apiFetch(`/api/worktrees/${id}/diff`),
    apiFetch(`/api/worktrees/${id}/diff?staged=true`),
  ]);
  const status = await statusResponse.json();
  const working = await workingResponse.json();
  const staged = await stagedResponse.json();
  if (!statusResponse.ok) throw new Error(status.detail || "Git 状态读取失败");
  $("#worktree-git-summary").textContent =
    `${status.branch} · ${status.files.length} 个变更 · 领先 ${status.ahead} / 落后 ${status.behind}`;
  const files = $("#worktree-git-files");
  files.innerHTML = "";
  status.files.forEach((file) => {
    const label = document.createElement("label");
    label.innerHTML = "<input type=\"checkbox\" checked><code></code><span></span>";
    label.querySelector("input").value = file.path;
    label.querySelector("code").textContent = `${file.index}${file.worktree}`;
    label.querySelector("span").textContent = file.path;
    files.append(label);
  });
  if (!status.files.length) files.innerHTML = '<p class="empty-realm">工作区干净，无待交付变更。</p>';
  const patches = [];
  if (working.patch) patches.push(`未暂存\n${working.patch}`);
  if (staged.patch) patches.push(`已暂存\n${staged.patch}`);
  $("#worktree-git-diff").textContent = patches.join("\n\n") || "暂无变更";
  feedback.textContent = "Git 状态已刷新";
  await loadManagedPullRequest().catch(() => {
    currentPullRequest = null;
    $("#worktree-pr-review").hidden = true;
  });
}

async function runWorktreeGitAction(action, payload) {
  const id = draftProjectContext.worktree_id;
  if (!id) return null;
  const response = await apiFetch(`/api/worktrees/${id}/${action}`, {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify(payload),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "Git 操作失败");
  await loadWorktreeDelivery();
  return result;
}

async function stageSelectedWorktreePaths(unstage = false) {
  const paths = selectedWorktreePaths();
  if (!paths.length) throw new Error("请先选择至少一个变更文件");
  await runWorktreeGitAction(unstage ? "unstage" : "stage", {paths});
}

async function commitManagedWorktree() {
  const message = $("#worktree-commit-message").value.trim();
  if (!message) throw new Error("请填写提交说明");
  const result = await runWorktreeGitAction("commit", {message});
  $("#worktree-commit-message").value = "";
  $("#worktree-git-feedback").textContent = `提交已创建：${result.head.slice(0, 8)}`;
}

async function pushManagedWorktree() {
  const {baseRemote, headRemote} = managedPullRequestRemotes();
  const pushRemote = headRemote || baseRemote;
  if (!confirm(`把当前隔离分支推送到 ${pushRemote}？不会强制推送。`)) return;
  const result = await runWorktreeGitAction(
    "push", {remote: pushRemote, set_upstream: true},
  );
  $("#worktree-git-feedback").textContent = `分支已推送：${result.branch}`;
}

function managedPullRequestRemotes() {
  return {
    baseRemote: $("#worktree-pr-base-remote").value.trim() || "origin",
    headRemote: $("#worktree-pr-head-remote").value.trim() || null,
  };
}

async function createManagedPullRequest() {
  const title = $("#worktree-pr-title").value.trim();
  if (!title) throw new Error("请填写 PR 标题");
  const {baseRemote, headRemote} = managedPullRequestRemotes();
  if (!confirm("在 GitHub 创建这个 Pull Request？")) return;
  const result = await runWorktreeGitAction("pull-request", {
    title,
    body: $("#worktree-pr-body").value,
    base: $("#worktree-pr-base").value.trim() || "main",
    remote: baseRemote,
    head_remote: headRemote,
    draft: $("#worktree-pr-draft").checked,
  });
  $("#worktree-git-feedback").textContent = result.url
    ? `Pull Request 已创建：${result.url}` : "Pull Request 已创建";
  await loadManagedPullRequest();
}

async function loadManagedPullRequest() {
  const id = draftProjectContext.worktree_id;
  if (!id) return;
  const {baseRemote, headRemote} = managedPullRequestRemotes();
  const params = new URLSearchParams({remote: baseRemote});
  if (headRemote) params.set("head_remote", headRemote);
  const response = await apiFetch(
    `/api/worktrees/${id}/pull-request?${params.toString()}`,
  );
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "PR 状态读取失败");
  currentPullRequest = result;
  $("#worktree-pr-review").hidden = false;
  $("#worktree-pr-summary").textContent = `#${result.number} · ${result.title}`;
  $("#worktree-pr-state").textContent =
    `${result.state} · ${result.merge_state || "UNKNOWN"} · 评审 ${result.review_decision || "未要求"}${result.merge_queue ? ` · 队列 ${result.merge_queue.state} #${result.merge_queue.position}${result.merge_queue.jump ? " · 队首优先" : ""}` : result.auto_merge_requested ? " · 自动合并等待中" : ""}`;
  const forkBlocked = result.cross_repository && !result.head_remote_bound;
  const collaborationSummary = $("#worktree-pr-collaboration-summary");
  collaborationSummary.textContent = forkBlocked
    ? `跨仓库 PR · head ${result.head_repository} · 未绑定匹配的 head remote，远端修改已锁定`
    : result.cross_repository
      ? `跨仓库 PR · head ${result.head_repository} · 已绑定 ${result.head_remote}`
    : `待评审：${(result.review_requests || []).join(", ") || "无"} · 标签：${(result.labels || []).join(", ") || "无"} · 里程碑：${result.milestone || "无"}`;
  collaborationSummary.classList.toggle("blocked", forkBlocked);
  $("#worktree-pr-title").value = result.title || "";
  $("#worktree-pr-base").value = result.base || "main";
  const checks = $("#worktree-pr-checks");
  checks.innerHTML = "";
  (result.checks || []).forEach((check) => {
    const row = document.createElement("article");
    row.className = check.passed ? "passed" : "blocked";
    const name = document.createElement("strong");
    name.textContent = check.name || "检查";
    const state = document.createElement("span");
    state.textContent = check.conclusion || check.status || "UNKNOWN";
    row.append(name, state);
    checks.append(row);
  });
  if (!result.checks?.length) checks.innerHTML = '<p class="empty-realm">没有配置远端检查。</p>';
  renderManagedPullRequestMergeGroup(result, forkBlocked);
  const conversation = $("#worktree-pr-conversation");
  conversation.innerHTML = "";
  [...(result.reviews || []), ...(result.comments || [])].forEach((item) => {
    const article = document.createElement("article");
    const header = document.createElement("strong");
    const location = item.path ? ` · ${item.path}${item.line ? `:${item.line}` : ""}` : "";
    header.textContent = `${item.author || "unknown"}${item.state ? ` · ${item.state}` : ""}${location}`;
    const body = document.createElement("p");
    body.textContent = item.body || "（无正文）";
    article.append(header, body);
    conversation.append(article);
  });
  if (!conversation.children.length) conversation.innerHTML = '<p class="empty-realm">暂无评审意见。</p>';
  renderManagedPullRequestThreads(result, forkBlocked);
  renderManagedPullRequestFiles(result, forkBlocked);
  $("#worktree-pr-update").disabled = result.state !== "OPEN" || forkBlocked;
  $("#worktree-pr-collaboration-update").disabled =
    result.state !== "OPEN" || forkBlocked;
  $("#worktree-pr-queue").disabled = !(
    result.state === "OPEN" && !result.draft && !forkBlocked
    && !result.merge_queue && !result.auto_merge_requested
    && !["CHANGES_REQUESTED", "REVIEW_REQUIRED"].includes(result.review_decision)
  );
  $("#worktree-pr-dequeue").disabled = !(
    result.state === "OPEN" && !forkBlocked && Boolean(result.merge_queue)
  );
  $("#worktree-pr-branch-update").disabled = !(
    result.state === "OPEN" && !forkBlocked && !result.merge_queue
  );
  $("#worktree-pr-merge").disabled = !(
    result.state === "OPEN" && !result.draft && result.merge_state === "CLEAN"
    && !forkBlocked
    && result.checks_passed
    && !["CHANGES_REQUESTED", "REVIEW_REQUIRED"].includes(result.review_decision)
  );
}

function renderManagedPullRequestMergeGroup(result, forkBlocked) {
  const panel = $("#worktree-pr-merge-group-panel");
  const container = $("#worktree-pr-merge-group");
  const group = result.merge_group;
  panel.hidden = !result.merge_queue;
  container.innerHTML = "";
  if (!result.merge_queue) return;
  const summary = document.createElement("article");
  summary.className = group?.state === "PASSED" ? "passed"
    : group?.state === "RUNNING" ? "running" : "blocked";
  const title = document.createElement("strong");
  title.textContent = group?.head_oid
    ? `${group.state} · merge ${group.head_oid.slice(0, 12)}`
    : `${group?.state || "NOT_FOUND"} · 等待 GitHub 创建合并组运行`;
  const note = document.createElement("small");
  note.textContent = group?.reason || `${group.runs.length} 个 GitHub Actions workflow`;
  summary.append(title, note);
  container.append(summary);
  (group?.runs || []).forEach((run) => {
    const article = document.createElement("article");
    article.className = run.retryable ? "blocked"
      : run.status === "completed" && run.conclusion === "success" ? "passed" : "running";
    const head = document.createElement("div");
    const name = document.createElement("strong");
    name.textContent = `${run.name} · attempt ${run.run_attempt}`;
    const state = document.createElement("span");
    state.textContent = run.conclusion || run.status;
    head.append(name, state);
    article.append(head);
    (run.failed_jobs || []).forEach((job) => {
      const failure = document.createElement("small");
      failure.textContent = `失败 job：${job.name}`;
      article.append(failure);
    });
    if (run.retryable) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = "重跑失败 jobs";
      button.disabled = forkBlocked || result.state !== "OPEN" || !group.head_oid;
      button.addEventListener("click", () => {
        retryManagedPullRequestMergeGroup(run.id, run.run_attempt, group.head_oid)
          .catch(showWorktreeGitError);
      });
      article.append(button);
    }
    container.append(article);
  });
}

async function retryManagedPullRequestMergeGroup(runId, runAttempt, mergeGroupOid) {
  const id = draftProjectContext.worktree_id;
  if (!id || !currentPullRequest) throw new Error("请先读取 Pull Request");
  const {baseRemote, headRemote} = managedPullRequestRemotes();
  if (!confirm(`重跑当前合并组中这个 workflow 的失败 jobs？\nPR head、merge group 和 attempt 都会再次核对。`)) return;
  const response = await apiFetch(
    `/api/worktrees/${id}/pull-request/merge-group/retry-failed`,
    {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        expected_head_oid: currentPullRequest.head_oid,
        expected_merge_group_oid: mergeGroupOid,
        workflow_run_id: runId, expected_run_attempt: runAttempt,
        remote: baseRemote, head_remote: headRemote, confirmed: true,
      }),
    },
  );
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "失败 jobs 重跑请求失败");
  $("#worktree-git-feedback").textContent =
    `GitHub 已接受 run ${result.workflow_run_id} 的失败 jobs 重跑请求。`;
  await loadManagedPullRequest();
}

function renderManagedPullRequestThreads(result, forkBlocked) {
  const container = $("#worktree-pr-threads");
  container.innerHTML = "";
  (result.review_threads || []).forEach((thread) => {
    const article = document.createElement("article");
    article.className = thread.resolved ? "resolved" : "open";
    const header = document.createElement("div");
    const title = document.createElement("strong");
    title.textContent = `${thread.path || "代码"}${thread.line ? `:${thread.line}` : ""} · ${thread.resolved ? "已解决" : "待处理"}${thread.outdated ? " · 已过时" : ""}`;
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = thread.resolved ? "重新打开" : "标记已解决";
    button.disabled = result.state !== "OPEN" || forkBlocked
      || (thread.resolved ? !thread.viewer_can_unresolve : !thread.viewer_can_resolve);
    button.addEventListener("click", () => {
      updateManagedPullRequestReviewThread(thread.id, !thread.resolved)
        .catch(showWorktreeGitError);
    });
    header.append(title, button);
    article.append(header);
    (thread.comments || []).forEach((comment) => {
      const commentElement = document.createElement("div");
      const author = document.createElement("strong");
      author.textContent = comment.author || "unknown";
      const body = document.createElement("p");
      body.textContent = comment.body || "（无正文）";
      commentElement.append(author, body);
      article.append(commentElement);
    });
    if (thread.comments_truncated) {
      const note = document.createElement("small");
      note.textContent = "此 thread 超过 100 条评论，请在 GitHub 查看其余内容。";
      article.append(note);
    }
    container.append(article);
  });
  if (!container.children.length) {
    container.innerHTML = '<p class="empty-realm">没有代码 Review Thread。</p>';
  }
}

function renderManagedPullRequestFiles(result, forkBlocked) {
  const container = $("#worktree-pr-files");
  container.innerHTML = "";
  (result.files || []).forEach((file) => {
    const row = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = file.viewed;
    input.disabled = result.state !== "OPEN" || forkBlocked;
    input.addEventListener("change", () => {
      input.disabled = true;
      updateManagedPullRequestFileViewed(file.path, input.checked)
        .catch(showWorktreeGitError);
    });
    const text = document.createElement("span");
    text.textContent = `${file.path} · +${file.additions} −${file.deletions} · ${file.change_type}`;
    row.append(input, text);
    container.append(row);
  });
  if (!container.children.length) {
    container.innerHTML = '<p class="empty-realm">没有变更文件。</p>';
  }
}

async function updateManagedPullRequestReviewThread(threadId, resolved) {
  const id = draftProjectContext.worktree_id;
  if (!id || !currentPullRequest) throw new Error("请先读取 Pull Request");
  const {baseRemote, headRemote} = managedPullRequestRemotes();
  if (!confirm(`${resolved ? "解决" : "重新打开"}这个代码讨论？\n执行时会锁定当前 PR head。`)) return;
  const response = await apiFetch(`/api/worktrees/${id}/pull-request/review-thread`, {
    method: "PATCH", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      expected_head_oid: currentPullRequest.head_oid, thread_id: threadId, resolved,
      remote: baseRemote, head_remote: headRemote, confirmed: true,
    }),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "Review Thread 更新失败");
  await loadManagedPullRequest();
  $("#worktree-git-feedback").textContent = resolved ? "代码讨论已解决" : "代码讨论已重新打开";
}

async function updateManagedPullRequestFileViewed(path, viewed) {
  const id = draftProjectContext.worktree_id;
  if (!id || !currentPullRequest) throw new Error("请先读取 Pull Request");
  const {baseRemote, headRemote} = managedPullRequestRemotes();
  const response = await apiFetch(`/api/worktrees/${id}/pull-request/file-viewed`, {
    method: "PATCH", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      expected_head_oid: currentPullRequest.head_oid, path, viewed,
      remote: baseRemote, head_remote: headRemote, confirmed: true,
    }),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "文件查看状态更新失败");
  await loadManagedPullRequest();
  $("#worktree-git-feedback").textContent = viewed ? "文件已标记为看过" : "文件已恢复为未查看";
}

function pullRequestValueList(selector) {
  return $(selector).value.split(/[,\n]/).map((value) => value.trim()).filter(Boolean);
}

async function updateManagedPullRequestCollaboration() {
  const id = draftProjectContext.worktree_id;
  if (!id || !currentPullRequest) throw new Error("请先读取 Pull Request");
  if (currentPullRequest.cross_repository && !currentPullRequest.head_remote_bound) {
    throw new Error("跨仓库 PR 尚未绑定 head remote，只允许读取");
  }
  const {baseRemote, headRemote} = managedPullRequestRemotes();
  const payload = {
    expected_head_oid: currentPullRequest.head_oid,
    add_reviewers: pullRequestValueList("#worktree-pr-add-reviewers"),
    remove_reviewers: pullRequestValueList("#worktree-pr-remove-reviewers"),
    add_labels: pullRequestValueList("#worktree-pr-add-labels"),
    remove_labels: pullRequestValueList("#worktree-pr-remove-labels"),
    milestone: $("#worktree-pr-milestone").value.trim() || null,
    clear_milestone: $("#worktree-pr-clear-milestone").checked,
    remote: baseRemote, head_remote: headRemote, confirmed: true,
  };
  if (![payload.add_reviewers, payload.remove_reviewers, payload.add_labels,
    payload.remove_labels].some((values) => values.length)
    && !payload.milestone && !payload.clear_milestone) {
    throw new Error("请填写至少一项协作修改");
  }
  if (!confirm(`更新 PR #${currentPullRequest.number} 的评审人、标签或里程碑？\n执行时会重新核验 head。`)) return;
  const response = await apiFetch(
    `/api/worktrees/${id}/pull-request/collaboration`,
    {method: "PATCH", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload)},
  );
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "PR 协作信息更新失败");
  ["#worktree-pr-add-reviewers", "#worktree-pr-remove-reviewers",
    "#worktree-pr-add-labels", "#worktree-pr-remove-labels",
    "#worktree-pr-milestone"].forEach((selector) => { $(selector).value = ""; });
  $("#worktree-pr-clear-milestone").checked = false;
  await loadManagedPullRequest();
  $("#worktree-git-feedback").textContent = `Pull Request #${result.number} 协作信息已更新`;
}

async function updateManagedPullRequest() {
  const id = draftProjectContext.worktree_id;
  if (!id || !currentPullRequest) throw new Error("请先读取 Pull Request");
  const {baseRemote, headRemote} = managedPullRequestRemotes();
  if (!confirm("更新 GitHub 上的 Pull Request 标题、说明和目标分支？")) return;
  const response = await apiFetch(`/api/worktrees/${id}/pull-request`, {
    method: "PATCH", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({title: $("#worktree-pr-title").value.trim(),
      body: $("#worktree-pr-body").value,
      base: $("#worktree-pr-base").value.trim() || "main",
      head_remote: headRemote, remote: baseRemote, confirmed: true}),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "PR 更新失败");
  await loadManagedPullRequest();
  $("#worktree-git-feedback").textContent = `Pull Request #${result.number} 已更新`;
}

async function updateManagedPullRequestBranch() {
  const id = draftProjectContext.worktree_id;
  if (!id || !currentPullRequest) throw new Error("请先读取 Pull Request");
  if (currentPullRequest.merge_queue) throw new Error("请先把 Pull Request 移出合并队列");
  const {baseRemote, headRemote} = managedPullRequestRemotes();
  const method = $("#worktree-pr-branch-update-method").value;
  const shortHead = currentPullRequest.head_oid.slice(0, 12);
  if (!confirm(`用 ${method === "rebase" ? "rebase" : "merge"} 更新 PR #${currentPullRequest.number} 的 head？\n将锁定当前 head ${shortHead}，不会重置本机副本。`)) return;
  const response = await apiFetch(`/api/worktrees/${id}/pull-request/update-branch`, {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      expected_head_oid: currentPullRequest.head_oid, method,
      remote: baseRemote, head_remote: headRemote, confirmed: true,
    }),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "PR head 分支更新失败");
  await loadManagedPullRequest();
  $("#worktree-git-feedback").textContent = result.changed
    ? `PR head 已更新${result.local_head_stale ? "；本机副本落后，请先同步再继续推送" : ""}`
    : "PR head 已经是最新状态";
}

async function mergeManagedPullRequest() {
  const id = draftProjectContext.worktree_id;
  if (!id || !currentPullRequest) throw new Error("请先读取 Pull Request");
  const {baseRemote, headRemote} = managedPullRequestRemotes();
  const shortHead = currentPullRequest.head_oid.slice(0, 12);
  if (!confirm(`确认合并 PR #${currentPullRequest.number}？\n将锁定已检查的 head ${shortHead}，若远端变化会拒绝。`)) return;
  const response = await apiFetch(`/api/worktrees/${id}/pull-request/merge`, {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({expected_head_oid: currentPullRequest.head_oid,
      method: $("#worktree-pr-merge-method").value,
      delete_branch: $("#worktree-pr-delete-branch").checked,
      remote: baseRemote, head_remote: headRemote, confirmed: true}),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "安全合并失败");
  await loadManagedPullRequest();
  $("#worktree-git-feedback").textContent = result.changed ? "Pull Request 已安全合并" : "Pull Request 已经合并";
}

async function enqueueManagedPullRequest() {
  const id = draftProjectContext.worktree_id;
  if (!id || !currentPullRequest) throw new Error("请先读取 Pull Request");
  const {baseRemote, headRemote} = managedPullRequestRemotes();
  const priority = $("#worktree-pr-queue-priority").value;
  const shortHead = currentPullRequest.head_oid.slice(0, 12);
  if (!confirm(`把 PR #${currentPullRequest.number} 加入仓库要求的合并队列？\n将锁定 head ${shortHead}${priority === "front" ? "，并请求移到队首" : ""}，且不会回退为普通合并。`)) return;
  const response = await apiFetch(`/api/worktrees/${id}/pull-request/queue`, {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      expected_head_oid: currentPullRequest.head_oid,
      remote: baseRemote, head_remote: headRemote, priority, confirmed: true,
    }),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "加入合并队列失败");
  await loadManagedPullRequest();
  $("#worktree-git-feedback").textContent = result.queue_requested
    ? "Pull Request 已进入合并队列等待" : "Pull Request 已由队列完成合并";
}

async function loadManagedPullRequestBatch() {
  const feedback = $("#worktree-pr-batch-feedback");
  feedback.textContent = "正在逐项读取受管 PR…";
  const worktreesResponse = await apiFetch("/api/worktrees");
  const worktrees = await worktreesResponse.json();
  if (!worktreesResponse.ok) throw new Error(worktrees.detail || "受管副本读取失败");
  const active = (worktrees.items || []).filter((item) => item.status === "active").slice(0, 20);
  if (!active.length) throw new Error("当前没有可扫描的受管副本");
  const {baseRemote, headRemote} = managedPullRequestRemotes();
  const response = await apiFetch("/api/pull-requests/managed/batch/status", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({items: active.map((item) => ({
      worktree_id: item.worktree_id, remote: baseRemote, head_remote: headRemote,
    }))}),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "批量 PR 读取失败");
  managedPullRequestBatch = result.items || [];
  managedPullRequestStackPlan = null;
  $("#worktree-pr-stack-list").innerHTML = '<p class="empty-realm">选择同一原生 stack 的全部 PR 后预览。</p>';
  $("#worktree-pr-stack-refresh").disabled = true;
  $("#worktree-pr-stack-conflicts").disabled = true;
  const list = $("#worktree-pr-batch-list");
  list.innerHTML = "";
  managedPullRequestBatch.forEach((item) => {
    const row = document.createElement("label");
    row.className = `worktree-pr-batch-row ${item.status}`;
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = item.worktree_id;
    input.disabled = item.status !== "succeeded" || item.pull_request.state !== "OPEN"
      || (item.pull_request.cross_repository && !item.pull_request.head_remote_bound);
    input.addEventListener("change", () => {
      managedPullRequestStackPlan = null;
      $("#worktree-pr-stack-refresh").disabled = true;
      $("#worktree-pr-stack-conflicts").disabled = true;
      $("#worktree-pr-stack-plan").disabled = !document.querySelector(
        "#worktree-pr-batch-list input:checked",
      );
    });
    const text = document.createElement("span");
    text.textContent = item.status === "succeeded"
      ? `#${item.pull_request.number} · ${item.pull_request.title} · ${item.pull_request.review_decision || "未要求评审"}`
      : `${item.worktree_id.slice(-8)} · ${item.error}`;
    row.append(input, text);
    list.append(row);
  });
  $("#worktree-pr-batch-apply").disabled = !managedPullRequestBatch.some(
    (item) => item.status === "succeeded" && item.pull_request.state === "OPEN"
      && (!item.pull_request.cross_repository || item.pull_request.head_remote_bound),
  );
  $("#worktree-pr-stack-plan").disabled = true;
  feedback.textContent = `扫描完成：${result.succeeded} 个可读，${result.failed} 个失败`;
}

async function applyManagedPullRequestBatch() {
  const selected = new Set(
    [...document.querySelectorAll("#worktree-pr-batch-list input:checked")]
      .map((input) => input.value),
  );
  if (!selected.size) throw new Error("请先选择至少一个受管 PR");
  const addReviewers = pullRequestValueList("#worktree-pr-batch-reviewers");
  const addLabels = pullRequestValueList("#worktree-pr-batch-labels");
  const removeLabels = pullRequestValueList("#worktree-pr-batch-remove-labels");
  const milestone = $("#worktree-pr-batch-milestone").value.trim() || null;
  if (!addReviewers.length && !addLabels.length && !removeLabels.length && !milestone) {
    throw new Error("请填写至少一项批量协作修改");
  }
  const items = managedPullRequestBatch
    .filter((item) => selected.has(item.worktree_id) && item.status === "succeeded")
    .map((item) => ({
      worktree_id: item.worktree_id,
      expected_head_oid: item.pull_request.head_oid,
      add_reviewers: addReviewers, add_labels: addLabels, remove_labels: removeLabels,
      milestone, remote: item.remote, head_remote: item.head_remote,
    }));
  if (!confirm(`对 ${items.length} 个 PR 执行批量协作修改？\n每个 PR 会独立重读和审计，部分失败不会伪装成整体成功。`)) return;
  const response = await apiFetch("/api/pull-requests/managed/batch/collaboration", {
    method: "PATCH", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({items, confirmed: true}),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "批量 PR 协作修改失败");
  $("#worktree-pr-batch-feedback").textContent =
    `批量完成：${result.succeeded} 个成功，${result.failed} 个失败`
    + (result.failed ? `；${result.items.filter((item) => item.status === "failed").map((item) => item.error).join("；")}` : "");
  await loadManagedPullRequestBatch();
}

function selectedManagedPullRequestBindings() {
  const selected = new Set(
    [...document.querySelectorAll("#worktree-pr-batch-list input:checked")]
      .map((input) => input.value),
  );
  return managedPullRequestBatch
    .filter((item) => selected.has(item.worktree_id) && item.status === "succeeded")
    .map((item) => ({
      worktree_id: item.worktree_id, remote: item.remote,
      head_remote: item.head_remote,
    }));
}

async function planManagedPullRequestStack() {
  const items = selectedManagedPullRequestBindings();
  if (!items.length) throw new Error("请先选择 stack 中的全部受管 PR");
  const feedback = $("#worktree-pr-stack-feedback");
  feedback.textContent = "正在向 GitHub 核验原生 stack 与每个受管副本…";
  const response = await apiFetch("/api/pull-requests/managed/stack/plan", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({items}),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "原生 Stack 预览失败");
  managedPullRequestStackPlan = payload;
  const list = $("#worktree-pr-stack-list");
  list.innerHTML = "";
  (payload.entries || []).forEach((entry) => {
    const row = document.createElement("article");
    const title = document.createElement("strong");
    title.textContent = `${entry.position}. PR #${entry.number} · ${entry.title}`;
    const refs = document.createElement("small");
    refs.textContent = `${entry.base} ← ${entry.head} · ${entry.head_oid.slice(0, 12)}`;
    row.append(title, refs);
    list.append(row);
  });
  $("#worktree-pr-stack-refresh").disabled = false;
  $("#worktree-pr-stack-conflicts").disabled = false;
  feedback.textContent = `已确认 GitHub Stack #${payload.stack.number}：${payload.count} 层，将从第 1 层向上执行。`;
}

async function previewManagedPullRequestStackConflicts() {
  if (!managedPullRequestStackPlan) throw new Error("请先预览原生 Stack");
  const method = $("#worktree-pr-stack-method").value;
  const items = managedPullRequestStackPlan.entries.map((entry) => ({
    worktree_id: entry.worktree_id, expected_head_oid: entry.head_oid,
    remote: entry.remote, head_remote: entry.head_remote,
  }));
  const feedback = $("#worktree-pr-stack-feedback");
  feedback.textContent = "正在用本地 git merge-tree 逐层判定冲突（零写入）…";
  const response = await apiFetch("/api/pull-requests/managed/stack/conflict-preview", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({items, method}),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "冲突预览失败");
  const list = $("#worktree-pr-stack-list");
  list.innerHTML = "";
  const labels = {clean: "可自动重放", conflicted: "有冲突", blocked: "被下层阻断"};
  (payload.entries || []).forEach((entry) => {
    const row = document.createElement("article");
    row.className = entry.status === "clean" ? "passed" : "blocked";
    const title = document.createElement("strong");
    title.textContent = `${entry.position}. PR #${entry.number} · ${labels[entry.status] || entry.status}`;
    const detail = document.createElement("small");
    detail.textContent = entry.status === "conflicted"
      ? `冲突文件：${(entry.conflicted_files || []).join(", ")}`
      : entry.status === "blocked"
        ? `等待第 ${entry.blocked_by_position} 层解决后才能更新`
        : `预计执行：${entry.planned_command}`;
    row.append(title, detail);
    list.append(row);
  });
  $("#worktree-pr-stack-refresh").disabled = payload.conflicted > 0;
  const conflicted = (payload.entries || []).find((entry) => entry.status === "conflicted");
  feedback.textContent = conflicted
    ? `第 ${conflicted.position} 层存在冲突（本地 git 判定），自动更新已锁定；请对该层打开冲突修复副本。`
    : `本地判定无冲突：${payload.clean} 层全部可自动重放。`;
}

async function refreshManagedPullRequestStack() {
  if (!managedPullRequestStackPlan) throw new Error("请先重新预览原生 Stack");
  const method = $("#worktree-pr-stack-method").value;
  const items = managedPullRequestStackPlan.entries.map((entry) => ({
    worktree_id: entry.worktree_id, expected_head_oid: entry.head_oid,
    remote: entry.remote, head_remote: entry.head_remote,
  }));
  if (!confirm(`按第 1 层到第 ${items.length} 层更新 GitHub Stack？\n每层都会重新锁定 head；失败层以上全部停止。`)) return;
  $("#worktree-pr-stack-refresh").disabled = true;
  const response = await apiFetch("/api/pull-requests/managed/stack/refresh", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({items, method, confirmed: true}),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "原生 Stack 更新失败");
  managedPullRequestStackPlan = null;
  $("#worktree-pr-stack-feedback").textContent =
    `整栈执行完成：${payload.succeeded} 成功，${payload.failed} 失败，${payload.blocked} 因依赖被阻断。`;
  await loadManagedPullRequestBatch();
}

async function openPullRequestConflictWorkspace() {
  const id = draftProjectContext.worktree_id;
  if (!id || !currentPullRequest) throw new Error("请先读取 Pull Request");
  const {baseRemote, headRemote} = managedPullRequestRemotes();
  const response = await apiFetch(`/api/worktrees/${id}/pull-request/conflicts/workspace`, {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({remote: baseRemote, head_remote: headRemote}),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "冲突修复副本打开失败");
  managedPullRequestConflict = payload;
  const container = $("#worktree-pr-conflicts");
  container.innerHTML = "";
  const summary = document.createElement("p");
  summary.textContent =
    `隔离副本 ${payload.path} · base ${payload.base_oid.slice(0, 12)} → head ${payload.head_oid.slice(0, 12)}；只在此副本内编辑。`;
  container.append(summary);
  (payload.conflicted_files || []).forEach((file) => {
    const card = document.createElement("article");
    card.className = "blocked";
    const name = document.createElement("strong");
    name.textContent = file.path;
    card.append(name);
    (file.hunks || []).forEach((hunk) => {
      const block = document.createElement("pre");
      block.textContent = [
        `<<<<<<< ours (${hunk.ours_label})`,
        ...(hunk.ours || []),
        ...(hunk.base ? ["||||||| base", ...hunk.base] : []),
        "=======",
        ...(hunk.theirs || []),
        `>>>>>>> theirs (${hunk.theirs_label})`,
      ].join("\n");
      card.append(block);
    });
    container.append(card);
  });
  if (!payload.conflicted_files?.length)
    container.insertAdjacentHTML("beforeend", '<p class="empty-realm">没有未解决的冲突文件。</p>');
  $("#worktree-pr-conflict-resolve").disabled = !payload.conflicted_files?.length;
}

async function resolvePullRequestConflict() {
  const id = draftProjectContext.worktree_id;
  if (!id || !currentPullRequest || !managedPullRequestConflict)
    throw new Error("请先打开冲突修复副本");
  if (!confirm(
    "确认副本内冲突标记已清零、已 git add 且验证通过？\n将运行验证链并以非强推方式推送解决结果。"
  )) return;
  const {baseRemote, headRemote} = managedPullRequestRemotes();
  const response = await apiFetch(`/api/worktrees/${id}/pull-request/conflicts/resolve`, {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      conflict_worktree_id: managedPullRequestConflict.conflict_worktree_id,
      expected_head_oid: currentPullRequest.head_oid,
      remote: baseRemote, head_remote: headRemote, approved: true,
    }),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "冲突解决验证失败");
  $("#worktree-git-feedback").textContent = payload.pushed
    ? `冲突解决结果已推送：${payload.new_head_oid.slice(0, 12)}`
    : "验证链已通过，等待显式审批后推送。";
  await loadManagedPullRequest();
}

async function loadPullRequestCheckRecovery() {
  const id = draftProjectContext.worktree_id;
  if (!id || !currentPullRequest) throw new Error("请先读取 Pull Request");
  const {baseRemote, headRemote} = managedPullRequestRemotes();
  const params = new URLSearchParams({remote: baseRemote});
  if (headRemote) params.set("head_remote", headRemote);
  const response = await apiFetch(
    `/api/worktrees/${id}/pull-request/check-recovery?${params.toString()}`,
  );
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "检查恢复指引读取失败");
  const container = $("#worktree-pr-check-recovery-list");
  container.innerHTML = "";
  (payload.items || []).forEach((item) => {
    const row = document.createElement("article");
    row.className = "blocked";
    const title = document.createElement("strong");
    title.textContent = `${item.name} · ${item.provider_name || item.provider}`;
    const meta = document.createElement("small");
    meta.textContent =
      `${item.conclusion || item.status} · ${item.updated_at || "时间未知"} · ${item.url || "无链接"}`;
    const guidance = document.createElement("p");
    guidance.textContent = item.guidance;
    row.append(title, meta, guidance);
    container.append(row);
  });
  if (!payload.items?.length)
    container.innerHTML = '<p class="empty-realm">没有失败的检查。</p>';
}

async function dequeueManagedPullRequest() {
  const id = draftProjectContext.worktree_id;
  if (!id || !currentPullRequest) throw new Error("请先读取 Pull Request");
  if (!currentPullRequest.merge_queue) throw new Error("Pull Request 当前不在合并队列");
  const {baseRemote, headRemote} = managedPullRequestRemotes();
  const shortHead = currentPullRequest.head_oid.slice(0, 12);
  if (!confirm(`把 PR #${currentPullRequest.number} 移出合并队列？\n将重新核验 head ${shortHead} 和真实队列状态。`)) return;
  const response = await apiFetch(`/api/worktrees/${id}/pull-request/queue`, {
    method: "DELETE", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      expected_head_oid: currentPullRequest.head_oid,
      remote: baseRemote, head_remote: headRemote, confirmed: true,
    }),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "退出合并队列失败");
  await loadManagedPullRequest();
  $("#worktree-git-feedback").textContent = result.queue_removed
    ? "Pull Request 已退出合并队列" : "Pull Request 原本不在合并队列";
}

async function loadProjects() {
  try {
    const response = await apiFetch("/api/projects");
    const payload = await response.json();
    projects = payload.items || [];
    renderProjectList();
    updateProjectIndicators();
  } catch {
    elements.projectList.innerHTML = '<p class="empty-state">项目读取失败</p>';
  }
}

function resetWorkflow() {
  ["manager", "router", "plan", "agent", "verify"].forEach((name) => {
    const step = $(`#step-${name}`);
    step.className = "";
    step.querySelector("b").textContent = "待命";
  });
  ["task", "agent", "route", "memory", "verify", "duration"].forEach((name) => {
    const element = $(`#detail-${name}`);
    element.textContent = "—";
    element.removeAttribute("title");
  });
  $("#progress-list").innerHTML = '<li class="progress-empty">等待任务开始</li>';
  $("#plan-panel").hidden = true;
  $("#plan-step-list").innerHTML = "";
  $("#plan-risk").hidden = true;
  subagentProgressCards.clear();
}

function setStep(name, state) {
  const step = $(`#step-${name}`);
  step.className = state;
  step.querySelector("b").textContent = state === "active" ? "进行中"
    : state === "done" ? "完成" : state === "failed" ? "失败" : "待命";
}

/* Graph nodes that all belong to the Execute stage: the workflow diagram keeps
   Execute lit while they run instead of flickering it off and on per node. */
const WORKFLOW_NODE_LABELS = {
  decompose: "拆解子任务",
  parallel_subtasks: "并行执行子任务",
  collect_dynamic_subtasks: "汇总动态子任务",
  subtask_prepare: "准备子任务",
  subtask_advance: "推进子任务",
  synthesize_evidence: "汇总证据",
  final_response: "生成最终回复",
  finalize: "收尾归档",
};

const workflowStepForNode = (node) =>
  node === "manager" ? "manager" :
  node === "router" ? "router" :
  node === "planner" ? "plan" :
  node === "verifier" ? "verify" : "agent";

function failActiveWorkflowStep() {
  const current = document.querySelector(".workflow li.active");
  if (current) setStep(current.id.slice("step-".length), "failed");
}

function addProgressEntry(label, state = "active") {
  const list = $("#progress-list");
  list.querySelector(".progress-empty")?.remove();
  const item = document.createElement("li");
  item.className = state;
  item.innerHTML = `<i></i><span></span><time>${timestamp()}</time>`;
  item.querySelector("span").textContent = label;
  list.append(item);
  while (list.children.length > 60) list.firstElementChild.remove();
  item.scrollIntoView({block: "nearest"});
  return item;
}

function attachProgressDetail(item, summary) {
  if (!summary) return;
  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "progress-detail-toggle";
  toggle.textContent = "展开详情";
  const detail = document.createElement("div");
  detail.className = "progress-detail";
  detail.hidden = true;
  detail.textContent = summary;
  toggle.addEventListener("click", () => {
    detail.hidden = !detail.hidden;
    toggle.textContent = detail.hidden ? "展开详情" : "收起详情";
  });
  item.append(toggle, detail);
}

function renderPlanPanel(plan) {
  const steps = plan?.steps || [];
  const list = $("#plan-step-list");
  list.innerHTML = "";
  steps.forEach((text) => {
    const item = document.createElement("li");
    item.innerHTML = "<i></i><span></span>";
    item.querySelector("span").textContent = text;
    list.append(item);
  });
  const risk = $("#plan-risk");
  risk.hidden = !plan?.risk_note;
  if (plan?.risk_note) risk.textContent = `风险提示：${plan.risk_note}`;
  $("#plan-panel").hidden = steps.length === 0 && risk.hidden;
}

function markPlanStepsDone(count) {
  [...$("#plan-step-list").children].forEach((item, index) => {
    item.classList.toggle("done", index < count);
  });
}

async function controlSubagent(subagentId, action) {
  const response = await apiFetch(`/api/subagents/${encodeURIComponent(subagentId)}`, {
    method: "PATCH",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({action}),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "子 Agent 控制失败");
  return payload;
}

async function messageSubagent(subagentId) {
  const text = window.prompt("给这个子 Agent 补充指令");
  if (!text?.trim()) return;
  const response = await apiFetch(
    `/api/subagents/${encodeURIComponent(subagentId)}/messages`,
    {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({text}),
    },
  );
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "指令发送失败");
}

async function spawnSubagent(subagentId) {
  const request = window.prompt("新增子 Agent 要独立完成什么任务？");
  if (!request?.trim()) return;
  const agent = window.prompt(
    "选择 Agent：work_agent / knowledge_agent / creative_agent / manager_agent",
    "work_agent",
  );
  if (!agent?.trim()) return;
  const taskTypes = {
    work_agent: "coding", knowledge_agent: "research",
    creative_agent: "writing", manager_agent: "analysis",
  };
  const response = await apiFetch(
    `/api/subagents/${encodeURIComponent(subagentId)}/spawn`,
    {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        agent: agent.trim(),
        task_type: taskTypes[agent.trim()] || "analysis",
        request: request.trim(),
      }),
    },
  );
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "新增子 Agent 失败");
  renderSubagentProgress(payload);
}

function renderSubagentProgress(subtask) {
  if (!subtask.subagent_id) return;
  const item = addProgressEntry(`子 Agent · ${subtask.request}`);
  item.classList.add("subagent-progress");
  item.dataset.subagentId = subtask.subagent_id;
  const controls = document.createElement("div");
  controls.className = "subagent-progress-actions";
  const message = document.createElement("button");
  message.type = "button";
  message.textContent = "传话";
  message.addEventListener("click", () => {
    messageSubagent(subtask.subagent_id).catch((error) => {
      elements.runState.textContent = error.message;
    });
  });
  const spawn = document.createElement("button");
  spawn.type = "button";
  spawn.textContent = "增派";
  spawn.addEventListener("click", () => {
    spawnSubagent(subtask.subagent_id).catch((error) => {
      elements.runState.textContent = error.message;
    });
  });
  const pause = document.createElement("button");
  pause.type = "button";
  pause.textContent = "暂停";
  pause.disabled = true;
  pause.addEventListener("click", () => {
    const action = pause.dataset.paused === "true" ? "resume" : "pause";
    controlSubagent(subtask.subagent_id, action).then((result) => {
      const paused = ["pause_requested", "paused"].includes(result.status);
      pause.dataset.paused = String(paused);
      pause.textContent = paused ? "恢复" : "暂停";
    }).catch((error) => { elements.runState.textContent = error.message; });
  });
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.textContent = "取消";
  cancel.addEventListener("click", () => {
    controlSubagent(subtask.subagent_id, "cancel").catch((error) => {
      elements.runState.textContent = error.message;
    });
  });
  controls.append(message, spawn, pause, cancel);
  item.querySelector("span").after(controls);
  subagentProgressCards.set(subtask.subagent_id, {item, message, spawn, pause, cancel});
}

function updateSubagentProgress(value, status) {
  const card = subagentProgressCards.get(value.subagent_id);
  if (!card) return;
  const terminal = ["complete", "incomplete", "cancelled"].includes(status);
  card.item.className = `subagent-progress ${status === "complete" ? "done" : terminal ? "failed" : "active"}`;
  card.pause.dataset.paused = String(status === "paused" || status === "pause_requested");
  card.pause.textContent = card.pause.dataset.paused === "true" ? "恢复" : "暂停";
  [card.message, card.spawn, card.pause, card.cancel].forEach((button) => { button.disabled = terminal; });
}

async function refreshSubagentDagPanel(threadId) {
  const panel = $("#subagent-dag");
  if (!panel || !threadId) return;
  try {
    const [dagResponse, timelineResponse] = await Promise.all([
      apiFetch(`/api/threads/${encodeURIComponent(threadId)}/subagent-dag`),
      apiFetch(`/api/threads/${encodeURIComponent(threadId)}/subagent-timeline`),
    ]);
    if (!dagResponse.ok || !timelineResponse.ok) return;
    const dag = await dagResponse.json();
    const timeline = await timelineResponse.json();
    renderSubagentDag(dag);
    renderSubagentTimeline(timeline.items || []);
    panel.hidden = !dag.count && !(timeline.items || []).length;
  } catch {
    // The DAG panel is supplementary; the progress list stays authoritative.
  }
}

function renderSubagentDag(dag) {
  const list = $("#subagent-dag-nodes");
  if (!list) return;
  list.innerHTML = "";
  $("#subagent-dag-resume")?.remove();
  (dag.nodes || []).forEach((node) => {
    const item = document.createElement("li");
    item.className = `subagent-dag-node ${node.status}`;
    const deps = (node.depends_on || []).length ? ` ← ${node.depends_on.join(", ")}` : "";
    const blockedBy = node.blocked_reason?.blocked_by || [];
    const blocked = blockedBy.length
      ? ` · 受阻: ${blockedBy.map((b) => `${b.logical_task_id}(${b.status})`).join(", ")}`
      : "";
    const origin = node.origin === "handoff" ? " · 接力导入" : "";
    item.textContent = `${node.logical_task_id} [${node.agent}/${node.task_type}] ${node.status} r${node.revision}${deps}${blocked}${origin}`;
    list.appendChild(item);
  });
  const awaitingConfirm = (dag.nodes || []).some(
    (node) => node.origin === "handoff" && node.status === "paused",
  );
  if (awaitingConfirm) {
    const button = document.createElement("button");
    button.type = "button";
    button.id = "subagent-dag-resume";
    button.textContent = "确认恢复接力任务";
    button.addEventListener("click", () => {
      const threadId = sessionStorage.getItem("bigbox-thread-id");
      if (!threadId) return;
      apiFetch(
        `/api/threads/${encodeURIComponent(threadId)}/subagent-handoff/resume?confirm=true`,
        {method: "POST"},
      ).then(() => refreshSubagentDagPanel(threadId)).catch((error) => {
        elements.runState.textContent = error.message;
      });
    });
    list.after(button);
  }
}

function renderSubagentTimeline(items) {
  const list = $("#subagent-timeline");
  if (!list) return;
  list.innerHTML = "";
  items.forEach((entry) => {
    const item = document.createElement("li");
    const consumed = entry.consumed_at ? "已读" : "未读";
    item.textContent = `${entry.from} → ${entry.to} · ${entry.kind} · ${consumed} · ${entry.preview || ""}${entry.truncated ? "…" : ""}`;
    list.appendChild(item);
  });
}

function clearWelcome() {
  $("#welcome")?.remove();
}

function scrollConversationToBottom(behavior = "smooth") {
  requestAnimationFrame(() => {
    requestAnimationFrame(() => {
      elements.conversation.scrollTo({
        top: elements.conversation.scrollHeight,
        behavior,
      });
    });
  });
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;",
  })[character]);
}

function renderInlineMarkdown(value) {
  return escapeHtml(value)
    .replace(/`([^`\n]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\*([^*\n]+)\*/g, "<em>$1</em>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener">$1</a>');
}

function renderMarkdown(value) {
  const lines = String(value ?? "").replace(/\r\n/g, "\n").split("\n");
  const output = [];
  for (let index = 0; index < lines.length;) {
    const line = lines[index];
    if (line.startsWith("```")) {
      const code = [];
      for (index += 1; index < lines.length && !lines[index].startsWith("```"); index += 1) code.push(lines[index]);
      output.push(`<pre><code>${escapeHtml(code.join("\n"))}</code></pre>`);
      index += 1;
      continue;
    }
    if (line.includes("|") && index + 1 < lines.length &&
        /^\s*\|?[\s:|-]+\|[\s:|-]+\|?\s*$/.test(lines[index + 1])) {
      const body = [];
      let cursor = index + 2;
      while (cursor < lines.length && lines[cursor].includes("|")) body.push(lines[cursor++]);
      const cells = (row) => row.replace(/^\s*\||\|\s*$/g, "").split("|");
      output.push(`<div class="markdown-table-wrap"><table><thead><tr>${cells(line).map(
        (cell) => `<th>${renderInlineMarkdown(cell.trim())}</th>`
      ).join("")}</tr></thead><tbody>${body.map(
        (row) => `<tr>${cells(row).map((cell) => `<td>${renderInlineMarkdown(cell.trim())}</td>`).join("")}</tr>`
      ).join("")}</tbody></table></div>`);
      index = cursor;
      continue;
    }
    const heading = line.match(/^(#{1,6})\s+(.+)$/);
    if (heading) {
      const level = Math.min(heading[1].length + 1, 6);
      output.push(`<h${level}>${renderInlineMarkdown(heading[2])}</h${level}>`);
    } else if (/^\s*[-*+]\s+/.test(line)) {
      const items = [];
      while (index < lines.length && /^\s*[-*+]\s+/.test(lines[index])) {
        items.push(`<li>${renderInlineMarkdown(lines[index].replace(/^\s*[-*+]\s+/, ""))}</li>`);
        index += 1;
      }
      output.push(`<ul>${items.join("")}</ul>`);
      continue;
    } else if (/^\s*\d+\.\s+/.test(line)) {
      const items = [];
      while (index < lines.length && /^\s*\d+\.\s+/.test(lines[index])) {
        items.push(`<li>${renderInlineMarkdown(lines[index].replace(/^\s*\d+\.\s+/, ""))}</li>`);
        index += 1;
      }
      output.push(`<ol>${items.join("")}</ol>`);
      continue;
    } else if (/^\s*>\s?/.test(line)) {
      output.push(`<blockquote>${renderInlineMarkdown(line.replace(/^\s*>\s?/, ""))}</blockquote>`);
    } else if (line.trim()) {
      output.push(`<p>${renderInlineMarkdown(line)}</p>`);
    }
    index += 1;
  }
  return output.join("");
}

function quoteSnippet(content, limit) {
  const normalized = String(content ?? "").replace(/\s+/g, " ").trim();
  return normalized.length > limit ? `${normalized.slice(0, limit)}…` : normalized;
}

function renderQuotePreview() {
  elements.quotePreview.hidden = !activeQuote;
  elements.quotePreviewText.textContent = activeQuote
    ? quoteSnippet(activeQuote.snippet, 80)
    : "";
}

function setActiveQuote(message) {
  if (!message?.id || message.withdrawn) return;
  activeQuote = {
    message_id: message.id,
    snippet: quoteSnippet(message.content, 80),
  };
  renderQuotePreview();
  elements.command.focus();
}

function renderWithdrawnMessage(article) {
  article.classList.add("withdrawn-message");
  article.querySelector(".message-body").innerHTML = '<div class="withdrawn-placeholder">消息已撤回</div>';
}

async function withdrawMessage(article, message) {
  const button = article.querySelector(".withdraw-message");
  button.disabled = true;
  button.textContent = "撤回中…";
  try {
    const threadId = article.dataset.threadId;
    const response = await apiFetch(
      `/api/threads/${encodeURIComponent(threadId)}/messages/${encodeURIComponent(message.id)}/withdraw`,
      {method: "POST"},
    );
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || "撤回失败");
    message.withdrawn = true;
    if (activeQuote?.message_id === message.id) {
      activeQuote = null;
      renderQuotePreview();
    }
    renderWithdrawnMessage(article);
  } catch (error) {
    button.disabled = false;
    button.textContent = "撤回";
    elements.runState.textContent = error.message;
  }
}

function addMessage(kind, label, content, routing = null, message = {}) {
  clearWelcome();
  const article = document.createElement("article");
  article.className = `message ${kind}-message`;
  const threadId = sessionStorage.getItem("bigbox-thread-id") || REMOTE_THREAD_ID;
  if (message.id) article.dataset.messageId = message.id;
  article.dataset.threadId = threadId;
  const meta = document.createElement("div");
  meta.className = "message-meta";
  meta.innerHTML = `<strong></strong><time>${timestamp()}</time>`;
  meta.querySelector("strong").textContent = label;
  const body = document.createElement("div");
  body.className = "message-body";
  if (message.withdrawn) {
    article.append(meta, body);
    renderWithdrawnMessage(article);
    elements.conversation.append(article);
    scrollConversationToBottom();
    return article;
  }
  if (message.quote?.snippet) {
    const quote = document.createElement("div");
    quote.className = "quote-block";
    quote.textContent = quoteSnippet(message.quote.snippet, 60);
    body.append(quote);
  }
  if (routing) {
    const route = document.createElement("div");
    route.className = "route-strip";
    [routing.task_type, routing.selected_agent, routing.reason].filter(Boolean).forEach((value) => {
      const chip = document.createElement("span");
      chip.textContent = value;
      route.append(chip);
    });
    body.append(route);
  }
  const text = document.createElement("div");
  text.className = "markdown-content";
  const rawContent = String(content ?? "");
  const imageMatch = rawContent.match(/\[bigbox-image:([a-f0-9]{32})\]/i);
  const visibleContent = rawContent.replace(/\n*\[bigbox-image:[a-f0-9]{32}\]\s*/ig, "").trim();
  text.dataset.raw = visibleContent;
  text.innerHTML = renderMarkdown(visibleContent);
  body.append(text);
  if (imageMatch) {
    const link = document.createElement("a");
    link.className = "message-image-link";
    const imageEndpoint = `/api/attachments/${imageMatch[1]}/content`;
    link.target = "_blank";
    link.rel = "noopener";
    const image = document.createElement("img");
    image.className = "message-image";
    image.alt = "手机发送的图片";
    link.append(image);
    body.append(link);
    apiFetch(imageEndpoint)
      .then((response) => {
        if (!response.ok) throw new Error("图片读取失败");
        return response.blob();
      })
      .then((blob) => {
        const objectUrl = URL.createObjectURL(blob);
        link.href = objectUrl;
        image.src = objectUrl;
      })
      .catch(() => {
        image.alt = "图片读取失败";
      });
  }
  if (kind === "agent") {
    const copy = document.createElement("button");
    copy.className = "copy-message";
    copy.type = "button";
    copy.textContent = "复制结果";
    copy.addEventListener("click", async () => {
      await navigator.clipboard.writeText(text.dataset.raw || "");
      copy.textContent = "已复制";
      setTimeout(() => { copy.textContent = "复制结果"; }, 1400);
    });
    body.append(copy);
  }
  if (message.id && (kind === "user" || kind === "agent")) {
    const actions = document.createElement("div");
    actions.className = "message-actions";
    const quote = document.createElement("button");
    quote.type = "button";
    quote.className = "quote-message";
    quote.textContent = "引用";
    quote.addEventListener("click", () => setActiveQuote(message));
    actions.append(quote);
    if (kind === "user") {
      const withdraw = document.createElement("button");
      withdraw.type = "button";
      withdraw.className = "withdraw-message";
      withdraw.textContent = "撤回";
      withdraw.addEventListener("click", () => withdrawMessage(article, message));
      actions.append(withdraw);
    }
    body.append(actions);
  }
  article.append(meta, body);
  elements.conversation.append(article);
  scrollConversationToBottom();
  return article;
}

function persistedMessagePresentation(message, agent) {
  if (message.goal_continuation) {
    return {kind: "agent", label: `GOAL AUTO · 第 ${message.continuation_round || "?"} 轮`};
  }
  if (message.automation_id) {
    return {kind: "agent", label: "AUTOMATION"};
  }
  return message.role === "user"
    ? {kind: "user", label: "YOU"}
    : {kind: "agent", label: displayAgentName(agent || "AGENT")};
}

function setApprovalCardState(approvalId, decision) {
  const card = approvalCards.get(approvalId);
  if (!card) return;
  card.dataset.state = decision;
  const status = card.querySelector(".approval-status");
  const labels = {
    pending: "等待你的决定",
    approving: "正在批准…",
    denying: "正在拒绝…",
    approved: "已批准",
    denied: "已拒绝",
    timeout: "已超时",
    cancelled: "已取消",
  };
  status.textContent = labels[decision] || decision;
  card.querySelectorAll("button").forEach((button) => {
    button.disabled = decision !== "pending";
  });
  if (!["pending", "approving", "denying"].includes(decision)) {
    window.clearInterval(Number(card.dataset.timer || 0));
  }
}

async function submitApproval(request, approved) {
  const card = approvalCards.get(request.approval_id);
  if (!card) return;
  setApprovalCardState(request.approval_id, approved ? "approving" : "denying");
  try {
    const response = await apiFetch(
      `/api/runs/${encodeURIComponent(request.run_id)}/approvals/${encodeURIComponent(request.approval_id)}`,
      {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({approved}),
      },
    );
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || "审批提交失败");
    setApprovalCardState(request.approval_id, payload.decision);
  } catch (error) {
    card.querySelector(".approval-error").textContent =
      `${error.message}，可重新点击或刷新状态。`;
    setApprovalCardState(request.approval_id, "pending");
  }
}

function renderApprovalCard(request) {
  if (approvalCards.has(request.approval_id)) return approvalCards.get(request.approval_id);
  clearWelcome();
  const card = document.createElement("article");
  card.className = "approval-card";
  card.dataset.state = "pending";
  const header = document.createElement("header");
  const title = document.createElement("div");
  const risk = document.createElement("span");
  risk.className = `approval-risk ${request.risk_level || "execute"}`;
  const permissionException = request.kind === "permission_exception";
  risk.textContent = permissionException ? "单次例外" : (request.risk_level || "execute");
  const heading = document.createElement("strong");
  heading.textContent = request.tool_name || request.tool || "未知工具";
  title.append(risk, heading);
  const status = document.createElement("span");
  status.className = "approval-status";
  header.append(title, status);
  const summary = document.createElement("p");
  summary.textContent = request.summary || (permissionException
    ? "当前任务规则拦截了这次调用。批准只对这一组精确参数生效。"
    : "该工具调用需要你的明确批准。");
  const preview = document.createElement("dl");
  preview.className = "approval-preview";
  Object.entries(request.arguments_preview || {}).forEach(([key, value]) => {
    const term = document.createElement("dt");
    term.textContent = key;
    const description = document.createElement("dd");
    description.textContent = value;
    preview.append(term, description);
  });
  const note = document.createElement("small");
  note.textContent = permissionException
    ? "只允许这一次；不会修改全局或任务规则，应用重启后也不会恢复。"
    : "参数只保留在当前进程；若应用重启，必须恢复原任务并重新产生一次新审批。";
  const error = document.createElement("p");
  error.className = "approval-error";
  const actions = document.createElement("div");
  actions.className = "approval-actions";
  const deny = document.createElement("button");
  deny.type = "button";
  deny.className = "deny";
  deny.textContent = "拒绝";
  deny.addEventListener("click", () => submitApproval(request, false));
  const approve = document.createElement("button");
  approve.type = "button";
  approve.className = "approve";
  approve.textContent = permissionException ? "仅允许这一次" : "批准";
  approve.addEventListener("click", () => submitApproval(request, true));
  actions.append(deny, approve);
  card.append(header, summary, preview, note, error, actions);
  elements.conversation.append(card);
  approvalCards.set(request.approval_id, card);
  setApprovalCardState(request.approval_id, "pending");
  const expiresAt = Number(request.expires_at || 0) * 1000;
  if (expiresAt) {
    const timer = window.setInterval(() => {
      if (card.dataset.state !== "pending") return;
      const remaining = Math.max(0, Math.ceil((expiresAt - Date.now()) / 1000));
      status.textContent = remaining ? `等待决定 · ${remaining}s` : "等待超时确认";
    }, 1000);
    card.dataset.timer = String(timer);
  }
  scrollConversationToBottom();
  return card;
}

async function resumeInterruptedApproval(request) {
  const card = approvalCards.get(request.approval_id);
  if (!card) return;
  const button = card.querySelector("button");
  button.disabled = true;
  card.querySelector(".approval-status").textContent = "正在恢复原任务";
  activeRunId = request.run_id;
  elements.stopRun.hidden = false;
  try {
    const response = await apiFetch(
      `/api/runs/${encodeURIComponent(request.run_id)}/approvals/${encodeURIComponent(request.approval_id)}/resume`,
      {method: "POST"},
    );
    if (!response.ok || !response.body) {
      const payload = await response.json();
      throw new Error(payload.detail || "任务恢复失败");
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const {value, done} = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, {stream: true});
      const frames = buffer.split("\n\n");
      buffer = frames.pop() || "";
      for (const frame of frames) {
        const dataLine = frame.split("\n").find((line) => line.startsWith("data: "));
        if (!dataLine) continue;
        const event = JSON.parse(dataLine.slice(6));
        if (event.type === "CUSTOM" && event.name === "bigbox.approval_request") {
          renderApprovalCard(event.value);
        } else if (event.type === "CUSTOM" && event.name === "bigbox.approval_resolved") {
          setApprovalCardState(event.value.approval_id, event.value.decision);
        } else if (event.type === "RUN_ERROR") {
          throw new Error(event.message || "任务恢复失败");
        }
      }
    }
    card.dataset.state = "resume_requested";
    card.querySelector(".approval-status").textContent = "已恢复 · 旧审批未继承";
    sessionStorage.setItem("bigbox-thread-id", request.thread_id);
    await refreshConversationMessages(request.thread_id);
    await loadHistory();
  } catch (error) {
    card.querySelector(".approval-error").textContent = error.message;
    card.querySelector(".approval-status").textContent = "恢复失败，可重试";
    button.disabled = false;
  } finally {
    activeRunId = null;
    elements.stopRun.hidden = true;
    loadPendingApprovals();
  }
}

function renderInterruptedApprovalCard(request) {
  if (approvalCards.has(request.approval_id)) return approvalCards.get(request.approval_id);
  clearWelcome();
  const card = document.createElement("article");
  card.className = "approval-card interrupted";
  card.dataset.state = "interrupted";
  card.innerHTML = '<header><div><span class="approval-risk">已中断</span><strong></strong></div><span class="approval-status">等待恢复</span></header><p></p><small>不会继承旧审批或旧参数；恢复原 run 后会重新检查全部权限，并产生新的实时审批。</small><p class="approval-error"></p><div class="approval-actions"><button class="approve" type="button">恢复任务并重新审批</button></div>';
  card.querySelector("strong").textContent = request.tool_name || "中断的工具调用";
  card.querySelector("p").textContent = request.summary || "任务在等待审批时中断。";
  card.querySelector("button").addEventListener("click", () => resumeInterruptedApproval(request));
  elements.conversation.append(card);
  approvalCards.set(request.approval_id, card);
  return card;
}

async function loadPendingApprovals() {
  try {
    const response = await apiFetch("/api/approvals");
    if (!response.ok) return;
    const payload = await response.json();
    (payload.pending || []).forEach(renderApprovalCard);
    (payload.recoverable || []).forEach(renderInterruptedApprovalCard);
  } catch {
    // Approval status can be retried on the next refresh.
  }
}

async function loadStatus() {
  try {
    const response = await apiFetch("/api/status");
    if (!response.ok) throw new Error();
    const status = await response.json();
    const availability = status.model_runtime?.availability;
    $("#provider").textContent = `${status.provider}${availability === "unavailable" ? " · 不可用" : availability === "unverified" ? " · 未验证" : ""}`;
    $("#memory").textContent = status.memory;
    $("#version").textContent = status.version;
    if (!greenBottleBusy && !greenBottleDiagnosis) {
      const memoryStatus = status.memory_details?.status;
      setGreenBottleState(
        memoryStatus === "unavailable"
          ? "critical"
          : memoryStatus === "degraded"
          ? "attention"
          : "healthy",
      );
    }
  } catch {
    $("#provider").textContent = "离线";
    elements.runState.textContent = "状态异常";
    if (!greenBottleBusy) setGreenBottleState("critical");
  }
}

async function loadUsage() {
  try {
    const response = await apiFetch("/api/usage");
    if (!response.ok) throw new Error();
    const usage = await response.json();
    $("#usage-total").textContent = usage.total_calls;
    const list = $("#usage-list");
    list.querySelectorAll("[data-provider]").forEach((item) => item.remove());
    Object.entries(usage.providers).forEach(([provider, item]) => {
      const row = document.createElement("div");
      row.dataset.provider = provider;
      row.innerHTML = `<dt></dt><dd></dd>`;
      row.querySelector("dt").textContent = provider;
      row.querySelector("dd").textContent =
        `${item.calls} 次 · ${item.input_tokens + item.output_tokens + (item.cached_tokens || 0)} tokens`;
      list.append(row);
    });
    const cards = $("#usage-provider-cards");
    cards.innerHTML = "";
    Object.entries(usage.provider_status || {}).forEach(([provider, status]) => {
      const item = usage.providers[provider] || {};
      const card = document.createElement("article");
      card.className = "usage-provider-card";
      card.innerHTML = `<div><strong></strong><span></span></div><b></b><small></small>`;
      card.querySelector("strong").textContent = provider;
      card.querySelector("span").textContent =
        `${item.input_tokens || 0} in / ${item.output_tokens || 0} out / ${item.cached_tokens || 0} cache`;
      card.querySelector("b").textContent =
        status.quota === "unavailable" ? "额度未开放" :
        status.quota === "interactive_only" ? "CLI 查看额度" :
        status.quota === "console_only" ? "控制台查看额度" :
        status.quota === "admin_api_required" ? "需 Admin Key" : "支持官方用量";
      card.querySelector("small").textContent = status.note;
      cards.append(card);
    });
    await Promise.all([loadUsageStats(), loadUsageSuggestions()]);
  } catch {
    $("#usage-total").textContent = "读取失败";
  }
}

const usageWindowLabels = window.BigboxUsageView.WINDOW_LABELS;

async function loadUsageStats() {
  const container = $("#usage-window-stats");
  container.innerHTML = "";
  try {
    const response = await apiFetch("/api/usage/stats");
    if (!response.ok) throw new Error();
    const stats = await response.json();
    window.BigboxUsageView.windowCards(stats).forEach((view) => {
      const card = document.createElement("article");
      card.className = "usage-window-card";
      card.innerHTML =
        `<div><strong></strong><span></span></div><p></p><small></small><small></small>`;
      card.querySelector("strong").textContent = view.label;
      card.querySelector("span").textContent = view.summary;
      card.querySelector("p").textContent = view.latency;
      const notes = card.querySelectorAll("small");
      notes[0].textContent = view.tiers;
      notes[1].textContent = view.policies;
      container.append(card);
    });
  } catch {
    container.innerHTML = '<small class="usage-note">窗口统计暂不可用</small>';
  }
}

function suggestionBasisText(suggestion) {
  return window.BigboxUsageView.basisText(suggestion);
}

async function applyUsageSuggestion(suggestion, button, errorSlot) {
  button.disabled = true;
  errorSlot.textContent = "";
  try {
    const configResponse = await apiFetch("/api/model-config");
    if (!configResponse.ok) throw new Error("配置读取失败，未应用");
    const config = await configResponse.json();
    const body = window.BigboxUsageView.applyBody(config, suggestion);
    const response = await apiFetch("/api/model-config", {
      method: "PUT",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(configurationErrorMessage(payload, "应用失败，已保留原配置"));
    await Promise.all([loadModelConfig(), loadUsageSuggestions(), loadUsageStats()]);
  } catch (error) {
    errorSlot.textContent = error.message;
    button.disabled = false;
  }
}

async function loadUsageSuggestions() {
  const container = $("#usage-suggestions");
  container.innerHTML = "";
  try {
    const response = await apiFetch("/api/usage/suggestions");
    if (!response.ok) throw new Error();
    const payload = await response.json();
    const view = window.BigboxUsageView.suggestionView(payload);
    if (!view.available) {
      container.innerHTML = `<small class="usage-note"></small>`;
      container.querySelector("small").textContent = view.message;
      return;
    }
    view.cards.forEach((suggestionView) => {
      const suggestion = suggestionView.raw;
      const card = document.createElement("article");
      card.className = "usage-suggestion-card";
      card.innerHTML =
        `<div><strong></strong><span></span></div><p class="suggestion-impact"></p>`
        + `<small class="suggestion-basis"></small><small class="suggestion-protection"></small>`
        + `<p class="suggestion-error"></p><button type="button">应用此建议</button>`;
      card.querySelector("strong").textContent = suggestionView.title;
      card.querySelector("span").textContent = suggestionView.sample;
      card.querySelector(".suggestion-impact").textContent = suggestionView.impact;
      card.querySelector(".suggestion-basis").textContent = suggestionView.basis;
      card.querySelector(".suggestion-protection").textContent = suggestionView.protection;
      card.querySelector("button").addEventListener("click", (event) =>
        applyUsageSuggestion(suggestion, event.target, card.querySelector(".suggestion-error")));
      container.append(card);
    });
  } catch {
    container.innerHTML = '<small class="usage-note">策略建议读取失败</small>';
  }
}

async function runCommand(message) {
  const submittedQuote = activeQuote ? {...activeQuote} : null;
  const submittedAttachments = [...pendingAttachments];
  pendingAttachments = [];
  renderAttachments();
  const attachmentLabel = submittedAttachments.length
    ? `\n\n附件：${submittedAttachments.map((item) => item.name).join("、")}` : "";
  const projectLabel = projectContext.project_name
    ? `\n\n项目：${projectContext.project_name} / ${projectContext.relative_path || "."}` : "";
  const submittedMessage = message || "请分析这些附件。";
  const optimisticUserMessage = {
    id: crypto.randomUUID(),
    role: "user",
    content: submittedMessage,
    quote: submittedQuote,
  };
  addMessage(
    "user",
    "YOU",
    `${submittedMessage}${attachmentLabel}${projectLabel}`,
    null,
    {...optimisticUserMessage, id: null},
  );
  let streamMessage = addMessage(
    "agent",
    "BIGBOX",
    submittedAttachments.length ? "正在读取附件并处理…" : "正在思考…",
  );
  let streamText = "";
  let answerStarted = false;
  let cancelled = false;
  let streamRenderFrame = null;
  const renderStreamText = () => {
    streamRenderFrame = null;
    if (!streamMessage) return;
    const streamBody = streamMessage.querySelector(".markdown-content");
    streamBody.dataset.raw = streamText;
    streamBody.innerHTML = renderMarkdown(streamText);
    scrollConversationToBottom();
  };
  const scheduleStreamRender = () => {
    if (streamRenderFrame === null) {
      streamRenderFrame = requestAnimationFrame(renderStreamText);
    }
  };
  conversationMessages.push(optimisticUserMessage);
  $("#chat-title").textContent = message.length > 28 ? `${message.slice(0, 28)}…` : message;
  elements.submit.disabled = true;
  elements.runState.textContent = "执行中";
  elements.runState.classList.add("running");
  resetWorkflow();
  const started = performance.now();
  let runThreadId = null;
  let activePhase = "启动工作流";
  let activeTool = null;
  const nodeProgress = new Map();
  const progressTicker = setInterval(() => {
    const seconds = Math.floor((performance.now() - started) / 1000);
    elements.runState.textContent =
      `${activePhase}${activeTool ? ` · ${activeTool}` : ""} · ${seconds}s`;
  }, 1000);
  try {
    const threadId = sessionStorage.getItem("bigbox-thread-id") || crypto.randomUUID();
    runThreadId = threadId;
    const runId = crypto.randomUUID();
    activeRunId = runId;
    elements.stopRun.hidden = false;
    elements.stopRun.disabled = false;
    elements.stopRun.textContent = "停止任务";
    sessionStorage.setItem("bigbox-thread-id", threadId);
    if (submittedQuote) {
      activeRunId = null;
      elements.stopRun.hidden = true;
      const response = await apiFetch("/api/chat", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          message: submittedMessage,
          attachment_ids: submittedAttachments.map((item) => item.id),
          thread_id: threadId,
          project_context: projectContext,
          quote: submittedQuote,
        }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "引用消息发送失败");
      streamText = payload.output || "任务已完成。";
      answerStarted = true;
      renderStreamText();
      if (payload.routing) {
        $("#detail-task").textContent = payload.routing.task_type || "—";
        $("#detail-agent").textContent = displayAgentName(payload.routing.selected_agent || "—");
      }
      activeQuote = null;
      renderQuotePreview();
      await refreshConversationMessages(threadId);
      elements.runState.textContent = "已完成";
      await loadHistory();
      return;
    }
    const response = await apiFetch("/api/ag-ui", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        threadId,
        runId,
        state: {
          attachment_ids: submittedAttachments.map((item) => item.id),
          project_context: projectContext,
        },
        messages: conversationMessages.slice(-12),
        tools: [],
        context: [],
        forwardedProps: {},
      }),
    });
    if (!response.ok || !response.body) {
      const payload = await response.json();
      throw new Error(payload.detail || "AG-UI connection failed");
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let finalState = null;
    while (true) {
      const {value, done} = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, {stream: true});
      const frames = buffer.split("\n\n");
      buffer = frames.pop() || "";
      for (const frame of frames) {
        const dataLine = frame.split("\n").find((line) => line.startsWith("data: "));
        if (!dataLine) continue;
        const event = JSON.parse(dataLine.slice(6));
        if (event.type === "STEP_STARTED") {
          const node = event.stepName;
          const step = workflowStepForNode(node);
          if (step === "agent") {
            setStep("agent", "active");
            if (WORKFLOW_NODE_LABELS[node]) {
              nodeProgress.set(node, addProgressEntry(WORKFLOW_NODE_LABELS[node]));
            }
          } else {
            if (step === "verify") setStep("agent", "done");
            setStep(step, "active");
          }
        } else if (event.type === "STEP_FINISHED") {
          const node = event.stepName;
          const step = workflowStepForNode(node);
          if (step === "agent") {
            const entry = nodeProgress.get(node);
            if (entry) {
              entry.className = "done";
              nodeProgress.delete(node);
            }
          } else {
            setStep(step, "done");
            if (node === "manager") markPlanStepsDone(1);
            if (node === "planner") markPlanStepsDone(2);
          }
        } else if (event.type === "CUSTOM" && event.name === "bigbox.routing") {
          $("#detail-task").textContent = event.value.task_type;
          $("#detail-agent").textContent = displayAgentName(event.value.selected_agent);
          if (event.value.reason) {
            const routeReason = $("#detail-route");
            routeReason.textContent = event.value.reason;
            routeReason.title = event.value.reason;
          }
        } else if (event.type === "CUSTOM" && event.name === "bigbox.plan") {
          activePhase = `规划完成 · ${event.value.steps.length} 步`;
          renderPlanPanel(event.value);
          // 规划事件到达时理解/选路两步必然已经完成
          markPlanStepsDone(2);
          addProgressEntry(activePhase, "done");
        } else if (event.type === "CUSTOM" && event.name === "bigbox.approval_request") {
          activePhase = `等待审批 · ${event.value.tool_name || event.value.tool}`;
          renderApprovalCard(event.value);
          addProgressEntry(activePhase, "retry");
        } else if (event.type === "CUSTOM" && event.name === "bigbox.approval_resolved") {
          setApprovalCardState(event.value.approval_id, event.value.decision);
          activePhase = `审批结果 · ${event.value.decision}`;
          addProgressEntry(activePhase, event.value.decision === "approved" ? "done" : "failed");
        } else if (event.type === "CUSTOM" && event.name === "bigbox.progress") {
          const value = event.value;
          if (value.type === "iteration_started") {
            activePhase = `第 ${value.iteration} 轮 · ${displayAgentName(value.agent)}`;
            addProgressEntry(activePhase);
          } else if (value.type === "tool_started") {
            activeTool = displayToolName(value.tool);
            const args = (value.arguments || []).join("、");
            addProgressEntry(args ? `${activeTool}（${args}）` : activeTool);
          } else if (value.type === "tool_finished") {
            activeTool = null;
            const label = displayToolName(value.tool).replace("正在执行", "");
            const entry = addProgressEntry(
              `${label}${value.success ? "已完成" : "失败"} · ${(value.duration_ms / 1000).toFixed(1)}s`,
              value.success ? "done" : "failed",
            );
            attachProgressDetail(entry, value.summary);
          } else if (value.type === "permission_decision") {
            const scope = value.scope === "task" ? "当前任务" : "全局";
            const fingerprint = value.rule_sha256
              ? ` · 规则 ${value.rule_sha256.slice(0, 8)}` : "";
            activePhase = `权限拦截 · ${scope}`;
            addProgressEntry(
              `${permissionDecisionText(value)} · ${scope}${fingerprint}`,
              "failed",
            );
          } else if (value.type === "interaction_evidence") {
            const surface = value.surface === "computer" ? "电脑操作" : "浏览器操作";
            const kind = value.kind === "observe" ? "观察证据" :
              value.kind === "navigate" ? "导航凭证" : "操作凭证";
            activePhase = `${surface} · ${kind}`;
            addProgressEntry(
              `${activePhase} · ${value.evidence_id.slice(-8)}`,
              value.status === "succeeded" ? "done" : "failed",
            );
          } else if (value.type === "model_provider_fallback") {
            activePhase = `模型降级 · ${value.from} → ${value.to}`;
            addProgressEntry(activePhase, "retry");
          } else if (value.type === "model_selected") {
            const tier = value.tier === "fast" ? "快速" : "主力";
            activePhase = `模型选择 · ${value.model}`;
            addProgressEntry(`${activePhase} · ${tier} · ${value.reason_code}`, "done");
          } else if (value.type === "subtasks_decomposed") {
            (value.subtasks || []).forEach(renderSubagentProgress);
          } else if (value.type === "subtask_started") {
            updateSubagentProgress(value, "running");
          } else if (value.type === "subtask_paused") {
            updateSubagentProgress(value, "paused");
          } else if (value.type === "subtask_spawned") {
            renderSubagentProgress(value);
          } else if (value.type === "subtask_recovered") {
            updateSubagentProgress(value, "complete");
          } else if (value.type === "subtask_cancelled") {
            updateSubagentProgress(value, "cancelled");
          } else if (value.type === "subtask_finished") {
            updateSubagentProgress(value, value.status);
          } else if (value.type === "verification") {
            activePhase = value.retry
              ? `验证未通过，准备第 ${value.iteration + 1} 轮`
              : `验证 ${value.status}`;
            addProgressEntry(`${activePhase} · ${value.reason}`, value.retry ? "retry" : "done");
          } else if (value.type === "cancelled") {
            cancelled = true;
            activePhase = "任务已停止";
            activeTool = null;
            failActiveWorkflowStep();
            addProgressEntry("任务已由你停止", "failed");
          } else if (value.type === "run_summary") {
            activePhase = `推演完成 · ${value.status || "unknown"}`;
            $("#detail-agent").textContent = displayAgentName(value.agent);
            const verifyCell = $("#detail-verify");
            verifyCell.textContent = value.verification_status || "—";
            verifyCell.title = `迭代 ${value.iterations} 轮`;
            setStep("agent", "done");
            markPlanStepsDone(Number.MAX_SAFE_INTEGER);
            addProgressEntry(
              `推演完成 · ${value.status} · 迭代 ${value.iterations} 轮 · 验证 ${value.verification_status}`,
              "done",
            );
          } else if (value.type === "run_failed") {
            // 用户主动停止时后端也会发 run_failed("Run cancelled")，
            // 交给 cancelled 分支表达，避免误报"执行失败"。
            if (value.message !== "Run cancelled") {
              activePhase = "执行失败";
              activeTool = null;
              failActiveWorkflowStep();
              elements.runState.textContent = `执行失败 · ${value.error_type || "未知错误"}`;
              addProgressEntry(
                `执行失败 · ${value.message || value.error_type || "未知错误"}`,
                "failed",
              );
            }
          }
        } else if (event.type === "CUSTOM" && event.name === "bigbox.verification") {
          activePhase = event.value.status === "complete"
            ? `验证通过 · ${event.value.iteration} 轮`
            : `执行结束 · ${event.value.status}`;
        } else if (event.type === "STATE_SNAPSHOT") {
          finalState = event.snapshot;
          renderGoal(finalState.goal);
          if ($("#plan-panel").hidden && finalState.autonomy?.plan?.steps?.length) {
            renderPlanPanel(finalState.autonomy.plan);
            if (finalState.autonomy?.trace?.length) {
              markPlanStepsDone(Number.MAX_SAFE_INTEGER);
            }
          }
          const contextUsed = finalState.context_stats?.used;
          $("#detail-memory").textContent = contextUsed
            ? `${finalState.memory_hits} / ${contextUsed} estimated tokens`
            : finalState.memory_hits;
        } else if (event.type === "TEXT_MESSAGE_START") {
          streamMessage.querySelector(".message-meta strong").textContent =
            displayAgentName(event.name || "AGENT");
          streamMessage.querySelector(".markdown-content").innerHTML = "";
          answerStarted = true;
        } else if (event.type === "TEXT_MESSAGE_CONTENT" && streamMessage) {
          streamText += event.delta;
          scheduleStreamRender();
        } else if (event.type === "TEXT_MESSAGE_END") {
          if (streamRenderFrame !== null) {
            cancelAnimationFrame(streamRenderFrame);
          }
          renderStreamText();
        } else if (event.type === "RUN_ERROR") {
          if (event.code === "cancelled") {
            cancelled = true;
            streamText = "任务已停止。";
            const streamBody = streamMessage.querySelector(".markdown-content");
            streamBody.dataset.raw = streamText;
            streamBody.innerHTML = renderMarkdown(streamText);
            answerStarted = true;
          } else {
            if (answerStarted && streamText) {
              streamText += "\n\n> 回复中断，可重试。";
              if (streamRenderFrame !== null) {
                cancelAnimationFrame(streamRenderFrame);
              }
              renderStreamText();
            }
            throw new Error(event.message);
          }
        } else if (event.type === "RUN_FINISHED") {
          finalState = event.result || finalState;
        }
      }
    }
    if (!answerStarted) throw new Error("AG-UI stream ended without an answer");
    conversationMessages.push({
      id: crypto.randomUUID(),
      role: "assistant",
      content: streamText,
    });
    $("#detail-duration").textContent = `${((performance.now() - started) / 1000).toFixed(1)}s`;
    elements.runState.textContent = cancelled ? "已停止" : "已完成 · AG-UI";
    await refreshConversationMessages(threadId);
    elements.runState.textContent = cancelled ? "已停止" : "已完成 · AG-UI";
    await loadHistory();
  } catch (error) {
    if (!answerStarted && streamMessage) {
      streamMessage.querySelector(".markdown-content").textContent = "任务未完成";
    }
    addMessage("system", "ERROR", error.message);
    elements.runState.textContent = "执行失败";
    failActiveWorkflowStep();
  } finally {
    if (streamRenderFrame !== null) {
      cancelAnimationFrame(streamRenderFrame);
    }
    clearInterval(progressTicker);
    activeRunId = null;
    elements.stopRun.hidden = true;
    elements.submit.disabled = false;
    elements.runState.classList.remove("running");
    if (runThreadId) publishViewChange("run_settled", runThreadId);
    loadUsage();
    elements.command.focus();
  }
}

function renderAttachments() {
  elements.attachmentRail.hidden = pendingAttachments.length === 0 && attachmentUploads === 0;
  elements.attachmentRail.innerHTML = "";
  pendingAttachments.forEach((item) => {
    const card = document.createElement("div");
    card.className = `attachment-card ${item.kind}`;
    card.innerHTML = `<i></i><div><strong></strong><span></span></div><button type="button" aria-label="移除附件">×</button>`;
    card.querySelector("i").textContent =
      item.kind === "image" ? "IMG" : item.kind === "video" ? "VID" : "DOC";
    card.querySelector("strong").textContent = item.name;
    card.querySelector("span").textContent = `${(item.size / 1024 / 1024).toFixed(1)} MB`;
    card.querySelector("button").addEventListener("click", () => {
      pendingAttachments = pendingAttachments.filter((entry) => entry.id !== item.id);
      renderAttachments();
    });
    elements.attachmentRail.append(card);
  });
  if (attachmentUploads) {
    const loading = document.createElement("div");
    loading.className = "attachment-card loading";
    loading.textContent = `正在处理 ${attachmentUploads} 个文件…`;
    elements.attachmentRail.append(loading);
  }
  elements.submit.disabled = attachmentUploads > 0;
}

const readFileBase64 = (file) => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(String(reader.result).split(",", 2)[1]);
  reader.onerror = () => reject(new Error(`无法读取 ${file.name}`));
  reader.readAsDataURL(file);
});

async function addAttachments(files) {
  const available = Math.max(0, 8 - pendingAttachments.length);
  const selected = [...files].slice(0, available);
  if (!selected.length) return;
  attachmentUploads += selected.length;
  renderAttachments();
  for (const file of selected) {
    try {
      const dataBase64 = await readFileBase64(file);
      const response = await apiFetch("/api/attachments", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          filename: file.name,
          content_type: file.type,
          data_base64: dataBase64,
        }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || `上传 ${file.name} 失败`);
      pendingAttachments.push(payload);
    } catch (error) {
      addMessage("system", "ATTACHMENT", error.message);
    } finally {
      attachmentUploads -= 1;
      renderAttachments();
    }
  }
}

function historyProjectKey(item) {
  const context = item.project_context || {};
  return context.project_id
    || context.project_path
    || (item.source === "mobile" ? "__mobile__" : "__personal__");
}

function historyLaneKey(item) {
  return `${historyProjectKey(item)}:${Boolean(item.archived)}:${Boolean(item.pinned)}`;
}

function renderHistory() {
  const matches = historyItems;
  const normalizedQuery = elements.search.value.trim().toLocaleLowerCase();
  if (!matches.length) {
    const searching = Boolean(elements.search.value.trim());
    elements.historyList.innerHTML = `<p class="empty-state">${searching ? "未寻得相关历练。" : showArchivedTasks ? "归档卷宗空空如也。" : "尚无历练，仙路自此始。"}</p>`;
    return;
  }
  elements.historyList.innerHTML = "";
  const groups = new Map();
  matches.forEach((item) => {
    const context = item.project_context || {};
    const projectName = item.project_context?.project_name || "";
    const key = historyProjectKey(item);
    if (!groups.has(key)) {
      groups.set(key, {
        key,
        name: projectName
          || (item.source === "mobile" ? "手机收件箱" : "个人对话"),
        path: context.project_path || "",
        context: {...context},
        items: [],
      });
    }
    groups.get(key).items.push(item);
  });
  const collapsed = new Set(JSON.parse(localStorage.getItem("bigbox-collapsed-projects") || "[]"));
  groups.forEach((group) => {
    const section = document.createElement("section");
    section.className = "conversation-project";
    const header = document.createElement("button");
    header.type = "button";
    header.className = "conversation-project-header";
    header.innerHTML = "<i></i><span><strong></strong><small></small></span><b></b>";
    header.querySelector("i").textContent = collapsed.has(group.key) && !normalizedQuery ? "›" : "⌄";
    header.querySelector("strong").textContent = group.name;
    header.querySelector("small").textContent = group.path || (
      group.key === "__mobile__" ? "来自手机的未归属会话" : "未绑定项目"
    );
    header.querySelector("b").textContent = String(group.items.length);
    const children = document.createElement("div");
    children.className = "conversation-project-children";
    children.hidden = collapsed.has(group.key) && !normalizedQuery;
    header.addEventListener("click", () => {
      children.hidden = !children.hidden;
      header.querySelector("i").textContent = children.hidden ? "›" : "⌄";
      children.hidden ? collapsed.add(group.key) : collapsed.delete(group.key);
      localStorage.setItem("bigbox-collapsed-projects", JSON.stringify([...collapsed]));
    });
    header.addEventListener("dragover", (event) => {
      if (![...event.dataTransfer.types].includes(TASK_DRAG_MIME)) return;
      event.preventDefault();
      event.stopPropagation();
      event.dataTransfer.dropEffect = "move";
      header.classList.add("task-drop-target");
    });
    header.addEventListener("dragleave", () => header.classList.remove("task-drop-target"));
    header.addEventListener("drop", async (event) => {
      if (![...event.dataTransfer.types].includes(TASK_DRAG_MIME)) return;
      event.preventDefault();
      event.stopPropagation();
      header.classList.remove("task-drop-target");
      try {
        const transfer = JSON.parse(event.dataTransfer.getData(TASK_DRAG_MIME));
        const item = historyItems.find((entry) => entry.thread_id === transfer.thread_id);
        if (!item || historyProjectKey(item) === group.key) return;
        await reviewAndMoveSessionProject(item, group.context, group.name);
      } catch (error) {
        elements.runState.textContent = error.message || "任务迁移失败";
      }
    });
    section.append(header, children);
    group.items.forEach((item) => children.append(createHistoryButton(item)));
    elements.historyList.append(section);
  });
}

function createHistoryButton(item) {
    const row = document.createElement("div");
    row.className = "history-row";
    row.dataset.threadId = item.thread_id || "";
    if (item.pinned) row.classList.add("pinned");
    if (item.archived) row.classList.add("archived");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "history-item";
    button.title = "打开任务；拖动排序；Alt+↑/↓ 调整顺序";
    button.setAttribute("aria-keyshortcuts", "Alt+ArrowUp Alt+ArrowDown");
    button.innerHTML = '<i class="task-drag-handle" aria-hidden="true">⠿</i><strong></strong><span><em></em><time></time></span>';
    const title = item.title || item.user_input || "未命名任务";
    button.querySelector("strong").textContent = `${item.pinned ? "⌖ " : ""}${title}`;
    const goalLabel = item.goal?.status ? ` · 目标${item.goal.status === "active" ? "进行中" : "已暂停"}` : "";
    const modeLabel = ` · ${(item.collaboration_mode || "build") === "plan" ? "Plan" : "Build"}`
      + `${item.collaboration_mode_source === "project" ? "（项目默认）" : ""}`;
    const permissionLabel = item.task_permissions_active ? " · 临时权限" : "";
    button.querySelector("em").textContent = `${item.message_count || 0} 条消息 · ${displayAgentName(item.agent)}${modeLabel}${permissionLabel}${item.parent_thread_id ? " · 分支" : ""}${goalLabel}`;
    button.querySelector("time").textContent = String(item.updated_at || item.timestamp || "").slice(5, 16);
    button.classList.toggle("active", sessionStorage.getItem("bigbox-thread-id") === item.thread_id);
    button.addEventListener("keydown", async (event) => {
      if (!event.altKey || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
      const lane = historyItems.filter((entry) => historyLaneKey(entry) === historyLaneKey(item));
      const index = lane.findIndex((entry) => entry.thread_id === item.thread_id);
      const direction = event.key === "ArrowUp" ? -1 : 1;
      const anchor = lane[index + direction];
      if (index < 0 || !anchor) return;
      event.preventDefault();
      try {
        await reorderSidebarTask(
          item.thread_id,
          anchor.thread_id,
          direction < 0 ? "before" : "after",
        );
        document.querySelector(
          `.history-row[data-thread-id="${CSS.escape(item.thread_id)}"] .history-item`,
        )?.focus();
      } catch (error) {
        elements.runState.textContent = error.message || "任务排序失败";
      }
    });
    button.addEventListener("click", () => {
      document.querySelectorAll(".history-item").forEach((node) => node.classList.remove("active"));
      button.classList.add("active");
      if (item.thread_id) {
        restoreThread(item.thread_id);
        return;
      }
      elements.conversation.innerHTML = "";
      $("#chat-title").textContent = item.user_input.length > 28 ? `${item.user_input.slice(0, 28)}…` : item.user_input;
      addMessage("user", "YOU", item.user_input);
      const savedResult = item.result || {};
      addMessage(
        "agent",
        displayAgentName(savedResult.agent || item.agent || "AGENT"),
        savedResult.result || "该历史记录没有保存回复正文。",
        {
          task_type: item.task_type,
          selected_agent: item.agent,
          reason: savedResult.route_reason,
        },
      );
      conversationMessages = [
        {id: crypto.randomUUID(), role: "user", content: item.user_input},
        {
          id: crypto.randomUUID(),
          role: "assistant",
          content: savedResult.result || "该历史记录没有保存回复正文。",
        },
      ];
      setStep("manager", "done");
      setStep("router", "done");
      setStep("agent", "done");
      $("#detail-task").textContent = item.task_type || "—";
      $("#detail-agent").textContent = displayAgentName(item.agent || "—");
      $("#detail-memory").textContent = savedResult.memory_hits ?? "—";
      $("#detail-duration").textContent = "历史记录";
      elements.runState.textContent = "历史记录";
    });
    row.append(button);
    if (item.thread_id) {
      row.draggable = true;
      row.addEventListener("dragstart", (event) => {
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData(
          TASK_DRAG_MIME,
          JSON.stringify({version: 1, thread_id: item.thread_id}),
        );
        event.dataTransfer.setData("text/plain", item.thread_id);
        row.classList.add("dragging");
      });
      row.addEventListener("dragend", () => {
        row.classList.remove("dragging");
        clearTaskDropIndicators();
      });
      row.addEventListener("dragover", (event) => {
        if (![...event.dataTransfer.types].includes(TASK_DRAG_MIME)) return;
        event.preventDefault();
        event.stopPropagation();
        event.dataTransfer.dropEffect = "move";
        clearTaskDropIndicators();
        const midpoint = row.getBoundingClientRect().top + row.offsetHeight / 2;
        row.classList.add(event.clientY < midpoint ? "drop-before" : "drop-after");
      });
      row.addEventListener("dragleave", (event) => {
        if (!row.contains(event.relatedTarget)) {
          row.classList.remove("drop-before", "drop-after");
        }
      });
      row.addEventListener("drop", async (event) => {
        if (![...event.dataTransfer.types].includes(TASK_DRAG_MIME)) return;
        event.preventDefault();
        event.stopPropagation();
        const position = row.classList.contains("drop-before") ? "before" : "after";
        clearTaskDropIndicators();
        try {
          const transfer = JSON.parse(event.dataTransfer.getData(TASK_DRAG_MIME));
          if (
            transfer.version !== 1
            || !transfer.thread_id
            || transfer.thread_id === item.thread_id
          ) return;
          await reorderSidebarTask(transfer.thread_id, item.thread_id, position);
        } catch (error) {
          elements.runState.textContent = error.message || "任务排序失败";
        }
      });
      const actions = document.createElement("div");
      actions.className = "session-actions";
      const addAction = (name, label, titleText, handler) => {
        const action = document.createElement("button");
        action.type = "button";
        action.dataset.sessionAction = name;
        action.textContent = label;
        action.title = titleText;
        action.setAttribute("aria-label", `${titleText}：${title}`);
        action.addEventListener("click", handler);
        actions.append(action);
      };
      if (!item.archived) {
        addAction("rename", "改", "重命名任务", () => renameSession(item));
        addAction("pin", item.pinned ? "取消⌖" : "⌖", item.pinned ? "取消置顶" : "置顶任务", () => togglePinnedSession(item));
        addAction("fork", "分", "分叉任务", () => forkSession(item));
        addAction("move", "移", "移动到其他项目", () => openTaskProjectMoveDialog(item));
        addAction("archive", "归", "归档任务", () => archiveSession(item));
      } else {
        addAction("restore", "复", "恢复任务", () => restoreArchivedSession(item));
        addAction("delete", "删", "永久删除任务", () => deleteArchivedSession(item));
      }
      row.append(actions);
    }
    return row;
}

function clearTaskDropIndicators() {
  document.querySelectorAll(".history-row.drop-before, .history-row.drop-after")
    .forEach((row) => row.classList.remove("drop-before", "drop-after"));
}

async function reorderSidebarTask(threadId, anchorThreadId, position) {
  const payload = position === "before"
    ? {before_thread_id: anchorThreadId}
    : {after_thread_id: anchorThreadId};
  const response = await apiFetch(
    `/api/sessions/${encodeURIComponent(threadId)}/sidebar-order`,
    {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    },
  );
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "任务排序失败");
  await loadHistory();
  elements.runState.textContent = "任务顺序已保存";
  return result;
}

function projectMoveTargetKey(target) {
  return target?.project_id || target?.project_path || "__personal__";
}

function openTaskProjectMoveDialog(item) {
  const currentKey = historyProjectKey(item);
  elements.taskProjectMoveCandidates.innerHTML = "";
  const candidates = [
    ...projects.map((project) => ({...project, label: project.name, unbind: false})),
    {label: "个人对话", path: "不绑定项目", unbind: true},
  ];
  candidates.forEach((target) => {
    const button = document.createElement("button");
    button.type = "button";
    button.innerHTML = "<strong></strong><small></small>";
    button.querySelector("strong").textContent = target.label;
    button.querySelector("small").textContent = target.path;
    const isCurrent = currentKey === projectMoveTargetKey(target);
    button.disabled = isCurrent;
    button.classList.toggle("current", isCurrent);
    if (isCurrent) button.querySelector("small").textContent += " · 当前项目";
    button.addEventListener("click", async () => {
      try {
        await reviewAndMoveSessionProject(item, target, target.label);
      } catch (error) {
        elements.runState.textContent = error.message || "任务迁移失败";
      }
    });
    elements.taskProjectMoveCandidates.append(button);
  });
  if (!elements.taskProjectMoveDialog.open) elements.taskProjectMoveDialog.showModal();
}

function projectMoveBasePayload(item, target) {
  const isUnbind = Boolean(target.unbind) || (!target.project_id && !target.project_path);
  const payload = {
    expected_updated_at: item.updated_at,
    unbind: isUnbind,
  };
  if (!isUnbind) {
    payload.target_project_path = target.project_path || null;
    payload.target_project_id = target.project_id || null;
    payload.target_project_host_id = target.project_host_id || null;
    payload.target_portable_key = target.portable_key || null;
  }
  return payload;
}

async function reviewAndMoveSessionProject(item, target, targetLabel) {
  const basePayload = projectMoveBasePayload(item, target);
  const response = await apiFetch(
    `/api/sessions/${encodeURIComponent(item.thread_id)}/project-move/preview`,
    {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(basePayload),
    },
  );
  const preview = await response.json();
  if (!response.ok) throw new Error(configurationErrorMessage(preview, "迁移预检失败"));
  const required = preview.required_options || {};
  if (!required.semantic_restart_goal
      && !required.retarget_automations
      && !required.remove_clean_worktrees) {
    elements.taskProjectMoveDialog.close();
    return confirmAndMoveSessionProject(item, target, targetLabel, {});
  }
  renderProjectMoveReview(item, target, targetLabel, preview);
  if (!elements.taskProjectMoveDialog.open) elements.taskProjectMoveDialog.showModal();
  return null;
}

function renderProjectMoveReview(item, target, targetLabel, preview) {
  const container = elements.taskProjectMoveCandidates;
  container.innerHTML = "";
  const heading = document.createElement("div");
  heading.className = "task-project-move-review-heading";
  heading.innerHTML = "<strong></strong><small></small>";
  heading.querySelector("strong").textContent = `迁移到 ${targetLabel}`;
  heading.querySelector("small").textContent = "逐项确认关联对象的安全处理方式";
  container.append(heading);
  const choices = [];
  const addChoice = (name, title, detail, enabled) => {
    const label = document.createElement("label");
    label.className = `task-project-move-choice${enabled ? "" : " unsafe"}`;
    label.innerHTML = '<input type="checkbox"><span><strong></strong><small></small></span>';
    const input = label.querySelector("input");
    input.disabled = !enabled;
    label.querySelector("strong").textContent = title;
    label.querySelector("small").textContent = detail;
    choices.push({name, input, enabled});
    container.append(label);
  };
  if (preview.goal) {
    addChoice(
      "semantic_restart_goal",
      "目标按新项目重新开始（保持暂停）",
      `${preview.goal.objective} · 当前${preview.goal.status}`,
      preview.goal.can_semantic_restart,
    );
  }
  if (preview.automations?.length) {
    const unsafe = preview.automations.filter((entry) => !entry.can_retarget);
    addChoice(
      "retarget_automations",
      `改绑 ${preview.automations.length} 个自动任务`,
      unsafe.length
        ? `${unsafe.length} 个正在运行，必须等待结束`
        : preview.automations.map((entry) => entry.name).join("、"),
      unsafe.length === 0,
    );
  }
  if (preview.worktrees?.length) {
    const unsafe = preview.worktrees.filter((entry) => !entry.can_remove_preserving_branch);
    addChoice(
      "remove_clean_worktrees",
      `清理 ${preview.worktrees.length} 个工作树（保留分支）`,
      unsafe.length
        ? `${unsafe.length} 个有未提交修改或状态异常，不能自动清理`
        : preview.worktrees.map((entry) => entry.branch).join("、"),
      unsafe.length === 0,
    );
  }
  const controls = document.createElement("div");
  controls.className = "task-project-move-review-actions";
  const back = document.createElement("button");
  back.type = "button";
  back.textContent = "返回项目列表";
  back.addEventListener("click", () => openTaskProjectMoveDialog(item));
  const execute = document.createElement("button");
  execute.type = "button";
  execute.textContent = "确认迁移";
  const refreshEnabled = () => {
    execute.disabled = preview.has_unsafe_blockers
      || choices.some((choice) => choice.enabled && !choice.input.checked);
  };
  choices.forEach((choice) => choice.input.addEventListener("change", refreshEnabled));
  refreshEnabled();
  execute.addEventListener("click", async () => {
    const options = Object.fromEntries(
      choices.map((choice) => [choice.name, choice.input.checked]),
    );
    elements.taskProjectMoveDialog.close();
    try {
      await confirmAndMoveSessionProject(item, target, targetLabel, options);
    } catch (error) {
      elements.runState.textContent = error.message || "任务迁移失败";
    }
  });
  controls.append(back, execute);
  container.append(controls);
}

async function confirmAndMoveSessionProject(item, target, targetLabel, options = {}) {
  const title = item.title || item.user_input || "未命名任务";
  const warning = `把“${title}”移动到“${targetLabel}”？\n\n迁移后会强制进入 Plan，并清空临时权限、已选文件和工作树别名。`;
  if (!window.confirm(warning)) return null;
  const payload = {
    ...projectMoveBasePayload(item, target),
    move_id: `project_move_${crypto.randomUUID().replaceAll("-", "")}`,
    semantic_restart_goal: Boolean(options.semantic_restart_goal),
    retarget_automations: Boolean(options.retarget_automations),
    remove_clean_worktrees: Boolean(options.remove_clean_worktrees),
    confirmed: true,
  };
  const response = await apiFetch(
    `/api/sessions/${encodeURIComponent(item.thread_id)}/project-move`,
    {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    },
  );
  const result = await response.json();
  if (!response.ok) throw new Error(configurationErrorMessage(result, "任务迁移失败"));
  await loadHistory();
  if (sessionStorage.getItem("bigbox-thread-id") === item.thread_id) {
    await restoreThread(item.thread_id);
  }
  elements.runState.textContent = `任务已移动到${targetLabel}，当前为 Plan`;
  return result;
}

async function patchSessionMetadata(threadId, changes) {
  const response = await apiFetch(`/api/sessions/${encodeURIComponent(threadId)}`, {
    method: "PATCH",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(changes),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "会话更新失败");
  return payload;
}

async function renameSession(item) {
  const currentTitle = item.title || item.user_input || "";
  const title = window.prompt("重命名任务", currentTitle);
  if (title === null || title.trim() === currentTitle.trim()) return;
  try {
    const session = await patchSessionMetadata(item.thread_id, {title});
    if (sessionStorage.getItem("bigbox-thread-id") === item.thread_id) {
      $("#chat-title").textContent = session.metadata.title || currentTitle;
    }
    await loadHistory();
  } catch (error) {
    elements.runState.textContent = error.message;
  }
}

async function togglePinnedSession(item) {
  try {
    await patchSessionMetadata(item.thread_id, {pinned: !item.pinned});
    await loadHistory();
  } catch (error) {
    elements.runState.textContent = error.message;
  }
}

async function forkSession(item) {
  const destinationThreadId = crypto.randomUUID();
  try {
    const response = await apiFetch(
      `/api/sessions/${encodeURIComponent(item.thread_id)}/fork`,
      {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({thread_id: destinationThreadId}),
      },
    );
    const forked = await response.json();
    if (!response.ok) throw new Error(forked.detail || "任务分叉失败");
    showArchivedTasks = false;
    elements.archivedTasksToggle.setAttribute("aria-pressed", "false");
    elements.archivedTasksToggle.textContent = "归档";
    elements.archivedTasksToggle.setAttribute("aria-label", "显示已归档任务");
    await loadHistory();
    await restoreThread(forked.thread_id);
    elements.runState.textContent = "已创建独立分支";
  } catch (error) {
    elements.runState.textContent = error.message;
  }
}

async function archiveSession(item) {
  if (!window.confirm(`归档“${item.title || item.user_input || "该任务"}”？消息和审计记录会保留。`)) return;
  try {
    await patchSessionMetadata(item.thread_id, {archived: true});
    if (sessionStorage.getItem("bigbox-thread-id") === item.thread_id) await newTask();
    await loadHistory();
  } catch (error) {
    elements.runState.textContent = error.message;
  }
}

async function restoreArchivedSession(item) {
  try {
    await patchSessionMetadata(item.thread_id, {archived: false});
    await loadHistory();
  } catch (error) {
    elements.runState.textContent = error.message;
  }
}

async function deleteArchivedSession(item) {
  const title = item.title || item.user_input || "该任务";
  if (!window.confirm(
    `永久删除“${title}”的会话消息和摘要？JSONL 与 MemPalace 审计记录仍会保留，此操作不能撤销。`,
  )) return;
  try {
    const response = await apiFetch(`/api/sessions/${encodeURIComponent(item.thread_id)}`, {
      method: "DELETE",
    });
    if (!response.ok) {
      const payload = await response.json();
      throw new Error(payload.detail || "永久删除失败");
    }
    await loadHistory();
    elements.runState.textContent = "会话已永久删除，审计记录已保留";
  } catch (error) {
    elements.runState.textContent = error.message;
  }
}

async function refreshConversationMessages(threadId) {
  try {
    const response = await apiFetch(`/api/sessions/${encodeURIComponent(threadId)}`);
    if (!response.ok) return false;
    const session = await response.json();
    renderGoal(session.goal);
    renderCollaborationMode(
      session.metadata?.collaboration_mode || "build",
      session.metadata?.collaboration_mode_source || "system",
    );
    renderTaskPermissions(
      session.metadata?.task_permissions,
      session.metadata?.task_permissions_updated_at,
    );
    await loadPermissionHistory(threadId);
    if (!session.messages?.length) return false;
    sessionStorage.setItem("bigbox-thread-id", threadId);
    renderedSessionUpdatedAt = session.updated_at;
    conversationMessages = session.messages;
    const state = session.state || {};
    elements.conversation.innerHTML = "";
    conversationMessages.forEach((message) => {
      const presentation = persistedMessagePresentation(message, state.agent);
      addMessage(
        presentation.kind,
        presentation.label,
        message.content,
        null,
        message,
      );
    });
    return true;
  } catch {
    return false;
  }
}

async function restoreThread(threadId, onlyIfChanged = false) {
  try {
    const response = await apiFetch(`/api/sessions/${encodeURIComponent(threadId)}`);
    if (!response.ok) throw new Error();
    const session = await response.json();
    renderGoal(session.goal);
    refreshSubagentDagPanel(threadId);
    renderCollaborationMode(
      session.metadata?.collaboration_mode || "build",
      session.metadata?.collaboration_mode_source || "system",
    );
    renderTaskPermissions(
      session.metadata?.task_permissions,
      session.metadata?.task_permissions_updated_at,
    );
    await loadPermissionHistory(threadId);
    if (!session.messages?.length) {
      sessionStorage.setItem("bigbox-thread-id", threadId);
      conversationMessages = [];
      elements.conversation.innerHTML = "";
      if (session.goal?.goal_id) {
        $("#chat-title").textContent = session.goal.objective.slice(0, 28) || "长期目标";
        elements.runState.textContent = session.goal.status === "paused" ? "目标已暂停" : "目标已恢复";
      } else {
        $("#chat-title").textContent = "新历练";
        elements.runState.textContent = activeCollaborationMode === "plan"
          ? "Plan 模式 · 服务端强制只读" : "Build 模式 · 按任务意图授权";
      }
      return true;
    }
    if (onlyIfChanged && session.updated_at === renderedSessionUpdatedAt) return true;
    if (onlyIfChanged && sessionStorage.getItem("bigbox-thread-id") !== threadId) {
      return false;
    }
    if (sessionStorage.getItem("bigbox-thread-id") !== threadId) {
      activeQuote = null;
      renderQuotePreview();
    }
    sessionStorage.setItem("bigbox-thread-id", threadId);
    renderedSessionUpdatedAt = session.updated_at;
    conversationMessages = session.messages;
    const state = session.state || {};
    resetWorkflow();
    elements.stopRun.hidden = true;
    elements.runState.classList.remove("running");
    renderPermissionDecisionsFromTrace(
      state.execution_trace || [],
      state.permission_decisions || [],
    );
    if (state.project_context?.project_path) {
      projectContext = state.project_context;
      localStorage.setItem("bigbox-project-context", JSON.stringify(projectContext));
      updateProjectIndicators();
    }
    elements.conversation.innerHTML = "";
    conversationMessages.forEach((message) => {
      const presentation = persistedMessagePresentation(message, state.agent);
      addMessage(
        presentation.kind,
        presentation.label,
        message.content,
        null,
        message,
      );
    });
    const lastUser = [...conversationMessages].reverse().find(
      (message) => message.role === "user" && !message.goal_continuation && !message.automation_id,
    );
    $("#chat-title").textContent = session.metadata?.title || lastUser?.content?.slice(0, 28) || "历史任务";
    elements.runState.textContent = "上下文已恢复";
    $("#detail-task").textContent = state.task_type || "—";
    $("#detail-agent").textContent = displayAgentName(state.agent || "—");
    return true;
  } catch {
    elements.runState.textContent = "上下文恢复失败";
    return false;
  }
}

async function initializeConversation() {
  const activeThreadId = sessionStorage.getItem("bigbox-thread-id");
  if (activeThreadId && await restoreThread(activeThreadId)) return;
  await restoreThread(REMOTE_THREAD_ID);
}

function renderCollaborationMode(mode = "build", source = "system") {
  activeCollaborationMode = mode === "plan" ? "plan" : "build";
  activeCollaborationModeSource = ["system", "project", "user"].includes(source)
    ? source : "system";
  const plan = activeCollaborationMode === "plan";
  elements.collaborationMode.dataset.mode = activeCollaborationMode;
  elements.collaborationMode.setAttribute("aria-pressed", String(plan));
  elements.collaborationMode.textContent = plan ? "Plan · 只读" : "Build · 可执行";
  elements.command.placeholder = plan
    ? "Plan 模式：只调查、分析和制定方案，不修改任何内容"
    : "给 Bigbox 一个任务；输入 /goal 开始长期目标（Ctrl + Enter 执行）";
}

function emptyTaskPermissions() {
  return {
    roots: [], denied_paths: [], read_only_paths: [],
    allowed_commands: [], denied_commands: [], rules_status: "current", revision: "",
  };
}

function renderTaskPermissions(policy = null, updatedAt = null) {
  activeTaskPermissions = policy && typeof policy === "object"
    ? policy : emptyTaskPermissions();
  const values = (key) => Array.isArray(activeTaskPermissions[key])
    ? activeTaskPermissions[key] : [];
  const commandValues = (key) => values(key)
    .filter((prefix) => Array.isArray(prefix))
    .map((prefix) => prefix.map(String));
  $("#task-permission-roots").value = values("roots").join("\n");
  $("#task-permission-denied-paths").value =
    values("denied_paths").join("\n");
  $("#task-permission-read-only-paths").value =
    values("read_only_paths").join("\n");
  $("#task-permission-allowed-commands").value =
    commandValues("allowed_commands")
      .map((prefix) => prefix.join(" | ")).join("\n");
  $("#task-permission-denied-commands").value =
    commandValues("denied_commands")
      .map((prefix) => prefix.join(" | ")).join("\n");
  const active = ["roots", "denied_paths", "read_only_paths", "allowed_commands", "denied_commands"]
    .some((key) => values(key).length);
  const status = $("#task-permission-status");
  if (activeTaskPermissions.rules_status === "invalid_blocked") {
    status.textContent = "配置异常 · 已封锁";
  } else if (active) {
    const revision = String(activeTaskPermissions.revision || "").slice(0, 8);
    status.textContent = `临时规则生效${revision ? ` · ${revision}` : ""}`;
  } else {
    status.textContent = "跟随全局";
  }
  status.title = updatedAt ? new Date(updatedAt).toLocaleString() : "";
}

function permissionDecisionText(decision) {
  const labels = {
    permission_policy_invalid: "权限配置异常，已安全封锁",
    path_denied: "路径被禁止规则拦截",
    path_read_only: "只读路径不能执行本次操作",
    path_outside_roots: "目标不在当前任务目录范围",
    command_denied: "命令被禁止规则拦截",
    command_not_allowed: "命令不在当前任务允许清单",
    command_allowlist_required: "路径受限时必须明确允许命令",
    tool_unavailable_under_path_rules: "该工具无法逐路径核验，已停用",
  };
  return labels[decision.code] || `权限拒绝：${decision.code}`;
}

function renderPermissionDecisionsFromTrace(trace, persisted = []) {
  const decisions = [
    ...trace.flatMap((iteration) => iteration.tools || [])
      .filter((tool) => tool.permission_decision)
      .map((tool) => tool.permission_decision),
    ...persisted,
  ];
  decisions.forEach((decision) => {
    const scope = decision.scope === "task" ? "当前任务" : "全局";
    const fingerprint = decision.rule_sha256
      ? ` · 规则 ${decision.rule_sha256.slice(0, 8)}` : "";
    addProgressEntry(`${permissionDecisionText(decision)} · ${scope}${fingerprint}`, "failed");
  });
}

async function saveTaskPermissions(event) {
  event.preventDefault();
  const threadId = sessionStorage.getItem("bigbox-thread-id") || crypto.randomUUID();
  sessionStorage.setItem("bigbox-thread-id", threadId);
  const feedback = $("#task-permission-feedback");
  feedback.textContent = "正在保存当前任务规则…";
  try {
    const response = await apiFetch(`/api/sessions/${encodeURIComponent(threadId)}/permissions`, {
      method: "PUT", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        roots: permissionLines("#task-permission-roots"),
        denied_paths: permissionLines("#task-permission-denied-paths"),
        read_only_paths: permissionLines("#task-permission-read-only-paths"),
        allowed_commands: permissionCommandPrefixes("#task-permission-allowed-commands"),
        denied_commands: permissionCommandPrefixes("#task-permission-denied-commands"),
      }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "当前任务权限保存失败");
    renderTaskPermissions(
      result.metadata.task_permissions,
      result.metadata.task_permissions_updated_at,
    );
    feedback.textContent = "当前任务规则已生效";
    await loadHistory();
  } catch (error) {
    feedback.textContent = error.message;
  }
}

async function clearTaskPermissions() {
  const threadId = sessionStorage.getItem("bigbox-thread-id") || REMOTE_THREAD_ID;
  const feedback = $("#task-permission-feedback");
  feedback.textContent = "正在恢复全局权限…";
  try {
    const response = await apiFetch(`/api/sessions/${encodeURIComponent(threadId)}/permissions`, {
      method: "DELETE",
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "临时规则清除失败");
    renderTaskPermissions(
      result.metadata.task_permissions,
      result.metadata.task_permissions_updated_at,
    );
    feedback.textContent = "当前任务已恢复跟随全局";
  } catch (error) {
    feedback.textContent = error.message;
  }
}

function currentTaskPermissionPayload() {
  return {
    roots: permissionLines("#task-permission-roots"),
    denied_paths: permissionLines("#task-permission-denied-paths"),
    read_only_paths: permissionLines("#task-permission-read-only-paths"),
    allowed_commands: permissionCommandPrefixes("#task-permission-allowed-commands"),
    denied_commands: permissionCommandPrefixes("#task-permission-denied-commands"),
  };
}

function renderPermissionTemplates() {
  const select = $("#permission-template-select");
  const selected = select.value;
  select.innerHTML = '<option value="">选择一个模板</option>';
  permissionTemplates.forEach((item) => {
    const option = document.createElement("option");
    option.value = item.template_id;
    option.textContent = `${item.name} · ${String(item.revision || "").slice(0, 8)}`;
    select.append(option);
  });
  if (permissionTemplates.some((item) => item.template_id === selected)) {
    select.value = selected;
  }
}

async function loadPermissionTemplates() {
  try {
    const response = await apiFetch("/api/permission-templates");
    if (!response.ok) return;
    permissionTemplates = (await response.json()).items || [];
    renderPermissionTemplates();
  } catch {
    // The user can retry from the permission panel.
  }
}

async function savePermissionTemplate() {
  const feedback = $("#permission-template-feedback");
  const name = $("#permission-template-name").value.trim();
  if (!name) {
    feedback.textContent = "请先填写模板名称";
    return;
  }
  try {
    const response = await apiFetch("/api/permission-templates", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({name, ...currentTaskPermissionPayload()}),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "模板保存失败");
    feedback.textContent = `模板“${result.name}”已保存`;
    $("#permission-template-name").value = "";
    await loadPermissionTemplates();
    $("#permission-template-select").value = result.template_id;
  } catch (error) {
    feedback.textContent = error.message;
  }
}

async function applyPermissionTemplate() {
  const templateId = $("#permission-template-select").value;
  const feedback = $("#permission-template-feedback");
  if (!templateId) {
    feedback.textContent = "请先选择模板";
    return;
  }
  const threadId = sessionStorage.getItem("bigbox-thread-id") || REMOTE_THREAD_ID;
  try {
    const response = await apiFetch(
      `/api/sessions/${encodeURIComponent(threadId)}/permission-templates/${encodeURIComponent(templateId)}/apply`,
      {method: "POST"},
    );
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "模板应用失败");
    renderTaskPermissions(
      result.session.metadata.task_permissions,
      result.session.metadata.task_permissions_updated_at,
    );
    feedback.textContent = `已应用模板“${result.template.name}”`;
  } catch (error) {
    feedback.textContent = error.message;
  }
}

async function deletePermissionTemplate() {
  const templateId = $("#permission-template-select").value;
  const feedback = $("#permission-template-feedback");
  if (!templateId) {
    feedback.textContent = "请先选择模板";
    return;
  }
  try {
    const response = await apiFetch(
      `/api/permission-templates/${encodeURIComponent(templateId)}`,
      {method: "DELETE"},
    );
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "模板删除失败");
    feedback.textContent = "模板已删除；已应用到任务的规则保持不变";
    await loadPermissionTemplates();
  } catch (error) {
    feedback.textContent = error.message;
  }
}

function updatePermissionSimulatorFields() {
  const command = $("#permission-simulator-tool").value === "run_project_command";
  $("#permission-simulator-path-row").hidden = command;
  $("#permission-simulator-command-fields").hidden = !command;
}

async function simulateTaskPermission(event) {
  event.preventDefault();
  const threadId = sessionStorage.getItem("bigbox-thread-id") || REMOTE_THREAD_ID;
  const toolName = $("#permission-simulator-tool").value;
  const resultBox = $("#permission-simulator-result");
  resultBox.dataset.state = "";
  resultBox.textContent = "正在按已保存规则试算…";
  const payload = {tool_name: toolName};
  if (toolName === "run_project_command") {
    payload.program = $("#permission-simulator-program").value.trim();
    payload.arguments = permissionLines("#permission-simulator-arguments");
    payload.working_directory = $("#permission-simulator-cwd").value.trim() || null;
  } else {
    payload.path = $("#permission-simulator-path").value.trim();
  }
  try {
    const response = await apiFetch(
      `/api/sessions/${encodeURIComponent(threadId)}/permission-simulations`,
      {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(payload),
      },
    );
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "规则试算失败");
    if (result.allowed) {
      resultBox.dataset.state = "allowed";
      resultBox.textContent = "配置规则允许 · 实际运行仍需通过本轮意图和操作审批。";
      return;
    }
    const scope = result.decision?.scope === "task" ? "当前任务" : "全局";
    const exception = result.exception_eligible
      ? " · 实际调用时可申请仅此一次的例外" : " · 不能申请任务例外";
    resultBox.dataset.state = "blocked";
    resultBox.textContent = `${permissionDecisionText(result.decision || {})} · ${scope}${exception}`;
  } catch (error) {
    resultBox.dataset.state = "blocked";
    resultBox.textContent = error.message;
  }
}

const permissionOutcomeLabels = {
  blocked: "已拦截",
  exception_approved: "已单次允许",
  exception_denied: "例外被拒绝",
  exception_timeout: "例外已超时",
  exception_cancelled: "例外已取消",
};

function renderPermissionHistory(items = []) {
  const list = $("#permission-history-list");
  list.innerHTML = "";
  if (!items.length) {
    const empty = document.createElement("p");
    empty.className = "empty-realm";
    empty.textContent = "暂无匹配的权限命中。";
    list.append(empty);
    return;
  }
  items.forEach((item) => {
    const card = document.createElement("article");
    card.className = "permission-history-item";
    card.dataset.outcome = item.outcome;
    const header = document.createElement("header");
    const title = document.createElement("strong");
    title.textContent = permissionDecisionText(item);
    const timestamp = document.createElement("time");
    timestamp.textContent = new Date(Number(item.occurred_at) * 1000).toLocaleString();
    const detail = document.createElement("p");
    const scope = item.scope === "task" ? "当前任务" : "全局";
    const fingerprint = item.rule_sha256 ? ` · 规则 ${item.rule_sha256.slice(0, 8)}` : "";
    detail.textContent = `${permissionOutcomeLabels[item.outcome] || item.outcome} · ${scope} · ${item.tool}${fingerprint}`;
    header.append(title, timestamp);
    card.append(header, detail);
    list.append(card);
  });
}

async function loadPermissionHistory(threadId = null) {
  const effectiveThreadId = threadId || sessionStorage.getItem("bigbox-thread-id");
  if (!effectiveThreadId) {
    renderPermissionHistory([]);
    return;
  }
  const params = new URLSearchParams({limit: "100"});
  const filters = {
    scope: $("#permission-history-scope").value,
    outcome: $("#permission-history-outcome").value,
    code: $("#permission-history-code").value,
    tool: $("#permission-history-tool").value,
  };
  Object.entries(filters).forEach(([key, value]) => {
    if (value) params.set(key, value);
  });
  try {
    const response = await apiFetch(
      `/api/sessions/${encodeURIComponent(effectiveThreadId)}/permission-events?${params}`,
    );
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || "权限记录读取失败");
    renderPermissionHistory(payload.items || []);
  } catch {
    renderPermissionHistory([]);
  }
}

async function toggleCollaborationMode() {
  if (activeRunId) {
    elements.runState.textContent = "任务执行中不能切换模式";
    return;
  }
  const threadId = sessionStorage.getItem("bigbox-thread-id") || crypto.randomUUID();
  sessionStorage.setItem("bigbox-thread-id", threadId);
  const nextMode = activeCollaborationMode === "plan" ? "build" : "plan";
  elements.collaborationMode.disabled = true;
  try {
    const response = await apiFetch(`/api/sessions/${encodeURIComponent(threadId)}/mode`, {
      method: "PUT", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({mode: nextMode}),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "协作模式切换失败");
    renderCollaborationMode(
      result.metadata.collaboration_mode,
      result.metadata.collaboration_mode_source,
    );
    elements.runState.textContent = nextMode === "plan"
      ? "Plan 模式 · 服务端强制只读" : "Build 模式 · 按任务意图授权";
    await loadHistory();
  } catch (error) {
    elements.runState.textContent = error.message;
  } finally {
    elements.collaborationMode.disabled = false;
  }
}

async function syncRemoteConversation() {
  if (sessionStorage.getItem("bigbox-thread-id") !== REMOTE_THREAD_ID) return;
  if (activeRunId) return;
  await restoreThread(REMOTE_THREAD_ID, true);
}

function scheduleRemoteSync() {
  window.clearTimeout(remoteSyncTimer);
  remoteSyncTimer = window.setTimeout(async () => {
    await syncRemoteConversation();
    scheduleRemoteSync();
  }, document.hidden ? 30_000 : 2_000);
}

function historyQuery(limit, offset, query) {
  const archived = showArchivedTasks ? "true" : "false";
  return `/api/history?limit=${limit}&offset=${offset}&include_archived=${archived}&archived_only=${archived}&query=${encodeURIComponent(query)}`;
}

function applyHistoryPage(payload, append) {
  const incoming = payload.items || [];
  if (append) {
    const known = new Set(historyItems.map((item) => item.thread_id));
    historyItems.push(...incoming.filter((item) => !known.has(item.thread_id)));
  } else {
    historyItems = incoming;
  }
  historyHasMore = Boolean(payload.has_more);
  elements.historyLoadMore.hidden = !historyHasMore;
  elements.historyLoadMore.textContent = historyHasMore
    ? `加载更多任务 · 已显示 ${historyItems.length}/${payload.total}`
    : `已显示全部 ${payload.total} 个任务`;
  renderHistory(elements.search.value);
}

async function loadHistory({append = false} = {}) {
  const offset = append ? historyItems.length : 0;
  const requestedQuery = elements.search.value.trim();
  const requestedArchived = showArchivedTasks;
  elements.historyLoadMore.disabled = true;
  if (!append && !historyItems.length) {
    elements.historyList.innerHTML = '<div class="history-skeleton" aria-hidden="true"><i></i><i></i><i></i></div>';
  }
  try {
    const response = await apiFetch(historyQuery(HISTORY_PAGE_SIZE, offset, requestedQuery));
    const payload = await response.json();
    if (requestedQuery !== elements.search.value.trim() || requestedArchived !== showArchivedTasks) return;
    applyHistoryPage(payload, append);
  } catch {
    if (!append) {
      elements.historyList.innerHTML = '<p class="empty-state">历练卷宗读取失败，请稍后重试。</p>';
    }
  } finally {
    elements.historyLoadMore.disabled = false;
  }
}

async function refreshHistoryHead() {
  if (historyRefreshPromise) return historyRefreshPromise;
  historyRefreshPromise = refreshHistoryHeadOnce();
  try {
    return await historyRefreshPromise;
  } finally {
    historyRefreshPromise = null;
  }
}

async function refreshHistoryHeadOnce() {
  if (historyItems.length <= HISTORY_PAGE_SIZE) {
    await loadHistory();
    return;
  }
  try {
    const requestedQuery = elements.search.value.trim();
    const requestedArchived = showArchivedTasks;
    const response = await apiFetch(historyQuery(HISTORY_PAGE_SIZE, 0, requestedQuery));
    const payload = await response.json();
    if (requestedQuery !== elements.search.value.trim() || requestedArchived !== showArchivedTasks) return;
    const headIds = new Set((payload.items || []).map((item) => item.thread_id));
    const retained = historyItems.filter((item) => !headIds.has(item.thread_id));
    historyItems = [...(payload.items || []), ...retained].slice(0, historyItems.length);
    historyHasMore = historyItems.length < payload.total;
    elements.historyLoadMore.hidden = !historyHasMore;
    renderHistory(elements.search.value);
  } catch {
    // Keep the already rendered pages when a background refresh fails.
  }
}

function scheduleHistoryRefresh() {
  window.clearTimeout(historyRefreshTimer);
  historyRefreshTimer = window.setTimeout(async () => {
    await refreshHistoryHead();
    scheduleHistoryRefresh();
  }, document.hidden ? 30_000 : 5_000);
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    refreshHistoryHead();
    syncRemoteConversation();
  }
  scheduleHistoryRefresh();
  scheduleRemoteSync();
});

async function newTask() {
  if (activeRunId) {
    const staleRunId = activeRunId;
    try {
      await apiFetch(`/api/runs/${staleRunId}/stop`, {method: "POST"});
    } catch {
      // The local run may already have ended; UI cleanup must still continue.
    }
    if (activeRunId === staleRunId) activeRunId = null;
  }
  elements.conversation.innerHTML = `<div id="welcome" class="welcome"><span class="welcome-mark">B</span>
    <h2>今日修行，推进何事？</h2><p class="welcome-verse">仙路漫漫，行则将至</p><p>输入目标，知知会分析任务、选择 Agent，并显示执行轨迹。</p>
    <div class="suggestions">
      <button type="button" data-prompt="帮我制定一个AI创业计划">制定 AI 创业计划</button>
      <button type="button" data-prompt="分析这个项目下一阶段最重要的三个任务">分析项目优先级</button>
      <button type="button" data-prompt="为我的产品写一份清晰的介绍">撰写产品介绍</button>
    </div></div>`;
  $("#chat-title").textContent = "新历练";
  elements.runState.textContent = "待命";
  elements.runState.classList.remove("running");
  elements.stopRun.hidden = true;
  resetWorkflow();
  resetWorkflow();
  conversationMessages = [];
  renderGoal(null);
  activeQuote = null;
  renderQuotePreview();
  renderedSessionUpdatedAt = null;
  pendingAttachments = [];
  renderAttachments();
  sessionStorage.setItem("bigbox-thread-id", crypto.randomUUID());
  renderCollaborationMode("build", "system");
  renderTaskPermissions();
  renderPermissionHistory([]);
  elements.command.value = "";
  scrollConversationToBottom("auto");
  elements.command.focus();
}

function setConfigTab(tab = "models") {
  document.querySelectorAll("[data-config-tab]").forEach((button) => {
    button.classList.toggle("active", button.dataset.configTab === tab);
  });
  document.querySelectorAll("[data-config-pane]").forEach((pane) => {
    pane.classList.toggle("active", pane.dataset.configPane === tab);
  });
}

function openModelPanel(tab = "models") {
  setConfigTab(typeof tab === "string" ? tab : "models");
  elements.modelPanel.classList.add("open");
  elements.modelPanel.setAttribute("aria-hidden", "false");
  elements.backdrop.classList.add("open");
  loadModelConfig();
  loadIntegrationConfig();
  loadCapabilities();
  loadAutomations();
  loadMemoryCatalog();
}

const MEMORY_ERASURE_LABELS = {
  recall_suppressed_not_physically_erased: "已从召回屏蔽，侧车擦除待执行",
  erase_pending: "侧车物理擦除排队中",
  erase_processing: "侧车物理擦除处理中",
  erased: "侧车副本已物理擦除",
  erase_failed: "侧车擦除失败，等待重试",
  erase_unavailable: "侧车擦除状态不可验证",
  erase_unknown: "侧车擦除状态未知",
};

function memoryCard(item) {
  const card = document.createElement("article");
  card.className = `memory-card ${item.status === "forgotten" ? "forgotten" : ""}`;
  card.innerHTML = `<header><strong></strong><small></small></header><p></p><footer><span></span><em></em><button type="button"></button></footer>`;
  card.querySelector("strong").textContent = item.scope === "project" ? "项目记忆" : "全局记忆";
  card.querySelector("small").textContent = new Date(item.timestamp).toLocaleString();
  card.querySelector("p").textContent = item.preview || "（无预览）";
  card.querySelector("span").textContent = item.project_path || item.thread_id || item.memory_id;
  card.querySelector("em").textContent = MEMORY_ERASURE_LABELS[item.sidecar_erasure] || "";
  const button = card.querySelector("button");
  button.textContent = item.status === "forgotten" ? "恢复使用" : "遗忘";
  button.addEventListener("click", async () => {
    if (item.status !== "forgotten" && !confirm("确认让后续任务不再召回这条记忆？原始审计记录仍会保留，并会异步物理擦除侧车副本。")) return;
    button.disabled = true;
    try {
      const action = item.status === "forgotten" ? "restore" : "forget";
      const response = await apiFetch(`/api/memories/${encodeURIComponent(item.memory_id)}/${action}`, {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: action === "forget" ? JSON.stringify({reason: "用户从记忆管理界面显式遗忘"}) : undefined,
      });
      if (!response.ok) {
        const detail = await response.json().catch(() => null);
        const message = detail && detail.detail && detail.detail.message ? detail.detail.message
          : (detail && typeof detail.detail === "string" ? detail.detail : "记忆状态更新失败");
        throw new Error(message);
      }
      $("#memory-feedback").textContent = action === "forget" ? "已停止召回这条记忆，侧车副本将异步物理擦除" : "这条记忆已恢复使用";
      await loadMemoryCatalog();
    } catch (error) {
      $("#memory-feedback").textContent = error.message;
      button.disabled = false;
    }
  });
  return card;
}

function profileValueText(field) {
  return field.value_type === "string" ? String(field.value) : JSON.stringify(field.value, null, 2);
}

function resetProfileFieldForm() {
  $("#profile-field-form").reset();
  $("#profile-field-name").disabled = false;
  $("#profile-field-type").value = "string";
  $("#profile-field-value").disabled = false;
}

function editProfileField(field) {
  $("#profile-field-name").value = field.name;
  $("#profile-field-name").disabled = true;
  $("#profile-field-type").value = field.value_type;
  $("#profile-field-value").value = field.value_type === "null" ? "" : profileValueText(field);
  $("#profile-field-value").disabled = field.value_type === "null";
  $("#profile-field-value").focus();
}

function renderUserProfile(payload) {
  profileRevision = payload.revision;
  $("#profile-revision").textContent = `Revision ${payload.revision}`;
  const host = $("#profile-field-list");
  host.innerHTML = "";
  if (!payload.fields.length) host.innerHTML = `<p class="empty-realm">尚未设置用户画像</p>`;
  payload.fields.forEach((field) => {
    const card = document.createElement("article");
    card.className = "memory-card";
    card.innerHTML = `<header><strong></strong><small></small></header><p></p><footer><span></span><div><button type="button">编辑</button><button type="button">删除</button></div></footer>`;
    card.querySelector("strong").textContent = field.name;
    card.querySelector("small").textContent = field.value_type;
    card.querySelector("p").textContent = profileValueText(field).slice(0, 1000);
    card.querySelector("span").textContent = "每轮上下文可见";
    const [editButton, deleteButton] = card.querySelectorAll("button");
    editButton.addEventListener("click", () => editProfileField(field));
    deleteButton.addEventListener("click", async () => {
      if (!confirm(`确认从用户画像中删除“${field.name}”？`)) return;
      const response = await apiFetch(
        `/api/user-profile/fields/${encodeURIComponent(field.name)}?expected_revision=${profileRevision}&confirm=true`,
        {method: "DELETE"},
      );
      const result = await response.json();
      if (!response.ok) {
        $("#memory-feedback").textContent = result.detail?.message || result.detail || "画像字段删除失败";
        await loadUserProfile();
        return;
      }
      resetProfileFieldForm();
      $("#memory-feedback").textContent = "画像字段已删除";
      await loadUserProfile();
    });
    host.append(card);
  });
  const events = $("#profile-event-list");
  events.innerHTML = "";
  if (!payload.events.length) events.innerHTML = `<p class="empty-realm">暂无变更记录</p>`;
  payload.events.forEach((event) => {
    const row = document.createElement("article");
    row.innerHTML = `<b></b><span></span><time></time>`;
    row.querySelector("b").textContent = `r${event.revision} · ${event.operation}`;
    row.querySelector("span").textContent = (event.fields || []).join("、") || "审计恢复";
    row.querySelector("time").textContent = new Date(event.committed_at || event.created_at).toLocaleString();
    events.append(row);
  });
}

async function loadUserProfile() {
  try {
    const response = await apiFetch("/api/user-profile");
    const payload = await response.json();
    if (!response.ok) throw new Error("用户画像读取失败");
    renderUserProfile(payload);
  } catch (error) {
    $("#profile-field-list").innerHTML = `<p class="empty-realm"></p>`;
    $("#profile-field-list p").textContent = error.message;
  }
}

function parseProfileFieldValue() {
  const type = $("#profile-field-type").value;
  const raw = $("#profile-field-value").value;
  if (type === "null") return null;
  if (type === "string") return raw;
  if (type === "number") {
    const value = Number(raw);
    if (!raw.trim() || !Number.isFinite(value)) throw new Error("请输入有效数字");
    return value;
  }
  if (type === "boolean") {
    if (!['true', 'false'].includes(raw.trim().toLowerCase())) throw new Error("是 / 否字段请输入 true 或 false");
    return raw.trim().toLowerCase() === "true";
  }
  const value = JSON.parse(raw);
  if (type === "array" && !Array.isArray(value)) throw new Error("请输入 JSON 列表，例如 [\"简洁\"]");
  if (type === "object" && (!value || Array.isArray(value) || typeof value !== "object")) throw new Error("请输入 JSON 对象，例如 {\"风格\":\"简洁\"}");
  return value;
}

async function saveProfileField(event) {
  event.preventDefault();
  const name = $("#profile-field-name").value.trim();
  try {
    const response = await apiFetch(`/api/user-profile/fields/${encodeURIComponent(name)}`, {
      method: "PUT", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({value: parseProfileFieldValue(), expected_revision: profileRevision}),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail?.message || result.detail || "画像字段保存失败");
    resetProfileFieldForm();
    $("#memory-feedback").textContent = result.status === "unchanged" ? "画像字段没有变化" : "画像字段已保存";
    await loadUserProfile();
  } catch (error) {
    $("#memory-feedback").textContent = error.message;
    await loadUserProfile();
  }
}

async function loadMemoryCatalog() {
  const memoryHost = $("#memory-list");
  const knowledgeHost = $("#knowledge-list");
  if (!memoryHost || !knowledgeHost) return;
  loadUserProfile();
  const params = new URLSearchParams({
    status: $("#memory-status").value,
    query: $("#memory-search").value.trim(),
    limit: "100",
  });
  try {
    const [memoryResponse, knowledgeResponse] = await Promise.all([
      apiFetch(`/api/memories?${params}`),
      apiFetch(`/api/knowledge?query=${encodeURIComponent($("#memory-search").value.trim())}`),
    ]);
    if (!memoryResponse.ok || !knowledgeResponse.ok) throw new Error("记忆目录读取失败");
    const memories = await memoryResponse.json();
    const knowledge = await knowledgeResponse.json();
    memoryHost.innerHTML = "";
    if (!memories.items.length) memoryHost.innerHTML = `<p class="empty-realm">没有符合条件的长期记忆</p>`;
    memories.items.forEach((item) => memoryHost.append(memoryCard(item)));
    knowledgeHost.innerHTML = "";
    if (!knowledge.items.length) knowledgeHost.innerHTML = `<p class="empty-realm">暂无整理过的知识</p>`;
    knowledge.items.forEach((item) => {
      const card = document.createElement("article");
      card.className = "memory-card";
      card.innerHTML = `<header><strong></strong><small></small></header><p></p><footer><span></span><button type="button">删除知识</button></footer>`;
      card.querySelector("strong").textContent = item.title;
      card.querySelector("small").textContent = `${item.size_bytes} bytes`;
      card.querySelector("p").textContent = item.preview;
      card.querySelector("span").textContent = item.name;
      card.querySelector("button").addEventListener("click", async () => {
        if (!confirm("这会删除本机权威 Markdown 知识文件，确认继续？")) return;
        const response = await apiFetch(`/api/knowledge/${encodeURIComponent(item.name)}?confirm=true`, {method: "DELETE"});
        $("#memory-feedback").textContent = response.ok ? "知识文件已删除" : "知识删除失败";
        if (response.ok) await loadMemoryCatalog();
      });
      knowledgeHost.append(card);
    });
  } catch (error) {
    memoryHost.innerHTML = `<p class="empty-realm"></p>`;
    memoryHost.querySelector("p").textContent = error.message;
  }
}

function automationScheduleFromForm() {
  const kind = $("#automation-kind").value;
  if (kind === "daily") return {kind, time: $("#automation-time").value};
  if (kind === "weekly") {
    const weekdays = $("#automation-weekdays").value.split(",")
      .map((value) => Number(value.trim()) - 1).filter((value) => value >= 0 && value <= 6);
    return {kind, time: $("#automation-time").value, weekdays};
  }
  if (kind === "interval") {
    return {kind, every: Number($("#automation-interval").value), unit: "hours"};
  }
  const raw = $("#automation-once").value;
  return {kind, at: raw ? new Date(raw).toISOString() : ""};
}

function updateAutomationFields() {
  const kind = $("#automation-kind").value;
  $("#automation-time-field").hidden = !["daily", "weekly"].includes(kind);
  $("#automation-weekdays-field").hidden = kind !== "weekly";
  $("#automation-interval-field").hidden = kind !== "interval";
  $("#automation-once-field").hidden = kind !== "once";
  $("#automation-catch-up-field").hidden =
    $("#automation-missed-policy").value !== "catch_up";
}

function describeMissedRunPolicy(item) {
  const minutes = Math.round((item.missed_grace_seconds || 0) / 60);
  if (item.missed_run_policy === "skip") return `离线超过 ${minutes} 分钟则跳过`;
  if (item.missed_run_policy === "catch_up") {
    return `离线后最多补跑 ${item.max_catch_up_runs || 1} 次`;
  }
  return `离线后合并补跑一次`;
}

function describeSchedule(item) {
  const schedule = item.schedule || {};
  if (schedule.kind === "daily") return `每天 ${schedule.time}`;
  if (schedule.kind === "weekly") return `每周 ${(schedule.weekdays || []).map((day) => day + 1).join("、")} · ${schedule.time}`;
  if (schedule.kind === "interval") return `每 ${schedule.every} 小时`;
  return `一次 · ${String(schedule.at || "").slice(0, 16)}`;
}

function resetAutomationForm() {
  $("#automation-id").value = "";
  elements.automationForm.reset();
  $("#automation-time").value = "09:00";
  $("#automation-weekdays").value = "1,2,3,4,5";
  $("#automation-interval").value = "24";
  $("#automation-missed-policy").value = "coalesce";
  $("#automation-missed-grace").value = "5";
  $("#automation-catch-up-limit").value = "3";
  $("#automation-cancel").hidden = true;
  updateAutomationFields();
}

function editAutomation(item) {
  $("#automation-id").value = item.automation_id;
  $("#automation-name").value = item.name;
  $("#automation-prompt").value = item.prompt;
  $("#automation-kind").value = item.schedule.kind;
  if (item.schedule.time) $("#automation-time").value = item.schedule.time;
  if (item.schedule.weekdays) $("#automation-weekdays").value = item.schedule.weekdays.map((day) => day + 1).join(",");
  if (item.schedule.every) $("#automation-interval").value = item.schedule.every;
  if (item.schedule.at) $("#automation-once").value = item.schedule.at.slice(0, 16);
  $("#automation-project").checked = Boolean(item.project_context?.project_path);
  $("#automation-worktree").checked = Boolean(item.run_in_worktree);
  $("#automation-archive").checked = Boolean(item.archive_on_success);
  $("#automation-missed-policy").value = item.missed_run_policy || "coalesce";
  $("#automation-missed-grace").value = String(
    Math.round((item.missed_grace_seconds ?? 300) / 60),
  );
  $("#automation-catch-up-limit").value = String(item.max_catch_up_runs || 3);
  $("#automation-cancel").hidden = false;
  updateAutomationFields();
}

function renderAutomationRuns(host, runs) {
  host.innerHTML = "";
  if (!runs.length) {
    host.innerHTML = '<p class="empty-realm">暂无运行记录。</p>';
    return;
  }
  const statuses = {
    running: "运行中", succeeded: "成功", failed: "失败",
    deferred: "等待任务空闲", cancelled: "已取消", skipped: "已跳过",
  };
  runs.forEach((run) => {
    const row = document.createElement("article");
    const title = document.createElement("strong");
    title.textContent = `${statuses[run.status] || run.status} · ${String(run.scheduled_for || "").slice(0, 16)}`;
    const evidence = document.createElement("small");
    const missed = run.missed_policy
      ? ` · ${run.missed_policy === "coalesce" ? "合并补跑" : run.missed_policy === "catch_up" ? "有限补跑" : "过期跳过"}${run.missed_count ? ` ${run.missed_count} 次` : ""}`
      : "";
    evidence.textContent = `attempt ${run.attempt}${missed}`;
    row.append(title, evidence);
    host.append(row);
  });
}

function renderAutomations(items) {
  elements.automationList.innerHTML = "";
  if (!items.length) {
    elements.automationList.innerHTML = '<p class="empty-realm">尚未建立定时任务。</p>';
    return;
  }
  items.forEach((item) => {
    const card = document.createElement("article");
    card.className = `automation-card ${item.status}`;
    card.innerHTML = `<div><strong></strong><small></small><p></p></div><div class="automation-card-actions">
      <button data-action="run">立即运行</button><button data-action="history">历史</button><button data-action="edit">编辑</button>
      <button data-action="toggle"></button><button data-action="delete">删除</button></div><div class="automation-run-history" hidden></div>`;
    card.querySelector("strong").textContent = item.name;
    card.querySelector("small").textContent = `${describeSchedule(item)} · ${describeMissedRunPolicy(item)}${item.archive_on_success ? " · 成功结束后归档" : ""} · ${item.status === "paused" ? "已暂停" : item.status === "completed" ? "已结束" : "运行中"}`;
    card.querySelector("p").textContent = item.prompt;
    card.querySelector('[data-action="toggle"]').textContent = item.status === "paused" ? "恢复" : "暂停";
    card.addEventListener("click", async (event) => {
      const action = event.target.closest("button")?.dataset.action;
      if (!action) return;
      if (action === "edit") return editAutomation(item);
      if (action === "history") {
        const history = card.querySelector(".automation-run-history");
        history.hidden = !history.hidden;
        card.classList.toggle("expanded", !history.hidden);
        if (!history.hidden && !history.dataset.loaded) {
          try {
            const response = await apiFetch(`/api/automations/${item.automation_id}/runs?limit=20`);
            const payload = await response.json();
            if (!response.ok) throw new Error(payload.detail || "运行历史读取失败");
            renderAutomationRuns(history, payload.items || []);
            history.dataset.loaded = "true";
          } catch (error) {
            history.innerHTML = "";
            const failure = document.createElement("p");
            failure.className = "empty-realm";
            failure.textContent = error.message;
            history.append(failure);
          }
        }
        return;
      }
      if (action === "delete" && !window.confirm(`删除定时任务“${item.name}”？运行历史与通知仍会保留。`)) return;
      try {
        let response;
        if (action === "run") response = await apiFetch(`/api/automations/${item.automation_id}/run`, {method: "POST"});
        if (action === "toggle") response = await apiFetch(`/api/automations/${item.automation_id}`, {
          method: "PATCH", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({enabled: item.status === "paused"}),
        });
        if (action === "delete") response = await apiFetch(`/api/automations/${item.automation_id}`, {method: "DELETE"});
        if (!response.ok) {
          const payload = await response.json();
          throw new Error(payload.detail || "定时任务操作失败");
        }
        await loadAutomations();
      } catch (error) { $("#automation-feedback").textContent = error.message; }
    });
    elements.automationList.append(card);
  });
}

function renderNotifications(items) {
  elements.notificationList.innerHTML = "";
  if (!items.length) {
    elements.notificationList.innerHTML = '<p class="empty-realm">暂无通知。</p>';
    return;
  }
  items.forEach((item) => {
    const card = document.createElement("button");
    card.type = "button";
    card.className = `notification-card ${item.level} ${item.read ? "read" : "unread"}`;
    card.innerHTML = "<strong></strong><span></span><small></small>";
    card.querySelector("strong").textContent = item.title;
    card.querySelector("span").textContent = item.body;
    card.querySelector("small").textContent = String(item.created_at).slice(0, 16);
    card.addEventListener("click", async () => {
      await apiFetch(`/api/notifications/${item.notification_id}/read`, {method: "POST"});
      card.classList.remove("unread"); card.classList.add("read");
    });
    elements.notificationList.append(card);
  });
}

async function loadAutomations() {
  try {
    const [tasksResponse, notificationsResponse, wakeResponse] = await Promise.all([
      apiFetch("/api/automations"), apiFetch("/api/notifications?limit=20"),
      apiFetch("/api/automation-wake"),
    ]);
    if (!tasksResponse.ok || !notificationsResponse.ok || !wakeResponse.ok) throw new Error("定时任务读取失败");
    renderAutomations((await tasksResponse.json()).items || []);
    renderNotifications((await notificationsResponse.json()).items || []);
    renderAutomationWake(await wakeResponse.json());
  } catch (error) { $("#automation-feedback").textContent = error.message; }
}

function renderAutomationWake(wake) {
  const status = $("#automation-wake-status");
  const button = $("#automation-wake-toggle");
  button.dataset.enabled = wake.enabled ? "true" : "false";
  button.disabled = !wake.supported;
  button.textContent = wake.enabled ? "关闭电脑唤醒" : "启用电脑唤醒";
  status.textContent = !wake.supported
    ? "当前系统不支持 Windows 任务唤醒"
    : wake.enabled
      ? `已启用 · ${wake.next_wake_at ? `下次 ${new Date(wake.next_wake_at).toLocaleString()}` : "当前无待运行计划"} · 可从睡眠唤醒`
      : wake.state === "drifted"
        ? "系统任务配置已漂移，请重新启用以修复"
        : "未启用；关闭 Bigbox 后不会自动启动到期任务";
  if (wake.last_refresh_error) {
    status.textContent += ` · 最近自动刷新失败：${wake.last_refresh_error}`;
  }
}

async function toggleAutomationWake() {
  const button = $("#automation-wake-toggle");
  button.disabled = true;
  try {
    const response = await apiFetch("/api/automation-wake", {
      method: "PUT",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({enabled: button.dataset.enabled !== "true"}),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || "系统唤醒配置失败");
    renderAutomationWake(payload);
  } catch (error) { $("#automation-feedback").textContent = error.message; }
  finally { button.disabled = false; }
}

async function loadUnreadNotifications() {
  try {
    const response = await apiFetch("/api/notifications?unread_only=true&limit=20");
    if (!response.ok) return;
    const items = (await response.json()).items || [];
    const count = $("#notification-count");
    count.hidden = items.length === 0;
    count.textContent = String(items.length);
    if (window.Notification?.permission !== "granted") return;
    const shown = new Set(JSON.parse(localStorage.getItem("bigbox-shown-notifications") || "[]"));
    items.filter((item) => !shown.has(item.notification_id)).forEach((item) => {
      new Notification(item.title, {body: item.body, tag: item.notification_id});
      shown.add(item.notification_id);
    });
    localStorage.setItem(
      "bigbox-shown-notifications",
      JSON.stringify([...shown].slice(-200)),
    );
  } catch {
    // Notification polling must never affect chat execution.
  }
}

async function saveAutomation(event) {
  event.preventDefault();
  const id = $("#automation-id").value;
  const threadId = sessionStorage.getItem("bigbox-thread-id") || crypto.randomUUID();
  sessionStorage.setItem("bigbox-thread-id", threadId);
  const body = {
    name: $("#automation-name").value,
    prompt: $("#automation-prompt").value,
    schedule: automationScheduleFromForm(),
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Shanghai",
    project_context: $("#automation-project").checked ? projectContext : {},
    run_in_worktree: $("#automation-worktree").checked,
    missed_run_policy: $("#automation-missed-policy").value,
    missed_grace_seconds: Number($("#automation-missed-grace").value) * 60,
    max_catch_up_runs: Number($("#automation-catch-up-limit").value),
    archive_on_success: $("#automation-archive").checked,
  };
  if (!id) body.thread_id = threadId;
  const response = await apiFetch(id ? `/api/automations/${id}` : "/api/automations", {
    method: id ? "PUT" : "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body),
  });
  const payload = await response.json();
  if (!response.ok) {
    $("#automation-feedback").textContent = payload.detail || "保存失败";
    return;
  }
  resetAutomationForm();
  $("#automation-feedback").textContent = "定时任务已保存";
  await loadAutomations();
}

async function loadCapabilities() {
  try {
    const params = new URLSearchParams();
    if (projectContext.project_path) params.set("project_path", projectContext.project_path);
    const response = await apiFetch(`/api/capabilities${params.size ? `?${params}` : ""}`);
    if (!response.ok) throw new Error("能力清单读取失败");
    capabilityState = await response.json();
    renderPermissions();
    renderCapabilityInventory();
    renderSkills();
    renderPlugins();
    renderMcpServers();
  } catch (error) {
    $("#skill-summary").textContent = error.message;
    $("#plugin-summary").textContent = error.message;
    $("#mcp-summary").textContent = error.message;
  }
}

function renderCapabilityInventory() {
  const host = $("#capability-health");
  if (!host) return;
  const items = capabilityState.inventory || [];
  const labels = {
    ready: "可用", disabled: "已停用", pending: "待连接", unavailable: "不可用",
    discovered: "待信任", modified: "内容已变化",
  };
  const authority = {
    trusted_adapter_only: "仅受信适配器",
    declared_read_only_then_approval: "只读直达，其余审批",
    approval_required: "调用前审批",
    execution_contract_and_runtime_approval: "执行契约与运行审批",
    observe_then_approve_actions: "先观察，再审批操作",
    fingerprint_trust_then_tool_grant: "指纹信任后授权",
    not_registered: "尚未接入",
  };
  host.innerHTML = "";
  if (!items.length) {
    host.innerHTML = '<p class="empty-realm">尚无能力记录。</p>';
    return;
  }
  items.forEach((item) => {
    const card = document.createElement("article");
    card.className = `capability-health-card ${item.health}`;
    card.innerHTML = "<div><strong></strong><small></small></div><b></b>";
    card.querySelector("strong").textContent = item.name;
    card.querySelector("small").textContent =
      `${item.kind} · ${authority[item.authority] || item.authority}`;
    card.querySelector("b").textContent = labels[item.health] || item.health;
    host.append(card);
  });
}

function renderPermissions() {
  const policy = capabilityState.permissions || {};
  const managed = policy.admin_policy || {status: "inactive", counts: {}};
  const managedBox = $("#admin-permission-policy");
  managedBox.dataset.status = managed.status || "inactive";
  const managedRevision = managed.revision ? ` · ${managed.revision.slice(0, 8)}` : "";
  if (managed.status === "invalid_blocked") {
    managedBox.querySelector("p").textContent =
      "管理员策略文件缺失或无效，文件、命令、委派、MCP 和 Git 已全部封锁。";
  } else if (managed.status === "active") {
    const counts = managed.counts || {};
    managedBox.querySelector("p").textContent =
      `只读策略已生效${managedRevision} · 目录 ${counts.allowed_roots || 0} · 禁止路径 ${counts.denied_paths || 0} · 命令上限 ${managed.max_command_mode || "full"}`;
  } else {
    managedBox.querySelector("p").textContent = "未配置部署级限制。";
  }
  const org = policy.org_policy || {status: "inactive", orgs: []};
  const orgBox = $("#org-permission-policy");
  orgBox.dataset.status = org.status || "inactive";
  if (org.status === "active" || (org.orgs || []).length) {
    const orgLabels = {
      active: "已生效",
      not_selected: "本机/本项目不在目标范围",
      not_yet_valid: "尚未到生效时间",
      expired_blocked: "已过期，高风险路径已封锁",
      revoked_blocked: "签名密钥已撤销，高风险路径已封锁",
      invalid_blocked: "策略包损坏，高风险路径已封锁",
    };
    orgBox.querySelector("p").textContent = (org.orgs || [])
      .map((item) => {
        const tightening = item.tightening || {counts: {}};
        const counts = tightening.counts || {};
        return `${item.org_id} · rev ${item.revision} · ${orgLabels[item.status] || item.status}` +
          ` · 签名 ${item.signature} · 目录 ${counts.allowed_roots || 0} · 禁止路径 ${counts.denied_paths || 0}` +
          ` · 命令上限 ${tightening.max_command_mode || "full"} · 有效期至 ${String(item.not_after || "").slice(0, 10)}`;
      })
      .join("；");
  } else {
    orgBox.querySelector("p").textContent = "未接入组织策略分发。";
  }
  const orgCaps = capabilityState.org_capabilities || null;
  if (orgCaps && orgCaps.status && orgCaps.status !== "none") {
    const locks = (orgCaps.orgs || []).filter((item) => item.has_plugin_policy);
    const lockText = locks
      .map((item) => {
        const detail = item.locks || {};
        const parts = [`${item.org_id} · rev ${item.revision} · 签名 ${item.signature}`];
        if (detail.allowed_plugins) parts.push(`插件白名单 ${detail.allowed_plugins}`);
        if (detail.denied_plugins) parts.push(`插件黑名单 ${detail.denied_plugins}`);
        if (detail.pinned_plugins) parts.push(`版本锁定 ${detail.pinned_plugins}`);
        if (detail.allowed_publishers) parts.push(`发布者白名单 ${detail.allowed_publishers}`);
        if (detail.disable_command_hooks) parts.push("已禁用组织外命令 Hook");
        if (detail.disable_hook_debugger) parts.push("已禁用 Hook 调试器");
        if (detail.hook_timeout_max_seconds) parts.push(`Hook 超时上限 ${detail.hook_timeout_max_seconds}s`);
        if (detail.hook_background_concurrency_max) parts.push(`后台并发上限 ${detail.hook_background_concurrency_max}`);
        return parts.join(" · ");
      })
      .join("；");
    const audit = orgCaps.audit || {};
    const auditText =
      `审计同步：待传 ${audit.pending || 0} · 已传 ${audit.synced || 0} · 失败 ${audit.failed || 0}` +
      (audit.last_sync_at ? ` · 最近 ${String(audit.last_sync_at).slice(0, 19)}` : "");
    orgBox.querySelector("p").textContent +=
      `｜组织插件/Hook 锁定（只读）：${lockText || "无"}｜${auditText}`;
  }
  $("#permission-manager").checked = policy.manager_access !== false;
  $("#permission-execution-owner").value = policy.execution_owner || "manager";
  $("#permission-command-mode").value = policy.command_mode || "controlled";
  $("#permission-roots").value = (policy.roots || []).join("\n");
  $("#permission-denied-paths").value = (policy.denied_paths || []).join("\n");
  $("#permission-read-only-paths").value = (policy.read_only_paths || []).join("\n");
  $("#permission-allowed-commands").value = (policy.allowed_commands || [])
    .map((prefix) => prefix.join(" | ")).join("\n");
  $("#permission-denied-commands").value = (policy.denied_commands || [])
    .map((prefix) => prefix.join(" | ")).join("\n");
  const notice = $("#permission-safety-notice");
  const message = notice.querySelector("p");
  const reset = $("#permission-reset-safe");
  const workspace = String(capabilityState.runtime_workspace || "");
  const normalized = (value) =>
    String(value).replaceAll("\\", "/").replace(/\/+$/, "").toLowerCase();
  const broadRoots = (policy.roots || []).filter((root) => {
    const path = normalized(root);
    return path.endsWith("/desktop") || path.endsWith("/documents");
  });
  const hasExtraRoots = (policy.roots || []).some(
    (root) => normalized(root) !== normalized(workspace)
  );
  if (policy.rules_status === "invalid_blocked") {
    notice.hidden = false;
    notice.dataset.level = "warning";
    message.textContent = managed.status === "invalid_blocked"
      ? "管理员策略异常，普通用户不能在此页解除；请修复部署配置。"
      : "权限细则配置无效，文件和命令能力已自动封锁；请重新保存本页。";
    reset.hidden = managed.status === "invalid_blocked";
  } else if (policy.roots_source === "default") {
    notice.hidden = false;
    notice.dataset.level = "safe";
    message.textContent = "当前仅授权项目工作区。如需操作其他目录，请显式添加。";
    reset.hidden = true;
  } else if (broadRoots.length || hasExtraRoots) {
    notice.hidden = false;
    notice.dataset.level = "warning";
    message.textContent = "当前保留了显式配置的额外目录权限，请确认这些范围仍然必要。";
    reset.hidden = false;
  } else {
    notice.hidden = false;
    notice.dataset.level = "safe";
    message.textContent = "当前仅授权项目工作区。";
    reset.hidden = true;
  }
  const events = $("#permission-events");
  events.innerHTML = "";
  (capabilityState.permission_events || []).forEach((event) => {
    const card = document.createElement("article");
    const counts = event.counts || {};
    card.innerHTML = "<time></time><span></span><b></b>";
    card.querySelector("time").textContent = new Date(event.created_at).toLocaleString();
    card.querySelector("span").textContent =
      `目录 ${counts.roots || 0} · 禁止 ${counts.denied_paths || 0} · 只读 ${counts.read_only_paths || 0}`;
    card.querySelector("b").textContent =
      `允许命令 ${counts.allowed_commands || 0} · 禁止命令 ${counts.denied_commands || 0}`;
    events.append(card);
  });
  if (!events.children.length) {
    events.innerHTML = '<p class="empty-realm">暂无记录。</p>';
  }
}

function permissionLines(selector) {
  return $(selector).value.split(/\r?\n/).map((item) => item.trim()).filter(Boolean);
}

function permissionCommandPrefixes(selector) {
  return permissionLines(selector).map((line) => {
    const tokens = line.split("|").map((token) => token.trim());
    if (tokens.some((token) => !token)) {
      throw new Error("命令规则的 | 两侧都必须填写内容");
    }
    return tokens;
  });
}

function addPermissionPreset(kind) {
  const home = capabilityState.config_path?.split("\\AppData\\")[0] || "";
  const presets = {
    desktop: home ? `${home}\\Desktop` : "",
    documents: home ? `${home}\\Documents` : "",
    workspace: capabilityState.runtime_workspace || "",
  };
  const path = presets[kind];
  const roots = $("#permission-roots").value.split(/\r?\n/).map((item) => item.trim()).filter(Boolean);
  if (path && !roots.includes(path)) roots.push(path);
  $("#permission-roots").value = roots.join("\n");
}

async function savePermissions(event) {
  event.preventDefault();
  const feedback = $("#permission-feedback");
  feedback.textContent = "正在颁发令牌…";
  try {
    const response = await apiFetch("/api/capabilities/permissions", {
      method: "PUT", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        roots: $("#permission-roots").value.split(/\r?\n/).map((item) => item.trim()).filter(Boolean),
        command_mode: $("#permission-command-mode").value,
        manager_access: $("#permission-manager").checked,
        execution_owner: $("#permission-execution-owner").value,
        denied_paths: permissionLines("#permission-denied-paths"),
        read_only_paths: permissionLines("#permission-read-only-paths"),
        allowed_commands: permissionCommandPrefixes("#permission-allowed-commands"),
        denied_commands: permissionCommandPrefixes("#permission-denied-commands"),
      }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "权限保存失败");
    capabilityState.permissions = result;
    feedback.textContent = "权限已生效，知知的工具已热加载";
    await Promise.all([loadCapabilities(), loadStatus()]);
  } catch (error) {
    feedback.textContent = error.message;
  }
}

function renderSkills() {
  const query = ($("#skill-search")?.value || "").trim().toLowerCase();
  const skills = (capabilityState.skills || []).filter((skill) =>
    [skill.name, skill.description, skill.source].join(" ").toLowerCase().includes(query));
  const enabled = (capabilityState.skills || []).filter((skill) => skill.enabled).length;
  $("#skill-summary").textContent =
    `已感知 ${capabilityState.skills.length} 部功法 · ${enabled} 部启用`;
  elements.skillList.innerHTML = "";
  skills.forEach((skill) => {
    const card = document.createElement("article");
    card.className = `skill-card ${skill.enabled ? "enabled" : "disabled"}`;
    card.innerHTML = `<div class="skill-seal">经</div><div class="skill-copy"><strong></strong><p></p>
      <small></small></div><label class="switch"><input type="checkbox"><i></i></label>`;
    card.querySelector("strong").textContent = skill.name;
    card.querySelector("p").textContent = skill.description || "暂无功法说明";
    card.querySelector("small").textContent =
      `${skill.source}${skill.version ? ` · v${skill.version}` : ""}`;
    const toggle = card.querySelector("input");
    toggle.checked = skill.enabled;
    toggle.addEventListener("change", async () => {
      toggle.disabled = true;
      try {
        const response = await apiFetch(`/api/capabilities/skills/${skill.id}`, {
          method: "PUT", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({enabled: toggle.checked}),
        });
        if (!response.ok) throw new Error("功法状态保存失败");
        skill.enabled = toggle.checked;
      } catch (error) {
        toggle.checked = !toggle.checked;
        $("#skill-summary").textContent = error.message;
      } finally {
        toggle.disabled = false;
        renderSkills();
      }
    });
    elements.skillList.append(card);
  });
}

function renderPlugins() {
  const plugins = capabilityState.plugins || [];
  const enabled = plugins.filter((plugin) => plugin.effective_enabled).length;
  $("#plugin-summary").textContent = `${plugins.length} 个插件 · ${enabled} 个已启用`;
  elements.pluginList.innerHTML = "";
  if (!plugins.length) {
    elements.pluginList.innerHTML = '<p class="empty-realm">尚未发现 Codex 插件。</p>';
  }
  const trustLabels = {trusted: "内容可信", modified: "内容或发布者已变化，已停用", discovered: "等待信任"};
  const signatureLabels = {verified: "发布者签名已验证", unsigned: "未签名", invalid: "签名无效", unknown_publisher: "发布者未知", revoked: "发布者密钥已撤销"};
  plugins.forEach((plugin) => {
    const card = document.createElement("article");
    card.className = `plugin-card ${plugin.effective_enabled ? "enabled" : plugin.trust_status}`;
    card.innerHTML = `<div class="plugin-copy"><div><strong></strong><span></span></div><p></p><small></small></div>
      <div class="plugin-actions"><button data-action="trust"></button><button data-action="toggle"></button>
      <button data-action="remove">移除</button></div>`;
    card.querySelector("strong").textContent = `${plugin.name} · v${plugin.version}`;
    card.querySelector("span").textContent = plugin.load_status === "invalid"
      ? "组件无效，已停用" : trustLabels[plugin.trust_status] || plugin.trust_status;
    card.querySelector("p").textContent = plugin.description || "暂无插件说明";
    const parts = [`${plugin.source} · ${plugin.path}`, signatureLabels[plugin.signature_status] || plugin.signature_status];
    if (plugin.apps?.length) parts.push(`${plugin.apps.length} 个 App 映射`);
    if (plugin.mcp_servers?.length) parts.push(`${plugin.mcp_servers.length} 个 MCP Server`);
    if (plugin.load_error) parts.push(plugin.load_error);
    card.querySelector("small").textContent = parts.join(" · ");
    card.querySelector('[data-action="trust"]').textContent = plugin.trust_status === "trusted"
      ? "取消信任" : plugin.signature_status === "verified" ? "信任已验证发布者" : "信任当前内容";
    card.querySelector('[data-action="toggle"]').textContent = plugin.effective_enabled ? "停用" : "启用";
    card.querySelector('[data-action="toggle"]').disabled = plugin.trust_status !== "trusted" || plugin.load_status === "invalid";
    card.querySelector('[data-action="remove"]').hidden = !plugin.managed;
    card.addEventListener("click", async (event) => {
      const action = event.target.closest("button")?.dataset.action;
      if (!action) return;
      if (action === "remove" && !confirm(`移除 Bigbox 中的插件「${plugin.name}」？原目录不会被删除。`)) return;
      const feedback = $("#plugin-feedback");
      feedback.textContent = "正在更新插件安全状态…";
      try {
        let response;
        if (action === "trust") {
          response = await apiFetch(`/api/capabilities/plugins/${plugin.id}/trust`, {
            method: "PUT", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({
              trusted: plugin.trust_status !== "trusted",
              method: plugin.signature_status === "verified" ? "publisher" : "manual",
            }),
          });
        } else if (action === "toggle") {
          response = await apiFetch(`/api/capabilities/plugins/${plugin.id}/enabled`, {
            method: "PUT", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({enabled: !plugin.effective_enabled}),
          });
        } else if (action === "remove") {
          response = await apiFetch(`/api/capabilities/plugins/${plugin.id}`, {method: "DELETE"});
        }
        const result = await response.json();
        if (!response.ok) throw new Error(result.detail || "插件状态更新失败");
        feedback.textContent = "插件状态已生效";
        await Promise.all([loadCapabilities(), loadStatus()]);
      } catch (error) {
        feedback.textContent = error.message;
      }
    });
    elements.pluginList.append(card);
  });
  const events = (capabilityState.plugin_events || []).slice(-12).reverse();
  const host = $("#plugin-events");
  host.innerHTML = "";
  if (!events.length) host.innerHTML = '<p class="empty-realm">暂无记录。</p>';
  events.forEach((event) => {
    const row = document.createElement("article");
    row.innerHTML = "<strong></strong><span></span><small></small>";
    row.querySelector("strong").textContent = event.action;
    row.querySelector("span").textContent = event.plugin_id;
    row.querySelector("small").textContent = new Date(event.created_at).toLocaleString();
    host.append(row);
  });
  renderPluginPublishers();
  renderPluginMarketplaces();
  renderPluginHooks();
}

function renderPluginHooks() {
  const hooks = capabilityState.hooks || [];
  const host = $("#plugin-hook-list");
  const summary = capabilityState.summary || {};
  $("#plugin-hook-summary").textContent =
    `${hooks.length} 个 Hook · ${summary.hooks_enabled || 0} 个生效 · ${summary.hooks_review || 0} 个待复核`;
  host.innerHTML = "";
  const layer = capabilityState.hook_project_layer || {present: false, trust_status: "absent"};
  const layerBox = $("#project-hook-layer");
  layerBox.hidden = !layer.present;
  if (layer.present) {
    const layerText = {
      review: "发现 .codex Hook 配置，尚未允许项目层运行",
      trusted: "项目配置层可信；每条命令仍需单独核验",
      modified: "项目配置内容已变化，全部项目 Hook 已停用",
    };
    layerBox.dataset.status = layer.trust_status;
    layerBox.querySelector("p").textContent = layerText[layer.trust_status] || layer.trust_status;
    const button = layerBox.querySelector("button");
    button.textContent = layer.trust_status === "trusted" ? "取消项目配置信任" : "信任当前项目配置";
    button.onclick = async () => {
      const response = await apiFetch("/api/capabilities/hooks/project-layer/trust", {
        method: "PUT", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          project_path: projectContext.project_path || capabilityState.runtime_workspace,
          trusted: layer.trust_status !== "trusted",
        }),
      });
      const result = await response.json();
      if (!response.ok) {
        $("#plugin-feedback").textContent = result.detail || "项目 Hook 信任更新失败";
        return;
      }
      $("#plugin-feedback").textContent = "项目 Hook 配置层信任已更新";
      await loadCapabilities();
    };
  }
  if (!hooks.length) host.innerHTML = '<p class="empty-realm">尚未发现 Hook。</p>';
  const trustLabels = {
    trusted: "定义可信", review: "等待单独信任", modified: "定义已变化，已停用",
    invalid: "定义无效", managed: "管理员策略，强制生效",
    unsupported: "已识别，但当前不执行此处理器类型",
  };
  const sourceLabels = {user: "个人配置", project: "项目配置", managed: "管理员配置", plugin: "插件"};
  hooks.forEach((hook) => {
    const card = document.createElement("article");
    card.className = `plugin-card hook-card ${hook.managed ? "managed" : ""} ${hook.effective_enabled ? "enabled" : hook.trust_status}`;
    card.innerHTML = '<div class="plugin-copy"><div><strong></strong><span></span></div><p></p><small></small><code></code><section class="hook-debug-result" hidden></section></div><div class="plugin-actions"><button data-action="debug">调试</button><button data-action="trust"></button><button data-action="toggle"></button></div>';
    card.querySelector("strong").textContent = `${hook.event} · ${hook.plugin_name || hook.plugin_id}`;
    card.querySelector("span").textContent = trustLabels[hook.trust_status] || hook.trust_status;
    card.querySelector("p").textContent = hook.skip_reason ||
      `匹配：${hook.matcher || "全部"} · 超时 ${hook.timeout}s · ${hook.async ? "后台运行" : "同步运行"}`;
    const warning = hook.layer_warning ? ` · 注意：${hook.layer_warning}` : "";
    card.querySelector("small").textContent = `${sourceLabels[hook.source_kind] || hook.source_kind} · ${hook.source} · 定义 ${String(hook.definition_hash || "").slice(0, 12)}${warning}`;
    card.querySelector("code").textContent = hook.command_windows || hook.command || hook.load_error || hook.handler_type || "";
    const trust = card.querySelector('[data-action="trust"]');
    const toggle = card.querySelector('[data-action="toggle"]');
    const debug = card.querySelector('[data-action="debug"]');
    trust.textContent = hook.managed ? "管理员锁定" : hook.trust_status === "trusted" ? "取消 Hook 信任" : "信任当前定义";
    trust.disabled = hook.managed || hook.trust_status === "invalid";
    toggle.textContent = hook.managed ? "强制启用" : hook.enabled ? "停用 Hook" : "启用 Hook";
    toggle.disabled = hook.managed || hook.trust_status !== "trusted";
    debug.disabled = !hook.effective_enabled || hook.handler_type !== "command";
    card.addEventListener("click", async (event) => {
      const action = event.target.closest("button")?.dataset.action;
      if (!action) return;
      if (action === "debug") {
        const matcherValue = hook.matcher
          ? window.prompt(`输入用于匹配「${hook.matcher}」的样例值`, hook.matcher === "*" ? "debug" : "")
          : "";
        if (matcherValue === null) return;
        const projectPath = projectContext.project_path || capabilityState.runtime_workspace;
        const previewResponse = await apiFetch(`/api/capabilities/hooks/${hook.id}/debug-preview`, {
          method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({project_path: projectPath, matcher_value: matcherValue, sample_input: {}}),
        });
        const preview = await previewResponse.json();
        if (!previewResponse.ok) {
          $("#plugin-feedback").textContent = preview.detail || "Hook 调试预览失败";
          return;
        }
        const approved = window.confirm(
          `只运行这一条 Hook，不应用任何工具控制结果。\n\n事件：${preview.event}\n命令：${preview.command}\n超时：${preview.timeout}s\n定义：${preview.definition_hash.slice(0, 12)}\n\n确认执行？`,
        );
        if (!approved) return;
        const executeResponse = await apiFetch("/api/capabilities/hooks/debug-execute", {
          method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            project_path: projectPath, preview_token: preview.preview_token, confirmed: true,
          }),
        });
        const result = await executeResponse.json();
        if (!executeResponse.ok) {
          $("#plugin-feedback").textContent = result.detail || "Hook 调试执行失败";
          return;
        }
        const resultHost = card.querySelector(".hook-debug-result");
        resultHost.hidden = false;
        resultHost.textContent = [
          `${result.status} · ${result.duration_ms}ms · exit ${result.exit_code ?? "-"}`,
          result.stdout ? `stdout\n${result.stdout}` : "",
          result.stderr ? `stderr\n${result.stderr}` : "",
          Object.keys(result.output || {}).length ? `output\n${JSON.stringify(result.output, null, 2)}` : "",
          "控制结果未应用到真实工具。",
        ].filter(Boolean).join("\n\n");
        $("#plugin-feedback").textContent = "Hook 调试完成；结果仅供观察";
        return;
      }
      const body = action === "trust"
        ? {trusted: hook.trust_status !== "trusted", project_path: capabilityState.runtime_workspace}
        : {enabled: !hook.enabled, project_path: capabilityState.runtime_workspace};
      if (projectContext.project_path) body.project_path = projectContext.project_path;
      const response = await apiFetch(`/api/capabilities/hooks/${hook.id}`, {
        method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
      });
      const result = await response.json();
      if (!response.ok) {
        $("#plugin-feedback").textContent = result.detail || "Hook 状态更新失败";
        return;
      }
      $("#plugin-feedback").textContent = "Hook 状态已按当前定义生效";
      await loadCapabilities();
    });
    host.append(card);
  });
  const events = $("#plugin-hook-events");
  events.innerHTML = "";
  const recent = (capabilityState.hook_events || []).slice(0, 20);
  if (!recent.length) events.innerHTML = '<p class="empty-realm">暂无执行记录。</p>';
  recent.forEach((item) => {
    const row = document.createElement("article");
    row.innerHTML = "<strong></strong><span></span><small></small>";
    row.querySelector("strong").textContent = `${item.hook_event} · ${item.outcome}${item.execution_kind === "debug" ? " · 调试" : ""}`;
    row.querySelector("span").textContent = `${item.duration_ms}ms · ${item.hook_id}`;
    row.querySelector("small").textContent = new Date(item.created_at).toLocaleString();
    events.append(row);
  });
}

function marketplaceSourceLabel(source) {
  if (source.source === "npm") {
    return `NPM · ${source.package}@${source.version || "latest"}`;
  }
  if (source.source === "local") return `本机 · ${source.path}`;
  const revision = source.sha ? source.sha.slice(0, 12) : source.ref || "HEAD";
  const subdir = source.path ? ` · ${source.path}` : "";
  return `Git · ${source.url} · ${revision}${subdir}`;
}

function renderPluginMarketplaces() {
  const host = elements.pluginMarketplaceList;
  const marketplaces = capabilityState.marketplaces || [];
  host.innerHTML = "";
  if (!marketplaces.length) {
    host.innerHTML = '<p class="empty-realm">尚未发现插件市场。</p>';
    return;
  }
  marketplaces.forEach((marketplace) => {
    const section = document.createElement("section");
    section.className = "marketplace-card";
    const heading = document.createElement("header");
    heading.innerHTML = "<strong></strong><small></small>";
    heading.querySelector("strong").textContent = marketplace.name;
    heading.querySelector("small").textContent = marketplace.status === "ready"
      ? marketplace.path : `清单无效 · ${marketplace.path}`;
    section.append(heading);
    (marketplace.plugins || []).forEach((entry) => {
      const row = document.createElement("article");
      row.className = "plugin-card discovered";
      row.innerHTML = '<div class="plugin-copy"><div><strong></strong><span></span></div><small></small></div><div class="plugin-actions"><button type="button">安装 / 检查新版</button></div>';
      row.querySelector("strong").textContent = entry.name;
      row.querySelector("span").textContent = entry.installation === "INSTALLED_BY_DEFAULT"
        ? "默认提供" : entry.installation === "NOT_AVAILABLE" ? "策略禁止安装" : "可安装";
      row.querySelector("small").textContent = marketplaceSourceLabel(entry.source);
      const button = row.querySelector("button");
      button.disabled = entry.installation === "NOT_AVAILABLE";
      button.addEventListener("click", async () => {
        button.disabled = true;
        const feedback = $("#plugin-feedback");
        feedback.textContent = `正在下载并核验「${entry.name}」…`;
        try {
          const response = await apiFetch("/api/capabilities/plugins/install-marketplace", {
            method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({
              marketplace_path: marketplace.path,
              plugin_name: entry.name,
            }),
          });
          const result = await response.json();
          if (!response.ok) throw new Error(result.detail || "市场插件安装失败");
          feedback.textContent = "来源与内容已核验；插件默认未信任、未启用";
          await loadCapabilities();
        } catch (error) {
          feedback.textContent = error.message;
        } finally {
          button.disabled = entry.installation === "NOT_AVAILABLE";
        }
      });
      section.append(row);
    });
    host.append(section);
  });
}

function renderPluginPublishers() {
  const host = $("#plugin-publisher-list");
  const publishers = capabilityState.plugin_publishers || [];
  host.innerHTML = "";
  if (!publishers.length) host.innerHTML = '<p class="empty-realm">暂无发布者密钥。</p>';
  publishers.forEach((publisher) => {
    const row = document.createElement("article");
    row.innerHTML = '<strong></strong><span></span><button type="button">撤销</button>';
    row.querySelector("strong").textContent = publisher.label;
    row.querySelector("span").textContent = `${publisher.key_id} · ${publisher.enabled ? "有效" : "已撤销"}`;
    const button = row.querySelector("button");
    button.hidden = !publisher.enabled;
    button.addEventListener("click", async () => {
      if (!confirm(`撤销发布者密钥「${publisher.label}」？依赖它的插件会立即停用。`)) return;
      const response = await apiFetch(`/api/capabilities/plugin-publishers/${publisher.key_id}`, {
        method: "DELETE", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({confirmed: true}),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "发布者密钥撤销失败");
      await loadCapabilities();
    });
    host.append(row);
  });
}

async function addPluginPublisher(event) {
  event.preventDefault();
  const response = await apiFetch("/api/capabilities/plugin-publishers", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      label: $("#plugin-publisher-label").value.trim(),
      public_key: $("#plugin-publisher-key").value.trim(),
    }),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "发布者密钥添加失败");
  elements.pluginPublisherForm.reset();
  await loadCapabilities();
}

async function installPlugin(event) {
  event.preventDefault();
  const feedback = $("#plugin-feedback");
  feedback.textContent = "正在复制并核验插件…";
  try {
    const response = await apiFetch("/api/capabilities/plugins/install", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({source: $("#plugin-source").value.trim()}),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "插件安装失败");
    elements.pluginForm.reset();
    feedback.textContent = "插件已复制，需信任当前内容后才能启用";
    await loadCapabilities();
  } catch (error) {
    feedback.textContent = error.message;
  }
}

function updateMcpFields() {
  const local = $("#mcp-transport").value === "stdio";
  document.querySelectorAll(".mcp-command-field").forEach((field) => { field.hidden = !local; });
  document.querySelectorAll(".mcp-url-field").forEach((field) => { field.hidden = local; });
}

function resetMcpForm() {
  elements.mcpForm.reset();
  $("#mcp-id").value = "";
  $("#mcp-enabled").checked = true;
  $("#mcp-cancel").hidden = true;
  $("#mcp-feedback").textContent = "";
  updateMcpFields();
}

function environmentPayload() {
  const rows = $("#mcp-environment").value.split(/\r?\n/).map((item) => item.trim()).filter(Boolean);
  if (!rows.length) return null;
  return Object.fromEntries(rows.map((row) => {
    const index = row.indexOf("=");
    return index < 1 ? [row, ""] : [row.slice(0, index).trim(), row.slice(index + 1)];
  }));
}

function mcpPayload() {
  return {
    name: $("#mcp-name").value.trim(),
    transport: $("#mcp-transport").value,
    command: $("#mcp-command").value.trim() || null,
    args: $("#mcp-args").value.split(/\r?\n/).map((item) => item.trim()).filter(Boolean),
    url: $("#mcp-url").value.trim() || null,
    environment: environmentPayload(),
    read_only_tools: $("#mcp-read-only-tools").value.split(/\r?\n/)
      .map((item) => item.trim()).filter(Boolean),
    enabled: $("#mcp-enabled").checked,
  };
}

function editMcpServer(server) {
  $("#mcp-id").value = server.id;
  $("#mcp-name").value = server.name;
  $("#mcp-transport").value = server.transport;
  $("#mcp-command").value = server.command || "";
  $("#mcp-args").value = (server.args || []).join("\n");
  $("#mcp-url").value = server.url || "";
  $("#mcp-environment").value = "";
  $("#mcp-environment").placeholder = server.environment_keys?.length
    ? `已保存：${server.environment_keys.join("、")}；留空则保留` : "密钥仅保存在本机配置";
  $("#mcp-read-only-tools").value = (server.read_only_tools || []).join("\n");
  $("#mcp-enabled").checked = server.enabled;
  $("#mcp-cancel").hidden = false;
  updateMcpFields();
  elements.mcpForm.scrollIntoView({behavior: "smooth", block: "start"});
}

function renderMcpServers() {
  const servers = capabilityState.mcp_servers || [];
  $("#mcp-summary").textContent =
    `${servers.length} 座法阵 · ${servers.filter((server) => server.enabled).length} 座已启用`;
  elements.mcpList.innerHTML = "";
  if (!servers.length) {
    elements.mcpList.innerHTML = '<p class="empty-realm">尚未建立传送法阵。</p>';
    return;
  }
  servers.forEach((server) => {
    const card = document.createElement("article");
    card.className = `mcp-card ${server.enabled ? "enabled" : ""}`;
    card.innerHTML = `<div class="array-glyph"><i></i><b>阵</b></div><div class="mcp-copy">
      <div><strong></strong><span></span></div><p></p><small></small></div>
      <div class="mcp-actions"><button data-action="test">测试连接</button><button data-action="edit">编辑</button>
      <button data-action="toggle"></button><button data-action="delete">删除</button></div>`;
    card.querySelector(".mcp-copy strong").textContent = server.name;
    card.querySelector(".mcp-copy span").textContent = server.enabled ? "灵脉已启" : "法阵封存";
    card.querySelector(".mcp-copy p").textContent =
      server.transport === "stdio" ? `${server.command} ${(server.args || []).join(" ")}` : server.url;
    card.querySelector(".mcp-copy small").textContent =
      `${server.transport.toUpperCase()}${server.environment_keys?.length ? ` · ${server.environment_keys.length} 个环境变量` : ""}`
      + `${server.external ? " · 外部数据连接" : ""}`;
    card.querySelector('[data-action="toggle"]').textContent = server.enabled ? "停用" : "启用";
    card.addEventListener("click", async (event) => {
      const action = event.target.closest("button")?.dataset.action;
      if (!action) return;
      if (action === "edit") return editMcpServer(server);
      if (action === "delete" && !confirm(`删除法阵「${server.name}」？`)) return;
      const feedback = $("#mcp-feedback");
      try {
        let response;
        if (action === "test") {
          feedback.textContent = `正在探测「${server.name}」…`;
          response = await apiFetch(`/api/capabilities/mcp/${server.id}/test`, {method: "POST"});
          const result = await response.json();
          if (!response.ok) throw new Error(result.detail || "连接检测失败");
          feedback.textContent = `${result.status} · ${result.message} · ${result.latency_ms}ms`;
          return;
        }
        if (action === "delete") {
          response = await apiFetch(`/api/capabilities/mcp/${server.id}`, {method: "DELETE"});
        } else if (action === "toggle") {
          response = await apiFetch(`/api/capabilities/mcp/${server.id}`, {
            method: "PUT", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({...server, environment: null, enabled: !server.enabled}),
          });
        }
        if (!response.ok) throw new Error("法阵配置更新失败");
        await loadCapabilities();
      } catch (error) {
        feedback.textContent = error.message;
      }
    });
    elements.mcpList.append(card);
  });
}

async function saveMcpServer(event) {
  event.preventDefault();
  const id = $("#mcp-id").value;
  $("#mcp-feedback").textContent = "正在刻录阵纹…";
  try {
    const response = await apiFetch(id ? `/api/capabilities/mcp/${id}` : "/api/capabilities/mcp", {
      method: id ? "PUT" : "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(mcpPayload()),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "法阵保存失败");
    resetMcpForm();
    $("#mcp-feedback").textContent = "法阵已刻录";
    await loadCapabilities();
  } catch (error) {
    $("#mcp-feedback").textContent = error.message;
  }
}
function closeModelPanel() {
  elements.modelPanel.classList.remove("open");
  elements.modelPanel.setAttribute("aria-hidden", "true");
  elements.backdrop.classList.remove("open");
}

function updateModelFields({applyDefaults = false} = {}) {
  const provider = elements.modelProvider.value;
  const isLocal = provider === "local";
  if (applyDefaults) {
    const defaults = {auto:["qwen3.8-max",.6],qwen:["qwen3.8-max",.6],
      openai:["gpt-4o-mini",.2],local:["local-planner",.2]};
    [elements.modelId.value, elements.temperature.value] = defaults[provider];
    if (provider === "qwen" || provider === "auto") {
      elements.decisionModelId.value = "qwen3.6-flash";
    }
  }
  elements.modelId.disabled = isLocal; elements.modelKey.disabled = isLocal;
  $("#model-id-field").hidden = isLocal; $("#temperature-field").hidden = isLocal;
  $("#key-field").hidden = isLocal;
  $("#reasoning-field").hidden = provider !== "qwen" && provider !== "auto";
  $("#decision-model-field").hidden = provider !== "qwen" && provider !== "auto";
  elements.decisionModelId.disabled = provider !== "qwen" && provider !== "auto";
}

function runtimeTransitionText(runtime) {
  if (!runtime || !runtime.generation) return "Runtime Generation 尚未就绪";
  const labels = {
    ready: "已就绪",
    switching: "正在切换",
    deferred: "等待活动任务结束",
    error: "需要检查",
    stopped: "已停止",
  };
  const phase = labels[runtime.phase] || runtime.phase || "未知";
  const active = runtime.active_leases ? ` · ${runtime.active_leases} 个活动任务` : "";
  return `Generation ${runtime.generation} · ${phase}${active}`;
}

const modelReasonLabels = {
  local_selected: "已明确选择本地规划器",
  qwen_selected: "Qwen Key 已配置",
  openai_selected: "OpenAI Key 已配置",
  auto_selected_qwen: "Auto 优先选择 Qwen",
  auto_selected_openai: "Qwen Key 缺失，Auto 选择 OpenAI",
  qwen_credential_missing: "Qwen Key 缺失，降级到本地",
  openai_credential_missing: "OpenAI Key 缺失，降级到本地",
  auto_no_cloud_credentials: "云端 Key 均缺失，降级到本地",
};

const probeReasonLabels = {
  live_probe_succeeded: "实时调用成功",
  local_runtime_available: "本地规划器可用",
  probe_timeout: "探测超时",
  authentication_failed: "认证或套餐权限失败",
  model_not_found: "模型不存在或无权限",
  rate_limited: "请求频率受限",
  network_error: "网络连接失败",
  client_configuration_invalid: "客户端配置无效",
  structured_output_unavailable: "结构化输出不可用",
  provider_error: "Provider 返回错误",
};

function renderModelRuntime(modelRuntime) {
  if (!modelRuntime) return;
  $("#model-provider-path").textContent =
    `${modelRuntime.configured_provider} → ${modelRuntime.effective_provider}`;
  $("#model-effective-path").textContent =
    `${modelRuntime.effective_model} / ${modelRuntime.decision_model}`;
  $("#model-resolution-reason").textContent =
    modelReasonLabels[modelRuntime.reason_code] || modelRuntime.reason_code;
  for (const target of ["primary", "decision"]) {
    const probe = modelRuntime.probes?.[target];
    $(`#model-${target}-probe-status`).textContent = !probe
      ? modelRuntime.availability === "local" ? "本地可用 · 无需联网" : "尚未执行实时探测"
      : `${probe.status === "available" ? "可用" : "不可用"} · ${probeReasonLabels[probe.reason_code] || probe.reason_code} · ${new Date(probe.checked_at).toLocaleString()}`;
  }
}

const circuitStateLabels = {
  closed: "正常",
  open: "已隔离",
  half_open: "恢复探测中",
};

function renderProviderCircuits(circuits = []) {
  const list = $("#provider-circuit-list");
  list.innerHTML = "";
  if (!circuits.length) {
    list.innerHTML = '<p class="empty-realm">尚无 Provider 故障记录</p>';
    return;
  }
  circuits.forEach((circuit) => {
    const item = document.createElement("article");
    item.className = `provider-circuit-card ${circuit.state}`;
    const reason = circuit.last_reason_code
      ? probeReasonLabels[circuit.last_reason_code] || circuit.last_reason_code
      : "近期调用正常";
    item.innerHTML = `<div><strong>${circuit.provider}</strong><span>${circuitStateLabels[circuit.state] || circuit.state}</span></div>
      <p>${reason} · 连续失败 ${circuit.consecutive_failures} 次${circuit.retry_in_seconds ? ` · ${circuit.retry_in_seconds} 秒后尝试恢复` : ""}</p>`;
    if (circuit.state !== "closed") {
      const reset = document.createElement("button");
      reset.type = "button";
      reset.textContent = "问题已处理，立即重试";
      reset.addEventListener("click", () => resetProviderCircuit(circuit.provider));
      item.append(reset);
    }
    list.append(item);
  });
}

async function resetProviderCircuit(provider) {
  elements.modelFeedback.textContent = `正在恢复 ${provider}…`;
  try {
    const response = await apiFetch(`/api/provider-circuits/${encodeURIComponent(provider)}/reset`, {method: "POST"});
    const payload = await response.json();
    if (!response.ok) throw new Error(configurationErrorMessage(payload, "恢复失败"));
    renderProviderCircuits(payload.provider_circuits);
    elements.modelFeedback.textContent = `${provider} 已允许立即重试`;
  } catch (error) {
    elements.modelFeedback.textContent = error.message;
  }
}

function configurationErrorMessage(payload, fallback = "保存失败") {
  const detail = payload?.detail;
  if (typeof detail === "string") return detail;
  if (detail?.message) return detail.message;
  if (detail?.code === "runtime_busy") return "当前有任务正在运行，配置未保存；请稍后重试。";
  return fallback;
}

async function loadModelConfig() {
  elements.modelFeedback.textContent = "正在读取配置…";
  try {
    const response = await apiFetch("/api/model-config");
    const config = await response.json();
    elements.modelProvider.value = config.provider;
    elements.modelId.value = config.model;
    elements.decisionModelId.value = config.decision_model;
    elements.modelRoutingMode.value = config.routing_mode || "balanced";
    elements.modelLongContextRatio.value = config.routing_long_context_ratio ?? 0.65;
    elements.reasoning.value = config.reasoning_effort;
    elements.temperature.value = config.temperature;
    elements.modelKey.value = "";
    const keyStatus = config.provider === "auto"
      ? `Qwen ${config.qwen_key_configured ? "已配置" : "未配置"} · OpenAI ${config.openai_key_configured ? "已配置" : "未配置"}`
      : (config.provider === "openai" ? config.openai_key_configured : config.qwen_key_configured)
        ? "Key 已配置；留空保持不变" : "Key 尚未配置";
    $("#key-status").textContent = keyStatus;
    $("#model-runtime-status").textContent = runtimeTransitionText(config.runtime);
    renderModelRuntime(config.model_runtime);
    $("#model-routing-status").textContent = `${config.routing_mode || "balanced"} · 长上下文阈值 ${Math.round((config.routing_long_context_ratio || 0.65) * 100)}%`;
    renderProviderCircuits(config.provider_circuits);
    elements.modelFeedback.textContent = "";
    updateModelFields();
  } catch { elements.modelFeedback.textContent = "配置读取失败"; }
}

async function saveModelConfig(event) {
  event.preventDefault();
  $("#save-model").disabled = true;
  elements.modelFeedback.textContent = "正在保存并重建 Agent…";
  try {
    const response = await apiFetch("/api/model-config", {
      method:"PUT", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({provider:elements.modelProvider.value,model:elements.modelId.value || "local-planner",
        decision_model:elements.decisionModelId.disabled ? null : elements.decisionModelId.value,
        routing_mode:elements.modelRoutingMode.value,
        long_context_ratio:Number(elements.modelLongContextRatio.value) || null,
        api_key:elements.modelKey.value || null,reasoning_effort:elements.reasoning.value,
        temperature:Number(elements.temperature.value)}),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(configurationErrorMessage(payload));
    const action = payload.status === "skipped" ? "配置未变化" : "已应用";
    elements.modelFeedback.textContent =
      `${action} / ACTIVE: ${payload.active_provider} / Generation ${payload.generation}`;
    $("#model-runtime-status").textContent =
      `Generation ${payload.generation} · ${payload.status === "skipped" ? "无需切换" : "已就绪"}`;
    elements.modelKey.value = "";
    await Promise.all([loadStatus(), loadModelConfig()]);
  } catch (error) { elements.modelFeedback.textContent = error.message; }
  finally { $("#save-model").disabled = false; }
}

async function probeModel() {
  const button = $("#probe-model");
  button.disabled = true;
  $("#model-primary-probe-status").textContent = "正在检测主模型…";
  $("#model-decision-probe-status").textContent = "等待检测决策模型…";
  try {
    const response = await apiFetch("/api/model-probe", {method: "POST"});
    const result = await response.json();
    if (!response.ok) throw new Error(configurationErrorMessage(result, "模型探测失败"));
    await Promise.all([loadStatus(), loadModelConfig()]);
  } catch (error) {
    $("#model-primary-probe-status").textContent = error.message;
    $("#model-decision-probe-status").textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

const integrationStatus = (id, available, enabled) => {
  const element = $(`#${id}-status`);
  element.textContent = !enabled ? "已停用" : available ? "可用" : "未就绪";
  element.dataset.state = available && enabled ? "ready" : "idle";
};

async function loadIntegrationConfig() {
  elements.integrationFeedback.textContent = "正在检测本机能力…";
  try {
    const response = await apiFetch("/api/integration-config");
    if (!response.ok) throw new Error("集成配置读取失败");
    const config = await response.json();
    $("#enable-codex").checked = config.enable_codex_tool;
    $("#enable-factory").checked = config.enable_factory_tool;
    $("#enable-kimi").checked = config.enable_kimi_tool;
    $("#enable-cursor").checked = config.enable_cursor_cloud_tool;
    $("#factory-model").value = config.factory_model;
    $("#factory-autonomy").value = config.factory_autonomy;
    $("#kimi-model").value = config.kimi_model;
    $("#cursor-base-url").value = config.cursor_base_url;
    $("#cursor-model").value = config.cursor_model;
    $("#n8n-url").value = config.n8n_webhook_url;
    ["factory-key", "cursor-key", "n8n-key"].forEach((id) => { $(`#${id}`).value = ""; });
    $("#factory-key-status").textContent = config.factory_key_configured ? "Key 已配置" : "Key 尚未配置";
    $("#cursor-key-status").textContent = config.cursor_key_configured ? "Key 已配置" : "Key 尚未配置";
    $("#n8n-key-status").textContent = config.n8n_key_configured ? "Key 已配置" : "Key 尚未配置";
    integrationStatus("codex", config.codex_available, config.enable_codex_tool);
    integrationStatus("factory", config.factory_available, config.enable_factory_tool);
    integrationStatus("kimi", config.kimi_available, config.enable_kimi_tool);
    integrationStatus("cursor", config.cursor_available, config.enable_cursor_cloud_tool);
    integrationStatus("n8n", config.n8n_available, Boolean(config.n8n_webhook_url));
    $("#integration-runtime-status").textContent = runtimeTransitionText(config.runtime);
    elements.integrationFeedback.textContent = "";
  } catch (error) {
    elements.integrationFeedback.textContent = error.message;
  }
}

async function saveIntegrationConfig(event) {
  event.preventDefault();
  $("#save-integrations").disabled = true;
  elements.integrationFeedback.textContent = "正在安全保存并重建工具…";
  try {
    const response = await apiFetch("/api/integration-config", {
      method: "PUT", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        enable_codex_tool: $("#enable-codex").checked,
        enable_factory_tool: $("#enable-factory").checked,
        factory_api_key: $("#factory-key").value || null,
        factory_model: $("#factory-model").value || null,
        factory_autonomy: $("#factory-autonomy").value,
        enable_kimi_tool: $("#enable-kimi").checked,
        kimi_model: $("#kimi-model").value || null,
        enable_cursor_cloud_tool: $("#enable-cursor").checked,
        cursor_api_key: $("#cursor-key").value || null,
        cursor_base_url: $("#cursor-base-url").value,
        cursor_model: $("#cursor-model").value || null,
        n8n_webhook_url: $("#n8n-url").value || null,
        n8n_api_key: $("#n8n-key").value || null,
      }),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(configurationErrorMessage(payload));
    elements.integrationFeedback.textContent = payload.status === "skipped"
      ? `配置未变化 / Generation ${payload.generation}`
      : `已应用，Agent 工具已加载 / Generation ${payload.generation}`;
    await Promise.all([loadIntegrationConfig(), loadStatus()]);
  } catch (error) {
    elements.integrationFeedback.textContent = error.message;
  } finally {
    $("#save-integrations").disabled = false;
  }
}

elements.greenBottleTrigger.addEventListener("pointerdown", (event) => {
  if (event.button !== 0 || greenBottleBusy) return;
  window.clearTimeout(greenBottleLongPressTimer);
  greenBottleLongPressTimer = window.setTimeout(() => {
    suppressNextBottleClick = true;
    playGreenBottleSound("jade");
    setGreenBottleMenu(true);
  }, 520);
});
["pointerup", "pointercancel", "pointerleave"].forEach((eventName) => {
  elements.greenBottleTrigger.addEventListener(eventName, () => {
    window.clearTimeout(greenBottleLongPressTimer);
    greenBottleLongPressTimer = null;
  });
});
elements.greenBottleTrigger.addEventListener("click", () => {
  if (suppressNextBottleClick) {
    suppressNextBottleClick = false;
    return;
  }
  runGreenBottle();
});
elements.greenBottleMenuToggle.addEventListener("click", (event) => {
  event.stopPropagation();
  playGreenBottleSound("jade");
  setGreenBottleMenu(elements.greenBottleMenu.hidden);
});
elements.greenBottleMenu.querySelectorAll("[data-bottle-effect]").forEach((button) => {
  button.addEventListener("click", () => {
    setGreenBottleMenu(false);
    runGreenBottle(button.dataset.bottleEffect);
  });
});
$("#green-bottle-sound-toggle").addEventListener("click", (event) => {
  event.stopPropagation();
  greenBottleSoundEnabled = !greenBottleSoundEnabled;
  localStorage.setItem("green-bottle-sound-enabled", String(greenBottleSoundEnabled));
  updateGreenBottleSoundControl();
  if (greenBottleSoundEnabled) playGreenBottleSound("jade");
});
$("#green-bottle-slip-close").addEventListener("click", closeGreenBottleSlip);
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    if (finishGreenBottleAnimation) {
      finishGreenBottleAnimation();
      elements.greenBottleAnnouncer.textContent = "已跳过动画，探查仍在继续";
      return;
    }
    if (!elements.greenBottleMenu.hidden || !elements.greenBottleSlip.hidden) {
      setGreenBottleMenu(false);
      closeGreenBottleSlip();
      return;
    }
    // 面板叠层时，天机阁在最上层，先关它
    if (elements.modelPanel.classList.contains("open")) {
      closeModelPanel();
      return;
    }
    if (elements.projectPanel.classList.contains("open")) closeProjectPanel();
  }
});
document.addEventListener("keydown", (event) => {
  const typing = event.target instanceof HTMLElement
    && (event.target.matches("input, textarea, select") || event.target.isContentEditable);
  if (event.key === "/" && !typing && !event.ctrlKey && !event.metaKey && !event.altKey) {
    event.preventDefault();
    elements.search.focus();
    elements.search.select();
    return;
  }
  if (event.key.toLowerCase() === "n" && event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey) {
    event.preventDefault();
    newTask();
  }
});
document.addEventListener("click", (event) => {
  if (!event.target.closest("#green-bottle-stage")) setGreenBottleMenu(false);
});

elements.form.addEventListener("submit", (event) => {
  event.preventDefault();
  const message = elements.command.value.trim();
  if (!message && !pendingAttachments.length) return;
  elements.command.value = "";
  if (message === "/goal" || message.startsWith("/goal ")) {
    const objective = message.slice(5).trim();
    if (!objective) {
      elements.runState.textContent = "请在 /goal 后写明完整目标";
      return;
    }
    startGoal(objective)
      .then(() => runCommand(objective))
      .catch((error) => { elements.runState.textContent = error.message; });
    return;
  }
  runCommand(message);
});
elements.goalPauseResume.addEventListener("click", () => {
  const action = activeGoal?.status === "active" ? "pause" : "resume";
  updateGoal(action).catch((error) => { elements.runState.textContent = error.message; });
});
$("#goal-edit").addEventListener("click", () => {
  if (!activeGoal) return;
  const objective = window.prompt("编辑长期目标", activeGoal.objective);
  if (objective === null || objective.trim() === activeGoal.objective) return;
  updateGoal("edit", {objective}).catch((error) => { elements.runState.textContent = error.message; });
});
elements.goalHandoffExport.addEventListener("click", () => {
  exportGoalHandoff().catch((error) => { elements.runState.textContent = error.message; });
});
elements.goalHandoffImport.addEventListener("click", () => elements.goalHandoffInput.click());
elements.goalHandoffInput.addEventListener("change", () => {
  importGoalHandoffFile(elements.goalHandoffInput.files?.[0]).catch((error) => {
    elements.runState.textContent = error.message;
    elements.goalHandoffInput.value = "";
  });
});
$("#goal-binding-cancel").addEventListener("click", () => elements.goalBindingDialog.close());
$("#task-project-move-cancel").addEventListener("click", () => elements.taskProjectMoveDialog.close());
$("#goal-clear").addEventListener("click", () => {
  if (!activeGoal) return;
  if (activeGoal.status === "complete") {
    renderGoal(null);
    return;
  }
  if (!window.confirm("清除这个长期目标？任务会话和已有记录仍会保留。")) return;
  updateGoal("clear").catch((error) => { elements.runState.textContent = error.message; });
});
elements.quotePreviewClose.addEventListener("click", () => {
  activeQuote = null;
  renderQuotePreview();
  elements.command.focus();
});
elements.stopRun.addEventListener("click", async () => {
  if (!activeRunId) return;
  elements.stopRun.disabled = true;
  elements.stopRun.textContent = "停止中…";
  elements.runState.textContent = "正在停止任务";
  try {
    const response = await apiFetch(`/api/runs/${activeRunId}/stop`, {method: "POST"});
    if (!response.ok && response.status !== 404) throw new Error("停止请求失败");
  } catch (error) {
    elements.stopRun.disabled = false;
    elements.stopRun.textContent = "重试停止";
    elements.runState.textContent = error.message;
  }
});
elements.command.addEventListener("keydown", (event) => {
  if (event.ctrlKey && event.key === "Enter") elements.form.requestSubmit();
});
elements.search.addEventListener("input", () => {
  window.clearTimeout(historySearchTimer);
  historySearchTimer = window.setTimeout(() => loadHistory(), 250);
});
$("#new-task").addEventListener("click", newTask);
$("#project-open").addEventListener("click", openProjectPanel);
$("#current-project-card").addEventListener("click", openProjectPanel);
$("#mobile-project-open").addEventListener("click", openProjectPanel);
$("#project-close").addEventListener("click", closeProjectPanel);
elements.projectBackdrop.addEventListener("click", closeProjectPanel);
elements.projectSearch.addEventListener("input", () => renderProjectList(elements.projectSearch.value));
$("#project-clear").addEventListener("click", () => {
  draftProjectContext = {};
  projectContext = {};
  localStorage.removeItem("bigbox-project-context");
  updateProjectIndicators();
  $("#project-profile").hidden = true;
  if (activeCollaborationModeSource !== "user") renderCollaborationMode("build", "system");
  closeProjectPanel();
});
$("#project-profile-save").addEventListener("click", saveProjectProfile);
$("#project-rule-load").addEventListener("click", () => {
  loadGuidanceFile(
    draftProjectContext.relative_path || ".",
    $("#project-rule-filename").value,
  ).catch((error) => { $("#project-rule-feedback").textContent = error.message; });
});
$("#project-rule-preview").addEventListener("click", () => {
  previewGuidanceEdit().catch((error) => { $("#project-rule-feedback").textContent = error.message; });
});
$("#project-rule-apply").addEventListener("click", () => {
  applyGuidanceEdit().catch((error) => { $("#project-rule-feedback").textContent = error.message; });
});
$("#project-rule-content").addEventListener("input", () => {
  guidancePreviewSha256 = null;
  guidancePreviewToken = null;
  $("#project-rule-apply").disabled = true;
});
$("#project-rule-filename").addEventListener("change", () => {
  guidancePreviewSha256 = null;
  guidancePreviewToken = null;
  $("#project-rule-apply").disabled = true;
  $("#project-rule-feedback").textContent = "文件名已切换，请重新读取";
});
$("#project-rule-history-clear").addEventListener("click", () => {
  deleteGuidanceHistory().catch((error) => {
    $("#project-rule-feedback").textContent = error.message;
  });
});
$("#project-worktree-create").addEventListener("click", () => {
  createProjectWorktree().catch((error) => { elements.runState.textContent = error.message; });
});
$("#project-worktree-remove").addEventListener("click", () => {
  removeProjectWorktree().catch((error) => { elements.runState.textContent = error.message; });
});
const showWorktreeGitError = (error) => {
  $("#worktree-git-feedback").textContent = error.message;
};
$("#worktree-git-refresh").addEventListener("click", () => {
  loadWorktreeDelivery().catch(showWorktreeGitError);
});
$("#worktree-stage").addEventListener("click", () => {
  stageSelectedWorktreePaths(false).catch(showWorktreeGitError);
});
$("#worktree-unstage").addEventListener("click", () => {
  stageSelectedWorktreePaths(true).catch(showWorktreeGitError);
});
$("#worktree-commit").addEventListener("click", () => {
  commitManagedWorktree().catch(showWorktreeGitError);
});
$("#worktree-push").addEventListener("click", () => {
  pushManagedWorktree().catch(showWorktreeGitError);
});
$("#worktree-pr-create").addEventListener("click", () => {
  createManagedPullRequest().catch(showWorktreeGitError);
});
$("#worktree-pr-refresh").addEventListener("click", () => {
  loadManagedPullRequest().catch(showWorktreeGitError);
});
$("#worktree-pr-update").addEventListener("click", () => {
  updateManagedPullRequest().catch(showWorktreeGitError);
});
$("#worktree-pr-branch-update").addEventListener("click", () => {
  updateManagedPullRequestBranch().catch(showWorktreeGitError);
});
$("#worktree-pr-batch-refresh").addEventListener("click", () => {
  loadManagedPullRequestBatch().catch(showWorktreeGitError);
});
$("#worktree-pr-batch-apply").addEventListener("click", () => {
  applyManagedPullRequestBatch().catch(showWorktreeGitError);
});
$("#worktree-pr-stack-plan").addEventListener("click", () => {
  planManagedPullRequestStack().catch(showWorktreeGitError);
});
$("#worktree-pr-stack-conflicts").addEventListener("click", () => {
  previewManagedPullRequestStackConflicts().catch(showWorktreeGitError);
});
$("#worktree-pr-conflict-open").addEventListener("click", () => {
  openPullRequestConflictWorkspace().catch(showWorktreeGitError);
});
$("#worktree-pr-conflict-resolve").addEventListener("click", () => {
  resolvePullRequestConflict().catch(showWorktreeGitError);
});
$("#worktree-pr-check-recovery").addEventListener("click", () => {
  loadPullRequestCheckRecovery().catch(showWorktreeGitError);
});
$("#worktree-pr-stack-refresh").addEventListener("click", () => {
  refreshManagedPullRequestStack().catch(showWorktreeGitError);
});
$("#worktree-pr-collaboration-update").addEventListener("click", () => {
  updateManagedPullRequestCollaboration().catch(showWorktreeGitError);
});
$("#worktree-pr-queue").addEventListener("click", () => {
  enqueueManagedPullRequest().catch(showWorktreeGitError);
});
$("#worktree-pr-dequeue").addEventListener("click", () => {
  dequeueManagedPullRequest().catch(showWorktreeGitError);
});
$("#worktree-pr-merge").addEventListener("click", () => {
  mergeManagedPullRequest().catch(showWorktreeGitError);
});
$("#project-confirm").addEventListener("click", () => {
  projectContext = {
    ...draftProjectContext,
    selected_files: [...(draftProjectContext.selected_files || [])],
  };
  localStorage.setItem("bigbox-project-context", JSON.stringify(projectContext));
  updateProjectIndicators();
  loadCapabilities();
  closeProjectPanel();
});
$("#attach-button").addEventListener("click", () => elements.attachmentInput.click());
elements.attachmentInput.addEventListener("change", () => {
  addAttachments(elements.attachmentInput.files);
  elements.attachmentInput.value = "";
});
elements.command.addEventListener("paste", (event) => {
  const files = [...event.clipboardData.files];
  if (files.length) addAttachments(files);
});
let dragDepth = 0;
document.addEventListener("dragenter", (event) => {
  if ([...event.dataTransfer.types].includes(TASK_DRAG_MIME)) return;
  if (![...event.dataTransfer.types].includes("Files")) return;
  event.preventDefault(); dragDepth += 1;
  elements.dropZone.classList.add("active");
});
document.addEventListener("dragover", (event) => {
  if (![...event.dataTransfer.types].includes(TASK_DRAG_MIME)) event.preventDefault();
});
document.addEventListener("dragleave", () => {
  dragDepth = Math.max(0, dragDepth - 1);
  if (!dragDepth) elements.dropZone.classList.remove("active");
});
document.addEventListener("drop", (event) => {
  if ([...event.dataTransfer.types].includes(TASK_DRAG_MIME)) return;
  event.preventDefault(); dragDepth = 0;
  elements.dropZone.classList.remove("active");
  addAttachments(event.dataTransfer.files);
});
$("#refresh-history").addEventListener("click", loadHistory);
elements.historyLoadMore.addEventListener("click", () => loadHistory({append: true}));
elements.collaborationMode.addEventListener("click", toggleCollaborationMode);
elements.archivedTasksToggle.addEventListener("click", async () => {
  showArchivedTasks = !showArchivedTasks;
  elements.archivedTasksToggle.setAttribute("aria-pressed", String(showArchivedTasks));
  elements.archivedTasksToggle.textContent = showArchivedTasks ? "进行中" : "归档";
  elements.archivedTasksToggle.setAttribute(
    "aria-label",
    showArchivedTasks ? "显示进行中的任务" : "显示已归档任务",
  );
  await loadHistory();
});
$("#config-center-open").addEventListener("click", () => openModelPanel("models"));
$("#notification-center-open").addEventListener("click", () => {
  openModelPanel("automations");
  const target = document.querySelector('[data-config-pane="automations"] #notification-list');
  if (!target) return;
  target.classList.remove("pane-flash");
  void target.offsetWidth;
  target.classList.add("pane-flash");
});
$("#model-close").addEventListener("click", closeModelPanel);
elements.backdrop.addEventListener("click", closeModelPanel);
elements.modelProvider.addEventListener("change", () => updateModelFields({applyDefaults:true}));
elements.modelForm.addEventListener("submit", saveModelConfig);
$("#probe-model").addEventListener("click", probeModel);
elements.integrationForm.addEventListener("submit", saveIntegrationConfig);
elements.automationForm.addEventListener("submit", saveAutomation);
$("#automation-kind").addEventListener("change", updateAutomationFields);
$("#automation-missed-policy").addEventListener("change", updateAutomationFields);
$("#automation-cancel").addEventListener("click", resetAutomationForm);
$("#automation-wake-toggle").addEventListener("click", toggleAutomationWake);
elements.mcpForm.addEventListener("submit", saveMcpServer);
elements.pluginForm.addEventListener("submit", installPlugin);
elements.pluginPublisherForm.addEventListener("submit", (event) => {
  addPluginPublisher(event).catch((error) => { $("#plugin-feedback").textContent = error.message; });
});
elements.permissionForm.addEventListener("submit", savePermissions);
elements.taskPermissionForm.addEventListener("submit", saveTaskPermissions);
$("#task-permission-clear").addEventListener("click", clearTaskPermissions);
$("#permission-template-save").addEventListener("click", savePermissionTemplate);
$("#permission-template-apply").addEventListener("click", applyPermissionTemplate);
$("#permission-template-delete").addEventListener("click", deletePermissionTemplate);
$("#task-permission-simulator").addEventListener("submit", simulateTaskPermission);
$("#permission-simulator-tool").addEventListener("change", updatePermissionSimulatorFields);
$("#permission-history-refresh").addEventListener("click", () => loadPermissionHistory());
$("#permission-manager").addEventListener("change", () => {
  if (!$("#permission-manager").checked) {
    $("#permission-execution-owner").value = "work";
  }
});
$("#permission-execution-owner").addEventListener("change", () => {
  if ($("#permission-execution-owner").value === "manager") {
    $("#permission-manager").checked = true;
  }
});
$("#permission-reset-safe").addEventListener("click", () => {
  $("#permission-roots").value = capabilityState.runtime_workspace || "";
  $("#permission-command-mode").value = "controlled";
  $("#permission-manager").checked = true;
  $("#permission-execution-owner").value = "manager";
  $("#permission-denied-paths").value = "";
  $("#permission-read-only-paths").value = "";
  $("#permission-allowed-commands").value = "";
  $("#permission-denied-commands").value = "";
  elements.permissionForm.requestSubmit();
});
$("#mcp-cancel").addEventListener("click", resetMcpForm);
$("#mcp-transport").addEventListener("change", updateMcpFields);
$("#skill-search").addEventListener("input", renderSkills);
$("#refresh-capabilities").addEventListener("click", loadCapabilities);
$("#memory-refresh").addEventListener("click", loadMemoryCatalog);
$("#memory-status").addEventListener("change", loadMemoryCatalog);
$("#memory-search").addEventListener("change", loadMemoryCatalog);
$("#profile-field-form").addEventListener("submit", saveProfileField);
$("#profile-field-cancel").addEventListener("click", resetProfileFieldForm);
$("#profile-field-type").addEventListener("change", () => {
  const type = $("#profile-field-type").value;
  $("#profile-field-value").disabled = type === "null";
  if (type === "boolean" && !$("#profile-field-value").value) $("#profile-field-value").value = "true";
});
document.querySelectorAll("[data-config-tab]").forEach((button) => {
  button.addEventListener("click", () => setConfigTab(button.dataset.configTab));
});
document.querySelectorAll("[data-permission-preset]").forEach((button) => {
  button.addEventListener("click", () => addPermissionPreset(button.dataset.permissionPreset));
});
document.addEventListener("click", (event) => {
  const prompt = event.target.closest("[data-prompt]")?.dataset.prompt;
  if (prompt) { elements.command.value = prompt; elements.command.focus(); }
});

async function loadInteractionDrivers() {
  const list = $("#interaction-driver-list");
  const select = $("#interaction-driver-id");
  if (!list || !select) return;
  try {
    const [statesResponse, plansResponse] = await Promise.all([
      apiFetch("/api/interaction-drivers"),
      apiFetch("/api/interaction-drivers/plans"),
    ]);
    const items = (await statesResponse.json()).items || [];
    const plans = (await plansResponse.json()).plans || [];
    const defaults = {};
    plans.forEach((plan) => { if (plan.is_default) defaults[plan.surface] = plan.driver_id; });
    select.innerHTML = items.map((item) =>
      `<option value="${escapeHtml(item.driver_id)}">${escapeHtml(item.name)}</option>`).join("");
    if (!items.length) {
      list.innerHTML = '<p class="empty-realm">暂无可盘点驱动。</p>';
      return;
    }
    const statusLabel = {
      not_installed: "未安装", installing: "安装中", installed: "已安装",
      failed: "安装失败", drifted: "已漂移",
    };
    list.innerHTML = items.map((item) => {
      const isDefault = defaults[item.surface] === item.driver_id;
      const actions = [
        item.status === "installed" || item.status === "drifted"
          ? `<button type="button" data-driver-verify="${escapeHtml(item.driver_id)}">复验</button>` : "",
        item.status !== "not_installed" && item.status !== "installing"
          ? `<button type="button" data-driver-uninstall="${escapeHtml(item.driver_id)}">卸载</button>` : "",
      ].join("");
      const error = item.error ? `<small>最近错误：${escapeHtml(item.error)}</small>` : "";
      return `<div class="permission-card interaction-driver-card">
        <div><strong>${escapeHtml(item.name)}${isDefault ? "（默认方案）" : ""}</strong>
        <p>${escapeHtml(item.summary)}</p>
        <small>体积约 ${escapeHtml(item.package_mb)}MB · 额外权限 ${escapeHtml(item.extra_permissions.join("、"))} · ${item.offline_installable ? "可离线安装" : "需联网"}</small>
        ${error}</div>
        <b>${escapeHtml(statusLabel[item.status] || item.status)}${item.installed_version ? ` · ${escapeHtml(item.installed_version)}` : ""}</b>
        <span class="interaction-driver-actions">${actions}</span>
      </div>`;
    }).join("");
  } catch {
    list.innerHTML = '<p class="empty-realm">驱动盘点失败。</p>';
  }
}

async function loadComputerUseStatus() {
  const panel = $("#computer-use-status");
  if (!panel) return;
  try {
    const response = await apiFetch("/api/computer-use/status");
    const status = await response.json();
    const state = status.available ? "可用" : "不可用";
    const reasons = (status.reasons || []).length
      ? `原因：${status.reasons.map(escapeHtml).join("、")}。` : "";
    panel.innerHTML = `<strong>桌面控制（Computer Use）：${state}</strong>
      <p>${escapeHtml(status.notice)}</p><p>${reasons}</p>`;
  } catch {
    panel.innerHTML = "<strong>桌面控制（Computer Use）</strong><p>状态读取失败。</p>";
  }
}

async function loadInteractionSessions() {
  const list = $("#interaction-session-list");
  if (!list) return;
  try {
    const response = await apiFetch("/api/interaction-sessions");
    const items = (await response.json()).items || [];
    if (!items.length) {
      list.innerHTML = '<p class="empty-realm">暂无页面会话。</p>';
      return;
    }
    list.innerHTML = items.map((item) => `<div class="permission-card interaction-session-card">
      <div><strong>${escapeHtml(item.origin)}</strong>
      <p>${escapeHtml(item.tab_title || "（无标题）")} · ${escapeHtml(item.surface)} · 任务 ${escapeHtml(item.thread_id)}</p>
      <small>驱动 ${escapeHtml(item.driver_id)}${item.driver_version ? `@${escapeHtml(item.driver_version)}` : ""} · 状态 ${escapeHtml(item.status)}</small></div>
      <span class="interaction-driver-actions">
        <button type="button" data-session-close="${escapeHtml(item.session_id)}">关闭</button>
        <button type="button" data-profile-clear="${escapeHtml(item.profile_ref)}">清除 profile</button>
      </span>
    </div>`).join("");
  } catch {
    list.innerHTML = '<p class="empty-realm">会话读取失败。</p>';
  }
}

$("#interaction-driver-install-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const feedback = $("#interaction-driver-feedback");
  const payload = {
    package_path: $("#interaction-driver-package").value.trim(),
    version: $("#interaction-driver-version").value.trim(),
    sha256: $("#interaction-driver-sha256").value.trim(),
    confirm: $("#interaction-driver-confirm").checked,
  };
  const response = await apiFetch(
    `/api/interaction-drivers/${encodeURIComponent($("#interaction-driver-id").value)}/install`,
    {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)},
  );
  const body = await response.json().catch(() => ({}));
  feedback.textContent = response.ok
    ? `安装完成：${body.installed_version || payload.version}`
    : `安装被拒绝：${body.detail || response.status}`;
  await loadInteractionDrivers();
  await loadComputerUseStatus();
});

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-driver-verify],[data-driver-uninstall],[data-session-close],[data-profile-clear]");
  if (!button) return;
  const {driverVerify, driverUninstall, sessionClose, profileClear} = button.dataset;
  let path = null;
  if (driverVerify) path = `/api/interaction-drivers/${encodeURIComponent(driverVerify)}/verify`;
  if (driverUninstall) path = `/api/interaction-drivers/${encodeURIComponent(driverUninstall)}/uninstall`;
  if (sessionClose) path = `/api/interaction-sessions/${encodeURIComponent(sessionClose)}/close`;
  if (profileClear) path = `/api/interaction-sessions/profiles/${encodeURIComponent(profileClear)}/clear`;
  await apiFetch(path, {method: "POST"});
  await loadInteractionDrivers();
  await loadComputerUseStatus();
  await loadInteractionSessions();
});

updateGreenBottleSoundControl();
updatePermissionSimulatorFields();
resetWorkflow();
loadStatus();
loadUsage();
loadHistory();
loadProjects();
loadPendingApprovals();
loadPermissionTemplates();
loadInteractionDrivers();
loadComputerUseStatus();
loadInteractionSessions();
updateAutomationFields();
loadUnreadNotifications();
initializeConversation();
scheduleRemoteSync();
scheduleHistoryRefresh();
window.setInterval(loadUnreadNotifications, 15_000);

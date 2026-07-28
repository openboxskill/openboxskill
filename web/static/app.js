const $ = (selector) => document.querySelector(selector);
const elements = {
  form: $("#command-form"), command: $("#command"), submit: $("#submit-button"),
  conversation: $("#conversation"), runState: $("#run-state"), historyList: $("#history-list"),
  search: $("#session-search"), modelPanel: $("#model-panel"), backdrop: $("#panel-backdrop"),
  modelForm: $("#model-form"), modelProvider: $("#model-provider"), modelId: $("#model-id"),
  modelKey: $("#model-api-key"), reasoning: $("#reasoning-effort"),
  temperature: $("#model-temperature"), modelFeedback: $("#model-feedback"),
  integrationForm: $("#integration-form"), integrationFeedback: $("#integration-feedback"),
  attachmentInput: $("#attachment-input"), attachmentRail: $("#attachment-rail"),
  dropZone: $("#drop-zone"), skillList: $("#skill-list"), mcpList: $("#mcp-list"),
  mcpForm: $("#mcp-form"), permissionForm: $("#permission-form"),
  stopRun: $("#stop-run"),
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
let attachmentUploads = 0;
let capabilityState = {skills: [], mcp_servers: [], summary: {}};
let activeRunId = null;
const approvalCards = new Map();
let projects = [];
let projectContext = JSON.parse(localStorage.getItem("bigbox-project-context") || "{}");
let draftProjectContext = {...projectContext, selected_files: [...(projectContext.selected_files || [])]};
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
  return response;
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

const displayAgentName = (name) => name === "manager_agent" ? "知知" : name;
const displayToolName = (name) => ({
  delegate_to_codex: "Codex 正在执行",
  delegate_to_kimi_code: "Kimi Code 正在执行",
  delegate_to_factory_droid: "Factory Droid 正在执行",
  delegate_to_cursor_cloud: "Cursor Cloud 正在执行",
  run_project_command: "正在运行项目命令",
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
    ? `⌂ ${projectContext.project_path}\n↳ ${path}`
    : "";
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
          relative_path: ".",
          selected_files: [],
        };
        renderProjectList(elements.projectSearch.value);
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
}

function updateProjectSummary() {
  $("#project-selection-summary").textContent = draftProjectContext.project_name
    ? `${draftProjectContext.project_name} / ${draftProjectContext.relative_path || "."} · ${(draftProjectContext.selected_files || []).length} 个文件`
    : "尚未选择项目";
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
  ["task", "agent", "memory", "duration"].forEach((name) => {
    $(`#detail-${name}`).textContent = "—";
  });
  $("#progress-list").innerHTML = '<li class="progress-empty">等待任务开始</li>';
}

function setStep(name, state) {
  const step = $(`#step-${name}`);
  step.className = state;
  step.querySelector("b").textContent = state === "active" ? "进行中" : state === "done" ? "完成" : "待命";
}

function addProgressEntry(label, state = "active") {
  const list = $("#progress-list");
  list.querySelector(".progress-empty")?.remove();
  const item = document.createElement("li");
  item.className = state;
  item.innerHTML = `<i></i><span></span><time>${timestamp()}</time>`;
  item.querySelector("span").textContent = label;
  list.append(item);
  while (list.children.length > 12) list.firstElementChild.remove();
  item.scrollIntoView({block: "nearest"});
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

function addMessage(kind, label, content, routing = null) {
  clearWelcome();
  const article = document.createElement("article");
  article.className = `message ${kind}-message`;
  const meta = document.createElement("div");
  meta.className = "message-meta";
  meta.innerHTML = `<strong></strong><time>${timestamp()}</time>`;
  meta.querySelector("strong").textContent = label;
  const body = document.createElement("div");
  body.className = "message-body";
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
  article.append(meta, body);
  elements.conversation.append(article);
  scrollConversationToBottom();
  return article;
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
  risk.textContent = request.risk_level || "execute";
  const heading = document.createElement("strong");
  heading.textContent = request.tool_name || request.tool || "未知工具";
  title.append(risk, heading);
  const status = document.createElement("span");
  status.className = "approval-status";
  header.append(title, status);
  const summary = document.createElement("p");
  summary.textContent = request.summary || "该工具调用需要你的明确批准。";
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
  note.textContent = "仅当前进程有效；应用重启后待审批任务不会继续。";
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
  approve.textContent = "批准";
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

async function loadPendingApprovals() {
  try {
    const response = await apiFetch("/api/approvals");
    if (!response.ok) return;
    const payload = await response.json();
    (payload.pending || []).forEach(renderApprovalCard);
  } catch {
    // Pending approvals are process-local and can be retried on the next refresh.
  }
}

async function loadStatus() {
  try {
    const response = await apiFetch("/api/status");
    if (!response.ok) throw new Error();
    const status = await response.json();
    $("#provider").textContent = status.provider;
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
  } catch {
    $("#usage-total").textContent = "读取失败";
  }
}

async function runCommand(message) {
  const submittedAttachments = [...pendingAttachments];
  pendingAttachments = [];
  renderAttachments();
  const attachmentLabel = submittedAttachments.length
    ? `\n\n附件：${submittedAttachments.map((item) => item.name).join("、")}` : "";
  const projectLabel = projectContext.project_name
    ? `\n\n项目：${projectContext.project_name} / ${projectContext.relative_path || "."}` : "";
  addMessage("user", "YOU", `${message || "请分析这些附件。"}${attachmentLabel}${projectLabel}`);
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
  conversationMessages.push({
    id: crypto.randomUUID(),
    role: "user",
    content: message || "请分析这些附件。",
  });
  $("#chat-title").textContent = message.length > 28 ? `${message.slice(0, 28)}…` : message;
  elements.submit.disabled = true;
  elements.runState.textContent = "执行中";
  elements.runState.classList.add("running");
  resetWorkflow();
  const started = performance.now();
  let activePhase = "启动工作流";
  const progressTicker = setInterval(() => {
    const seconds = Math.floor((performance.now() - started) / 1000);
    elements.runState.textContent = `${activePhase} · ${seconds}s`;
  }, 1000);
  try {
    const threadId = sessionStorage.getItem("bigbox-thread-id") || crypto.randomUUID();
    const runId = crypto.randomUUID();
    activeRunId = runId;
    elements.stopRun.hidden = false;
    elements.stopRun.disabled = false;
    elements.stopRun.textContent = "停止任务";
    sessionStorage.setItem("bigbox-thread-id", threadId);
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
          const step = event.stepName === "manager" ? "manager" :
            event.stepName === "router" ? "router" :
            event.stepName === "planner" ? "plan" :
            event.stepName === "verifier" ? "verify" : "agent";
          setStep(step, "active");
        } else if (event.type === "STEP_FINISHED") {
          const step = event.stepName === "manager" ? "manager" :
            event.stepName === "router" ? "router" :
            event.stepName === "planner" ? "plan" :
            event.stepName === "verifier" ? "verify" : "agent";
          setStep(step, "done");
        } else if (event.type === "CUSTOM" && event.name === "bigbox.routing") {
          $("#detail-task").textContent = event.value.task_type;
          $("#detail-agent").textContent = displayAgentName(event.value.selected_agent);
        } else if (event.type === "CUSTOM" && event.name === "bigbox.plan") {
          activePhase = `规划完成 · ${event.value.steps.length} 步`;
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
            activePhase = displayToolName(value.tool);
            addProgressEntry(activePhase);
          } else if (value.type === "tool_finished") {
            activePhase = value.success
              ? `${displayToolName(value.tool).replace("正在执行", "")}已完成`
              : `${displayToolName(value.tool).replace("正在执行", "")}失败`;
            addProgressEntry(
              `${activePhase} · ${(value.duration_ms / 1000).toFixed(1)}s`,
              value.success ? "done" : "failed",
            );
          } else if (value.type === "verification") {
            activePhase = value.retry
              ? `验证未通过，准备第 ${value.iteration + 1} 轮`
              : `验证 ${value.status}`;
            addProgressEntry(`${activePhase} · ${value.reason}`, value.retry ? "retry" : "done");
          } else if (value.type === "cancelled") {
            cancelled = true;
            activePhase = "任务已停止";
            addProgressEntry("任务已由你停止", "failed");
          }
        } else if (event.type === "CUSTOM" && event.name === "bigbox.verification") {
          activePhase = event.value.status === "complete"
            ? `验证通过 · ${event.value.iteration} 轮`
            : `执行结束 · ${event.value.status}`;
        } else if (event.type === "STATE_SNAPSHOT") {
          finalState = event.snapshot;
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
    await loadHistory();
  } catch (error) {
    if (!answerStarted && streamMessage) {
      streamMessage.querySelector(".markdown-content").textContent = "任务未完成";
    }
    addMessage("system", "ERROR", error.message);
    elements.runState.textContent = "执行失败";
    ["manager", "router", "plan", "agent", "verify"].forEach((name) => setStep(name, ""));
  } finally {
    if (streamRenderFrame !== null) {
      cancelAnimationFrame(streamRenderFrame);
    }
    clearInterval(progressTicker);
    activeRunId = null;
    elements.stopRun.hidden = true;
    elements.submit.disabled = false;
    elements.runState.classList.remove("running");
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

function renderHistory(query = "") {
  const normalizedQuery = query.trim().toLocaleLowerCase();
  const matches = historyItems.filter((item) => {
    const projectName = item.project_context?.project_name || "";
    return !normalizedQuery
      || `${item.user_input} ${projectName}`.toLocaleLowerCase().includes(normalizedQuery);
  });
  if (!matches.length) {
    elements.historyList.innerHTML = '<p class="empty-state">没有匹配的任务。</p>';
    return;
  }
  elements.historyList.innerHTML = "";
  const groups = new Map();
  matches.forEach((item) => {
    const context = item.project_context || {};
    const key = context.project_path
      || (item.source === "mobile" ? "__mobile__" : "__personal__");
    if (!groups.has(key)) {
      groups.set(key, {
        key,
        name: context.project_name
          || (item.source === "mobile" ? "手机收件箱" : "个人对话"),
        path: context.project_path || "",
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
    section.append(header, children);
    group.items.forEach((item) => children.append(createHistoryButton(item)));
    elements.historyList.append(section);
  });
}

function createHistoryButton(item) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "history-item";
    button.innerHTML = "<strong></strong><span><em></em><time></time></span>";
    button.querySelector("strong").textContent = item.user_input;
    button.querySelector("em").textContent = `${item.message_count || 0} 条消息 · ${displayAgentName(item.agent)}`;
    button.querySelector("time").textContent = String(item.timestamp).slice(5, 16);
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
    return button;
}

async function restoreThread(threadId, onlyIfChanged = false) {
  try {
    const response = await apiFetch(`/api/sessions/${encodeURIComponent(threadId)}`);
    if (!response.ok) throw new Error();
    const session = await response.json();
    if (!session.messages?.length) return false;
    if (onlyIfChanged && session.updated_at === renderedSessionUpdatedAt) return true;
    if (onlyIfChanged && sessionStorage.getItem("bigbox-thread-id") !== threadId) {
      return false;
    }
    sessionStorage.setItem("bigbox-thread-id", threadId);
    renderedSessionUpdatedAt = session.updated_at;
    conversationMessages = session.messages;
    const state = session.state || {};
    resetWorkflow();
    elements.stopRun.hidden = true;
    elements.runState.classList.remove("running");
    if (state.project_context?.project_path) {
      projectContext = state.project_context;
      localStorage.setItem("bigbox-project-context", JSON.stringify(projectContext));
      updateProjectIndicators();
    }
    elements.conversation.innerHTML = "";
    conversationMessages.forEach((message) => {
      addMessage(
        message.role === "user" ? "user" : "agent",
        message.role === "user" ? "YOU" : displayAgentName(state.agent || "AGENT"),
        message.content,
      );
    });
    const lastUser = [...conversationMessages].reverse().find((message) => message.role === "user");
    $("#chat-title").textContent = lastUser?.content?.slice(0, 28) || "历史任务";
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

async function syncRemoteConversation() {
  if (sessionStorage.getItem("bigbox-thread-id") !== REMOTE_THREAD_ID) return;
  await restoreThread(REMOTE_THREAD_ID, true);
}

async function loadHistory() {
  try {
    const response = await apiFetch("/api/history?limit=40");
    const payload = await response.json();
    historyItems = payload.items || [];
    renderHistory(elements.search.value);
  } catch {
    elements.historyList.innerHTML = '<p class="empty-state">历史任务读取失败。</p>';
  }
}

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
    <h2>今日修行，推进何事？</h2><p>输入目标，知知会分析任务、选择 Agent，并显示执行轨迹。</p></div>`;
  $("#chat-title").textContent = "新历练";
  elements.runState.textContent = "待命";
  elements.runState.classList.remove("running");
  elements.stopRun.hidden = true;
  resetWorkflow();
  resetWorkflow();
  conversationMessages = [];
  renderedSessionUpdatedAt = null;
  pendingAttachments = [];
  renderAttachments();
  sessionStorage.setItem("bigbox-thread-id", crypto.randomUUID());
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
}

async function loadCapabilities() {
  try {
    const response = await apiFetch("/api/capabilities");
    if (!response.ok) throw new Error("能力清单读取失败");
    capabilityState = await response.json();
    renderPermissions();
    renderSkills();
    renderMcpServers();
  } catch (error) {
    $("#skill-summary").textContent = error.message;
    $("#mcp-summary").textContent = error.message;
  }
}

function renderPermissions() {
  const policy = capabilityState.permissions || {};
  $("#permission-manager").checked = policy.manager_access !== false;
  $("#permission-command-mode").value = policy.command_mode || "controlled";
  $("#permission-roots").value = (policy.roots || []).join("\n");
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
  if (policy.roots_source === "default") {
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
    const defaults = {auto:["qwen3.8-max-preview",.6],qwen:["qwen3.8-max-preview",.6],
      openai:["gpt-4o-mini",.2],local:["local-planner",.2]};
    [elements.modelId.value, elements.temperature.value] = defaults[provider];
  }
  elements.modelId.disabled = isLocal; elements.modelKey.disabled = isLocal;
  $("#model-id-field").hidden = isLocal; $("#temperature-field").hidden = isLocal;
  $("#key-field").hidden = isLocal;
  $("#reasoning-field").hidden = provider !== "qwen" && provider !== "auto";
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
    elements.reasoning.value = config.reasoning_effort;
    elements.temperature.value = config.temperature;
    elements.modelKey.value = "";
    const configured = config.active_provider === "openai" ? config.openai_key_configured : config.qwen_key_configured;
    $("#key-status").textContent = configured ? "Key 已配置；留空保持不变" : "Key 尚未配置";
    $("#model-runtime-status").textContent = runtimeTransitionText(config.runtime);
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
    await loadStatus();
  } catch (error) { elements.modelFeedback.textContent = error.message; }
  finally { $("#save-model").disabled = false; }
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
    } else {
      setGreenBottleMenu(false);
      closeGreenBottleSlip();
    }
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
  runCommand(message);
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
elements.search.addEventListener("input", () => renderHistory(elements.search.value));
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
  closeProjectPanel();
});
$("#project-confirm").addEventListener("click", () => {
  projectContext = {
    ...draftProjectContext,
    selected_files: [...(draftProjectContext.selected_files || [])],
  };
  localStorage.setItem("bigbox-project-context", JSON.stringify(projectContext));
  updateProjectIndicators();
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
  if (![...event.dataTransfer.types].includes("Files")) return;
  event.preventDefault(); dragDepth += 1;
  elements.dropZone.classList.add("active");
});
document.addEventListener("dragover", (event) => event.preventDefault());
document.addEventListener("dragleave", () => {
  dragDepth = Math.max(0, dragDepth - 1);
  if (!dragDepth) elements.dropZone.classList.remove("active");
});
document.addEventListener("drop", (event) => {
  event.preventDefault(); dragDepth = 0;
  elements.dropZone.classList.remove("active");
  addAttachments(event.dataTransfer.files);
});
$("#refresh-history").addEventListener("click", loadHistory);
$("#config-center-open").addEventListener("click", () => openModelPanel("models"));
$("#model-close").addEventListener("click", closeModelPanel);
elements.backdrop.addEventListener("click", closeModelPanel);
elements.modelProvider.addEventListener("change", () => updateModelFields({applyDefaults:true}));
elements.modelForm.addEventListener("submit", saveModelConfig);
elements.integrationForm.addEventListener("submit", saveIntegrationConfig);
elements.mcpForm.addEventListener("submit", saveMcpServer);
elements.permissionForm.addEventListener("submit", savePermissions);
$("#permission-reset-safe").addEventListener("click", () => {
  $("#permission-roots").value = capabilityState.runtime_workspace || "";
  $("#permission-command-mode").value = "controlled";
  elements.permissionForm.requestSubmit();
});
$("#mcp-cancel").addEventListener("click", resetMcpForm);
$("#mcp-transport").addEventListener("change", updateMcpFields);
$("#skill-search").addEventListener("input", renderSkills);
$("#refresh-capabilities").addEventListener("click", loadCapabilities);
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

updateGreenBottleSoundControl();
resetWorkflow();
loadStatus();
loadUsage();
loadHistory();
loadProjects();
loadPendingApprovals();
initializeConversation();
window.setInterval(syncRemoteConversation, 2_000);
window.setInterval(loadHistory, 5_000);

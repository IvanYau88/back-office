"use strict";

/*
 * The admin page. Everything that comes from records, logs or model output is untrusted, so
 * this file only ever puts it on the page with textContent or text nodes (see `h`). There is no
 * innerHTML, no insertAdjacentHTML, and no document.write anywhere in it.
 */

const POLL_MS = 2000;
const VIEWS = ["chats", "board", "logs"];
const STATUS_LABEL = {
  running: "Running",
  needs_you: "Needs you",
  done: "Done",
  failed: "Failed",
  ok: "ok",
  error: "error",
  rejected: "rejected",
};
const STEP_TYPE_LABEL = {
  model_call: "Model call",
  tool_validation: "Tool validation",
  tool_call: "Tool call",
  done_check: "Done check",
  terminal: "Finished",
  http_request: "HTTP request",
};

const EMPTY_COLUMN = {
  working: "No task is running.",
  needs_you: "Nothing needs you right now.",
  done: "No task has finished yet.",
  failed: "No task has failed.",
};

const app = {
  view: "board",
  openId: null,
  overview: null,
  detail: null,
  logs: null,
  overviewJson: "",
  detailJson: "",
  logsJson: "",
  loadError: null,
  opener: null,
  decisionError: null,
  deciding: false,
};

const $ = (id) => document.getElementById(id);

/** Build an element. Text goes in as text nodes; attributes are never taken from data. */
function h(tag, props, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") el.className = value;
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (value === true) el.setAttribute(key, "");
    else el.setAttribute(key, String(value));
  }
  for (const child of children.flat()) {
    if (child === undefined || child === null || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

function parseDate(iso) {
  const ms = Date.parse(iso || "");
  return Number.isNaN(ms) ? null : ms;
}

function ago(iso) {
  const ms = parseDate(iso);
  if (ms === null) return "unknown time";
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
  if (s < 5) return "just now";
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

/** The time of day, with the date too when it is not today. */
function stamp(iso) {
  const ms = parseDate(iso);
  if (ms === null) return "unknown time";
  const when = new Date(ms);
  const time = when.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
  if (when.toDateString() === new Date().toDateString()) return time;
  return `${when.toLocaleDateString([], { month: "short", day: "numeric" })} ${time}`;
}

function absolute(iso) {
  const ms = parseDate(iso);
  return ms === null ? "unknown time" : new Date(ms).toLocaleString();
}

/** A relative time that the one-second ticker keeps fresh without re-rendering the page. */
function timeAgo(iso) {
  return h("time", { class: "ago", datetime: iso || null, title: absolute(iso), "data-iso": iso || "" }, ago(iso));
}

function duration(ms) {
  if (typeof ms !== "number") return "";
  if (ms < 1) return "<1 ms";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(1)} s`;
}

function label(key) {
  return STATUS_LABEL[key] || key;
}

function chip(status, text) {
  return h("span", { class: `chip ${status}` }, text || label(status));
}

async function getJson(path) {
  const response = await fetch(path, { headers: { Accept: "application/json" } });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error || `request failed (${response.status})`);
  return body;
}

/* ---- data loading ------------------------------------------------------------------- */

async function refresh() {
  try {
    const wants = [loadOverview()];
    if (app.view === "logs") wants.push(loadLogs());
    if (app.openId) wants.push(loadDetail());
    await Promise.all(wants);
    app.loadError = null;
  } catch (error) {
    app.loadError = `Cannot reach the admin server: ${error.message}`;
  }
  render();
}

async function loadOverview() {
  const data = await getJson("/api/overview");
  const json = JSON.stringify({ ...data, generated_at: "" });
  app.overviewChanged = json !== app.overviewJson;
  app.overviewJson = json;
  app.overview = data;
}

async function loadLogs() {
  const data = await getJson("/api/logs");
  app.logsChanged = JSON.stringify(data) !== app.logsJson;
  app.logsJson = JSON.stringify(data);
  app.logs = data;
}

async function loadDetail() {
  const id = app.openId;
  try {
    const data = await getJson(`/api/tasks/${encodeURIComponent(id)}`);
    if (id !== app.openId) return;
    app.detailChanged = JSON.stringify(data) !== app.detailJson;
    app.detailJson = JSON.stringify(data);
    app.detail = data;
  } catch (error) {
    if (id !== app.openId) return;
    app.detail = { id, missing: true, problem: error.message };
    app.detailJson = "";
    app.detailChanged = true;
  }
}

/* ---- routing ------------------------------------------------------------------------ */

function readRoute() {
  const [, view, id] = location.hash.split("/");
  app.view = VIEWS.includes(view) ? view : "board";
  const next = id ? decodeURIComponent(id) : null;
  if (next !== app.openId) {
    app.openId = next;
    app.detail = null;
    app.detailJson = "";
    app.decisionError = null;
  }
}

function go(view, id) {
  const hash = id ? `#/${view}/${encodeURIComponent(id)}` : `#/${view}`;
  if (location.hash === hash) return;
  location.hash = hash;
}

function openTask(id, opener) {
  app.opener = (opener && opener.dataset.key) || null;
  go(app.view, id);
}

function closePanel() {
  go(app.view);
}

/* ---- rendering ---------------------------------------------------------------------- */

function render() {
  renderRail();
  const forceMain = app.mainView !== app.view || app.loadError !== app.renderedError;
  app.mainView = app.view;
  app.renderedError = app.loadError;
  if (forceMain || app.overviewChanged || (app.view === "logs" && app.logsChanged)) {
    renderMain();
  }
  if (app.panelId !== app.openId || app.detailChanged || app.panelNeedsRender) {
    renderPanel();
  }
  app.overviewChanged = app.logsChanged = app.detailChanged = false;
  tick();
}

/** Re-render `root`'s content but keep keyboard focus, scroll positions and open sections. */
function keepFocus(root, build) {
  const active = document.activeElement;
  const key = active && root.contains(active) ? active.dataset.key : null;
  const body = root.querySelector(".panel-body");
  const scrolls = [root.scrollTop, body ? body.scrollTop : 0];
  const open = new Set([...root.querySelectorAll("details[open]")].map((el) => el.dataset.key));
  build();
  root.scrollTop = scrolls[0];
  const freshBody = root.querySelector(".panel-body");
  if (freshBody) freshBody.scrollTop = scrolls[1];
  for (const el of root.querySelectorAll("details")) el.open = open.has(el.dataset.key);
  if (key) {
    const again = [...root.querySelectorAll("[data-key]")].find((el) => el.dataset.key === key);
    if (again) again.focus({ preventScroll: true });
  }
}

function renderRail() {
  for (const link of document.querySelectorAll(".nav-link")) {
    if (link.dataset.view === app.view) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  const count = $("needs-count");
  const needs = app.overview ? app.overview.needs_you_count : 0;
  count.hidden = needs === 0;
  count.textContent = String(needs);
  count.setAttribute("aria-label", `${needs} ${needs === 1 ? "item needs" : "items need"} you`);
  count.title = count.getAttribute("aria-label");
  const lead = app.overview ? app.overview.lead_name : "";
  $("lead").hidden = !lead;
  $("lead-name").textContent = lead;
  $("rail-note").textContent = app.overview && app.overview.demo ? "Demo data" : "";
  document.title = needs ? `(${needs}) Back office` : "Back office";
}

function renderMain() {
  const main = $("main");
  keepFocus(main, () => {
    main.replaceChildren();
    if (app.loadError) main.append(h("p", { class: "banner error", role: "alert" }, app.loadError));
    if (app.view === "chats") main.append(chatsView());
    else if (app.view === "logs") main.append(...logsView());
    else main.append(...boardView());
  });
}

function chatsView() {
  return h(
    "section",
    { "aria-labelledby": "view-title" },
    h("div", { class: "view-head" }, h("h1", { id: "view-title" }, "Chats")),
    h(
      "div",
      { class: "placeholder" },
      h("h2", null, "Chat with the lead - coming later"),
      h("p", null, "The chat pane arrives with the lead stage (admin page, part 2). Approvals will show inline in the conversation then."),
      h("p", null, "For now, use the Board to see tasks and record your decisions.")
    )
  );
}

function problemBanner(overview) {
  const lines = [];
  for (const task of overview.unreadable_tasks) lines.push(`Task ${task.id} is unreadable: ${task.problem}`);
  if (overview.unreadable_log_lines)
    lines.push(`${overview.unreadable_log_lines} unreadable ${overview.unreadable_log_lines === 1 ? "line" : "lines"} in the step log.`);
  if (overview.unreadable_decision_lines)
    lines.push(`${overview.unreadable_decision_lines} unreadable ${overview.unreadable_decision_lines === 1 ? "line" : "lines"} in the decisions file.`);
  if (!lines.length) return null;
  return h("div", { class: "banner", role: "status" }, "Some records could not be read. They are shown as unreadable and nothing else is affected.", h("ul", null, lines.map((line) => h("li", null, line))));
}

function boardView() {
  const overview = app.overview;
  if (!overview) return [h("h1", null, "Board"), h("p", { class: "muted" }, "Loading...")];
  const out = [
    h(
      "div",
      { class: "view-head" },
      h("h1", { id: "view-title" }, "Board"),
      h("span", { class: "updated" }, "Updates every 2 seconds")
    ),
  ];
  if (overview.demo)
    out.push(h("p", { class: "banner demo" }, "Demo mode: this is made-up sample data from a temporary folder. Decisions are kept there and are removed when the page stops."));
  const problems = problemBanner(overview);
  if (problems) out.push(problems);
  out.push(subagentsSection(overview));
  out.push(h("div", { class: "board" }, overview.columns.map(columnView)));
  return out;
}

function subagentsSection(overview) {
  const list = overview.subagents;
  return h(
    "section",
    { class: "section", "aria-labelledby": "subagents-title" },
    h("div", { class: "section-head" }, h("h2", { id: "subagents-title" }, "Live subagents"), h("span", { class: "muted" }, `${list.length} running`)),
    list.length
      ? h("ul", { class: "subagents", tabindex: "0", "aria-label": "Running subagents" }, list.map((s) => h("li", null, subagentRow(s))))
      : h("p", { class: "empty box" }, "No subagent is running right now.")
  );
}

function subagentRow(s) {
  const percent = s.max_steps ? Math.min(100, Math.round((s.step / s.max_steps) * 100)) : 0;
  const bar = h("div", { class: "bar", "aria-hidden": "true" }, h("span"));
  bar.firstChild.style.width = `${percent}%`;
  const tool = s.latest_tool;
  return h(
    "button",
    { class: "subagent", type: "button", "data-key": `sub-${s.task_id}`, onclick: (e) => openTask(s.task_id, e.currentTarget) },
    h(
      "span",
      { class: "subagent-who" },
      h("span", { class: "subagent-name" }, h("span", { class: "pulse", "aria-hidden": "true" }), s.agent, chip("running")),
      h("span", { class: "subagent-title" }, s.title)
    ),
    h("span", { class: "steps" }, h("span", null, `Step ${s.step} of ${s.max_steps}`), bar),
    h(
      "span",
      { class: "subagent-tool-wrap" },
      h("span", { class: "label" }, "Latest tool call"),
      h("span", { class: "subagent-tool mono" }, tool ? tool.summary : "none yet"),
      h("span", { class: "muted small" }, "Last activity ", timeAgo(s.last_activity))
    )
  );
}

function columnView(column) {
  const empty = EMPTY_COLUMN[column.key] || "Nothing here.";
  return h(
    "section",
    { class: "column", "aria-labelledby": `col-${column.key}` },
    h(
      "div",
      { class: "column-head" },
      h("span", { class: `dot ${column.status}`, "aria-hidden": "true" }),
      h("h2", { id: `col-${column.key}` }, column.label),
      h("span", { class: "column-count" }, String(column.total))
    ),
    column.cards.length
      ? h("ul", { class: "cards" }, column.cards.map((card) => h("li", null, cardView(card))))
      : h("p", { class: "empty" }, empty),
    column.total > column.cards.length
      ? h("p", { class: "more" }, `Showing the newest ${column.cards.length} of ${column.total}.`)
      : null
  );
}

function cardView(card) {
  const open = app.openId === card.id;
  const summary = card.summary || card.summary_note || "";
  return h(
    "button",
    {
      class: "card",
      type: "button",
      "aria-expanded": String(open),
      "data-key": `card-${card.id}`,
      onclick: (e) => openTask(card.id, e.currentTarget),
    },
    h("span", { class: "card-title" }, card.title),
    h("span", { class: "card-meta" }, h("span", { class: "mono", title: card.id }, card.id), h("span", { title: "Subagent" }, card.agent)),
    h("span", { class: card.summary ? "card-summary" : "card-summary note" }, summary),
    card.decision ? chip(card.decision.choice === "approve" ? "done" : "failed", card.decision.choice === "approve" ? "Approved" : "Rejected") : null
  );
}

function logsView() {
  const out = [h("div", { class: "view-head" }, h("h1", { id: "view-title" }, "Logs"), h("span", { class: "updated" }, "Newest first, from logs/steps.jsonl"))];
  const logs = app.logs;
  if (!logs) return [...out, h("p", { class: "muted" }, "Loading...")];
  if (logs.unreadable_total)
    out.push(h("p", { class: "banner", role: "status" }, `${logs.unreadable_total} unreadable ${logs.unreadable_total === 1 ? "line is" : "lines are"} marked Unreadable below. The other lines are not affected.`));
  if (!logs.entries.length) return [...out, h("p", { class: "empty box" }, "The step log is empty.")];
  out.push(
    h(
      "ul",
      { class: "log-list", "aria-label": "Step log" },
      h(
        "li",
        { class: "log-row head", "aria-hidden": "true" },
        h("span", null, "Time"),
        h("span", null, "Task"),
        h("span", null, "Step"),
        h("span", null, "Type"),
        h("span", null, "Status"),
        h("span", { class: "gist" }, "What happened")
      ),
      logs.entries.map(logRow)
    )
  );
  return out;
}

function logRow(entry) {
  const bad = entry.problem !== null;
  let task = h("span", { class: "muted task" }, "task unknown");
  if (entry.task_exists) {
    task = h("button", { class: "link mono task", type: "button", "data-key": `log-${entry.line_no}`, title: entry.task_id, onclick: (e) => openTask(entry.task_id, e.currentTarget) }, entry.task_id);
  } else if (entry.task_id) {
    task = h("span", { class: "mono task", title: entry.task_id }, entry.task_id);
  }
  return h(
    "li",
    { class: bad ? "log-row bad" : "log-row" },
    h("span", { class: "time mono", title: absolute(entry.timestamp) }, bad ? `line ${entry.line_no}` : stamp(entry.timestamp)),
    task,
    h("span", { class: "mono step" }, bad ? "" : String(entry.step)),
    h("span", { class: "type" }, bad ? "" : STEP_TYPE_LABEL[entry.step_type] || entry.step_type),
    bad ? chip("unreadable", "Unreadable") : chip(entry.status),
    h("span", { class: "gist mono", title: bad ? entry.problem : null }, bad ? `${entry.problem}: ${entry.gist}` : entry.gist)
  );
}

/* ---- detail panel ------------------------------------------------------------------- */

function narrow() {
  return window.matchMedia("(max-width: 1100px)").matches;
}

function renderPanel() {
  const panel = $("panel");
  const opening = app.panelId !== app.openId;
  app.panelId = app.openId;
  app.panelNeedsRender = false;
  document.body.classList.toggle("panel-open", Boolean(app.openId));
  for (const id of ["rail", "main"]) {
    if (app.openId && narrow()) $(id).setAttribute("inert", "");
    else $(id).removeAttribute("inert");
  }
  if (!app.openId) {
    panel.hidden = true;
    panel.replaceChildren();
    if (opening) restoreOpener();
    return;
  }
  panel.hidden = false;
  keepFocus(panel, () => {
    panel.replaceChildren(...panelContent());
  });
  if (opening) $("panel-title").focus({ preventScroll: true });
  markSelectedCard();
}

function restoreOpener() {
  const key = app.opener || `card-${app.lastClosed}`;
  app.opener = null;
  const target = [...document.querySelectorAll("[data-key]")].find((el) => el.dataset.key === key);
  (target || $("main")).focus({ preventScroll: true });
}

function markSelectedCard() {
  for (const el of document.querySelectorAll(".card")) {
    el.setAttribute("aria-expanded", String(el.dataset.key === `card-${app.openId}`));
  }
}

function panelContent() {
  const detail = app.detail;
  const close = h("button", { class: "icon-btn", type: "button", "aria-label": "Close details", title: "Close (Esc)", onclick: closePanel }, "×");
  if (!detail) {
    return [h("div", { class: "panel-head" }, h("div", { class: "panel-head-text" }, h("h2", { class: "panel-title", id: "panel-title", tabindex: "-1" }, "Loading...")), close)];
  }
  if (detail.missing) {
    return [
      h("div", { class: "panel-head" }, h("div", { class: "panel-head-text" }, h("h2", { class: "panel-title", id: "panel-title", tabindex: "-1" }, "Task not found"), h("div", { class: "panel-meta mono" }, detail.id)), close),
      h("div", { class: "panel-body" }, h("p", { class: "banner error" }, detail.problem)),
    ];
  }
  if (!detail.readable) {
    return [
      h("div", { class: "panel-head" }, h("div", { class: "panel-head-text" }, h("h2", { class: "panel-title", id: "panel-title", tabindex: "-1" }, "Unreadable task"), h("div", { class: "panel-meta mono" }, detail.id)), close),
      h("div", { class: "panel-body" }, h("p", { class: "banner error" }, `This task's record cannot be read: ${detail.problem}`)),
    ];
  }
  const card = detail.card;
  const head = h(
    "div",
    { class: "panel-head" },
    h(
      "div",
      { class: "panel-head-text" },
      h("h2", { class: "panel-title", id: "panel-title", tabindex: "-1" }, card.title),
      h("div", { class: "panel-meta" }, chip(card.status), h("span", { class: "mono" }, card.id), h("span", null, card.agent))
    ),
    close
  );
  const body = h("div", { class: "panel-body" });
  const decision = decisionBlock(detail);
  if (decision) body.append(decision);
  body.append(summarySection(detail), evidenceSection(detail), timelineSection(detail));
  return [head, body];
}

function summarySection(detail) {
  const card = detail.card;
  const parts = [h("h3", null, "Summary"), h("p", { class: card.summary ? "prose" : "prose muted" }, card.summary || card.summary_note || "")];
  if (detail.failure_reason) parts.push(h("p", { class: "muted" }, `Failure reason: ${detail.failure_reason}`));
  if (detail.details) parts.push(h("h3", null, "Details"), h("p", { class: "prose" }, detail.details));
  if (detail.result_problem) parts.push(h("p", { class: "banner error" }, `result.md could not be read: ${detail.result_problem}`));
  return h("section", null, parts);
}

function evidenceSection(detail) {
  if (detail.card.status === "running") return h("section", null, h("h3", null, "Evidence"), h("p", { class: "muted" }, "No evidence yet. The subagent is still working."));
  return h(
    "section",
    null,
    h("h3", null, "Evidence"),
    detail.evidence.length
      ? h(
          "ul",
          { class: "evidence" },
          detail.evidence.map((item) =>
            h("li", null, h("p", { class: "quote" }, `“${item.quote}”`), h("span", { class: "mono muted" }, item.source ? `from ${item.source}` : "source not recorded"))
          )
        )
      : h("p", { class: "muted" }, "No evidence quotes were recorded.")
  );
}

function timelineSection(detail) {
  const steps = detail.timeline;
  const head = h("h3", null, `Timeline (${detail.timeline_total} ${detail.timeline_total === 1 ? "entry" : "entries"})`);
  if (!steps.length) return h("section", null, head, h("p", { class: "muted" }, "No steps were logged for this task."));
  const note = detail.timeline_total > steps.length ? h("p", { class: "muted" }, `Showing the latest ${steps.length}.`) : null;
  return h("section", null, head, note, h("ol", { class: "timeline", "aria-label": "Steps" }, steps.map(timelineStep)));
}

function timelineStep(step) {
  if (!step.readable) {
    return h(
      "li",
      { class: "unreadable" },
      h("div", { class: "step-head" }, h("span", { class: "step-type" }, `Line ${step.line_no}`), chip("unreadable", "Unreadable")),
      h("p", { class: "step-gist" }, step.problem),
      step.raw ? rawBlock("Raw line", [["Line", step.raw]], `raw-${step.line_no}`) : null
    );
  }
  return h(
    "li",
    { class: step.status },
    h(
      "div",
      { class: "step-head" },
      h("span", { class: "step-type" }, `${step.step}. ${STEP_TYPE_LABEL[step.step_type] || step.step_type}`),
      chip(step.status),
      h("span", { class: "step-time", title: absolute(step.timestamp) }, `${stamp(step.timestamp)} - ${duration(step.duration_ms)}`)
    ),
    step.gist ? h("p", { class: "step-gist mono" }, step.gist) : null,
    rawBlock("Input and output", [["Input", step.input], ["Output", step.output]], `step-${step.line_no}`)
  );
}

function rawBlock(summary, pairs, key) {
  const details = h("details", { class: "raw", "data-key": key }, h("summary", { "data-key": `${key}-s` }, summary));
  for (const [name, text] of pairs) details.append(h("p", { class: "raw-label" }, name), h("pre", null, text));
  return details;
}

function decisionBlock(detail) {
  const card = detail.card;
  if (card.status !== "needs_you") return null;
  if (card.decision) {
    const word = card.decision.choice === "approve" ? "Approved" : "Rejected";
    return h(
      "section",
      { class: "decision recorded", "aria-label": "Your decision", tabindex: "-1" },
      h("p", null, h("strong", null, `${word}.`), ` Recorded ${absolute(card.decision.timestamp)}.`),
      h("p", { class: "muted" }, "The decision is only recorded. Nothing has been done because of it, and it cannot be changed.")
    );
  }
  const blocked = detail.decision_block;
  const disabled = Boolean(blocked) || app.deciding;
  const button = (choice, text, primary) =>
    h("button", { class: primary ? "btn primary" : "btn", type: "button", disabled, "data-key": `decide-${choice}`, onclick: () => decide(card, choice) }, text);
  return h(
    "section",
    { class: "decision", "aria-label": "Your decision" },
    h("p", null, h("strong", null, "This needs your decision.")),
    h("p", { class: "muted" }, "Approve and Reject only record your choice with a timestamp. No action runs, and a decision cannot be changed afterwards."),
    blocked ? h("p", { class: "form-error", role: "alert" }, blocked) : null,
    h("div", { class: "actions" }, button("approve", "Approve", true), button("reject", "Reject", false)),
    app.decisionError ? h("p", { class: "form-error", role: "alert" }, app.decisionError) : null
  );
}

async function decide(card, choice) {
  app.deciding = true;
  app.decisionError = null;
  app.panelNeedsRender = true;
  render();
  try {
    const response = await fetch(`/api/tasks/${encodeURIComponent(card.id)}/decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ choice, request_id: card.request_id }),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) app.decisionError = body.error || `the decision was not recorded (${response.status})`;
  } catch (error) {
    app.decisionError = `the decision was not recorded: ${error.message}`;
  }
  app.deciding = false;
  app.panelNeedsRender = true;
  await refresh();
  // The buttons are gone once a decision is recorded, so keep keyboard focus in the panel.
  const recorded = document.querySelector(".decision.recorded");
  if (recorded && !$("panel").contains(document.activeElement)) recorded.focus();
}

/* ---- ticking and wiring ------------------------------------------------------------- */

function tick() {
  for (const el of document.querySelectorAll("time.ago")) {
    const text = ago(el.dataset.iso);
    if (el.textContent !== text) el.textContent = text;
  }
}

function onHashChange() {
  app.lastClosed = app.openId;
  const before = app.view;
  readRoute();
  if (app.view !== before) window.scrollTo(0, 0);
  app.mainView = null;
  app.panelNeedsRender = true;
  refresh();
}

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && app.openId) {
    event.preventDefault();
    closePanel();
  }
});

document.querySelector(".skip-link").addEventListener("click", (event) => {
  event.preventDefault(); // a "#main" link would change the hash, which is the router's state
  $("main").focus();
});

window.addEventListener("hashchange", onHashChange);
window.addEventListener("resize", () => {
  app.panelNeedsRender = true;
  render();
});

readRoute();
refresh();
setInterval(() => {
  if (!document.hidden) refresh();
}, POLL_MS);
setInterval(tick, 1000);

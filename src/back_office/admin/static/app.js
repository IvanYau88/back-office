"use strict";

/*
 * The admin page. Everything that comes from records, logs, chat or model output is untrusted,
 * so this file only ever puts it on the page with textContent or text nodes (see `h`). There is
 * no innerHTML, no insertAdjacentHTML, and no document.write anywhere in it. Icons are built
 * from fixed path data in this file with createElementNS, never from data.
 */

const POLL_MS = 2000;
const VIEWS = ["lead", "board", "logs", "subagents"];
const SVG_NS = "http://www.w3.org/2000/svg";

const STATUS_LABEL = {
  running: "Working",
  needs_you: "Needs you",
  done: "Done",
  failed: "Failed",
  ok: "ok",
  error: "error",
  rejected: "rejected",
};
const STATUS_ICON = { running: "ring", needs_you: "clock", done: "check", failed: "cross", idle: "clock" };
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
const DECISION_WORD = { approve: "Approved", reject: "Rejected" };
const NO_OK_NEEDED = "Nothing is sent, deleted, or changed without your OK. Your decision is recorded and cannot be edited.";

/* Fixed stroke icons, 24 by 24. Path data only: nothing here comes from records. */
const ICONS = {
  check: ["M5 12.5l4.5 4.5L19 7.5"],
  ring: ["circle:12,12,7.5"],
  cross: ["M7 7l10 10", "M17 7L7 17"],
  clock: ["circle:12,12,8.5", "M12 7.5V12l3 2"],
  board: ["M4 5h4.5v14H4z", "M10 5h4v9h-4z", "M15.5 5H20v11h-4.5z"],
  logs: ["M8 6h12", "M8 12h12", "M8 18h12", "M4 6h.01", "M4 12h.01", "M4 18h.01"],
  lock: ["M6.5 11h11v9h-11z", "M9 11V8a3 3 0 0 1 6 0v3"],
  eye: ["M2.5 12s3.5-6.5 9.5-6.5 9.5 6.5 9.5 6.5-3.5 6.5-9.5 6.5S2.5 12 2.5 12z", "circle:12,12,2.75"],
  arrow: ["M5 12h14", "M13 6l6 6-6 6"],
  close: ["M6 6l12 12", "M18 6L6 18"],
  send: ["M4 12l16-8-6 16-2.5-6.5z"],
  info: ["circle:12,12,8.5", "M12 11v5", "M12 8h.01"],
};

const app = {
  view: "lead",
  name: null, // the subagent shown on a subagent page
  openId: null, // the task shown in the detail panel
  panelId: null, // the task the panel shows right now; differs from openId while it changes
  data: {},
  json: {},
  changed: {},
  loadError: null,
  opener: null,
  deciding: new Set(),
  decisionErrors: {},
};

const $ = (id) => document.getElementById(id);

/** Build an element. Text goes in as text nodes; attributes are never taken from markup. */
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

/** An inline stroke icon. Decorative: the word next to it carries the meaning. */
function icon(name, extra) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  svg.setAttribute("class", `icon icon-${name}${extra ? ` ${extra}` : ""}`);
  for (const part of ICONS[name]) {
    let shape;
    if (part.startsWith("circle:")) {
      const [cx, cy, r] = part.slice(7).split(",");
      shape = document.createElementNS(SVG_NS, "circle");
      shape.setAttribute("cx", cx);
      shape.setAttribute("cy", cy);
      shape.setAttribute("r", r);
    } else {
      shape = document.createElementNS(SVG_NS, "path");
      shape.setAttribute("d", part);
    }
    svg.append(shape);
  }
  return svg;
}

function avatar(name, kind) {
  const letter = (Array.from((name || "?").trim())[0] || "?").toUpperCase();
  return h("span", { class: `avatar ${kind || ""}`, "aria-hidden": "true" }, letter);
}

/* ---- time --------------------------------------------------------------------------- */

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
function stamp(iso, withSeconds) {
  const ms = parseDate(iso);
  if (ms === null) return "unknown time";
  const when = new Date(ms);
  const options = { hour: "2-digit", minute: "2-digit", hour12: false };
  if (withSeconds) options.second = "2-digit";
  const time = when.toLocaleTimeString([], options);
  if (when.toDateString() === new Date().toDateString()) return time;
  return `${when.toLocaleDateString([], { month: "short", day: "numeric" })} ${time}`;
}

/** A short time for lists: the clock today, the date otherwise. */
function shortStamp(iso) {
  const ms = parseDate(iso);
  if (ms === null) return "";
  const when = new Date(ms);
  if (when.toDateString() === new Date().toDateString()) {
    return when.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  }
  return when.toLocaleDateString([], { month: "short", day: "numeric" });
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

function span(fromIso, toIso) {
  const from = parseDate(fromIso);
  const to = toIso ? parseDate(toIso) : Date.now();
  if (from === null || to === null) return "time unknown";
  const s = Math.max(0, Math.round((to - from) / 1000));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

/* ---- small pieces ------------------------------------------------------------------- */

function plural(n, word) {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

/** A status pill: always a word, and an icon for the four task states. */
function pill(status, text) {
  const name = STATUS_ICON[status];
  return h("span", { class: `pill ${status}` }, name ? icon(name) : null, text || STATUS_LABEL[status] || status);
}

function waitingPill() {
  return h("span", { class: "pill needs_you" }, icon("clock"), "Waiting on you");
}

function label(text, props) {
  return h("p", { class: "label", ...(props || {}) }, text);
}

function sectionTitle(text, id) {
  return h("h2", { class: "label", id }, text);
}

function mono(text, props) {
  return h("span", { class: "mono", ...(props || {}) }, text);
}

function progress(step, max) {
  const percent = max ? Math.min(100, Math.round((step / max) * 100)) : 0;
  const fill = h("span");
  fill.style.width = `${percent}%`;
  return h(
    "span",
    { class: "progress" },
    h("span", { class: "bar", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": String(max), "aria-valuenow": String(step), "aria-label": "Steps used" }, fill),
    h("span", { class: "progress-text" }, `Step ${step} of ${max}`)
  );
}

function routeHash(view, name, id) {
  const parts = ["#", view];
  if (view === "subagents") parts.push(encodeURIComponent(name || ""));
  if (id) parts.push(encodeURIComponent(id));
  return parts.join("/");
}

function taskHash(id) {
  return routeHash(app.view, app.name, id);
}

/* ---- data loading ------------------------------------------------------------------- */

async function getJson(path) {
  const response = await fetch(path, { headers: { Accept: "application/json" } });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(body.error || `request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return body;
}

/** Fetch `path` into app.data[key] and note whether it changed since the last time. */
async function load(key, path, ignore) {
  const data = await getJson(path);
  const json = JSON.stringify(ignore ? { ...data, [ignore]: "" } : data);
  app.changed[key] = app.changed[key] || json !== app.json[key];
  app.json[key] = json;
  app.data[key] = data;
}

async function loadSubagent() {
  const name = app.name;
  try {
    await load("subagent", `/api/subagents/${encodeURIComponent(name)}`);
  } catch (error) {
    if (error.status !== 404) throw error;
    app.data.subagent = { missing: true, name };
    app.json.subagent = "";
    app.changed.subagent = true;
  }
}

async function loadDetail() {
  const id = app.openId;
  try {
    const data = await getJson(`/api/tasks/${encodeURIComponent(id)}`);
    if (id !== app.openId) return;
    const json = JSON.stringify(data);
    app.changed.detail = app.changed.detail || json !== app.json.detail;
    app.json.detail = json;
    app.data.detail = data;
  } catch (error) {
    if (id !== app.openId) return;
    app.data.detail = { id, missing: true, problem: error.message };
    app.json.detail = "";
    app.changed.detail = true;
  }
}

async function refresh() {
  try {
    const wants = [load("overview", "/api/overview", "generated_at")];
    if (app.view === "lead") wants.push(load("chat", "/api/chat"), load("activity", "/api/activity"));
    if (app.view === "logs") wants.push(load("logs", "/api/logs"));
    if (app.view === "subagents") wants.push(loadSubagent());
    if (app.openId) wants.push(loadDetail());
    await Promise.all(wants);
    app.loadError = null;
  } catch (error) {
    app.loadError = `Cannot reach the admin server: ${error.message}`;
  }
  render();
}

/* ---- routing ------------------------------------------------------------------------ */

function readRoute() {
  const parts = location.hash.split("/").slice(1).map((part) => {
    try {
      return decodeURIComponent(part);
    } catch {
      return part;
    }
  });
  let [view, ...rest] = parts;
  if (view === "chats" || !VIEWS.includes(view)) view = "lead";
  let name = null;
  if (view === "subagents") {
    name = rest.shift() || null;
    if (!name) view = "lead";
  }
  const next = rest[0] || null;
  if (name !== app.name) {
    app.data.subagent = null;
    app.json.subagent = "";
  }
  app.view = view;
  app.name = name;
  if (next !== app.openId) {
    app.openId = next;
    app.data.detail = null;
    app.json.detail = "";
  }
}

function go(hash) {
  if (location.hash === hash) return;
  location.hash = hash;
}

function openTask(id, opener) {
  app.opener = (opener && opener.dataset.key) || null;
  go(taskHash(id));
}

function closePanel() {
  go(routeHash(app.view, app.name));
}

/* ---- rendering ---------------------------------------------------------------------- */

function render() {
  const routeKey = `${app.view}/${app.name}`;
  const routeChanged = app.renderedRoute !== routeKey;
  const errorChanged = app.renderedError !== app.loadError;
  app.renderedRoute = routeKey;
  app.renderedError = app.loadError;
  const c = app.changed;
  layout();
  if (routeChanged || c.overview || app.railNeedsRender) renderRail();
  const mainData = { lead: c.chat || c.overview, board: c.overview, logs: c.logs, subagents: c.subagent || c.overview }[app.view];
  if (routeChanged || errorChanged || mainData) renderMain();
  const sideData = { lead: c.activity, subagents: c.subagent }[app.view];
  if (routeChanged || sideData) renderSide();
  if (app.panelId !== app.openId || c.detail || app.panelNeedsRender) renderPanel();
  app.changed = {};
  app.railNeedsRender = false;
  tick();
}

function layout() {
  const hasSide = app.view === "lead" || app.view === "subagents";
  document.body.classList.toggle("has-side", hasSide);
  document.body.classList.toggle("panel-open", Boolean(app.openId));
  document.body.dataset.view = app.view;
}

/** Re-render `root`'s content but keep keyboard focus, scroll positions and open sections. */
function keepFocus(root, build) {
  const active = document.activeElement;
  const key = active && root.contains(active) ? active.dataset.key : null;
  const scrollers = [...root.querySelectorAll("[data-scroll]")].map((el) => [el.dataset.scroll, el.scrollTop, el.scrollHeight - el.scrollTop - el.clientHeight]);
  const rootScroll = root.scrollTop;
  const open = new Set([...root.querySelectorAll("details[open]")].map((el) => el.dataset.key));
  build();
  root.scrollTop = rootScroll;
  const seen = new Set();
  for (const [name, top, fromBottom] of scrollers) {
    const el = root.querySelector(`[data-scroll="${name}"]`);
    if (!el) continue;
    seen.add(name);
    // A list that was scrolled to the end stays at the end when something new arrives.
    el.scrollTop = fromBottom < 8 ? el.scrollHeight : top;
  }
  // A conversation opens at its newest message.
  for (const el of root.querySelectorAll("[data-scroll=thread]")) {
    if (!seen.has("thread")) el.scrollTop = el.scrollHeight;
  }
  for (const el of root.querySelectorAll("details")) el.open = open.has(el.dataset.key);
  if (key) {
    const again = [...root.querySelectorAll("[data-key]")].find((el) => el.dataset.key === key);
    if (again) again.focus({ preventScroll: true });
  }
}

/* ---- the rail ----------------------------------------------------------------------- */

function renderRail() {
  const rail = $("rail");
  const overview = app.data.overview;
  keepFocus(rail, () => {
    rail.replaceChildren(
      h(
        "div",
        { class: "brand" },
        h("p", { class: "brand-name" }, "Back Office"),
        h("p", { class: "brand-note" }, "Running on this computer")
      ),
      navLinks(overview),
      leadSection(overview),
      railFooter(overview)
    );
  });
  const needs = overview ? overview.needs_you_count : 0;
  document.title = needs ? `(${needs}) Back Office` : "Back Office";
  announceCount(overview);
}

/** Say a changed "needs you" count once, politely, without moving focus. */
function announceCount(overview) {
  if (!overview) return;
  const needs = overview.needs_you_count;
  if (app.announced !== undefined && app.announced !== needs) {
    $("live").textContent = needs ? `${needs} ${needs === 1 ? "task needs" : "tasks need"} your OK.` : "Nothing needs your OK now.";
  }
  app.announced = needs;
}

function navLinks(overview) {
  const needs = overview ? overview.needs_you_count : 0;
  const link = (view, text, iconName, extra) =>
    h(
      "a",
      { class: "nav-link", href: `#/${view}`, "data-key": `nav-${view}`, "aria-current": app.view === view ? "page" : null },
      icon(iconName),
      h("span", { class: "nav-text" }, text),
      extra
    );
  const badge = needs
    ? h("span", { class: "badge", title: `${needs} ${needs === 1 ? "task needs" : "tasks need"} you` }, String(needs), h("span", { class: "sr-only" }, needs === 1 ? " task needs you" : " tasks need you"))
    : null;
  return h("ul", { class: "nav" }, h("li", null, link("board", "Board", "board", badge)), h("li", null, link("logs", "Logs", "logs")));
}

function leadSection(overview) {
  if (!overview) return h("p", { class: "muted rail-loading" }, "Loading...");
  const lead = overview.lead;
  const name = lead.name;
  const preview = lead.chat_available ? lead.preview || "No messages yet." : "Chat arrives with the lead stage.";
  const leadRow = h(
    "a",
    { class: "agent-row lead-row", href: "#/lead", "data-key": "rail-lead", "aria-current": app.view === "lead" ? "page" : null },
    avatar(name, "lead"),
    h(
      "span",
      { class: "agent-text" },
      h("span", { class: "agent-line" }, h("span", { class: "agent-name" }, name), lead.latest_at ? h("time", { class: "agent-time", datetime: lead.latest_at, title: absolute(lead.latest_at) }, shortStamp(lead.latest_at)) : null),
      h("span", { class: "agent-preview", title: preview }, preview)
    )
  );
  const rows = overview.subagents.map(subagentRow);
  return h(
    "div",
    { class: "team" },
    label("Lead", { id: "lead-label" }),
    h("ul", { class: "agent-list", "aria-labelledby": "lead-label" }, h("li", null, leadRow)),
    h(
      "div",
      { class: "crew" },
      label(`Working for ${name}`, { id: "crew-label" }),
      rows.length
        ? h("ul", { class: "agent-list", "aria-labelledby": "crew-label" }, rows)
        : h("p", { class: "muted crew-empty" }, "No subagent has run a task yet.")
    )
  );
}

function subagentState(row) {
  if (row.state === "waiting") return h("span", { class: "agent-state waiting" }, h("span", { class: "badge small" }, String(row.waiting)), ` waiting on you`);
  const map = {
    working: ["ring", "Working"],
    done: ["check", "Done"],
    failed: ["cross", "Failed"],
    idle: ["clock", "Idle"],
  };
  const [iconName, word] = map[row.state] || ["clock", row.state];
  return h("span", { class: `agent-state ${row.state}` }, icon(iconName), word);
}

function subagentRow(row) {
  const current = app.view === "subagents" && app.name === row.name;
  return h(
    "li",
    null,
    h(
      "a",
      { class: "agent-row", href: routeHash("subagents", row.name), "data-key": `rail-sub-${row.name}`, "aria-current": current ? "page" : null },
      avatar(row.display_name, "sub"),
      h(
        "span",
        { class: "agent-text" },
        h("span", { class: "agent-line" }, h("span", { class: "agent-name" }, row.display_name), subagentState(row)),
        h("span", { class: "agent-preview", title: row.preview }, row.preview)
      )
    )
  );
}

function railFooter(overview) {
  const models = overview ? overview.models : { subagent: null, lead: null };
  const line = (name, value) => h("div", { class: "model-line" }, h("dt", null, name), h("dd", { class: value ? "mono" : "muted" }, value || "not set"));
  return h(
    "div",
    { class: "rail-footer" },
    h("dl", { class: "models" }, line("Subagent model", models.subagent), line("Lead model", models.lead)),
    overview && overview.demo ? h("p", { class: "demo-tag" }, icon("info"), "Demo data") : null
  );
}

/* ---- main column -------------------------------------------------------------------- */

function renderMain() {
  const main = $("main");
  keepFocus(main, () => {
    main.replaceChildren();
    if (app.loadError) main.append(h("p", { class: "banner error", role: "alert" }, app.loadError));
    if (app.view === "lead") main.append(chatView());
    else if (app.view === "logs") main.append(...logsView());
    else if (app.view === "subagents") main.append(subagentView());
    else main.append(...boardView());
  });
}

/* ---- the lead chat ------------------------------------------------------------------ */

function chatView() {
  const overview = app.data.overview;
  const chat = app.data.chat;
  const name = overview ? overview.lead.name : "Lead";
  const next = overview ? overview.next_decision : null;
  const head = h(
    "header",
    { class: "chat-head" },
    avatar(name, "lead large"),
    h("div", { class: "chat-head-text" }, h("h1", { id: "view-title" }, name), h("p", { class: "muted" }, "Lead. Plans and hands out work, never touches your mail or files himself.")),
    next
      ? h("button", { class: "btn primary", type: "button", "data-key": "next-decision", onclick: (e) => openTask(next, e.currentTarget) }, icon("clock"), "Next decision")
      : overview
        ? h("p", { class: "nothing-waiting" }, icon("check"), "Nothing is waiting on you")
        : null
  );
  const section = h("section", { class: "chat", "aria-labelledby": "view-title" }, head);
  if (!chat) {
    section.append(h("p", { class: "muted chat-loading" }, "Loading..."));
    return section;
  }
  const thread = h("div", { class: "thread", "data-scroll": "thread", tabindex: "0", "aria-label": `Conversation with ${name}` });
  if (overview && overview.demo) thread.append(h("p", { class: "banner demo" }, icon("info"), "Demo mode: a sample conversation and made-up tasks from a temporary folder. Decisions are kept there and removed when the page stops."));
  if (chat.problem) thread.append(h("p", { class: "banner error" }, `The chat file could not be read: ${chat.problem}`));
  if (chat.unreadable_lines) thread.append(h("p", { class: "banner", role: "status" }, `${plural(chat.unreadable_lines, "chat line")} could not be read and ${chat.unreadable_lines === 1 ? "is" : "are"} left out.`));
  if (!chat.available) thread.append(emptyChat(name, chat.waiting));
  else if (!chat.messages.length) thread.append(h("p", { class: "muted empty-thread" }, `No messages with ${name} yet.`));
  else thread.append(h("ol", { class: "messages" }, chat.messages.map((m, i) => messageView(m, i, name))));
  section.append(thread, composer(name, chat.available));
  return section;
}

function emptyChat(name, waiting) {
  const box = h(
    "div",
    { class: "empty-chat" },
    avatar(name, "lead large"),
    h("h2", null, `${name} is not here yet`),
    h("p", null, "Chat arrives with the lead stage. Until then, tasks are started with ", h("code", { class: "mono" }, "back-office run"), " and show on the Board.")
  );
  if (!waiting.length) return box;
  return h(
    "div",
    null,
    box,
    h("h2", { class: "label waiting-label" }, "Waiting on you"),
    h("ul", { class: "approval-list" }, waiting.map((a) => h("li", null, approvalCard(a))))
  );
}

function messageView(message, index, leadName) {
  const mine = message.role === "captain";
  const who = mine ? "You" : leadName;
  const bubble = h(
    "div",
    { class: "bubble" },
    h("p", { class: "sr-only" }, `${who} said:`),
    h("p", { class: "bubble-text" }, message.text)
  );
  const parts = [bubble];
  if (message.dispatches.length) parts.push(h("ul", { class: "chips dispatches", "aria-label": "Jobs handed out" }, message.dispatches.map(dispatchChip)));
  if (message.approval) parts.push(approvalCard(message.approval));
  parts.push(h("time", { class: "msg-time", datetime: message.timestamp, title: absolute(message.timestamp) }, stamp(message.timestamp)));
  return h(
    "li",
    { class: mine ? "message mine" : "message theirs" },
    mine ? null : avatar(leadName, "lead"),
    h("div", { class: "message-body" }, parts)
  );
}

function dispatchChip(d) {
  let state = ["ring", "running", "running"];
  if (!d.task_exists) state = ["info", "missing", "task not found"];
  else if (d.status === "done" || d.status === "needs_you") state = ["check", "done", "done"];
  else if (d.status === "failed") state = ["cross", "failed", "failed"];
  return h(
    "li",
    { class: `chip dispatch ${state[1]}`, title: `${d.display_name}: ${d.label} (${state[2]})` },
    icon(state[0]),
    h("span", null, `Sent ${d.display_name}: ${d.label}`),
    h("span", { class: "sr-only" }, ` (${state[2]})`)
  );
}

/** The inline "Needs your OK" card, with Allow and Deny wired to the decision endpoint. */
function approvalCard(approval) {
  if (!approval.readable) {
    return h("div", { class: "approval broken" }, h("p", null, h("strong", null, "A task that needs you cannot be shown. "), approval.problem), mono(approval.task_id));
  }
  const card = approval.card;
  const decided = card.decision;
  const head = h(
    "div",
    { class: "approval-head" },
    decided ? pill(decided.choice === "approve" ? "done" : "failed", DECISION_WORD[decided.choice]) : h("span", { class: "pill needs_you" }, icon("clock"), "Needs your OK"),
    h("span", { class: "approval-who" }, `${card.agent_display} proposes`)
  );
  const body = [
    head,
    h("h2", { class: "approval-title" }, card.title),
    card.summary ? h("p", { class: "approval-summary" }, card.summary) : null,
  ];
  if (decided) {
    body.push(h("p", { class: "muted approval-note" }, `${DECISION_WORD[decided.choice]} ${absolute(decided.timestamp)}. Only your decision was recorded, and it cannot be edited.`));
  } else {
    body.push(
      h(
        "ul",
        { class: "outcomes" },
        h("li", null, icon("check"), "Allow records your OK with the time. Deny records your no."),
        h("li", null, icon("cross"), "Nothing is sent, deleted, or changed by this page.")
      ),
      decisionButtons(card, approval.decision_block, `inline-${card.id}`)
    );
  }
  body.push(h("a", { class: "text-link", href: taskHash(card.id), "data-key": `inline-open-${card.id}` }, "See evidence and steps", icon("arrow")));
  return h("article", { class: decided ? "approval decided" : "approval", "aria-label": `Needs your OK: ${card.title}` }, body);
}

function decisionButtons(card, blocked, keyPrefix) {
  const busy = app.deciding.has(card.id);
  const disabled = Boolean(blocked) || busy;
  const error = app.decisionErrors[card.id];
  const button = (choice, text, primary) =>
    h("button", { class: primary ? "btn primary" : "btn", type: "button", disabled, "data-key": `${keyPrefix}-${choice}`, onclick: () => decide(card, choice) }, icon(choice === "approve" ? "check" : "cross"), text);
  return h(
    "div",
    { class: "decision-actions", "aria-busy": busy ? "true" : null },
    blocked ? h("p", { class: "form-error", role: "alert" }, blocked) : null,
    h("div", { class: "actions" }, button("approve", "Allow", true), button("reject", "Deny", false)),
    error ? h("p", { class: "form-error", role: "alert" }, error) : null
  );
}

function composer(name, available) {
  const note = available ? "This is a sample conversation. Sending arrives with the lead stage." : "Chat arrives with the lead stage.";
  return h(
    "div",
    { class: "composer" },
    h("label", { class: "sr-only", for: "composer-input" }, `Message ${name}`),
    h("textarea", { id: "composer-input", rows: "1", placeholder: `Give ${name} a job or ask a question`, disabled: true, "aria-describedby": "composer-note" }),
    h("p", { class: "composer-note", id: "composer-note" }, icon("info"), note)
  );
}

/* ---- the side column ---------------------------------------------------------------- */

function renderSide() {
  const side = $("side");
  const wanted = app.view === "lead" || app.view === "subagents";
  side.hidden = !wanted;
  if (!wanted) {
    side.replaceChildren();
    return;
  }
  keepFocus(side, () => {
    side.replaceChildren(app.view === "lead" ? activityPanel() : subagentFacts());
  });
}

function stepIcon(state) {
  return { done: icon("check"), waiting: icon("ring"), failed: icon("cross") }[state] || icon("ring");
}

const STEP_WORD = { done: "done", waiting: "waiting", failed: "failed" };

function activityPanel() {
  const activity = app.data.activity;
  const parts = [h("h2", { class: "side-title", id: "side-title" }, "Activity")];
  if (!activity) return h("section", { "aria-labelledby": "side-title" }, parts, h("p", { class: "muted" }, "Loading..."));
  if (activity.request_id) {
    parts.push(
      h(
        "section",
        { class: "side-section", "aria-labelledby": "ran-title" },
        h("h3", { class: "label", id: "ran-title" }, "How request ", h("span", { class: "mono id-inline" }, activity.request_id), " ran"),
        h(
          "ol",
          { class: "run-steps" },
          activity.steps.map((s) =>
            h(
              "li",
              { class: `run-step ${s.state}` },
              stepIcon(s.state),
              h(
                "span",
                { class: "run-step-text" },
                h("span", { class: "run-step-label" }, s.label),
                h("span", { class: "run-step-detail" }, s.detail || STEP_WORD[s.state])
              )
            )
          )
        )
      )
    );
  } else {
    parts.push(h("section", { class: "side-section" }, label("Latest request"), h("p", { class: "muted" }, "No request has run yet. The steps of the newest one show here.")));
  }
  parts.push(
    h(
      "section",
      { class: "side-section", "aria-labelledby": "guard-title" },
      h("h3", { class: "label", id: "guard-title" }, "Guardrails"),
      h("ul", { class: "chips" }, activity.guardrails.map((g) => h("li", { class: g.startsWith("Logged under") ? "chip mono-chip" : "chip" }, g)))
    ),
    h("p", { class: "closing" }, icon("lock"), "Subagents can only read. Anything that changes something waits for you.")
  );
  return h("section", { "aria-labelledby": "side-title" }, parts);
}

function subagentFacts() {
  const page = app.data.subagent;
  const parts = [h("h2", { class: "side-title", id: "side-title" }, "About this subagent")];
  if (!page || page.missing) return h("section", { "aria-labelledby": "side-title" }, parts, page ? null : h("p", { class: "muted" }, "Loading..."));
  const access = page.read_only === null ? "Not recorded" : page.read_only ? "Read only" : "Can write";
  parts.push(
    h(
      "dl",
      { class: "tiles" },
      tile("Model", page.model || "not recorded", Boolean(page.model)),
      tile("Step limit", String(page.max_steps)),
      tile("Access", access)
    ),
    h(
      "section",
      { class: "side-section", "aria-labelledby": "tools-title" },
      h("h3", { class: "label", id: "tools-title" }, "Allowed tools"),
      page.allowed_tools.length
        ? h(
            "table",
            { class: "table" },
            h("thead", null, h("tr", null, h("th", { scope: "col" }, "Tool"), h("th", { scope: "col" }, "Access"))),
            h(
              "tbody",
              null,
              page.allowed_tools.map((t) =>
                h(
                  "tr",
                  null,
                  h("td", { class: "mono" }, t.name),
                  h("td", null, t.read_only ? h("span", { class: "access read" }, icon("eye"), "Read") : h("span", { class: "access write" }, icon("lock"), "Write, needs your OK"))
                )
              )
            )
          )
        : h("p", { class: "muted" }, "Not recorded for this task. Tasks store their tools from now on.")
    ),
    h(
      "section",
      { class: "side-section", "aria-labelledby": "runs-title" },
      h("h3", { class: "label", id: "runs-title" }, "Recent runs"),
      h(
        "table",
        { class: "table runs" },
        h("thead", null, h("tr", null, h("th", { scope: "col" }, "Time"), h("th", { scope: "col" }, "Title and request"), h("th", { scope: "col" }, "Status"))),
        h(
          "tbody",
          null,
          page.recent_runs.map((run) =>
            h(
              "tr",
              null,
              h("td", { class: "nowrap run-time" }, h("time", { datetime: run.created_at, title: absolute(run.created_at) }, shortStamp(run.created_at))),
              h(
                "td",
                { class: "run-title" },
                h("a", { class: "table-link", href: taskHash(run.id), "data-key": `run-${run.id}` }, h("span", { class: "clamp" }, run.title)),
                h("span", { class: "mono run-request" }, run.request_id || "no request id")
              ),
              h("td", { class: "run-status" }, run.decision ? pill(run.decision === "approve" ? "done" : "failed", DECISION_WORD[run.decision]) : pill(run.status))
            )
          )
        )
      )
    ),
    h("section", { class: "side-section", "aria-labelledby": "limits-title" }, h("h3", { class: "label", id: "limits-title" }, "Limits"), h("ul", { class: "chips" }, page.limits.map((l) => h("li", { class: "chip" }, l))))
  );
  return h("section", { "aria-labelledby": "side-title" }, parts);
}

function tile(name, value, isMono) {
  return h("div", { class: "tile" }, h("dt", null, name), h("dd", { class: isMono ? "mono" : null }, value));
}

/* ---- the subagent page -------------------------------------------------------------- */

function subagentView() {
  const page = app.data.subagent;
  const overview = app.data.overview;
  const leadName = overview ? overview.lead.name : "the lead";
  if (!page) return h("section", null, h("h1", { id: "view-title" }, "Subagent"), h("p", { class: "muted" }, "Loading..."));
  if (page.missing) {
    return h(
      "section",
      { class: "placeholder" },
      h("h1", { id: "view-title" }, "No such subagent"),
      h("p", null, "No task record names this subagent."),
      h("a", { class: "text-link", href: "#/lead" }, `Back to ${leadName}`, icon("arrow"))
    );
  }
  const latest = page.latest;
  const card = latest.card;
  const status =
    page.state === "waiting"
      ? h("span", { class: "pill needs_you" }, icon("clock"), `${page.waiting} waiting on you`)
      : pill({ working: "running", done: "done", failed: "failed" }[page.state] || "idle", { working: "Working", done: "Done", failed: "Failed", idle: "Idle" }[page.state]);
  const stepText = card.status === "running" ? `Step ${card.step} of ${card.max_steps}` : plural(card.step, "step");
  const head = h(
    "header",
    { class: "sub-head" },
    avatar(page.display_name, "sub large"),
    h(
      "div",
      { class: "sub-head-text" },
      h("h1", { id: "view-title" }, `${page.display_name} subagent`),
      h("p", { class: "muted" }, `Ran ${plural(page.runs, "task")}. Latest started `, timeAgo(card.created_at), "."),
      h("p", { class: "sub-status" }, status, h("span", { class: "muted" }, stepText))
    )
  );
  const work = h("div", { class: "work", "data-scroll": "work" }, briefCard(latest.brief, card, leadName), workSection(latest), resultSection(page, latest));
  const bar = h(
    "div",
    { class: "readonly-bar" },
    icon("eye"),
    h("p", null, `This is a read-only view of ${page.display_name}'s work. You only talk to ${leadName}.`),
    h("a", { class: "btn", href: "#/lead", "data-key": "to-lead" }, `Go to ${leadName}'s chat`, icon("arrow"))
  );
  return h("section", { class: "subagent-page", "aria-labelledby": "view-title" }, head, work, bar);
}

function briefCard(brief, card, leadName) {
  if (!brief) {
    return h(
      "section",
      { class: "brief", "aria-labelledby": "brief-title" },
      h("h2", { class: "label", id: "brief-title" }, "Brief"),
      h("p", { class: "brief-goal" }, card.title),
      h("p", { class: "muted" }, "This task was created before briefs were recorded, so only its title is known.")
    );
  }
  const from = brief.written_by === "lead" ? `Brief from ${leadName}` : "Brief from you";
  const row = (name, value) => h("div", { class: "brief-row" }, h("dt", null, name), h("dd", null, value));
  return h(
    "section",
    { class: "brief", "aria-labelledby": "brief-title" },
    h("h2", { class: "label", id: "brief-title" }, from),
    h(
      "dl",
      { class: "brief-list" },
      row("Goal", h("span", { class: "brief-goal" }, brief.goal)),
      row("Ids", brief.ids.length ? h("ul", { class: "chips" }, brief.ids.map((id) => h("li", { class: "chip mono-chip" }, id))) : h("span", { class: "muted" }, "none")),
      row("Allowed tools", h("ul", { class: "chips" }, brief.allowed_tools.map((t) => h("li", { class: "chip mono-chip" }, t)))),
      row("Done when", brief.done_criteria),
      row("This run", h("span", { class: "run-ids" }, h("span", { class: "mono" }, `task ${card.id}`), card.request_id ? h("span", { class: "mono" }, `request ${card.request_id}`) : null))
    )
  );
}

function workSection(latest) {
  const calls = latest.tool_calls;
  return h(
    "section",
    { class: "work-section", "aria-labelledby": "calls-title" },
    h("h2", { class: "label", id: "calls-title" }, "Tool calls"),
    calls.length
      ? h(
          "ol",
          { class: "chips tool-calls" },
          calls.map((call) => {
            const ok = call.status === "ok";
            return h("li", { class: `chip tool-chip ${ok ? "ok" : "bad"}` }, icon(ok ? "check" : "cross"), mono(call.label), ok ? null : h("span", null, call.status || "unreadable"));
          })
        )
      : h("p", { class: "muted" }, latest.card.status === "running" ? "No tool call yet." : "No tool calls were logged.")
  );
}

function resultSection(page, latest) {
  const parts = [h("h2", { class: "label", id: "result-title" }, "Result")];
  const result = latest.result;
  if (!result) {
    parts.push(h("p", { class: "muted" }, "Still working. The result shows here when the done check passes."));
  } else {
    const evidence = result.evidence;
    parts.push(
      h(
        "div",
        { class: "message theirs result" },
        avatar(page.display_name, "sub"),
        h(
          "div",
          { class: "message-body" },
          h(
            "div",
            { class: "bubble" },
            h("p", { class: result.summary ? "bubble-text" : "bubble-text muted" }, result.summary || result.summary_note || "No summary."),
            evidence
              ? h("blockquote", { class: "evidence-quote" }, h("p", null, `“${evidence.quote}”`), h("footer", { class: "mono small" }, evidence.source ? `from ${evidence.source}` : "source not recorded"))
              : null
          )
        )
      )
    );
  }
  const chips = [];
  if (latest.done_check === "passed") chips.push(h("li", { class: "chip ok" }, icon("check"), "Done check passed"));
  else if (latest.done_check === "rejected") chips.push(h("li", { class: "chip bad" }, icon("cross"), "Done check rejected"));
  if (latest.card.request_id) chips.push(h("li", { class: "chip mono-chip" }, `Request ${latest.card.request_id}`));
  if (chips.length) parts.push(h("ul", { class: "chips" }, chips));
  return h("section", { class: "work-section", "aria-labelledby": "result-title" }, parts);
}

/* ---- the board ---------------------------------------------------------------------- */

function problemBanner(overview) {
  const lines = [];
  for (const task of overview.unreadable_tasks) lines.push(`Task ${task.id} is unreadable: ${task.problem}`);
  if (overview.unreadable_log_lines) lines.push(`${plural(overview.unreadable_log_lines, "unreadable line")} in the step log.`);
  if (overview.unreadable_decision_lines) lines.push(`${plural(overview.unreadable_decision_lines, "unreadable line")} in the decisions file.`);
  if (!lines.length) return null;
  return h("div", { class: "banner", role: "status" }, h("p", null, "Some records could not be read. They are shown as unreadable and nothing else is affected."), h("ul", null, lines.map((line) => h("li", null, line))));
}

function viewHead(title, note) {
  return h("div", { class: "view-head" }, h("h1", { id: "view-title" }, title), note ? h("span", { class: "muted" }, note) : null);
}

function boardView() {
  const overview = app.data.overview;
  if (!overview) return [viewHead("Board"), h("p", { class: "muted" }, "Loading...")];
  const out = [viewHead("Board", "Updates every 2 seconds")];
  if (overview.demo) out.push(h("p", { class: "banner demo" }, icon("info"), "Demo mode: made-up sample data from a temporary folder. Decisions are kept there and removed when the page stops."));
  const problems = problemBanner(overview);
  if (problems) out.push(problems);
  out.push(h("div", { class: "board" }, overview.columns.map(columnView)));
  return out;
}

function columnView(column) {
  const empty = EMPTY_COLUMN[column.key] || "Nothing here.";
  return h(
    "section",
    { class: `column ${column.status}`, "aria-labelledby": `col-${column.key}` },
    h(
      "div",
      { class: "column-head" },
      icon(STATUS_ICON[column.status] || "ring"),
      h("h2", { id: `col-${column.key}` }, column.label),
      h("span", { class: "column-count", "aria-label": plural(column.total, "task") }, String(column.total))
    ),
    column.cards.length ? h("ul", { class: "cards" }, column.cards.map((card) => h("li", null, cardView(card)))) : h("p", { class: "empty" }, empty),
    column.total > column.cards.length ? h("p", { class: "more" }, `Showing the newest ${column.cards.length} of ${column.total}.`) : null
  );
}

function cardView(card) {
  const open = app.openId === card.id;
  let foot = null;
  if (card.status === "running") foot = progress(card.step, card.max_steps);
  else foot = h("span", { class: card.summary ? "card-summary" : "card-summary note" }, card.summary || card.summary_note || "");
  let state = null;
  if (card.decision) state = pill(card.decision.choice === "approve" ? "done" : "failed", DECISION_WORD[card.decision.choice]);
  else if (card.status === "needs_you") state = waitingPill();
  return h(
    "button",
    { class: "card", type: "button", "aria-expanded": String(open), "data-key": `card-${card.id}`, onclick: (e) => openTask(card.id, e.currentTarget) },
    h("span", { class: "card-title" }, card.title),
    h("span", { class: "card-meta" }, h("span", { class: "card-agent" }, card.agent_display), mono(card.id, { title: card.id })),
    foot,
    state
  );
}

/* ---- logs --------------------------------------------------------------------------- */

function logsView() {
  const out = [viewHead("Logs", "Newest first, from logs/steps.jsonl")];
  const logs = app.data.logs;
  if (!logs) return [...out, h("p", { class: "muted" }, "Loading...")];
  if (logs.unreadable_total) out.push(h("p", { class: "banner", role: "status" }, `${plural(logs.unreadable_total, "unreadable line")} ${logs.unreadable_total === 1 ? "is" : "are"} marked Unreadable below. The other lines are not affected.`));
  if (!logs.entries.length) return [...out, h("p", { class: "empty box" }, "The step log is empty.")];
  out.push(
    h(
      "ul",
      { class: "log-list", "aria-label": "Step log" },
      h("li", { class: "log-row head", "aria-hidden": "true" }, h("span", { class: "time" }, "Time"), h("span", { class: "task" }, "Task"), h("span", { class: "step" }, "Step"), h("span", { class: "type" }, "Type"), h("span", { class: "status" }, "Status"), h("span", { class: "gist" }, "What happened")),
      logs.entries.map(logRow)
    )
  );
  return out;
}

function logRow(entry) {
  const bad = entry.problem !== null;
  let task = h("span", { class: "muted task" }, "task unknown");
  if (entry.task_exists) {
    task = h("a", { class: "table-link mono task", href: taskHash(entry.task_id), "data-key": `log-${entry.line_no}`, title: entry.task_id }, entry.task_id);
  } else if (entry.task_id) {
    task = h("span", { class: "mono task", title: entry.task_id }, entry.task_id);
  }
  return h(
    "li",
    { class: bad ? "log-row bad" : "log-row" },
    h("span", { class: "time mono", title: absolute(entry.timestamp) }, bad ? `line ${entry.line_no}` : stamp(entry.timestamp, true)),
    task,
    h("span", { class: "mono step" }, bad ? "" : String(entry.step)),
    h("span", { class: "type" }, bad ? "" : STEP_TYPE_LABEL[entry.step_type] || entry.step_type),
    bad ? h("span", { class: "pill unreadable" }, icon("cross"), "Unreadable") : logStatus(entry.status),
    h("span", { class: "gist mono", title: bad ? entry.problem : null }, bad ? `${entry.problem}: ${entry.gist}` : entry.gist)
  );
}

function logStatus(status) {
  const map = { ok: ["check", "done"], error: ["cross", "failed"], rejected: ["cross", "failed"], failed: ["cross", "failed"] };
  const [name, tone] = map[status] || ["ring", "running"];
  return h("span", { class: `pill small ${tone}` }, icon(name), status);
}

/* ---- the detail panel --------------------------------------------------------------- */

function narrow() {
  return window.matchMedia("(max-width: 1100px)").matches;
}

function renderPanel() {
  const panel = $("panel");
  const opening = app.panelId !== app.openId;
  app.panelId = app.openId;
  app.panelNeedsRender = false;
  for (const id of ["rail", "main", "side"]) {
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

function closeButton() {
  return h("button", { class: "icon-btn", type: "button", "aria-label": "Close details", title: "Close (Esc)", "data-key": "panel-close", onclick: closePanel }, icon("close"));
}

function simplePanel(title, id, message) {
  return [
    h("div", { class: "panel-head" }, h("div", { class: "panel-head-text" }, h("h2", { class: "panel-title", id: "panel-title", tabindex: "-1" }, title), id ? h("p", { class: "panel-ids mono" }, id) : null), closeButton()),
    message ? h("div", { class: "panel-body" }, h("p", { class: "banner error" }, message)) : null,
  ];
}

function panelContent() {
  const detail = app.data.detail;
  if (!detail) return simplePanel("Loading...");
  if (detail.missing) return simplePanel("Task not found", detail.id, detail.problem);
  if (!detail.readable) return simplePanel("Unreadable task", detail.id, `This task's record cannot be read: ${detail.problem}`);
  const card = detail.card;
  let state = pill(card.status);
  if (card.decision) state = pill(card.decision.choice === "approve" ? "done" : "failed", DECISION_WORD[card.decision.choice]);
  else if (card.status === "needs_you") state = waitingPill();
  const head = h(
    "div",
    { class: "panel-head" },
    h(
      "div",
      { class: "panel-head-text" },
      h("h2", { class: "panel-title", id: "panel-title", tabindex: "-1" }, card.title),
      h("div", { class: "panel-meta" }, state),
      h(
        "dl",
        { class: "panel-ids" },
        h("div", null, h("dt", null, "Request"), h("dd", { class: "mono" }, card.request_id || "none yet")),
        h("div", null, h("dt", null, "Task"), h("dd", { class: "mono" }, card.id))
      )
    ),
    closeButton()
  );
  const steps = card.status === "running" ? `Step ${card.step} of ${card.max_steps}` : `${card.step} of ${card.max_steps} steps`;
  const body = h(
    "div",
    { class: "panel-body" },
    h("dl", { class: "tiles" }, tile("Subagent", card.agent_display), tile("Model", card.model || "not recorded", Boolean(card.model)), tile("Steps and time", `${steps}, ${span(card.created_at, card.finished_at)}`))
  );
  const decision = decisionSection(detail);
  if (decision) body.append(decision);
  body.append(summarySection(detail), evidenceSection(detail), timelineSection(detail), h("p", { class: "panel-foot" }, h("a", { class: "text-link", href: "#/logs", "data-key": "panel-logs" }, "Open the full logs", icon("arrow"))));
  return [head, body];
}

function decisionSection(detail) {
  const card = detail.card;
  if (card.status !== "needs_you") return null;
  if (card.decision) {
    const word = DECISION_WORD[card.decision.choice];
    return h(
      "section",
      { class: "decision recorded", "aria-label": "Your decision", tabindex: "-1" },
      h("p", null, h("strong", null, `${word}.`), ` Recorded ${absolute(card.decision.timestamp)}.`),
      h("p", { class: "muted" }, "Only your decision was recorded. Nothing was done because of it, and it cannot be edited.")
    );
  }
  return h(
    "section",
    { class: "decision", "aria-label": "Your decision" },
    h("p", null, h("strong", null, "This needs your OK.")),
    decisionButtons(card, detail.decision_block, "decide"),
    h("p", { class: "muted small-print" }, NO_OK_NEEDED)
  );
}

function summarySection(detail) {
  const card = detail.card;
  const parts = [h("h3", { class: "label" }, "Summary"), h("p", { class: card.summary ? "prose" : "prose muted" }, card.summary || card.summary_note || "")];
  if (detail.failure_reason) parts.push(h("p", { class: "muted" }, `Failure reason: ${detail.failure_reason}`));
  if (detail.details) parts.push(h("h3", { class: "label" }, "Details"), h("p", { class: "prose" }, detail.details));
  if (detail.result_problem) parts.push(h("p", { class: "banner error" }, `result.md could not be read: ${detail.result_problem}`));
  return h("section", { class: "panel-section" }, parts);
}

function evidenceSection(detail) {
  const head = h("h3", { class: "label" }, "Evidence");
  if (detail.card.status === "running") return h("section", { class: "panel-section" }, head, h("p", { class: "muted" }, "No evidence yet. The subagent is still working."));
  return h(
    "section",
    { class: "panel-section" },
    head,
    detail.evidence.length
      ? h("ul", { class: "evidence" }, detail.evidence.map((item) => h("li", null, h("p", { class: "quote" }, `“${item.quote}”`), h("span", { class: "mono muted small" }, item.source ? `from ${item.source}` : "source not recorded"))))
      : h("p", { class: "muted" }, "No evidence quotes were recorded.")
  );
}

function timelineSection(detail) {
  const steps = detail.timeline;
  const head = h("h3", { class: "label" }, `Timeline (${detail.timeline_total} ${detail.timeline_total === 1 ? "entry" : "entries"})`);
  if (!steps.length) return h("section", { class: "panel-section" }, head, h("p", { class: "muted" }, "No steps were logged for this task."));
  const note = detail.timeline_total > steps.length ? h("p", { class: "muted" }, `Showing the latest ${steps.length}.`) : null;
  return h("section", { class: "panel-section" }, head, note, h("ol", { class: "timeline", "aria-label": "Steps" }, steps.map(timelineStep)));
}

function timelineStep(step) {
  if (!step.readable) {
    return h(
      "li",
      { class: "unreadable" },
      h("div", { class: "step-head" }, h("span", { class: "step-type" }, `Line ${step.line_no}`), h("span", { class: "pill small unreadable" }, icon("cross"), "Unreadable")),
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
      logStatus(step.status),
      h("span", { class: "step-time", title: absolute(step.timestamp) }, `${stamp(step.timestamp, true)} - ${duration(step.duration_ms)}`)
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

/* ---- decisions ---------------------------------------------------------------------- */

async function decide(card, choice) {
  app.deciding.add(card.id);
  delete app.decisionErrors[card.id];
  rerenderEverything();
  try {
    const response = await fetch(`/api/tasks/${encodeURIComponent(card.id)}/decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ choice, request_id: card.request_id }),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) app.decisionErrors[card.id] = body.error || `the decision was not recorded (${response.status})`;
  } catch (error) {
    app.decisionErrors[card.id] = `the decision was not recorded: ${error.message}`;
  }
  app.deciding.delete(card.id);
  rerenderEverything();
  await refresh();
  // The buttons are gone once a decision is recorded, so keep keyboard focus nearby.
  if (document.activeElement === document.body || !document.activeElement) {
    const recorded = document.querySelector(".decision.recorded") || document.querySelector(`[data-key="inline-open-${CSS.escape(card.id)}"]`);
    if (recorded) recorded.focus();
  }
}

function rerenderEverything() {
  app.changed = { overview: true, chat: true, subagent: true, logs: true, activity: true };
  app.panelNeedsRender = true;
  render();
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
  const before = `${app.view}/${app.name}`;
  readRoute();
  if (`${app.view}/${app.name}` !== before) window.scrollTo(0, 0);
  app.renderedRoute = null;
  app.panelNeedsRender = true;
  app.railNeedsRender = true;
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

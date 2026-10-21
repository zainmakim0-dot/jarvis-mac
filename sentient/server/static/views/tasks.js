// Tasks: what the agent wants your approval for, what it is doing now, and what it finished.
import { h, clear, icon, get, post, md, toast, toastError, ago, duration, plural, humanKey, emptyState, unavailableNote,
  skeleton, button, busy, kindTile, badge, ApiError, nowS } from "../lib.js";
import { refreshStatus, shot, openSheet, closeSheet } from "../ui.js";

const ACTIVE = new Set(["queued", "running", "approved"]);
const STATUS = {
  draft: ["Draft", "neutral"], queued: ["Queued", "neutral"], running: ["Running", "info"], approved: ["Resuming", "info"],
  awaiting_approval: ["Waiting for you", "accent"], done: ["Done", "ok"], failed: ["Failed", "bad"],
  cancelled: ["Cancelled", "neutral"], rejected: ["Rejected", "neutral"],
};
const TASK_TILE = { cancel_subscription: "subscription", book_travel: "travel", expense_report: "expense", fill_form: "task", custom: "open", desktop: "screenshot" };

export function describeAction(a, el) {
  if (!a || typeof a !== "object") return "Continue";
  const verb = a.action || a.type || a.name || a.kind || "";
  const target = el?.name || el?.label || el?.text || el?.value || a.label || a.target || (a.ref != null ? `element ${a.ref}` : "");
  const q = (s) => (s ? `“${String(s).slice(0, 90)}”` : "");
  switch (verb) {
    case "click": case "press_button": case "AXPress": return `Click ${q(target) || "a button"}`;
    case "type": case "set_value": return `Type ${q(a.text ?? a.value)}${target ? ` into ${q(target)}` : ""}`;
    case "select": return `Choose ${q(a.option ?? a.value)}${target ? ` in ${q(target)}` : ""}`;
    case "check": return `Tick ${q(target) || "a checkbox"}`;
    case "goto": return `Go to ${a.url || "a page"}`;
    case "press": return `Press ${a.key || "a key"}${target ? ` in ${q(target)}` : ""}`;
    case "scroll": return `Scroll ${a.dir || a.direction || "down"}`;
    case "wait": return `Wait ${a.s ?? a.seconds ?? 1}s`;
    case "extract": return `Note: ${a.note || "read the page"}`;
    case "ask_user": return `Ask you: ${a.question || ""}`;
    case "done": return `Finish: ${a.summary || "done"}`;
    case "user_decision": return a.approved ? `You approved${a.of === "report" ? " the report" : ""}${a.note ? `: “${a.note}”` : ""}` : `You rejected it${a.note ? `: “${a.note}”` : ""}`;
    case "user_answer": return `You answered: “${String(a.text || "").slice(0, 120)}”`;
    case "invalid": return "Couldn't read the model's reply";
    case "fail": return `Stop: ${a.reason || "couldn't continue"}`;
    default: return verb ? `${humanKey(verb)} ${q(target)}`.trim() : "Continue";
  }
}

let poll = null;
let rootEl = null;
const nodes = new Map(); // task id → {el, updated, status, steps}

export async function render(root, ctx) {
  rootEl = root;
  nodes.clear();
  const newBtn = button("New task", { kind: "primary", ico: "plus", onclick: () => newTaskSheet() });
  root.append(
    h("header.view-head", h("div", h("h1", "Tasks"), h("p.view-sub", "Sentient prepares and navigates. Anything that submits, pays, books, sends or deletes waits here for you.")), h("div.view-actions", newBtn)),
    h("section#approvals.task-section", { hidden: true }, h("div.section-head", h("h2", "Waiting for you")), h("div.approval-list")),
    h("section#active.task-section", { hidden: true }, h("div.section-head", h("h2", "In progress")), h("div.active-list")),
    h("section#finished.task-section", h("div.section-head", h("h2", "Finished")), h("ul.group-list.finished-list", h("li", skeleton(3)))),
  );
  if (ctx.opts?.newTask) newTaskSheet(ctx.opts.newTask);
  await tick(true);
  poll = setInterval(() => { if (!document.hidden) tick(); }, 1500);
  return () => { clearInterval(poll); poll = null; rootEl = null; nodes.clear(); };
}

let ticking = false;
let lastSlowTick = 0;
async function tick(first = false) {
  if (ticking || !rootEl) return;
  ticking = true;
  try {
    const anyActive = [...nodes.values()].some((n) => ACTIVE.has(n.status) || n.status === "awaiting_approval");
    // When nothing is moving, poll the list every ~6s instead of every 1.5s.
    if (!first && !anyActive && Date.now() - lastSlowTick < 6000) return;
    lastSlowTick = Date.now();
    const { tasks } = await get("/api/tasks?limit=80");
    if (!rootEl) return;
    reconcile(tasks, first);
  } catch (e) {
    if (first && rootEl) {
      const fin = rootEl.querySelector(".finished-list");
      clear(fin).append(h("li.unavail", unavailableNote(e, "Tasks")));
    }
  } finally { ticking = false; }
}

function reconcile(tasks, first) {
  const appr = tasks.filter((t) => t.status === "awaiting_approval");
  const act = tasks.filter((t) => ACTIVE.has(t.status));
  const fin = tasks.filter((t) => !ACTIVE.has(t.status) && t.status !== "awaiting_approval");
  const seen = new Set(tasks.map((t) => t.id));
  for (const [id, n] of nodes) if (!seen.has(id)) { n.el.remove(); nodes.delete(id); }

  place(rootEl.querySelector("#approvals"), rootEl.querySelector(".approval-list"), appr, approvalCard);
  place(rootEl.querySelector("#active"), rootEl.querySelector(".active-list"), act, activeCard);
  const finList = rootEl.querySelector(".finished-list");
  if (first) clear(finList);
  place(rootEl.querySelector("#finished"), finList, fin, finishedRow, true);
  if (!fin.length && !finList.querySelector(".empty-li")) {
    finList.append(h("li.empty-li", emptyState({ icon: "tasks", title: tasks.length ? "Nothing finished yet" : "No tasks yet",
      body: tasks.length ? "Finished tasks and what they produced will collect here." : "Start one from a Sidekick card on Today, or press New task to have Sentient fill a form, book a hotel or cancel a subscription. You approve the final step.",
    })));
  } else if (fin.length) finList.querySelector(".empty-li")?.remove();
  rootEl.querySelector("#finished .section-head").hidden = !fin.length && !tasks.length;

  for (const t of act) refreshSteps(t);
}

function place(section, list, tasks, make, keepEmpty = false) {
  if (!keepEmpty) section.hidden = !tasks.length;
  tasks.forEach((t, i) => {
    let n = nodes.get(t.id);
    const sameSection = n && n.el.parentElement === list;
    if (!n || !sameSection || n.updated !== t.updated_at || n.status !== t.status) {
      if (n && sameSection && n.status === t.status && ACTIVE.has(t.status)) { n.updated = t.updated_at; return; } // steps refresh in place
      const keepNote = n?.el.querySelector(".approval-note")?.value;
      const el = make(t);
      if (keepNote) { const inp = el.querySelector(".approval-note"); if (inp) inp.value = keepNote; }
      if (n) n.el.replaceWith(el); else list.append(el);
      n = { el, updated: t.updated_at, status: t.status, steps: n && sameSection ? n.steps : -1 };
      nodes.set(t.id, n);
    }
    if (list.children[i] !== n.el) list.insertBefore(n.el, list.children[i] || null);
  });
}

// ------------------------------------------------------------------ approvals

function approvalCard(t) {
  const p = t.pending || {};
  const isQuestion = p.type === "question" || (p.action && (p.action.action || p.action.type) === "ask_user");
  const card = h("article.approval", { dataset: { id: t.id } });
  const head = h("header.approval-head", kindTile(TASK_TILE[t.kind] || "task"),
    h("div", h("h3", t.title), h("p.muted", `Paused ${ago(t.updated_at)}`)), badge(isQuestion ? "Question for you" : "Needs approval", "accent"));
  card.append(head);
  if (isQuestion) {
    const question = p.question || p.action?.question || p.reason || "Sentient needs more information to continue.";
    const answer = h("textarea.approval-note.answer-box", { rows: 3, placeholder: "Your answer", "aria-label": "Your answer" });
    const sendBtn = button("Send answer", { kind: "primary", ico: "send" });
    sendBtn.addEventListener("click", () => busy(sendBtn, async () => {
      if (!answer.value.trim()) { answer.focus(); toast("Type an answer first", { kind: "error" }); return; }
      await decide(t, true, answer.value.trim(), "Answer sent; Sentient is continuing.");
    }));
    const cancelBtn = button("Cancel task", { kind: "quiet" });
    cancelBtn.addEventListener("click", () => busy(cancelBtn, () => cancelTask(t)));
    card.append(h("div.approval-body", h("div.approval-what", h("p.approval-q", question)),
      p.screenshot_url ? shot(p.screenshot_url, `Task #${t.id} when it asked`, "approval-shot") : null),
    h("div.approval-form", answer, h("div.approval-buttons", cancelBtn, sendBtn)));
    return card;
  }
  if (p.type === "report" || p.type === "review") {
    const files = (t.artifacts || []).filter((a) => a.url);
    const reportUrl = p.report_url || files[0]?.url;
    const approveBtn = button(t.params?.submit_url ? "Approve and submit" : "Approve", { kind: "primary", ico: "check" });
    const rejectBtn = button("Reject", { kind: "danger" });
    const note = h("input.approval-note", { type: "text", placeholder: "Note (optional)", "aria-label": "Note for Sentient" });
    approveBtn.addEventListener("click", () => busy(approveBtn, () => decide(t, true, note.value.trim(), t.params?.submit_url ? "Approved. Sentient is filing the report." : "Report approved.")));
    rejectBtn.addEventListener("click", () => busy(rejectBtn, () => decide(t, false, note.value.trim(), "Rejected. Nothing was submitted.")));
    card.append(h("div.approval-body",
      h("div.approval-what", h("p.approval-label", "Sentient compiled"), h("p.approval-action", "An expense report for you to check"),
        h("p.approval-reason", icon("info"), h("span", p.reason || "Review the expense report before Sentient files it")),
        t.params?.submit_url ? h("dl.approval-facts", h("dt", "Files it at"), h("dd", t.params.submit_url)) : null),
      reportUrl ? h("a.report-link", { href: reportUrl, target: "_blank", rel: "noopener" }, icon("expense"), h("span", h("strong", "Open the report"), h("span.muted", (p.report_path || files[0]?.path || "").split("/").pop()))) : h("div.approval-noshot", icon("expense"), h("span", "The report file isn't available"))),
    h("div.approval-form", note, h("div.approval-buttons", rejectBtn, approveBtn)));
    return card;
  }
  const el = p.element || {};
  const facts = [];
  if (el.role || el.type) facts.push(["Control", [el.role, el.type].filter(Boolean).join(", ")]);
  if (el.href) facts.push(["Goes to", el.href]);
  if (el.form?.action) facts.push(["Sends to", `${(el.form.method || "").toUpperCase()} ${el.form.action}`.trim()]);
  if (p.url || p.page_url) facts.push(["Page", p.url || p.page_url]);
  const note = h("input.approval-note", { type: "text", placeholder: "Note for Sentient (optional), e.g. “use the work card”", "aria-label": "Note for Sentient" });
  const approveBtn = button("Approve", { kind: "primary", ico: "check" });
  const rejectBtn = button("Reject", { kind: "danger" });
  approveBtn.addEventListener("click", () => busy(approveBtn, () => decide(t, true, note.value.trim(), "Approved. Sentient is carrying on.")));
  rejectBtn.addEventListener("click", () => busy(rejectBtn, () => decide(t, false, note.value.trim(), "Rejected. Nothing was submitted.")));
  note.addEventListener("keydown", (e) => { if (e.key === "Enter") approveBtn.click(); });
  card.append(
    h("div.approval-body",
      h("div.approval-what",
        h("p.approval-label", "Sentient wants to"),
        h("p.approval-action", describeAction(p.action, el)),
        p.title ? h("p.muted.approval-page", `On “${p.title}”`) : null,
        p.reason ? h("p.approval-reason", icon("info"), h("span", p.reason)) : null,
        facts.length ? h("dl.approval-facts", facts.map(([k, v]) => [h("dt", k), h("dd", v)])) : null,
        t.step_count ? h("p.muted.approval-steps", `After ${plural(t.step_count, "step")}. `, h("button.link", { type: "button", onclick: () => showSteps(t) }, "See what it did")) : null),
      p.screenshot_url ? shot(p.screenshot_url, `What Sentient sees: ${describeAction(p.action, el)}`, "approval-shot") : h("div.approval-noshot", icon("screenshot"), h("span", "No screenshot for this step"))),
    h("div.approval-form", note, h("div.approval-buttons", rejectBtn, approveBtn)));
  return card;
}

async function decide(t, approved, note, msg) {
  try {
    const res = await post(`/api/tasks/${t.id}/approve`, { approved, note: note || null });
    toast(msg, { kind: "ok" });
    if (res.approve_result === "awaiting_approval" && approved) toast("It has another step for you to check.", { kind: "info" });
    refreshStatus(false);
    lastSlowTick = 0;
    await tick();
  } catch (e) { toastError(e); }
}

async function cancelTask(t) {
  try {
    await post(`/api/tasks/${t.id}/cancel`);
    toast(`Cancelled “${t.title}”`, { kind: "ok" });
    refreshStatus(false);
    lastSlowTick = 0;
    await tick();
  } catch (e) { toastError(e); }
}

// ------------------------------------------------------------------ in progress

function activeCard(t) {
  const cancelBtn = button("Stop", { small: true, kind: "quiet", ico: "stop" });
  cancelBtn.addEventListener("click", () => busy(cancelBtn, () => cancelTask(t)));
  const [label, kind] = STATUS[t.status] || [t.status, "neutral"];
  return h("article.active-task", { dataset: { id: t.id } },
    h("header.active-head", kindTile(TASK_TILE[t.kind] || "task"),
      h("div", h("h3", t.title), h("p.muted.active-sub", `Started ${ago(t.created_at)}`)),
      h("div.active-right", badge(label, kind, t.status === "running" ? "dot" : null), cancelBtn)),
    h("ol.timeline", h("li.timeline-wait", h("span.pulse"), "Starting…")));
}

async function refreshSteps(t) {
  const n = nodes.get(t.id);
  if (!n) return;
  try {
    const full = await get(`/api/tasks/${t.id}`);
    if (!nodes.get(t.id)) return;
    const steps = full.steps || [];
    if (n.steps === steps.length) return;
    n.steps = steps.length;
    const ol = n.el.querySelector(".timeline");
    clear(ol).append(...stepItems(steps, t), ACTIVE.has(full.status) ? h("li.timeline-wait", h("span.pulse"), full.status === "queued" ? "Waiting to start…" : "Working…") : null);
    const sub = n.el.querySelector(".active-sub");
    if (sub) sub.textContent = `Started ${ago(t.created_at)}, ${plural(steps.length, "step")} so far`;
  } catch { /* the next tick tries again */ }
}

function stepItems(steps, t) {
  return steps.map((s) => {
    const a = s.action && typeof s.action === "object" ? s.action : null;
    return h("li.step",
      h("span.step-n", String(s.n)),
      h("div.step-text",
        h("p.step-action", a ? describeAction(a, a.element) : "Looked at the page"),
        s.thought ? h("p.step-thought", s.thought) : null,
        s.observation ? h("p.step-obs", s.observation.length > 220 ? s.observation.slice(0, 219) + "…" : s.observation) : null),
      s.screenshot_url ? shot(s.screenshot_url, `${t.title}, step ${s.n}`, "step-shot") : null);
  });
}

async function showSteps(t) {
  const body = h("div", skeleton(5));
  openSheet({ title: t.title, sub: `Task #${t.id}`, body, wide: true });
  try {
    const full = await get(`/api/tasks/${t.id}`);
    clear(body).append(full.steps?.length ? h("ol.timeline", stepItems(full.steps, t)) : h("p.muted", "No steps recorded."));
  } catch (e) { clear(body).append(unavailableNote(e, "This task")); }
}

// ------------------------------------------------------------------ finished

function resultText(r) {
  if (!r) return "";
  if (typeof r === "string") return r;
  return r.summary || r.message || r.reason || r.error || "";
}

function finishedRow(t) {
  const [label, kind] = STATUS[t.status] || [t.status, "neutral"];
  const li = h("li.finished-row", { dataset: { id: t.id } });
  const steps = h("div.finished-steps", { hidden: true });
  const res = resultText(t.result);
  const expand = h("button.card-expand", { type: "button", "aria-expanded": "false", "aria-label": "Show steps" }, icon("chevron"));
  expand.addEventListener("click", async () => {
    const open = steps.hidden;
    steps.hidden = !open;
    li.classList.toggle("open", open);
    expand.setAttribute("aria-expanded", String(open));
    if (open && !steps.childNodes.length) {
      steps.append(skeleton(3));
      try {
        const full = await get(`/api/tasks/${t.id}`);
        clear(steps).append(full.steps?.length ? h("ol.timeline", stepItems(full.steps, t)) : h("p.muted", "No steps recorded."));
      } catch (e) { clear(steps).append(unavailableNote(e, "This task")); }
    }
  });
  li.append(
    h("div.finished-main", kindTile(TASK_TILE[t.kind] || "task", "tile-sm"),
      h("div.finished-text", h("h4", t.title),
        res ? h("p.finished-result", res.length > 180 ? res.slice(0, 179) + "…" : res) : null,
        t.artifacts?.length ? h("p.finished-files", t.artifacts.filter((a) => a.url).map((a) => h("a", { href: a.url, target: "_blank", rel: "noopener" }, icon("file"), a.label || (a.path || "").split("/").pop()))) : null),
      h("div.finished-side", badge(label, kind), h("span.muted.finished-when", ago(t.updated_at)), expand)),
    steps);
  return li;
}

// ------------------------------------------------------------------ new task

const PARAM_UI = {
  url: { label: "Web address", type: "url", placeholder: "https://…" },
  manage_url: { label: "Account page", type: "url", placeholder: "https://… (optional)" },
  submit_url: { label: "Submit at", type: "url", placeholder: "Expense system URL (optional)" },
  start_url: { label: "Start at", type: "url" },
  instructions: { label: "Instructions", area: true, placeholder: "Anything Sentient should know, e.g. “use my work email”" },
  notes: { label: "Preferences", area: true, placeholder: "e.g. near the venue, under €200 a night" },
  goal: { label: "What should Sentient do?", area: true, placeholder: "e.g. Find the cheapest train to Porto on Friday morning and get to the payment page" },
  destination: { label: "Destination", placeholder: "City or venue" },
  check_in: { label: "Check in", type: "date" },
  check_out: { label: "Check out", type: "date" },
  service: { label: "Service", placeholder: "e.g. Netflix" },
  report_path: { label: "Report file", placeholder: "Path to the compiled report" },
  app: { label: "App", placeholder: "e.g. Numbers" },
};
const REQUIRED = { custom: ["goal"], desktop: ["app", "goal"], fill_form: ["url"], cancel_subscription: ["service"], book_travel: ["destination"] };

async function newTaskSheet(prefill = {}) {
  const body = h("div.new-task", skeleton(4));
  openSheet({ title: "New task", sub: "Sentient does the legwork in its own browser window. You approve the final step.", body, wide: true });
  let wfs;
  try { wfs = (await get("/api/workflows")).workflows; }
  catch (e) { clear(body).append(unavailableNote(e, "The agent")); return; }
  let kind = prefill.kind && wfs.some((w) => w.kind === prefill.kind) ? prefill.kind : wfs[0]?.kind;
  const picker = h("div.wf-picker", { role: "radiogroup", "aria-label": "What kind of task" });
  const fields = h("div.wf-fields");
  const form = h("form.wf-form", picker, fields);
  const submit = button("Start task", { kind: "primary", type: "submit", ico: "play" });
  form.append(h("div.form-foot", h("p.muted", "Consequential steps pause in Waiting for you."), submit));
  clear(body).append(form);

  const paintFields = () => {
    const wf = wfs.find((w) => w.kind === kind);
    clear(fields).append(h("p.wf-desc", wf?.description || ""));
    for (const p of wf?.params || []) {
      const ui = PARAM_UI[p] || { label: humanKey(p) };
      const req = (REQUIRED[kind] || []).includes(p);
      const id = `wf-${p}`;
      const ctl = ui.area
        ? h("textarea", { id, name: p, rows: 3, placeholder: ui.placeholder || "", required: req })
        : h("input", { id, name: p, type: ui.type || "text", placeholder: ui.placeholder || "", required: req });
      if (prefill.params?.[p]) ctl.value = prefill.params[p];
      fields.append(h("label.field", { for: id }, h("span.field-label", ui.label, req ? null : h("span.optional", " optional")), ctl));
    }
  };
  for (const w of wfs) {
    const b = h("button.wf-option", { type: "button", role: "radio", "aria-checked": String(w.kind === kind), dataset: { kind: w.kind } },
      kindTile(TASK_TILE[w.kind] || "task", "tile-sm"), h("span", w.title));
    b.addEventListener("click", () => {
      kind = w.kind;
      for (const x of picker.children) x.setAttribute("aria-checked", String(x.dataset.kind === kind));
      paintFields();
    });
    picker.append(b);
  }
  paintFields();
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    busy(submit, async () => {
      const params = {};
      for (const el of fields.querySelectorAll("[name]")) if (el.value.trim()) params[el.name] = el.value.trim();
      try {
        const t = await post("/api/tasks", { kind, params });
        closeSheet();
        toast(`Started “${t.title}”`, { kind: "ok" });
        refreshStatus(false);
        lastSlowTick = 0;
        tick();
      } catch (err) { toastError(err); }
    });
  });
  setTimeout(() => fields.querySelector("input, textarea")?.focus(), 60);
}
export { md, duration, ApiError, nowS };

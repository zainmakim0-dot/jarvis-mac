// Today: greeting over last night's horizon, Sidekick cards grouped by urgency, the morning briefing.
import { h, clear, icon, get, post, md, toast, toastError, friendlyDue, longDate, clock, ago, nowS, num, plural,
  emptyState, unavailableNote, skeleton, button, busy, kindTile, KIND_LABEL, ApiError } from "../lib.js";
import { state, refreshStatus, openItem, openMarkdown } from "../ui.js";

const GROUPS = [
  { p: 1, title: "Needs you soon" },
  { p: 2, title: "Coming up" },
  { p: 3, title: "When you have a minute" },
];

export async function render(root, ctx) {
  const hero = h("header.hero");
  const cardsCol = h("section.today-cards", { "aria-label": "Sidekick" }, skeleton(4, "sk-card"), skeleton(3, "sk-card"));
  const briefCol = h("section.today-brief", { "aria-label": "Morning briefing" }, skeleton(8));
  root.append(hero, h("div.today-grid", cardsCol, briefCol));
  paintHero(hero, state.status, null);

  const [b, c] = await Promise.allSettled([get("/api/briefing"), get("/api/cards")]);
  if (!ctx.alive()) return;
  const briefing = b.status === "fulfilled" ? b.value : null;
  const cards = c.status === "fulfilled" ? c.value.cards : null;
  paintHero(hero, state.status, briefing);

  const noData = !(state.status?.counts?.items) && !(cards && cards.length) && !(briefing && briefing.briefing);
  if (noData) {
    clear(root).append(hero, firstRun(ctx));
    paintHero(hero, state.status, briefing);
    return;
  }
  paintCards(cardsCol, cards, c.reason, ctx);
  paintBriefing(briefCol, briefing, b.reason);
}

// ------------------------------------------------------------------ hero

function greeting(now) {
  const hr = new Date(now * 1000).getHours();
  if (hr >= 5 && hr < 12) return "Good morning";
  if (hr >= 12 && hr < 17) return "Good afternoon";
  if (hr >= 17 && hr < 23) return "Good evening";
  return "Still up";
}

const hourLabel = (ts) => new Date(ts * 1000).toLocaleTimeString(undefined, { hour: "numeric" });
const toMin = (hhmm) => { const [a, b] = String(hhmm || "00:00").split(":").map(Number); return a * 60 + (b || 0); };

function runSummary(run, prepared) {
  if (!run) return null;
  const st = run.stats && typeof run.stats === "object" ? run.stats : {};
  const pick = (...keys) => { for (const k of keys) { const v = st[k]; if (typeof v === "number") return v; } return null; };
  let items = pick("items", "new_items", "ingested", "new");
  if (items == null && st.ingest && typeof st.ingest === "object") {
    items = Object.values(st.ingest).reduce((a, v) => a + (v && typeof v === "object" ? (v.new || 0) + (v.updated || 0) : typeof v === "number" ? v : 0), 0);
  }
  let cards = pick("cards");
  if (cards == null && Array.isArray(st.sidekick)) cards = st.sidekick.length;
  if (cards == null && typeof st.sidekick === "number") cards = st.sidekick;
  if (cards == null && prepared) cards = prepared.cards.length;
  return { items, cards };
}

function paintHero(hero, status, briefing) {
  const now = nowS();
  const name = (status?.name || "").trim().split(/\s+/)[0];
  const run = briefing?.last_run || status?.last_run || null;
  const sum = runSummary(run, briefing?.prepared);
  let line;
  if (!run) line = "Sentient hasn't had a night with your data yet.";
  else if (run.status === "running" && !run.finished) line = "Sentient is working through your data right now.";
  else {
    const bits = [];
    if (sum.items) bits.push(`read ${plural(sum.items, "new item")}`);
    if (sum.cards) bits.push(`prepared ${plural(sum.cards, "thing")} for you`);
    const night = now - run.started < 20 * 3600 && new Date(run.started * 1000).getHours() < 9;
    const lead = night ? "Last night Sentient" : `Sentient ran ${ago(run.started, now)} and`;
    line = bits.length ? `${lead} ${bits.join(" and ")}.` : `${lead} checked your sources; nothing new turned up.`;
    if (run.status === "partial") line += " Some steps were skipped; see Knowledge for details.";
    if (run.status === "failed") line = `The last overnight run failed (${ago(run.started, now)}). Knowledge has the details.`;
  }
  clear(hero).append(
    h("div.hero-text",
      h("h1.hero-greeting", name ? `${greeting(now)}, ${name}.` : `${greeting(now)}.`),
      h("p.hero-date", longDate(now)),
      h("p.hero-line", line)),
    horizon(status?.overnight, run, now, status?.paused),
  );
}

/** The night just gone, drawn as a horizon: the overnight window, when the run happened, and dawn. */
function horizon(win, run, now, paused) {
  const W = 560, H = 92, base = 64;
  const d = new Date(now * 1000);
  // Axis: 18:00 the evening before → 09:00 this morning (or tonight, once it's evening).
  const start = new Date(d); start.setHours(18, 0, 0, 0);
  if (d.getHours() < 18) start.setDate(start.getDate() - 1);
  const t0 = start.getTime() / 1000, t1 = t0 + 15 * 3600;
  const x = (ts) => Math.max(0, Math.min(W, ((ts - t0) / (t1 - t0)) * W));
  const at = (min) => { const m = min < 18 * 60 ? min + 24 * 60 : min; return t0 + (m - 18 * 60) * 60; };
  const ws = at(toMin(win?.window_start || "00:30"));
  let we = at(toMin(win?.window_end || "06:30"));
  if (we < ws) we += 86400;
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("class", "horizon");
  svg.setAttribute("role", "img");
  const el = (tag, attrs, text) => { const e = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); if (text) e.textContent = text; svg.append(e); return e; };
  const defs = el("defs", {});
  defs.innerHTML = `<radialGradient id="hz-glow" cx=".5" cy="1" r=".5"><stop offset="0" style="stop-color:var(--dawn);stop-opacity:.55"/><stop offset=".55" style="stop-color:var(--dawn);stop-opacity:.14"/><stop offset="1" style="stop-color:var(--dawn);stop-opacity:0"/></radialGradient>`;
  // the overnight window
  el("rect", { x: x(ws), y: 14, width: Math.max(2, x(we) - x(ws)), height: base - 14, rx: 6, class: "hz-window" });
  el("text", { x: x(ws) + 8, y: 28, class: "hz-label" }, paused ? "Overnight window, paused" : "Overnight window");
  // hour ticks
  for (let i = 0; i <= 15; i++) {
    const tx = (i / 15) * W;
    el("line", { x1: tx, x2: tx, y1: base, y2: base + (i % 3 === 0 ? 6 : 3), class: "hz-tick" });
    if (i % 3 === 0) el("text", { x: tx, y: base + 20, class: "hz-hour", "text-anchor": i === 0 ? "start" : i === 15 ? "end" : "middle" }, hourLabel(t0 + i * 3600));
  }
  // dawn glow at sunrise-ish (06:30)
  const dawnX = x(t0 + 12.5 * 3600);
  el("rect", { x: dawnX - 110, y: base - 46, width: 220, height: 46, fill: "url(#hz-glow)", class: "hz-dawn" });
  el("line", { x1: 0, x2: W, y1: base, y2: base, class: "hz-base" });
  // the run
  let desc = "No overnight run in this window yet.";
  if (run && run.started < t1 && (run.finished || now) > t0) {
    const rs = x(run.started), re = x(run.finished || now);
    el("rect", { x: rs, y: base - 3, width: Math.max(4, re - rs), height: 6, rx: 3, class: `hz-run hz-run-${run.status}` });
    el("circle", { cx: re, cy: base, r: 4.5, class: "hz-run-end" });
    desc = `Ran from ${clock(run.started)}${run.finished ? ` to ${clock(run.finished)}` : " and is still running"}.`;
    el("text", { x: Math.min(W - 4, Math.max(4, (rs + re) / 2)), y: base - 10, class: "hz-run-label", "text-anchor": "middle" },
      run.finished ? `${clock(run.started)} to ${clock(run.finished)}` : `since ${clock(run.started)}`);
  }
  // now: a sun on the horizon
  if (now > t0 && now < t1) {
    const nx = x(now);
    el("path", { d: `M ${nx - 9} ${base} a 9 9 0 0 1 18 0`, class: "hz-sun" });
  }
  svg.setAttribute("aria-label", `Last night: overnight window ${clock(ws)} to ${clock(we)}. ${desc}`);
  return h("div.hero-horizon", svg);
}

// ------------------------------------------------------------------ first run

function firstRun(ctx) {
  const runBtn = button("Run overnight now", { kind: "primary", ico: "play" });
  runBtn.addEventListener("click", () => busy(runBtn, async () => {
    try { await post("/api/overnight/run"); toast("Overnight run started. Follow it in Knowledge.", { kind: "ok", action: { href: "#/knowledge", label: "Watch" } }); ctx.go("knowledge"); }
    catch (e) { toastError(e); }
  }));
  return h("section.first-run",
    emptyState({
      icon: "moon",
      title: "Your first morning starts tonight",
      body: h("span", "Sentient reads Mail, Messages, Notes, Calendar and your files on this Mac while it charges, then puts what matters here. To see it working now, run ",
        h("code", "sentient demo"), " in Terminal, or turn on your sources in Knowledge."),
      actions: [runBtn, button("Choose sources", { onclick: () => ctx.go("knowledge") })],
    }));
}

// ------------------------------------------------------------------ cards

function paintCards(col, cards, err, ctx) {
  clear(col);
  col.append(h("div.section-head", h("h2", "Sidekick"), cards && cards.length ? h("span.section-count", plural(cards.length, "open card")) : null));
  if (!cards) { col.append(unavailableNote(err, "Sidekick")); return; }
  if (!cards.length) {
    col.append(emptyState({ icon: "check", title: "Nothing needs you right now", body: "When a renewal, a trip, a meeting or a promise you made comes up, it will appear here with what Sentient has prepared." }));
    return;
  }
  for (const g of GROUPS) {
    const list = cards.filter((c) => (c.priority <= 1 ? 1 : c.priority >= 3 ? 3 : 2) === g.p);
    if (!list.length) continue;
    const ul = h("ul.group-list.cards", list.map((c) => cardRow(c, ctx)));
    col.append(h("div.card-group", { class: `prio-${g.p}` }, h("h3.group-title", g.title), ul));
  }
}

function cardRow(c, ctx) {
  const li = h("li.card-row", { dataset: { id: c.id } });
  const due = c.due_ts ? friendlyDue(c.due_ts) : "";
  const overdue = c.due_ts && c.due_ts < nowS() - 3600;
  const hasBody = !!(c.body_md && c.body_md.trim()) || (c.sources || []).length;
  const body = h("div.card-body", { hidden: true });
  const expander = hasBody ? h("button.card-expand", { type: "button", "aria-expanded": "false", "aria-label": "Show details" }, icon("chevron")) : null;
  const toggle = () => {
    const open = body.hidden;
    body.hidden = !open;
    li.classList.toggle("open", open);
    expander?.setAttribute("aria-expanded", String(open));
    if (open && !body.childNodes.length) fillBody(body, c);
  };
  expander?.addEventListener("click", toggle);

  const actions = h("div.card-actions");
  const acts = c.actions || [];
  // One clear next step: the first task, or the only "open" when it's the card's main action.
  const opens = acts.filter((a) => a.type === "open").length;
  let primaryIdx = acts.findIndex((a) => a.type === "task");
  if (primaryIdx < 0 && opens === 1) primaryIdx = acts.findIndex((a) => a.type === "open");
  acts.forEach((a, i) => {
    if (a.type === "dismiss") {
      actions.append(button(a.label || "Dismiss", { small: true, kind: "quiet", onclick: () => setStatus(li, c, "dismissed", a.label) }));
      return;
    }
    const kind = i === primaryIdx ? "primary" : "secondary";
    const btn = button(a.label || "Open", { small: true, kind, title: a.label, ico: a.type === "task" ? "sparkle" : a.type === "ask" ? "ask" : null });
    btn.addEventListener("click", () => busy(btn, () => runAction(li, c, i, a, ctx)));
    actions.append(btn);
  });

  li.append(
    h("div.card-main",
      kindTile(c.kind),
      h("div.card-text",
        h("div.card-title-row", h("h4.card-title", c.title), c.status === "new" ? h("span.new-dot", { title: "New since you last looked" }) : null),
        c.summary ? h("p.card-summary", c.summary) : null,
        h("p.card-meta", h("span", KIND_LABEL[c.kind] || c.kind), due ? h("span.card-due", { class: overdue ? "overdue" : "" }, due) : null)),
      h("div.card-side",
        h("button.icon-btn.card-done", { type: "button", title: "Mark done", "aria-label": `Mark “${c.title}” done`, onclick: () => setStatus(li, c, "done") }, icon("check")),
        expander)),
    actions.childNodes.length ? actions : null,
    body);
  li.addEventListener("dblclick", (e) => { if (hasBody && !e.target.closest("button")) toggle(); });
  return li;
}

async function fillBody(body, c) {
  if (c.body_md && c.body_md.trim()) body.append(h("div.prose", { html: md(c.body_md, { headingOffset: 3 }) }));
  const ids = (c.sources || []).filter((x) => Number.isInteger(x)).slice(0, 5);
  if (!ids.length) return;
  const wrap = h("div.card-sources", h("span.muted", "From"));
  body.append(wrap);
  const items = await Promise.all(ids.map((id) => get(`/api/items/${id}`).catch(() => null)));
  items.forEach((it, i) => {
    if (!it) return;
    wrap.append(h("button.source-chip", { type: "button", onclick: () => openItem(ids[i]) }, kindTile(it.kind, "tile-xs"), h("span", it.title || KIND_LABEL[it.kind])));
  });
}

async function setStatus(li, c, status, label) {
  try {
    await post(`/api/cards/${c.id}/status`, { status });
    li.classList.add("leaving");
    setTimeout(() => {
      const group = li.closest(".card-group");
      li.remove();
      if (group && !group.querySelector(".card-row")) group.remove();
    }, 260);
    toast(status === "done" ? `Marked “${c.title}” done` : `${label && label !== "Dismiss" ? label + ": " : "Dismissed "}“${c.title}”`, { kind: "ok" });
    refreshStatus(false);
  } catch (e) { toastError(e); }
}

async function runAction(li, c, i, a, ctx) {
  if (a.type === "ask") {
    ctx.go("ask", { cardAction: { cardId: c.id, index: i, question: a.question || c.title } });
    return;
  }
  try {
    const res = await post(`/api/cards/${c.id}/actions/${i}`);
    if (res.type === "task") {
      toast(`Started “${a.label}”. Sentient will ask before anything is submitted.`, { kind: "ok", action: { href: "#/tasks", label: "Follow it" } });
      li.querySelector(".new-dot")?.remove();
      refreshStatus(false);
    } else if (res.type === "open") {
      li.querySelector(".new-dot")?.remove();
      if (res.url) window.open(res.url, "_blank", "noopener");
      else openMarkdown(res.title || c.title, res.body_md, KIND_LABEL[c.kind]);
    } else if (res.type === "dismiss") {
      setStatus(li, c, "dismissed");
    }
  } catch (e) {
    if (e instanceof ApiError && e.unavailable) toast(`${a.label}: ${e.message}`, { kind: "error" });
    else toastError(e);
  }
}

// ------------------------------------------------------------------ briefing

function paintBriefing(col, data, err) {
  clear(col);
  const letter = h("article.letter");
  col.append(letter);
  if (!data) { letter.append(unavailableNote(err, "The briefing")); return; }
  const b = data.briefing;
  if (!b) {
    letter.append(h("h2.letter-title", "Morning briefing"),
      h("p.letter-empty", "Your briefing is written after the first overnight run: today's meetings, what's due, and what changed while you were away."));
  } else {
    let src = b.body_md || "";
    src = src.replace(/^\s*#\s+[^\n]*\n+/, ""); // the hero already shows the date
    letter.append(
      h("div.letter-head", h("h2.letter-title", "Morning briefing"), h("span.letter-when", b.day === dayKey(nowS()) ? `Written ${clock(b.created_at)}` : `From ${longDate(b.created_at)}`)),
      h("div.prose.prose-serif", { html: md(src, { headingOffset: 2 }) }));
  }
  const p = data.prepared || {};
  const files = [...(p.artifacts || []), ...(p.tasks || []).flatMap((t) => t.artifacts || [])].filter((a) => a.url);
  if (files.length) {
    col.append(h("div.prepared", h("h3.group-title", "Prepared overnight"),
      h("ul.prepared-list", files.slice(0, 8).map((f) => h("li", h("a", { href: f.url, target: "_blank", rel: "noopener" }, icon(/\.html?$/i.test(f.path || f.url) ? "file" : "note"), h("span", f.label || (f.path || "").split("/").pop())))))));
  }
}

function dayKey(ts) { const d = new Date(ts * 1000); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; }
export { num };

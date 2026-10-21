// Knowledge: what Sentient has read, from where, with which permissions, and when it works overnight.
import { h, clear, icon, get, post, patch, toast, toastError, ago, clock, duration, num, plural, humanKey, shortDate,
  unavailableNote, skeleton, button, busy, toggle, badge, kindTile, emptyState, KIND_LABEL, SOURCE_LABEL, SOURCE_ICON, nowS } from "../lib.js";
import { refreshStatus, openItem, state } from "../ui.js";

let runPoll = null;

export async function render(root, ctx) {
  const search = h("input#kb-search.search-input", { type: "search", placeholder: "Search everything Sentient knows", "aria-label": "Search your knowledge base", autocomplete: "off" });
  const results = h("section.search-results", { hidden: true, "aria-live": "polite" });
  const stats = h("p.view-sub", "Loading…");
  const sources = h("section.panel", h("div.section-head", h("h2", "Sources")), skeleton(5));
  const perms = h("section.panel", h("div.section-head", h("h2", "Permissions")), skeleton(4));
  const overnight = h("section.panel.overnight", h("div.section-head", h("h2", "Overnight")), skeleton(3));
  const runs = h("section.panel", h("div.section-head", h("h2", "Recent runs")), skeleton(3));
  const activity = h("section.panel", h("div.section-head", h("h2", "Activity")), skeleton(5));
  root.append(
    h("header.view-head", h("div", h("h1", "Knowledge"), stats)),
    h("form.search-bar", { role: "search", onsubmit: (e) => { e.preventDefault(); doSearch(search.value, results); } },
      icon("search", "search-ico"), search, h("kbd.search-kbd", "/")),
    results,
    h("div.kb-grid", h("div.kb-col", overnight, sources), h("div.kb-col", perms, runs, activity)),
  );
  let t = null;
  search.addEventListener("input", () => { clearTimeout(t); t = setTimeout(() => doSearch(search.value, results), 280); });

  const s = await refreshStatus(true) || state.status;
  if (!ctx.alive()) return;
  if (s) {
    const c = s.counts || {};
    const extra = [c.indexed ? `${num(c.indexed)} indexed for search` : null, c.people ? plural(c.people, "person", "people") : null,
      c.extractions ? `${plural(c.extractions, "fact")} pulled out` : null].filter(Boolean);
    stats.textContent = c.items
      ? `${plural(c.items, "item")} from ${plural((s.sources || []).filter((x) => x.items).length, "source")}${extra.length ? ", " + extra.join(", ") : ""}. All of it stays on this Mac.`
      : "Nothing read yet. Turn on the sources you want and run it now, or try the demo persona.";
    paintSources(sources, s);
    paintPerms(perms, s);
    paintOvernight(overnight, s);
  } else {
    stats.textContent = "Couldn't reach Sentient.";
  }
  loadRuns(runs);
  loadActivity(activity);
  const current = await get("/api/runs/current").catch(() => null);
  if (current && (current.running || current.lines?.length)) watchRun(overnight, current, runs, activity);
  return () => { clearInterval(runPoll); runPoll = null; clearTimeout(t); };
}

// ------------------------------------------------------------------ search

let searchSeq = 0;
async function doSearch(q, box) {
  q = q.trim();
  const seq = ++searchSeq;
  if (!q) { box.hidden = true; clear(box); return; }
  box.hidden = false;
  clear(box).append(skeleton(3));
  try {
    const { hits } = await get(`/api/search?q=${encodeURIComponent(q)}&k=12`);
    if (seq !== searchSeq) return;
    clear(box).append(h("div.section-head", h("h2", hits.length ? `Results for “${q}”` : `Nothing found for “${q}”`), hits.length ? h("span.section-count", plural(hits.length, "match", "matches")) : null));
    if (!hits.length) { box.append(h("p.muted", "Try fewer words, a name, or a company.")); return; }
    box.append(h("ul.group-list.hits", hits.map((x) => {
      const it = x.item;
      return h("li", h("button.hit", { type: "button", onclick: () => openItem(it.id) },
        kindTile(it.kind, "tile-sm"),
        h("span.hit-text", h("span.hit-title", it.title || KIND_LABEL[it.kind]),
          h("span.hit-snippet", (x.snippet || it.body || "").replace(/\s+/g, " ").slice(0, 220))),
        h("span.hit-meta", h("span", SOURCE_LABEL[it.source] || it.source), h("span", shortDate(it.ts)))));
    })));
  } catch (e) {
    if (seq === searchSeq) clear(box).append(unavailableNote(e, "Search"));
  }
}

// ------------------------------------------------------------------ sources

const SOURCE_HELP = {
  mail: "Mail.app on this Mac", messages: "iMessage and SMS", notes: "Apple Notes", calendar: "Calendar events, 60 days ahead",
  files: "Documents in the folders you choose", screenshots: "Text in your screenshots", demo: "A synthetic person, for trying Sentient out",
};

function paintSources(panel, s) {
  const list = h("ul.group-list.sources");
  const srcs = [...(s.sources || [])].sort((a, b) => Number(b.enabled) - Number(a.enabled));
  for (const src of srcs) {
    const st = src.status;
    const statusEl = !src.enabled ? null
      : st === "ok" ? h("span.src-status.ok", icon("check"), h("span", src.last_run ? `Read ${ago(src.last_run)}` : "Ready"))
      : st === "unavailable" ? h("span.src-status.warn", icon("warn"), h("span", src.detail || "Unavailable"))
      : st === "error" ? h("span.src-status.bad", icon("warn"), h("span", src.detail || "Error"))
      : h("span.src-status", "Not read yet");
    list.append(h("li.source-row",
      kindTile(SOURCE_ICON[src.name] || "file", "tile-sm"),
      h("div.source-text", h("span.source-name", SOURCE_LABEL[src.name] || humanKey(src.name)), h("span.source-help", SOURCE_HELP[src.name] || ""), statusEl),
      h("span.source-count", src.items ? num(src.items) : ""),
      (src.name in (s.defaults_sources || DEFAULT_SOURCES)) ? toggle(src.enabled, async (on, input) => {
        try { await patch("/api/settings", { sources: { [src.name]: on } }); toast(`${SOURCE_LABEL[src.name] || src.name} ${on ? "on" : "off"}`, { kind: "ok" }); }
        catch (e) { input.checked = !on; toastError(e); }
      }, `Read ${SOURCE_LABEL[src.name] || src.name}`) : h("span")));
  }
  clear(panel).append(h("div.section-head", h("h2", "Sources"), h("span.section-count", "Read only. Sentient never changes them.")), list);
}
const DEFAULT_SOURCES = { mail: 1, messages: 1, notes: 1, calendar: 1, files: 1, screenshots: 1, demo: 1 };

// ------------------------------------------------------------------ permissions

function paintPerms(panel, s) {
  clear(panel).append(h("div.section-head", h("h2", "Permissions"), h("button.link", { type: "button", onclick: async () => { const x = await refreshStatus(true); if (x) paintPerms(panel, x); } }, "Check again")));
  if (!s.permissions) { panel.append(h("div.notice.notice-soft", icon("info"), h("div", h("strong", "The checklist isn't available yet"), h("p", s.permissions_error || "")))); return; }
  const missing = s.permissions.filter((p) => !p.ok).length;
  panel.append(h("p.panel-note", missing ? `${plural(missing, "permission")} still to grant. macOS asks once; you can change these in System Settings at any time.` : "Everything Sentient needs is granted."));
  panel.append(h("ul.group-list.perms", s.permissions.map((p) => h("li.perm-row", { class: p.ok ? "ok" : "missing" },
    h("span.perm-mark", icon(p.ok ? "check" : "warn")),
    h("div.perm-text", h("span.perm-name", p.name), p.detail ? h("span.perm-detail", p.detail) : null),
    !p.ok && p.settings_url ? h("a.btn.btn-secondary.btn-sm", { href: p.settings_url }, "Open System Settings") : null))));
}

// ------------------------------------------------------------------ overnight

function paintOvernight(panel, s) {
  const o = s.overnight || {};
  const ld = s.launchd || {};
  const installed = !!(ld.installed ?? ld.loaded);
  const runBtn = button("Run now", { kind: "primary", ico: "play" });
  const stopBtn = button("Stop", { kind: "secondary", ico: "stop" });
  stopBtn.hidden = true;
  const log = h("ol.run-log", { hidden: true, "aria-live": "polite" });
  runBtn.addEventListener("click", () => busy(runBtn, async () => {
    try {
      const snap = await post("/api/overnight/run");
      toast("Overnight run started", { kind: "ok" });
      watchRun(panel, snap);
    } catch (e) { toastError(e); }
  }));
  stopBtn.addEventListener("click", () => busy(stopBtn, async () => {
    try { const snap = await post("/api/overnight/stop"); paintRun(panel, snap); } catch (e) { toastError(e); }
  }));
  clear(panel).append(
    h("div.section-head", h("h2", "Overnight"), h("div.head-buttons", stopBtn, runBtn)),
    h("p.schedule", `Runs between ${o.window_start} and ${o.window_end}`,
      o.require_ac_power ? " while your Mac is charging" : "",
      o.min_idle_minutes ? ` and you've been away for ${o.min_idle_minutes} minutes` : "", ". ",
      h("a", { href: "#/settings" }, "Change the window")),
    h("ul.group-list.toggles",
      h("li.toggle-row", h("div", h("span.toggle-name", "Pause scheduled runs"), h("span.toggle-help", s.paused ? "Paused. Nothing runs tonight until you turn this off." : "Turn on to skip the next nights; Run now still works.")),
        toggle(!!s.paused, async (on, input) => {
          try { await post("/api/overnight/pause", { paused: on }); toast(on ? "Overnight runs paused" : "Overnight runs resumed", { kind: "ok" }); const x = await refreshStatus(false); if (x) paintOvernight(panel, { ...s, ...x }); }
          catch (e) { input.checked = !on; toastError(e); }
        }, "Pause scheduled runs")),
      h("li.toggle-row", h("div", h("span.toggle-name", "Start at login"), h("span.toggle-help", ld.ok === false ? (ld.error || "The launch agent isn't available yet") : installed ? "The overnight helper starts when you log in." : "Install a small launch agent so overnight runs happen without the dashboard open.")),
        ld.ok === false ? h("span.muted", "Unavailable") : toggle(installed, async (on, input) => {
          try { await post("/api/overnight/agent", { installed: on }); toast(on ? "Launch agent installed" : "Launch agent removed", { kind: "ok" }); }
          catch (e) { input.checked = !on; toastError(e); }
        }, "Start the overnight helper at login"))),
    log);
  panel._run = { runBtn, stopBtn, log };
  if (s.run_active) watchRun(panel, null);
}

function paintRun(panel, snap) {
  const r = panel._run;
  if (!r || !snap) return;
  r.runBtn.hidden = !!snap.running;
  r.stopBtn.hidden = !snap.running || snap.stop_requested;
  const lines = snap.lines || [];
  r.log.hidden = !lines.length && !snap.running;
  clear(r.log).append(...lines.slice(-80).map((l) => h("li", h("time", clock(l.ts)), h("span", l.msg))));
  if (snap.running) r.log.append(h("li.run-live", h("span.pulse"), h("span", snap.stop_requested ? "Stopping after the current step…" : "Working…")));
  else if (snap.error) r.log.append(h("li.run-err", h("time", ""), h("span", snap.error)));
  else if (snap.result) r.log.append(h("li.run-done", h("time", snap.finished ? clock(snap.finished) : ""), h("span", `Finished: ${snap.result.status || "done"}`)));
  r.log.scrollTop = r.log.scrollHeight;
}

function watchRun(panel, snap, runsPanel, activityPanel) {
  if (snap) paintRun(panel, snap);
  clearInterval(runPoll);
  runPoll = setInterval(async () => {
    try {
      const s = await get("/api/runs/current");
      paintRun(panel, s);
      if (!s.running) {
        clearInterval(runPoll); runPoll = null;
        refreshStatus(false);
        const root = panel.closest(".view");
        if (root) { const ps = root.querySelectorAll(".kb-col:last-child .panel"); if (ps[1]) loadRuns(ps[1]); if (ps[2]) loadActivity(ps[2]); }
      }
    } catch { /* keep trying */ }
  }, 1000);
}

// ------------------------------------------------------------------ runs + activity

const RUN_STATUS = { ok: ["Completed", "ok"], partial: ["Partial", "warn"], failed: ["Failed", "bad"], stopped: ["Stopped", "neutral"], running: ["Running", "info"] };

function statLine(stats) {
  if (!stats || typeof stats !== "object") return "";
  const out = [];
  for (const [k, v] of Object.entries(stats)) {
    if (/seconds|_ms$|^ms$|duration/.test(k)) continue;
    if (typeof v === "number" && out.length < 4) out.push(`${num(v)} ${humanKey(k).toLowerCase()}`);
  }
  return out.join(", ");
}

async function loadRuns(panel) {
  try {
    const { runs } = await get("/api/runs?limit=8");
    clear(panel).append(h("div.section-head", h("h2", "Recent runs")));
    if (!runs.length) { panel.append(h("p.panel-note", "No runs yet. The first one happens tonight, or press Run now.")); return; }
    panel.append(h("ul.group-list.runs", runs.map((r) => {
      const [label, kind] = RUN_STATUS[r.status] || [humanKey(r.status), "neutral"];
      return h("li.run-row",
        h("div.run-text", h("span.run-when", `${shortDate(r.started)}, ${clock(r.started)}`), h("span.run-stats", [humanKey(r.kind), r.finished ? duration(r.finished - r.started) : null, statLine(r.stats)].filter(Boolean).join(", "))),
        badge(label, kind));
    })));
  } catch (e) { clear(panel).append(h("div.section-head", h("h2", "Recent runs")), unavailableNote(e, "Runs")); }
}

async function loadActivity(panel) {
  try {
    const { activity } = await get("/api/activity?limit=40");
    clear(panel).append(h("div.section-head", h("h2", "Activity")));
    if (!activity.length) { panel.append(h("p.panel-note", "What Sentient does (reads, runs, tasks, settings you change) is listed here.")); return; }
    panel.append(h("ol.activity", activity.map((a) => h("li", h("time", { title: new Date(a.ts * 1000).toLocaleString() }, ago(a.ts)), h("span", a.message)))));
  } catch (e) { clear(panel).append(h("div.section-head", h("h2", "Activity")), unavailableNote(e, "Activity")); }
}
export { emptyState, nowS };

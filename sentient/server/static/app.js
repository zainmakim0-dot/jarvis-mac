// Sentient dashboard shell: sidebar, hash routing, keyboard shortcuts, status polling.
import { h, clear, icon, ICONS, toastError } from "./lib.js";
import { state, onStatus, refreshStatus, closeSheet, closeLightbox, sheetOpen, openSheet } from "./ui.js";
import * as today from "./views/today.js";
import * as ask from "./views/ask.js";
import * as tasks from "./views/tasks.js";
import * as knowledge from "./views/knowledge.js";
import * as doubletap from "./views/doubletap.js";
import * as profile from "./views/profile.js";
import * as settings from "./views/settings.js";

const VIEWS = [
  { id: "today", title: "Today", icon: "today", key: "t", view: today, badge: (s) => s.counts?.cards_open },
  { id: "ask", title: "Ask", icon: "ask", key: "a", view: ask },
  { id: "tasks", title: "Tasks", icon: "tasks", key: "w", view: tasks, badge: (s) => s.counts?.approvals, urgent: true },
  { id: "knowledge", title: "Knowledge", icon: "knowledge", key: "k", view: knowledge },
  { id: "doubletap", title: "Double Tap", icon: "doubletap", key: "d", view: doubletap },
  { id: "profile", title: "Profile", icon: "profile", key: "p", view: profile },
  { id: "settings", title: "Settings", icon: "settings", key: "s", view: settings },
];

const main = document.getElementById("main");
const nav = document.getElementById("nav");
let current = { id: null, cleanup: null, token: 0 };

// ------------------------------------------------------------------ sidebar

function buildNav() {
  clear(nav);
  for (const v of VIEWS) {
    nav.append(h("li", h("a.nav-item", { href: `#/${v.id}`, dataset: { view: v.id }, title: `${v.title} (g then ${v.key})` },
      icon(v.icon, "nav-ico"), h("span.nav-label", v.title), h("span.nav-badge", { hidden: true }))));
  }
  document.querySelector(".ask-hint-ico").append(icon("search"));
  document.getElementById("ask-hint").addEventListener("click", () => go("ask", { focus: true }));
}

function paintStatus(s) {
  for (const v of VIEWS) {
    const el = nav.querySelector(`[data-view="${v.id}"] .nav-badge`);
    const n = v.badge ? v.badge(s) : 0;
    el.hidden = !n;
    el.textContent = n > 99 ? "99+" : String(n || "");
    el.classList.toggle("urgent", !!(v.urgent && n));
  }
  const line = document.getElementById("privacy-line");
  clear(line);
  const cloudRoles = s.models ? Object.entries(s.models).filter(([, m]) => m.cloud).map(([r]) => r) : [];
  if (s.allow_cloud && cloudRoles.length) {
    line.className = "privacy-line cloud";
    line.append(icon("cloud"), h("span", `Cloud on for ${cloudRoles.join(", ")}`));
  } else if (s.allow_cloud) {
    line.className = "privacy-line cloud";
    line.append(icon("cloud"), h("span", "Cloud allowed, not in use"));
  } else {
    line.className = "privacy-line";
    line.append(icon("lock"), h("span", "Everything stays on this Mac"));
  }
  const approvals = s.counts?.approvals || 0;
  document.title = approvals ? `(${approvals}) Sentient` : "Sentient";
}

// ------------------------------------------------------------------ routing

function parse() {
  const raw = (location.hash || "").replace(/^#\/?/, "");
  const [path, query = ""] = raw.split("?");
  const [id, ...rest] = path.split("/");
  return { id: VIEWS.some((v) => v.id === id) ? id : "today", rest, params: new URLSearchParams(query) };
}

export function go(id, opts = {}) {
  pendingOpts = opts;
  if (parse().id === id && current.id === id) { route(); return; }
  location.hash = `#/${id}`;
}
let pendingOpts = {};

async function route() {
  const r = parse();
  const v = VIEWS.find((x) => x.id === r.id);
  const opts = pendingOpts; pendingOpts = {};
  for (const a of nav.querySelectorAll(".nav-item")) {
    const on = a.dataset.view === v.id;
    a.classList.toggle("active", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  }
  if (current.id === v.id && v.view.reenter) { v.view.reenter(r, opts); return; }
  if (current.cleanup) { try { current.cleanup(); } catch { /* ignore */ } }
  closeSheet();
  const token = ++current.token;
  current.id = v.id;
  clear(main);
  const root = h("div.view", { class: `view-${v.id}` });
  main.append(root);
  main.scrollTop = 0;
  try {
    const cleanup = await v.view.render(root, { route: r, opts, go, alive: () => current.token === token });
    if (current.token === token) current.cleanup = typeof cleanup === "function" ? cleanup : null;
    else if (typeof cleanup === "function") cleanup();
  } catch (e) {
    toastError(e);
  }
}

// ------------------------------------------------------------------ keyboard

let gPending = 0;
function typing(e) {
  const t = e.target;
  return t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
}

function shortcutsSheet() {
  const rows = [["⌘K", "Ask your knowledge base"], ["/", "Search (on Knowledge)"], ...VIEWS.map((v) => [`g ${v.key}`, `Go to ${v.title}`]), ["Esc", "Close a panel"], ["?", "Show these shortcuts"]];
  openSheet({ title: "Keyboard shortcuts", body: h("dl.shortcuts", rows.map(([k, d]) => [h("dt", k.split(" ").map((x) => h("kbd", x))), h("dd", d)])) });
}

document.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    go("ask", { focus: true });
    return;
  }
  if (e.key === "Escape") {
    if (closeLightbox() || closeSheet()) { e.preventDefault(); return; }
  }
  if (typing(e) || e.metaKey || e.ctrlKey || e.altKey) return;
  if (sheetOpen()) return;
  if (e.key === "?") { e.preventDefault(); shortcutsSheet(); return; }
  if (e.key === "/" && current.id === "knowledge") {
    const s = document.getElementById("kb-search");
    if (s) { e.preventDefault(); s.focus(); }
    return;
  }
  if (e.key === "g") { gPending = Date.now(); return; }
  if (gPending && Date.now() - gPending < 1200) {
    gPending = 0;
    const v = VIEWS.find((x) => x.key === e.key.toLowerCase());
    if (v) { e.preventDefault(); go(v.id); }
  }
});

document.getElementById("sheet").addEventListener("click", (e) => { if (e.target.closest("[data-close]")) closeSheet(); });
document.getElementById("lightbox").addEventListener("click", () => closeLightbox());

// ------------------------------------------------------------------ boot

buildNav();
onStatus(paintStatus);
window.addEventListener("hashchange", route);
refreshStatus(false).finally(() => { route(); refreshStatus(true); });
setInterval(() => { if (!document.hidden) refreshStatus(false); }, 15000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshStatus(false); });
export { state, ICONS };

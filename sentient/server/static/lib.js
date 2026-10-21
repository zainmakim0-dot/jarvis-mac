// Shared helpers: API client, DOM builder, toasts, time formatting, a safe markdown renderer.

// ------------------------------------------------------------------ API

export class ApiError extends Error {
  constructor(status, message, data) {
    super(message);
    this.status = status;
    this.data = data;
  }
  get unavailable() { return this.status === 503; }
}

export async function api(path, { method = "GET", body, signal } = {}) {
  const headers = { Accept: "application/json" };
  const unsafe = method !== "GET" && method !== "HEAD";
  if (unsafe) headers["X-Sentient"] = "1";
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let res;
  try {
    res = await fetch(path, { method, headers, signal, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch (e) {
    if (e.name === "AbortError") throw e;
    throw new ApiError(0, "Can't reach Sentient. Is `sentient serve` still running?");
  }
  let data = null;
  const text = await res.text();
  if (text) {
    try { data = JSON.parse(text); } catch { data = { error: text.slice(0, 300) }; }
  }
  if (!res.ok) throw new ApiError(res.status, (data && data.error) || `Request failed (${res.status})`, data);
  return data;
}

export const get = (p, o) => api(p, o);
export const post = (p, body) => api(p, { method: "POST", body: body ?? {} });
export const put = (p, body) => api(p, { method: "PUT", body });
export const patch = (p, body) => api(p, { method: "PATCH", body });
export const del = (p) => api(p, { method: "DELETE" });

// ------------------------------------------------------------------ DOM

// Views build DOM with `el.append(a, cond ? b : null, [list])`. Make the native append skip
// null/false/"" and flatten arrays, so a missing optional child never renders as the text "null".
for (const proto of [Element.prototype, DocumentFragment.prototype]) {
  const native = proto.append;
  proto.append = function (...nodes) {
    return native.apply(this, nodes.flat(Infinity).filter((n) => n !== null && n !== undefined && n !== false && n !== ""));
  };
}

const SVG_NS = "http://www.w3.org/2000/svg";

/** h("div.card#x", {onclick, class, dataset, ...}, ...children) — text children are always text nodes. */
export function h(spec, attrs, ...children) {
  if (attrs == null || typeof attrs !== "object" || attrs instanceof Node || Array.isArray(attrs)) {
    if (attrs !== undefined && attrs !== null) children.unshift(attrs);
    attrs = {};
  }
  const m = /^([a-z0-9-]+)?((?:[.#][\w-]+)*)$/i.exec(spec) || [];
  const tag = m[1] || "div";
  const el = tag === "svg" || attrs.svg ? document.createElementNS(SVG_NS, tag) : document.createElement(tag);
  for (const part of (m[2] || "").match(/[.#][\w-]+/g) || []) {
    if (part[0] === ".") el.classList.add(part.slice(1)); else el.id = part.slice(1);
  }
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false || k === "svg") continue;
    if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k === "class") String(v).split(/\s+/).filter(Boolean).forEach((c) => el.classList.add(c));
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
    else if (k === "html") el.innerHTML = v; // only ever used with md() output or our own icon SVG strings
    else if (k === "value" && "value" in el) el.value = v;
    else if (k === "checked" || k === "disabled" || k === "selected" || k === "hidden" || k === "required") el[k] = !!v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  append(el, children);
  return el;
}

export function append(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false || c === "") continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

export function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); return el; }

export function icon(name, cls = "") {
  const span = document.createElement("span");
  span.className = "ico " + cls;
  span.setAttribute("aria-hidden", "true");
  span.innerHTML = ICONS[name] || ICONS.dot;
  return span;
}

// Stroke icons drawn for this app (20×20 grid, 1.6 stroke), in the spirit of SF Symbols.
const S = (d, extra = "") => `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" ${extra}>${d}</svg>`;
const F = (d) => `<svg viewBox="0 0 20 20" fill="currentColor">${d}</svg>`;
export const ICONS = {
  today: S('<path d="M4 13.5a6 6 0 0 1 12 0"/><path d="M2 16.5h16"/><path d="M10 3.5v2M4.3 6.3l1.3 1.3M15.7 6.3l-1.3 1.3"/>'),
  ask: S('<path d="M4 4.5h12a1.5 1.5 0 0 1 1.5 1.5v7a1.5 1.5 0 0 1-1.5 1.5H9l-3.5 2.8V14.5H4A1.5 1.5 0 0 1 2.5 13V6A1.5 1.5 0 0 1 4 4.5z"/>'),
  tasks: S('<path d="M5.5 3.5h9A1.5 1.5 0 0 1 16 5v11a1.5 1.5 0 0 1-1.5 1.5h-9A1.5 1.5 0 0 1 4 16V5a1.5 1.5 0 0 1 1.5-1.5z"/><path d="M7 8l1.3 1.3L10.8 7M7 13l1.3 1.3 2.5-2.3M12.5 8.3H14M12.5 13.3H14"/>'),
  knowledge: S('<ellipse cx="10" cy="5" rx="6" ry="2.3"/><path d="M4 5v10c0 1.3 2.7 2.3 6 2.3s6-1 6-2.3V5"/><path d="M4 10c0 1.3 2.7 2.3 6 2.3s6-1 6-2.3"/>'),
  doubletap: S('<rect x="2.5" y="6" width="6.5" height="6.5" rx="1.6"/><rect x="11" y="6" width="6.5" height="6.5" rx="1.6"/><path d="M5.75 15.5v1.5M14.25 15.5v1.5"/>'),
  profile: S('<circle cx="10" cy="7" r="3.2"/><path d="M3.8 17c.8-3.1 3.2-4.8 6.2-4.8s5.4 1.7 6.2 4.8"/>'),
  settings: S('<circle cx="10" cy="10" r="2.6"/><path d="M10 2.5v2.2M10 15.3v2.2M2.5 10h2.2M15.3 10h2.2M4.7 4.7l1.6 1.6M13.7 13.7l1.6 1.6M4.7 15.3l1.6-1.6M13.7 6.3l1.6-1.6"/>'),
  subscription: S('<path d="M15.5 8a5.6 5.6 0 0 0-10.3-1.7M4.5 12a5.6 5.6 0 0 0 10.3 1.7"/><path d="M5 3.5v3h3M15 16.5v-3h-3"/>'),
  meeting_prep: S('<circle cx="7" cy="7.5" r="2.4"/><circle cx="13.6" cy="8.3" r="2"/><path d="M2.8 15.8c.6-2.5 2.2-3.8 4.2-3.8s3.6 1.3 4.2 3.8M12 12.3c.5-.2 1-.3 1.6-.3 1.7 0 3 1.1 3.5 3.3"/>'),
  travel: S('<path d="M17 4.2c-.6-.6-1.7-.5-2.4.2l-2.5 2.5-6.7-2-1.3 1.3 5.4 3.3-2.6 2.6-2.2-.4-1 1 2.9 1.6 1.6 2.9 1-1-.4-2.2 2.6-2.6 3.3 5.4 1.3-1.3-2-6.7 2.5-2.5c.7-.7.8-1.8.2-2.4z"/>'),
  expense: S('<path d="M5 2.8h10v14.4l-1.7-1.2-1.6 1.2-1.7-1.2-1.7 1.2-1.6-1.2L5 17.2z"/><path d="M7.5 7h5M7.5 10h5M7.5 13h3"/>'),
  task: S('<circle cx="10" cy="10" r="7"/><path d="M6.8 10.2l2.2 2.2 4.3-4.6"/>'),
  digest: S('<path d="M3 11.5l2.2-6.3A1.5 1.5 0 0 1 6.6 4.2h6.8a1.5 1.5 0 0 1 1.4 1l2.2 6.3V15a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 3 15z"/><path d="M3 11.5h4l1 2h4l1-2h4"/>'),
  email: S('<rect x="2.5" y="4.5" width="15" height="11" rx="1.8"/><path d="M3 5.5l7 5.2 7-5.2"/>'),
  message: S('<path d="M10 3.5c4.1 0 7.5 2.7 7.5 6s-3.4 6-7.5 6c-.9 0-1.8-.1-2.6-.4L3.8 16.6l1-3A5.6 5.6 0 0 1 2.5 9.5c0-3.3 3.4-6 7.5-6z"/>'),
  note: S('<path d="M5 2.8h7.5L16 6.3v10.9H5z"/><path d="M12.5 2.8v3.5H16M7.5 10h6M7.5 13h4"/>'),
  event: S('<rect x="3" y="4" width="14" height="13" rx="2"/><path d="M3 8h14M7 2.5v3M13 2.5v3"/>'),
  file: S('<path d="M5.5 2.8H11l3.5 3.5v10.9h-9z"/><path d="M11 2.8v3.5h3.5"/>'),
  screenshot: S('<path d="M3 7V4.5A1.5 1.5 0 0 1 4.5 3H7M13 3h2.5A1.5 1.5 0 0 1 17 4.5V7M17 13v2.5a1.5 1.5 0 0 1-1.5 1.5H13M7 17H4.5A1.5 1.5 0 0 1 3 15.5V13"/>'),
  search: S('<circle cx="8.8" cy="8.8" r="5.3"/><path d="M12.8 12.8l4 4"/>'),
  plus: S('<path d="M10 4v12M4 10h12"/>'),
  close: S('<path d="M5.5 5.5l9 9M14.5 5.5l-9 9"/>'),
  check: S('<path d="M4.5 10.5l3.5 3.5 7.5-8"/>'),
  chevron: S('<path d="M7.5 5l5 5-5 5"/>'),
  down: S('<path d="M5 7.5l5 5 5-5"/>'),
  trash: S('<path d="M4 6h12M8 6V4.3h4V6M5.5 6l.7 10.5h7.6L14.5 6"/>'),
  edit: S('<path d="M12.8 4.2l3 3L7.5 15.5 4 16.5l1-3.5z"/>'),
  copy: S('<rect x="6.5" y="6.5" width="10" height="10" rx="1.8"/><path d="M13.5 6.5V4.8A1.3 1.3 0 0 0 12.2 3.5H4.8a1.3 1.3 0 0 0-1.3 1.3v7.4a1.3 1.3 0 0 0 1.3 1.3h1.7"/>'),
  lock: S('<rect x="4" y="8.5" width="12" height="8.5" rx="2"/><path d="M6.8 8.5V6.3a3.2 3.2 0 0 1 6.4 0v2.2"/>'),
  cloud: S('<path d="M6 15.5a3.5 3.5 0 0 1-.5-7 4.8 4.8 0 0 1 9.2 1.3A2.9 2.9 0 0 1 14.5 15.5z"/>'),
  play: F('<path d="M6.5 4.6v10.8a.8.8 0 0 0 1.2.7l8.6-5.4a.8.8 0 0 0 0-1.4L7.7 3.9a.8.8 0 0 0-1.2.7z"/>'),
  stop: F('<rect x="5" y="5" width="10" height="10" rx="2"/>'),
  pause: F('<rect x="5" y="4.5" width="3.4" height="11" rx="1"/><rect x="11.6" y="4.5" width="3.4" height="11" rx="1"/>'),
  sparkle: S('<path d="M10 2.8l1.7 4.6 4.6 1.7-4.6 1.7L10 15.4l-1.7-4.6-4.6-1.7 4.6-1.7z"/><path d="M15.5 13.5l.6 1.4 1.4.6-1.4.6-.6 1.4-.6-1.4-1.4-.6 1.4-.6z"/>'),
  warn: S('<path d="M10 3.2l7.5 13H2.5z"/><path d="M10 8.3v3.5M10 14.2v.1"/>'),
  info: S('<circle cx="10" cy="10" r="7"/><path d="M10 9v4.5M10 6.5v.1"/>'),
  open: S('<path d="M11.5 3.5h5v5M16.5 3.5L9.5 10.5M14 11.5v4A1.5 1.5 0 0 1 12.5 17h-8A1.5 1.5 0 0 1 3 15.5v-8A1.5 1.5 0 0 1 4.5 6h4"/>'),
  send: S('<path d="M3.5 10L16.5 4l-5 12.5-2-5z"/><path d="M9.5 11.5l7-7.5"/>'),
  person: S('<circle cx="10" cy="7" r="3.2"/><path d="M3.8 17c.8-3.1 3.2-4.8 6.2-4.8s5.4 1.7 6.2 4.8"/>'),
  refresh: S('<path d="M16 10a6 6 0 1 1-1.8-4.3M16 3.5v3.7h-3.7"/>'),
  dot: F('<circle cx="10" cy="10" r="3"/>'),
  key: S('<circle cx="6.5" cy="10" r="3.5"/><path d="M10 10h7.5M14.5 10v3M17 10v2"/>'),
  moon: S('<path d="M15.5 12.6A6.5 6.5 0 0 1 7.4 4.5 6.5 6.5 0 1 0 15.5 12.6z"/>'),
};

export const KIND_LABEL = {
  subscription: "Subscription", meeting_prep: "Meeting prep", travel: "Travel", expense: "Expenses",
  task: "Commitment", digest: "Heads-up", email: "Email", message: "Message", note: "Note",
  event: "Event", file: "File", screenshot: "Screenshot",
};

export const SOURCE_LABEL = {
  mail: "Mail", messages: "Messages", notes: "Notes", calendar: "Calendar", files: "Files",
  screenshots: "Screenshots", demo: "Demo persona",
};
export const SOURCE_ICON = {
  mail: "email", messages: "message", notes: "note", calendar: "event", files: "file",
  screenshots: "screenshot", demo: "sparkle",
};

// ------------------------------------------------------------------ toasts

export function toast(message, { kind = "info", action, timeout } = {}) {
  const host = document.getElementById("toasts");
  if (!host) return;
  const el = h("div.toast", { class: `toast-${kind}`, role: kind === "error" ? "alert" : "status" },
    icon(kind === "error" ? "warn" : kind === "ok" ? "check" : "info", "toast-ico"),
    h("span.toast-msg", message),
    action ? h("a.toast-action", { href: action.href, onclick: () => dismiss() }, action.label) : null,
    h("button.toast-x", { type: "button", "aria-label": "Dismiss", onclick: () => dismiss() }, icon("close")));
  host.append(el);
  requestAnimationFrame(() => el.classList.add("in"));
  let t = setTimeout(dismiss, timeout ?? (kind === "error" ? 7000 : 3800));
  el.addEventListener("mouseenter", () => clearTimeout(t));
  el.addEventListener("mouseleave", () => { t = setTimeout(dismiss, 2000); });
  function dismiss() {
    clearTimeout(t);
    el.classList.remove("in");
    el.addEventListener("transitionend", () => el.remove(), { once: true });
    setTimeout(() => el.remove(), 400);
  }
}

export function toastError(e) {
  if (e && e.name === "AbortError") return;
  toast(e instanceof ApiError ? e.message : String(e && e.message ? e.message : e), { kind: "error" });
}

// ------------------------------------------------------------------ time

const DAY = 86400;
const dayStart = (ts) => { const d = new Date(ts * 1000); d.setHours(0, 0, 0, 0); return d.getTime() / 1000; };
export const nowS = () => (window.__sentientNow ?? Date.now() / 1000);

export function clock(ts) {
  return new Date(ts * 1000).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
}

export function shortDate(ts, withYear = false) {
  const d = new Date(ts * 1000);
  const opts = { weekday: "short", day: "numeric", month: "short" };
  if (withYear || d.getFullYear() !== new Date(nowS() * 1000).getFullYear()) opts.year = "numeric";
  return d.toLocaleDateString(undefined, opts);
}

export function longDate(ts) {
  return new Date(ts * 1000).toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" });
}

function hasTime(ts) { const d = new Date(ts * 1000); return d.getHours() !== 0 || d.getMinutes() !== 0; }

/** Due dates people say out loud: "Today at 15:00", "Tomorrow", "Friday", "In 12 days", "2 days ago". */
export function friendlyDue(ts, now = nowS()) {
  if (!ts) return "";
  const days = Math.round((dayStart(ts) - dayStart(now)) / DAY);
  const t = hasTime(ts) ? ` at ${clock(ts)}` : "";
  if (days === 0) return ts < now && hasTime(ts) ? `Earlier today${t.replace(" at", ", ")}` : `Today${t}`;
  if (days === 1) return `Tomorrow${t}`;
  if (days === -1) return "Yesterday";
  if (days > 1 && days < 7) return new Date(ts * 1000).toLocaleDateString(undefined, { weekday: "long" }) + t;
  if (days >= 7 && days <= 30) return `In ${days} days, ${shortDate(ts)}`;
  if (days < -1 && days > -30) return `${-days} days ago`;
  return shortDate(ts, true);
}

export function ago(ts, now = nowS()) {
  if (!ts) return "never";
  const s = Math.max(0, now - ts);
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < DAY && dayStart(ts) === dayStart(now)) return `today at ${clock(ts)}`;
  if (dayStart(now) - dayStart(ts) === DAY) return `yesterday at ${clock(ts)}`;
  if (s < 7 * DAY) return new Date(ts * 1000).toLocaleDateString(undefined, { weekday: "long" }) + ` at ${clock(ts)}`;
  return shortDate(ts);
}

export function duration(s) {
  if (s == null || s < 0) return "";
  if (s < 60) return `${Math.round(s)}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`;
  return `${Math.floor(s / 3600)}h ${Math.round((s % 3600) / 60)}m`;
}

export const num = (n) => (n ?? 0).toLocaleString();
export const plural = (n, one, many = one + "s") => `${num(n)} ${n === 1 ? one : many}`;
export const humanKey = (k) => String(k).replace(/[_.-]+/g, " ").replace(/^\w/, (c) => c.toUpperCase());

// ------------------------------------------------------------------ markdown (safe subset)

export function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

const SAFE_URL = /^(https?:\/\/|mailto:|message:\/\/|\/api\/artifacts\/|#\/)/i;

function inline(s, opts) {
  // s is already HTML-escaped. Protect code spans first.
  const codes = [];
  const links = [];
  s = s.replace(/`([^`]+)`/g, (_, c) => { codes.push(c); return `\u0000${codes.length - 1}\u0000`; });
  s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (m, text, url) => {
    const raw = url.replace(/&amp;/g, "&");
    if (!SAFE_URL.test(raw)) return text;
    const ext = /^https?:/i.test(raw) ? ' target="_blank" rel="noopener noreferrer"' : "";
    links.push(`<a href="${url}"${ext}>${text}</a>`);
    return `\u0001${links.length - 1}\u0001`;
  });
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>").replace(/__([^_]+)__/g, "<strong>$1</strong>");
  s = s.replace(/(^|[^*\w])\*([^*\s][^*]*?)\*(?!\*)/g, "$1<em>$2</em>").replace(/(^|\W)_([^_\s][^_]*?)_(?=\W|$)/g, "$1<em>$2</em>");
  if (opts.citations) {
    s = s.replace(/\[(\d{1,2})\](?!\()/g, (m, n) => opts.citations.has(Number(n))
      ? `<button type="button" class="cite" data-cite="${n}" aria-label="Source ${n}">${n}</button>` : m);
  }
  s = s.replace(/\u0001(\d+)\u0001/g, (_, i) => links[Number(i)]);
  s = s.replace(/\u0000(\d+)\u0000/g, (_, i) => `<code>${codes[Number(i)]}</code>`);
  return s;
}

/** Render a safe subset of markdown to HTML. All input text is escaped before any markup is added. */
export function md(src, opts = {}) {
  const lines = escapeHtml(src || "").replace(/\r\n?/g, "\n").split("\n");
  const out = [];
  let i = 0;
  const para = [];
  const flush = () => { if (para.length) { out.push(`<p>${inline(para.join(" "), opts)}</p>`); para.length = 0; } };
  while (i < lines.length) {
    const line = lines[i];
    if (/^\s*```/.test(line)) {
      flush();
      const buf = [];
      i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) buf.push(lines[i++]);
      i++;
      out.push(`<pre><code>${buf.join("\n")}</code></pre>`);
      continue;
    }
    let m;
    if ((m = /^(#{1,4})\s+(.*)$/.exec(line))) {
      flush();
      const lvl = Math.min(6, m[1].length + (opts.headingOffset ?? 1));
      out.push(`<h${lvl}>${inline(m[2].replace(/\s#+$/, ""), opts)}</h${lvl}>`);
      i++; continue;
    }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { flush(); out.push("<hr>"); i++; continue; }
    if (/^\s*&gt;\s?/.test(line)) {
      flush();
      const buf = [];
      while (i < lines.length && /^\s*&gt;\s?/.test(lines[i])) buf.push(lines[i++].replace(/^\s*&gt;\s?/, ""));
      out.push(`<blockquote>${md_inner(buf, opts)}</blockquote>`);
      continue;
    }
    if (/^\s*([-*+]|\d+[.)])\s+/.test(line)) {
      flush();
      const ordered = /^\s*\d+[.)]\s+/.test(line);
      const items = [];
      while (i < lines.length && (/^\s*([-*+]|\d+[.)])\s+/.test(lines[i]) || (/^\s{2,}\S/.test(lines[i]) && items.length))) {
        if (/^\s*([-*+]|\d+[.)])\s+/.test(lines[i])) items.push(lines[i].replace(/^\s*([-*+]|\d+[.)])\s+/, ""));
        else items[items.length - 1] += " " + lines[i].trim();
        i++;
      }
      const lis = items.map((t) => {
        const task = /^\[( |x)\]\s+/i.exec(t);
        if (task) return `<li class="check${task[1].trim() ? " done" : ""}">${inline(t.slice(task[0].length), opts)}</li>`;
        return `<li>${inline(t, opts)}</li>`;
      });
      out.push(ordered ? `<ol>${lis.join("")}</ol>` : `<ul>${lis.join("")}</ul>`);
      continue;
    }
    if (!line.trim()) { flush(); i++; continue; }
    para.push(line.trim());
    i++;
  }
  flush();
  return out.join("\n");
}
function md_inner(lines, opts) { return md(lines.join("\n").replace(/&gt;/g, ">").replace(/&lt;/g, "<").replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, "&"), opts); }

// ------------------------------------------------------------------ small UI pieces

export function emptyState({ title, body, icon: ic = "sparkle", actions = [] }) {
  return h("div.empty", icon(ic, "empty-ico"), h("h3", title), body ? h("p", body) : null,
    actions.length ? h("div.empty-actions", actions) : null);
}

/** A section that couldn't load: 503 says what is missing, anything else shows the error. */
export function unavailableNote(e, what) {
  const unavailable = e instanceof ApiError && e.unavailable;
  return h("div.notice", { class: unavailable ? "notice-soft" : "notice-bad" },
    icon(unavailable ? "info" : "warn"),
    h("div", h("strong", unavailable ? `${what} isn't available yet` : `Couldn't load ${what.toLowerCase()}`),
      h("p", e && e.message ? e.message : String(e))));
}

export function skeleton(lines = 3, cls = "") {
  return h("div.skeleton", { class: cls, "aria-busy": "true", "aria-label": "Loading" },
    Array.from({ length: lines }, (_, i) => h("div.sk-line", { style: { width: `${[92, 76, 84, 60, 70][i % 5]}%` } })));
}

export function button(label, { kind = "secondary", onclick, ico, title, type = "button", disabled, small } = {}) {
  return h("button.btn", { class: `btn-${kind}${small ? " btn-sm" : ""}`, type, onclick, title, disabled },
    ico ? icon(ico) : null, label ? h("span", label) : null);
}

/** Run an async click handler with the button disabled and a spinner. */
export async function busy(btn, fn) {
  if (btn.disabled) return;
  btn.disabled = true;
  btn.classList.add("is-busy");
  try { return await fn(); } finally { btn.disabled = false; btn.classList.remove("is-busy"); }
}

export function toggle(checked, onchange, label) {
  const input = h("input", { type: "checkbox", role: "switch", checked, "aria-label": label });
  input.addEventListener("change", () => onchange(input.checked, input));
  return h("label.switch", input, h("span.switch-track", h("span.switch-thumb")));
}

export function badge(text, kind = "neutral", ico) {
  return h("span.badge", { class: `badge-${kind}` }, ico ? icon(ico) : null, text);
}

export function kindTile(kind, size = "") {
  return h("span.tile", { class: `tile-${kind} ${size}` }, icon(ICONS[kind] ? kind : "digest"));
}

export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const ta = h("textarea", { style: { position: "fixed", opacity: "0" } }, text);
    document.body.append(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }
}

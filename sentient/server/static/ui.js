// App-wide surfaces shared by the views: the side sheet, the screenshot lightbox, the item drawer,
// and a tiny store for the status the sidebar shows.
import { h, clear, icon, get, md, KIND_LABEL, SOURCE_LABEL, longDate, clock, humanKey, kindTile, toastError, skeleton } from "./lib.js";

// ------------------------------------------------------------------ status store

const listeners = new Set();
export const state = { status: null };
export function onStatus(fn) { listeners.add(fn); return () => listeners.delete(fn); }
export async function refreshStatus(full = false) {
  try {
    const s = await get(`/api/status?full=${full ? "true" : "false"}`);
    // When the server runs on a pinned clock (SENTIENT_NOW, used by demos), relative dates follow it.
    if (s && s.now) window.__sentientNow = Math.abs(s.now - Date.now() / 1000) > 300 ? s.now : undefined;
    state.status = { ...(state.status || {}), ...s };
    for (const fn of listeners) fn(state.status);
    return state.status;
  } catch (e) {
    return null;
  }
}

// ------------------------------------------------------------------ sheet

let lastFocus = null;
let onSheetClose = null;
export function openSheet({ title, sub = "", body, wide = false, onClose } = {}) {
  const sheet = document.getElementById("sheet");
  document.getElementById("sheet-title").textContent = title || "";
  document.getElementById("sheet-sub").textContent = sub || "";
  const b = clear(document.getElementById("sheet-body"));
  if (body) b.append(body);
  sheet.classList.toggle("wide", wide);
  lastFocus = document.activeElement;
  onSheetClose = onClose || null;
  sheet.setAttribute("aria-hidden", "false");
  sheet.classList.add("open");
  setTimeout(() => sheet.querySelector(".sheet-panel [autofocus], .sheet-panel button[data-close]")?.focus(), 30);
  return b;
}
export function setSheetBody(node) { clear(document.getElementById("sheet-body")).append(node); }
export function closeSheet() {
  const sheet = document.getElementById("sheet");
  if (!sheet.classList.contains("open")) return false;
  sheet.classList.remove("open");
  sheet.setAttribute("aria-hidden", "true");
  if (onSheetClose) { const f = onSheetClose; onSheetClose = null; f(); }
  lastFocus?.focus?.();
  return true;
}
export const sheetOpen = () => document.getElementById("sheet").classList.contains("open");

// ------------------------------------------------------------------ lightbox

export function lightbox(src, caption = "") {
  const lb = document.getElementById("lightbox");
  document.getElementById("lightbox-img").src = src;
  document.getElementById("lightbox-cap").textContent = caption;
  lb.classList.add("open");
  lb.setAttribute("aria-hidden", "false");
}
export function closeLightbox() {
  const lb = document.getElementById("lightbox");
  if (!lb.classList.contains("open")) return false;
  lb.classList.remove("open");
  lb.setAttribute("aria-hidden", "true");
  return true;
}

export function shot(url, caption, cls = "") {
  if (!url) return null;
  return h("button.shot", { type: "button", class: cls, onclick: () => lightbox(url, caption), "aria-label": `View screenshot: ${caption}` },
    h("img", { src: url, alt: caption, loading: "lazy" }));
}

// ------------------------------------------------------------------ item drawer (citations, search hits)

const DATA_LABELS = {
  subscription: (d) => [d.service, d.amount != null ? `${d.currency || ""} ${d.amount}`.trim() + (d.period ? ` ${d.period}` : "") : null, d.renews_on ? `renews ${d.renews_on}` : null],
  flight: (d) => [`${d.airline || ""} ${d.flight_number || ""}`.trim(), d.from && d.to ? `${d.from} to ${d.to}` : null, d.depart, d.confirmation ? `confirmation ${d.confirmation}` : null],
  hotel: (d) => [d.name, d.check_in && d.check_out ? `${d.check_in} to ${d.check_out}` : null, d.confirmation ? `confirmation ${d.confirmation}` : null],
  car: (d) => [d.company, d.location, d.pickup],
  receipt: (d) => [d.merchant, d.amount != null ? `${d.currency || ""} ${d.amount}`.trim() : null, d.date, d.business ? "business" : null],
  task: (d) => [d.text, d.due ? `due ${d.due}` : null],
};

export async function openItem(id) {
  const body = h("div.item-drawer", skeleton(6));
  openSheet({ title: "Loading…", body, wide: true });
  try {
    const it = await get(`/api/items/${id}`);
    const sheetTitle = document.getElementById("sheet-title");
    sheetTitle.textContent = it.title || KIND_LABEL[it.kind] || "Item";
    document.getElementById("sheet-sub").textContent = `${SOURCE_LABEL[it.source] || it.source}, ${longDate(it.ts)} at ${clock(it.ts)}`;
    const meta = [];
    if (it.author) meta.push([it.kind === "event" ? "Organizer" : "From", it.author]);
    const parts = Array.isArray(it.participants) ? it.participants.filter((p) => p && p !== it.author) : [];
    if (parts.length) meta.push(["With", parts.slice(0, 8).join(", ") + (parts.length > 8 ? ` and ${parts.length - 8} more` : "")]);
    const m = it.meta || {};
    if (m.location) meta.push(["Where", m.location]);
    if (m.mailbox) meta.push(["Mailbox", m.mailbox]);
    if (m.folder) meta.push(["Folder", m.folder]);
    const link = it.artifact_url || (it.url && /^(message:|https?:)/.test(it.url) ? it.url : null);
    clear(body).append(
      h("div.item-head", kindTile(it.kind, "tile-lg"),
        h("dl.item-meta", meta.map(([k, v]) => [h("dt", k), h("dd", v)]))),
      link ? h("p.item-link", h("a.btn.btn-secondary.btn-sm", { href: link, target: "_blank", rel: "noopener noreferrer" }, icon("open"),
        h("span", it.url && it.url.startsWith("message:") ? "Open in Mail" : "Open original"))) : null,
      it.url && !link ? h("p.item-path", it.url) : null,
      (it.extractions || []).length ? h("div.item-extractions", h("h4", "What Sentient pulled out"),
        h("ul", it.extractions.map((x) => {
          const d = x.data || {};
          const bits = (DATA_LABELS[x.kind] || ((dd) => Object.entries(dd).slice(0, 4).map(([k, v]) => `${humanKey(k)}: ${v}`)))(d).filter(Boolean);
          return h("li", h("span.badge.badge-neutral", humanKey(x.kind)), h("span", bits.join(", ")));
        }))) : null,
      h("div.item-body", it.body ? it.body : h("em", "No text in this item.")),
    );
  } catch (e) {
    document.getElementById("sheet-title").textContent = "Couldn't open this item";
    clear(body).append(h("p.muted", e.message));
    toastError(e);
  }
}

// ------------------------------------------------------------------ markdown sheet (briefs, card bodies)

export function openMarkdown(title, markdown, sub = "") {
  openSheet({ title, sub, wide: true, body: h("div.prose.prose-serif", { html: md(markdown || "_Nothing here yet._", { headingOffset: 1 }) }) });
}

// Ask: a conversation with your knowledge base. Answers cite their sources; [n] opens the item.
import { h, clear, icon, post, md, toastError, shortDate, kindTile, KIND_LABEL, SOURCE_LABEL, button, ApiError } from "../lib.js";
import { openItem } from "../ui.js";

const convo = []; // survives navigation for the life of the page
let els = null;

const SUGGESTIONS = [
  "What's on my calendar tomorrow, and who am I meeting?",
  "Which subscriptions renew in the next two weeks?",
  "When does my next flight leave, and what's the confirmation code?",
  "What did I promise to send someone this week?",
];

export async function render(root, ctx) {
  const log = h("div.chat-log", { role: "log", "aria-live": "polite" });
  const input = h("textarea#ask-input.chat-input", { rows: 1, placeholder: "Ask about your mail, messages, notes, calendar and files…", "aria-label": "Your question" });
  const send = h("button.btn.btn-primary.chat-send", { type: "submit", "aria-label": "Ask" }, icon("send"));
  const form = h("form.chat-composer", input, send);
  root.append(
    h("header.view-head", h("div", h("h1", "Ask"), h("p.view-sub", "Answers come only from what's on this Mac, with the sources they used."))),
    log,
    h("div.chat-dock", form, h("p.chat-hint", h("kbd", "Return"), " to ask, ", h("kbd", "Shift"), h("kbd", "Return"), " for a new line")),
  );
  els = { log, input, form, send };
  const grow = () => { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 180) + "px"; };
  input.addEventListener("input", grow);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); }
  });
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const q = input.value.trim();
    if (!q) return;
    input.value = ""; grow();
    ask(q);
  });
  log.addEventListener("click", (e) => {
    const b = e.target.closest("[data-cite]");
    if (!b) return;
    const msg = convo[Number(b.closest("[data-msg]")?.dataset.msg)];
    const c = msg?.citations?.find((x) => String(x.n) === b.dataset.cite);
    if (c) openItem(c.item_id);
  });
  paint();
  reenter(ctx.route, ctx.opts);
  return () => { els = null; };
}

export function reenter(route, opts = {}) {
  if (!els) return;
  if (opts.cardAction) {
    const { cardId, index, question } = opts.cardAction;
    ask(question, () => post(`/api/cards/${cardId}/actions/${index}`).then((r) => r.result));
  } else {
    const q = route?.params?.get("q");
    if (q) ask(q);
  }
  els.input.focus();
}

async function ask(question, fetcher) {
  convo.push({ role: "user", text: question });
  const msg = { role: "assistant", pending: true };
  convo.push(msg);
  paint();
  try {
    const res = fetcher ? await fetcher() : await post("/api/ask", { question });
    Object.assign(msg, { pending: false, text: res.answer || "", citations: res.citations || [] });
  } catch (e) {
    Object.assign(msg, { pending: false, error: e });
    if (!(e instanceof ApiError && e.unavailable)) toastError(e);
  }
  paint();
}

function paint() {
  if (!els) return;
  const { log } = els;
  clear(log);
  if (!convo.length) {
    log.append(h("div.chat-empty",
      h("div.chat-empty-mark", icon("ask")),
      h("h2", "Ask anything about your own life"),
      h("p", "Sentient searches your knowledge base on this Mac and answers with numbered sources you can open."),
      h("ul.suggestions", SUGGESTIONS.map((s) => h("li", h("button.suggestion", { type: "button", onclick: () => ask(s) }, s))))));
    return;
  }
  convo.forEach((m, i) => log.append(m.role === "user" ? userBubble(m) : answer(m, i)));
  requestAnimationFrame(() => { log.lastElementChild?.scrollIntoView({ block: "end", behavior: "smooth" }); });
}

function userBubble(m) {
  return h("div.msg.msg-user", h("p", m.text));
}

function answer(m, i) {
  const el = h("div.msg.msg-answer", { dataset: { msg: i } });
  el.append(h("span.msg-avatar", { "aria-hidden": "true" }, icon("today")));
  const body = h("div.msg-content");
  el.append(body);
  if (m.pending) {
    body.append(h("div.thinking", { "aria-label": "Thinking" }, h("span"), h("span"), h("span"), h("em", "Reading your knowledge base…")));
    return el;
  }
  if (m.error) {
    const unavailable = m.error instanceof ApiError && m.error.unavailable;
    body.append(h("div.notice", { class: unavailable ? "notice-soft" : "notice-bad" }, icon(unavailable ? "info" : "warn"),
      h("div", h("strong", unavailable ? "Ask isn't available yet" : "Sentient couldn't answer that"), h("p", m.error.message),
        unavailable ? h("p.muted", "Ask needs the knowledge base (intel) and a local model in Ollama. Check Settings, Models.") : null)));
    return el;
  }
  const ns = new Set((m.citations || []).map((c) => Number(c.n)));
  body.append(h("div.prose", { html: md(m.text || "_No answer._", { citations: ns, headingOffset: 3 }) }));
  if (m.citations?.length) {
    body.append(h("ol.citations", m.citations.map((c) => h("li",
      h("button.citation", { type: "button", onclick: () => openItem(c.item_id) },
        h("span.cite-n", String(c.n)), kindTile(c.kind, "tile-xs"),
        h("span.citation-title", c.title || KIND_LABEL[c.kind] || "Untitled"),
        h("span.citation-meta", [SOURCE_LABEL[c.source] || c.source, c.ts ? shortDate(c.ts) : null].filter(Boolean).join(", ")))))));
  }
  const q = convo[i - 1]?.text;
  if (q) body.append(h("div.msg-tools", button("Ask again", { small: true, kind: "quiet", ico: "refresh", onclick: () => ask(q) })));
  return el;
}

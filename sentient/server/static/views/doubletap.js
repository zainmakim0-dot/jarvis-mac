// Double Tap: the hotkey's status, the voice Sentient writes in, and a box to try it.
import { h, clear, icon, get, post, put, patch, md, toast, toastError, num, humanKey, unavailableNote, skeleton, button,
  busy, toggle, badge, copyText, ApiError } from "../lib.js";

const KEYS = {
  right_option: ["⌥", "Right Option"], left_option: ["⌥", "Left Option"], right_command: ["⌘", "Right Command"],
  right_control: ["⌃", "Right Control"], right_shift: ["⇧", "Right Shift"], fn: ["fn", "Fn"],
};

export async function render(root, ctx) {
  const status = h("section.panel.dt-status", skeleton(4));
  const voice = h("section.panel.dt-voice", h("div.section-head", h("h2", "Your voice")), skeleton(6));
  const tryit = h("section.panel.dt-try");
  root.append(
    h("header.view-head", h("div", h("h1", "Double Tap"), h("p.view-sub", "Tap a key twice in any text field and Sentient drafts the reply you would write. Nothing is sent until you press send."))),
    status,
    h("div.dt-grid", tryit, voice),
  );
  paintTry(tryit);
  const [st, vp] = await Promise.allSettled([get("/api/doubletap/status"), get("/api/voice")]);
  if (!ctx.alive()) return;
  if (st.status === "fulfilled") paintStatus(status, st.value); else clear(status).append(unavailableNote(st.reason, "Double Tap status"));
  paintVoice(voice, vp.status === "fulfilled" ? vp.value : null, vp.reason);
  const iv = setInterval(async () => {
    if (document.hidden) return;
    try { paintStatus(status, await get("/api/doubletap/status")); } catch { /* keep the last one */ }
  }, 10000);
  return () => clearInterval(iv);
}

// ------------------------------------------------------------------ status

function paintStatus(panel, s) {
  const [glyph, keyName] = KEYS[s.key] || ["⌥", humanKey(s.key || "right_option")];
  const rows = [];
  rows.push(h("li.dt-row", h("span.dt-row-name", "Accessibility"),
    s.accessibility === true ? badge("Granted", "ok", "check")
      : s.accessibility === false ? h("span.dt-row-val", badge("Not granted", "warn", "warn"), h("a.btn.btn-secondary.btn-sm", { href: s.accessibility_url }, "Open System Settings"))
        : badge("Unknown", "neutral"),
    h("span.dt-row-help", "Needed to read the text field you're in and to put the draft there.")));
  rows.push(h("li.dt-row", h("span.dt-row-name", "Listener"),
    s.listener_running ? badge("Running", "ok", "dot") : badge("Not running", "neutral"),
    h("span.dt-row-help", s.listener_running ? `Checked in ${Math.round(s.heartbeat_age)}s ago.`
      : h("span", "Start it with ", h("code", "sentient menubar"), " (menu bar icon and hotkey) or ", h("code", "sentient doubletap"), " (hotkey only)."))));
  if (!s.available) rows.push(h("li.dt-row", h("span.dt-row-name", "Drafting"), badge("Not installed", "warn"), h("span.dt-row-help", s.unavailable_reason || "")));
  clear(panel).append(
    h("div.dt-hero",
      h("div.keycaps", { "aria-label": `${keyName}, tapped twice` }, h("kbd.keycap", glyph), h("kbd.keycap.second", glyph)),
      h("div.dt-hero-text",
        h("h2", `Tap ${keyName} twice`),
        h("p", `Within ${s.interval_ms || 350} ms, with nothing else pressed. ${s.confirm ? "The draft opens in a small panel: Return inserts it, Esc dismisses it." : "The draft goes straight into the field."}`)),
      h("div.dt-enable", h("span", s.enabled ? "On" : "Off"), toggle(!!s.enabled, async (on, input) => {
        try { await patch("/api/settings", { doubletap: { enabled: on } }); toast(on ? "Double Tap on" : "Double Tap off", { kind: "ok" }); panel.querySelector(".dt-enable > span").textContent = on ? "On" : "Off"; }
        catch (e) { input.checked = !on; toastError(e); }
      }, "Double Tap"))),
    h("ul.group-list.dt-rows", rows));
}

// ------------------------------------------------------------------ voice

const STAT_FORMAT = {
  avg_words: (v) => `${Math.round(v)} words on average`, median_words: (v) => `${Math.round(v)} words typically`,
  emoji_rate: (v) => `${Math.round(v * 100)}% of messages use emoji`, exclamation_rate: (v) => `${Math.round(v * 100)}% use exclamation marks`,
  lowercase_start_rate: (v) => `${Math.round(v * 100)}% start in lowercase`, contraction_rate: (v) => `${Math.round(v * 100)}% use contractions`,
};

function statEntries(stats) {
  const out = [];
  const walk = (obj, prefix) => {
    for (const [k, v] of Object.entries(obj || {})) {
      if (out.length >= 12) return;
      const key = prefix ? `${prefix} ${humanKey(k).toLowerCase()}` : humanKey(k);
      if (typeof v === "number") out.push([key, STAT_FORMAT[k] ? STAT_FORMAT[k](v) : (v > 0 && v < 1 ? `${Math.round(v * 100)}%` : num(Math.round(v * 10) / 10))]);
      else if (typeof v === "string" && v.length < 80) out.push([key, v]);
      else if (Array.isArray(v) && v.length && v.every((x) => typeof x === "string")) out.push([key, v.slice(0, 4).map((x) => `“${x}”`).join(", ")]);
      else if (v && typeof v === "object" && !Array.isArray(v) && !prefix) walk(v, humanKey(k));
    }
  };
  walk(stats, "");
  return out;
}

function paintVoice(panel, data, err) {
  clear(panel).append(h("div.section-head", h("h2", "Your voice")));
  if (!data) { panel.append(unavailableNote(err, "Your voice profile")); return; }
  const vp = data.profile || {};
  const stats = vp.stats || {};
  const guide = vp.guide || vp.style_guide || vp.style || "";
  const counts = vp.counts || {};
  const samples = (counts.email || 0) + (counts.message || 0) || vp.samples || null;
  const rebuild = button("Rebuild from my writing", { small: true, kind: "secondary", ico: "refresh" });
  rebuild.addEventListener("click", () => busy(rebuild, async () => {
    try { const d = await post("/api/voice/rebuild"); toast("Voice profile rebuilt", { kind: "ok" }); paintVoice(panel, d); }
    catch (e) { toastError(e); }
  }));
  panel.querySelector(".section-head").append(rebuild);
  panel.append(h("p.panel-note", samples ? `Learned from ${num(samples)} things you wrote: ${num(counts.email || 0)} sent emails and ${num(counts.message || 0)} of your Messages conversations.` : "Learned from your sent mail and your side of Messages. Nothing to learn from yet."));
  const table = channelTable(stats);
  if (table) panel.append(table);
  else {
    const entries = statEntries(stats);
    if (entries.length) panel.append(h("dl.voice-stats", entries.map(([k, v]) => h("div", h("dt", k), h("dd", v)))));
  }
  panel.append(h("h3.sub-head", "Style guide"),
    guide ? h("div.prose.voice-guide", { html: md(guide, { headingOffset: 3 }) }) : h("p.muted", "No style guide yet. It is written overnight, or press Rebuild."));
  const notes = h("textarea.voice-notes", { rows: 4, placeholder: "e.g. I sign off with just my initial. Never use “Hope this finds you well”. With family I write in Spanish.", "aria-label": "Your notes for Double Tap" }, data.notes || "");
  const save = button("Save notes", { small: true, kind: "secondary" });
  save.addEventListener("click", () => busy(save, async () => {
    try { const d = await put("/api/voice/notes", { notes: notes.value }); toast("Notes saved. Drafts will follow them.", { kind: "ok" }); paintVoice(panel, d); }
    catch (e) { toastError(e); }
  }));
  panel.append(h("h3.sub-head", "Your notes"), h("p.panel-note", "Added to the style guide for every draft."), notes, h("div.right", save));
}

const pct = (v) => (v == null ? "" : `${Math.round(v * 100)}%`);
const topForm = (entries) => {
  const e = Array.isArray(entries) ? entries[0] : null;
  if (!e) return "";
  const f = e.form === "none" ? "None" : `“${String(e.form).replace(/\n/g, " / ")}”`;
  return `${f} (${pct(e.share)})`;
};

/** Email vs Messages side by side: what a reader would notice about how you write. */
function channelTable(stats) {
  const chans = [["email", "Email"], ["message", "Messages"]].filter(([k]) => stats?.[k]?.n);
  if (!chans.length) return null;
  const rows = [
    ["Written", (s) => num(s.n)],
    ["Typical length", (s) => s.length_words ? `${s.length_words.p25}–${s.length_words.p75} words` : ""],
    ["Greeting", (s) => topForm(s.greetings?.all)],
    ["Sign-off", (s) => topForm(s.signoffs?.all)],
    ["Starts with a capital", (s) => pct(s.capitalised_start)],
    ["Exclamation marks", (s) => s.punctuation ? `${pct(s.punctuation.exclamation)} of messages` : ""],
    ["Emoji", (s) => s.emoji ? `${pct(s.emoji.rate)}${s.emoji.top?.length ? "  " + s.emoji.top.slice(0, 4).join(" ") : ""}` : ""],
    ["Contractions", (s) => pct(s.contractions)],
    ["Phrases", (s) => (s.phrases || []).slice(0, 3).map((p) => `“${p.phrase}”`).join(", ")],
  ];
  return h("table.voice-table",
    h("thead", h("tr", h("th", ""), chans.map(([, l]) => h("th", l)))),
    h("tbody", rows.map(([label, fn]) => {
      const vals = chans.map(([k]) => fn(stats[k]) || "");
      return vals.some(Boolean) ? h("tr", h("th", { scope: "row" }, label), vals.map((v) => h("td", v || "–"))) : null;
    })));
}

// ------------------------------------------------------------------ try it

function paintTry(panel) {
  const thread = h("textarea#dt-thread", { rows: 7, placeholder: "Paste a message you received.\n\nHi! Are you still OK to move our call to Thursday at 3? Also, could you send over the deck from last week?", "aria-label": "Message to reply to" });
  const recipient = h("input#dt-recipient", { type: "text", placeholder: "Name or email (optional)" });
  const kind = h("select#dt-kind", ["message", "email", "chat", "other"].map((k) => h("option", { value: k }, { message: "Message", email: "Email", chat: "Chat", other: "Other" }[k])));
  const instr = h("input#dt-instructions", { type: "text", placeholder: "e.g. say yes but not before 4, keep it short" });
  const go = button("Draft reply", { kind: "primary", ico: "sparkle", type: "submit" });
  const out = h("div.draft-out", { hidden: true });
  const form = h("form.try-form",
    h("label.field", { for: "dt-thread" }, h("span.field-label", "Message"), thread),
    h("div.field-row",
      h("label.field", { for: "dt-recipient" }, h("span.field-label", "To"), recipient),
      h("label.field.field-narrow", { for: "dt-kind" }, h("span.field-label", "Kind"), kind)),
    h("label.field", { for: "dt-instructions" }, h("span.field-label", "Instructions", h("span.optional", " optional")), instr),
    h("div.form-foot", h("p.muted", "Drafted on this Mac with your local model."), go));
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (!thread.value.trim()) { thread.focus(); toast("Paste a message to reply to first", { kind: "error" }); return; }
    busy(go, () => draft());
  });
  async function draft() {
    out.hidden = false;
    clear(out).append(h("div.thinking", h("span"), h("span"), h("span"), h("em", "Writing it the way you would…")));
    try {
      const d = await post("/api/draft", { thread: thread.value, recipient: recipient.value, kind: kind.value, instructions: instr.value });
      const text = h("p.draft-text", d.text || "");
      const meta = [d.model, d.ms != null ? `${(d.ms / 1000).toFixed(1)}s` : null,
        d.examples_used != null ? `${Array.isArray(d.examples_used) ? d.examples_used.length : d.examples_used} of your messages as examples` : null,
        d.kb_hits != null ? `${Array.isArray(d.kb_hits) ? d.kb_hits.length : d.kb_hits} facts from your knowledge base` : null].filter(Boolean);
      const copy = button("Copy", { small: true, kind: "secondary", ico: "copy" });
      copy.addEventListener("click", async () => { await copyText(d.text || ""); copy.querySelector("span:last-child").textContent = "Copied"; setTimeout(() => { copy.querySelector("span:last-child").textContent = "Copy"; }, 1500); });
      const again = button("Try again", { small: true, kind: "quiet", ico: "refresh", onclick: () => busy(go, () => draft()) });
      clear(out).append(h("div.draft-head", h("span.draft-label", d.recipient ? `Draft to ${d.recipient}` : "Draft"), h("div.draft-tools", again, copy)), text,
        meta.length ? h("p.draft-meta", meta.join(", ")) : null);
    } catch (e) {
      clear(out).append(unavailableNote(e, "Drafting"));
      if (!(e instanceof ApiError && e.unavailable)) toastError(e);
    }
  }
  clear(panel).append(h("div.section-head", h("h2", "Try it")), form, out);
}

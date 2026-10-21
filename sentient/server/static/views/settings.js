// Settings: models, privacy, the overnight window, folders for Files, Double Tap, the agent's approval rules.
import { h, clear, icon, get, patch, toast, toastError, unavailableNote, skeleton, button, busy, toggle, badge, humanKey } from "../lib.js";
import { refreshStatus } from "../ui.js";

const ROLES = {
  fast: "Extraction, classification and short summaries, all night long.",
  smart: "Your briefing, meeting prep, answers in Ask and Double Tap drafts.",
  agent: "Decides each step when Sentient works in its browser or a Mac app.",
  embed: "Turns text into vectors for search. Falls back to a simple on-device method if missing.",
};
const DT_KEYS = { right_option: "Right Option ⌥", left_option: "Left Option ⌥", right_command: "Right Command ⌘", right_control: "Right Control ⌃", right_shift: "Right Shift ⇧", fn: "Fn" };

export async function render(root, ctx) {
  const body = h("div.settings", skeleton(8));
  root.append(h("header.view-head", h("div", h("h1", "Settings"), h("p.view-sub", "Changes save as you make them."))), body);
  let data, status;
  try {
    [data, status] = await Promise.all([get("/api/settings"), refreshStatus(true)]);
  } catch (e) { clear(body).append(unavailableNote(e, "Settings")); return; }
  if (!ctx.alive()) return;
  paint(body, data, status || {});
}

async function save(p, what) {
  try {
    const d = await patch("/api/settings", p);
    toast(`Saved ${what}`, { kind: "ok", timeout: 2200 });
    return d;
  } catch (e) { toastError(e); return null; }
}

function section(title, note, ...rows) {
  return h("section.panel.settings-section", h("div.section-head", h("h2", title)), note ? h("p.panel-note", note) : null, h("ul.group-list.form-list", rows));
}
function row(label, help, control, extra) {
  return h("li.form-row", h("div.form-label", h("span.form-name", label), help ? h("span.form-help", help) : null), h("div.form-control", control, extra || null));
}
function inputSaver(input, makePatch, what, { revert } = {}) {
  let last = input.value;
  const commit = async () => {
    if (input.value === last) return;
    const d = await save(makePatch(input.value), what);
    if (d) last = input.value; else if (revert !== false) input.value = last;
  };
  input.addEventListener("change", commit);
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && input.tagName !== "TEXTAREA") { e.preventDefault(); input.blur(); } });
  return input;
}

function paint(body, data, status) {
  const s = data.settings;
  const models = status.models || {};
  clear(body);

  // ---- privacy
  const cloudNote = h("p.cloud-note", { class: s.allow_cloud ? "on" : "" });
  const setNote = (on) => {
    clear(cloudNote).append(icon(on ? "cloud" : "lock"),
      h("span", on
        ? "Cloud models are allowed. When on, the text sent to that role leaves your Mac: for the smart role that means your questions, the passages Sentient retrieves for them, and meeting notes. Roles still set to ollama stay on this Mac."
        : "Off. Every model runs on this Mac through Ollama, and your knowledge base never leaves it."));
    cloudNote.classList.toggle("on", on);
  };
  setNote(s.allow_cloud);
  const keys = Object.entries(data.cloud_keys || {}).map(([p, ok]) => badge(`${({ gemini: "Gemini", openrouter: "OpenRouter", anthropic: "Anthropic" })[p] || humanKey(p)} key ${ok ? "found" : "not set"}`, ok ? "ok" : "neutral"));
  body.append(section("Privacy", null,
    row("Allow cloud models", "Only used by roles you point at a cloud provider below.",
      toggle(s.allow_cloud, async (on, input) => { const d = await save({ allow_cloud: on }, "cloud setting"); if (!d) input.checked = !on; else { setNote(on); refreshStatus(true); } }, "Allow cloud models")),
    h("li.form-row.form-row-note", cloudNote, keys.length ? h("div.key-badges", keys) : null)));

  // ---- models
  const modelRows = Object.keys(ROLES).map((role) => {
    const m = models[role] || {};
    const input = h("input.mono-input", { type: "text", value: s.models[role], spellcheck: "false", "aria-label": `${role} model` });
    const st = h("span.model-status");
    const paintSt = (mm) => clear(st).append(
      mm.ok === undefined ? badge("Checking…", "neutral") : mm.ok ? badge("Available", "ok", "check") : badge("Unavailable", "warn", "warn"),
      mm.cloud ? badge("Cloud", "accent", "cloud") : badge("On this Mac", "neutral", "lock"),
      mm.ok === false && mm.detail ? h("span.model-detail", mm.detail) : null);
    paintSt(m);
    inputSaver(input, (v) => ({ models: { [role]: v.trim() } }), `${role} model`);
    input.addEventListener("change", async () => { const x = await refreshStatus(true); const mm = x?.models?.[role]; if (mm) paintSt(mm); });
    return row(humanKey(role), ROLES[role], input, st);
  });
  body.append(section("Models", "Ids look like provider:model, for example ollama:qwen2.5:14b. Providers: ollama (on this Mac), gemini, openrouter, anthropic.", ...modelRows));

  // ---- overnight
  const o = s.overnight;
  const ws = inputSaver(h("input", { type: "time", value: o.window_start, "aria-label": "Window starts" }), (v) => ({ overnight: { window_start: v } }), "overnight window");
  const we = inputSaver(h("input", { type: "time", value: o.window_end, "aria-label": "Window ends" }), (v) => ({ overnight: { window_end: v } }), "overnight window");
  const idle = inputSaver(h("input.num-input", { type: "number", min: 0, max: 240, value: o.min_idle_minutes, "aria-label": "Minutes away" }), (v) => ({ overnight: { min_idle_minutes: Number(v) } }), "idle time");
  body.append(section("Overnight", "Heavy work waits for the night window. Sentient stops early if you come back or unplug.",
    row("Window", "Local time. It may cross midnight.", h("div.time-range", ws, h("span.muted", "to"), we)),
    row("Only while charging", null, toggle(o.require_ac_power, async (on, input) => { if (!await save({ overnight: { require_ac_power: on } }, "power setting")) input.checked = !on; }, "Only while charging")),
    row("Away for at least", "Minutes without keyboard or mouse before starting.", h("div.with-unit", idle, h("span.muted", "minutes")))));

  // ---- files
  const folders = [...(s.files.folders || [])];
  const chips = h("ul.chips");
  const addIn = h("input.mono-input", { type: "text", placeholder: "~/Projects", "aria-label": "Add a folder" });
  const paintChips = () => clear(chips).append(folders.map((f, i) => h("li.chip", h("span", f), h("button.chip-x", { type: "button", "aria-label": `Remove ${f}`, onclick: async () => {
    const next = folders.filter((_, j) => j !== i);
    if (await save({ files: { folders: next } }, "folders")) { folders.splice(i, 1); paintChips(); }
  } }, icon("close")))));
  paintChips();
  const addBtn = button("Add folder", { small: true, kind: "secondary", ico: "plus" });
  const addFolder = () => busy(addBtn, async () => {
    const v = addIn.value.trim();
    if (!v || folders.includes(v)) return;
    if (await save({ files: { folders: [...folders, v] } }, "folders")) { folders.push(v); addIn.value = ""; paintChips(); }
  });
  addBtn.addEventListener("click", addFolder);
  addIn.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); addFolder(); } });
  const exts = inputSaver(h("input.mono-input", { type: "text", value: (s.files.extensions || []).join(", "), spellcheck: "false", "aria-label": "File types" }),
    (v) => ({ files: { extensions: v.split(/[\s,]+/).filter(Boolean).map((x) => (x.startsWith(".") ? x : "." + x).toLowerCase()) } }), "file types");
  body.append(section("Files", "Folders the Files source reads. Sentient only reads them; it never moves or changes a file.",
    row("Folders", null, h("div.folder-edit", chips, h("div.inline-add", addIn, addBtn))),
    row("File types", "Comma separated.", exts)));

  // ---- double tap
  const dt = s.doubletap;
  const keySel = h("select", { "aria-label": "Double Tap key" }, Object.entries(DT_KEYS).map(([k, label]) => h("option", { value: k, selected: k === dt.key }, label)));
  inputSaver(keySel, (v) => ({ doubletap: { key: v } }), "Double Tap key");
  const interval = inputSaver(h("input.num-input", { type: "number", min: 150, max: 1500, step: 25, value: dt.interval_ms, "aria-label": "Tap interval" }), (v) => ({ doubletap: { interval_ms: Number(v) } }), "tap interval");
  const roleSel = h("select", { "aria-label": "Model for drafts" }, [["smart", "Smart: better drafts"], ["fast", "Fast: snappier, rougher"]].map(([k, l]) => h("option", { value: k, selected: k === dt.model_role }, l)));
  inputSaver(roleSel, (v) => ({ doubletap: { model_role: v } }), "draft model");
  body.append(section("Double Tap", null,
    row("Enabled", null, toggle(dt.enabled, async (on, input) => { if (!await save({ doubletap: { enabled: on } }, "Double Tap")) input.checked = !on; }, "Double Tap enabled")),
    row("Key", "Tap it twice, alone, to draft.", keySel),
    row("Time between taps", "Longer is easier to trigger, shorter avoids accidents.", h("div.with-unit", interval, h("span.muted", "ms"))),
    row("Show the draft first", "Off inserts the draft straight into the field.", toggle(dt.confirm, async (on, input) => { if (!await save({ doubletap: { confirm: on } }, "Double Tap")) input.checked = !on; }, "Show the draft first")),
    row("Model for drafts", null, roleSel)));

  // ---- agent
  const a = s.agent;
  const kw = inputSaver(h("textarea.mono-input", { rows: 3, spellcheck: "false", "aria-label": "Approval words" }, (a.approval_keywords || []).join(", ")),
    (v) => ({ agent: { approval_keywords: v.split(",").map((x) => x.trim()).filter(Boolean) } }), "approval words");
  const steps = inputSaver(h("input.num-input", { type: "number", min: 1, max: 200, value: a.max_steps, "aria-label": "Maximum steps" }), (v) => ({ agent: { max_steps: Number(v) } }), "step limit");
  body.append(section("Agent", "Sentient pauses for your approval before clicking anything that matches these words, and before submitting forms that send data.",
    row("Ask me before", "Comma separated.", kw),
    row("Step limit", "Stop a task that takes more steps than this.", steps)));

  body.append(h("p.settings-foot.muted", `Your data lives in ${status.home || "your Sentient folder"}.`));
}

// Profile: the facts Sentient uses to fill forms. Inferred ones are marked until you confirm them.
import { h, clear, icon, get, put, del, toast, toastError, humanKey, ago, unavailableNote, skeleton, button, busy, badge, emptyState } from "../lib.js";

const SUGGESTED = ["full_name", "first_name", "last_name", "email", "phone", "date_of_birth", "address_line1", "address_line2",
  "city", "postcode", "country", "company", "job_title", "passport_number", "passport_expiry", "nationality", "frequent_flyer",
  "dietary", "seat_preference", "emergency_contact"];

const GROUPS = [
  ["You", ["name", "full_name", "first_name", "last_name", "date_of_birth", "nationality", "pronouns"]],
  ["Contact", ["email", "work_email", "phone", "mobile", "emergency_contact"]],
  ["Address", ["address", "address_line1", "address_line2", "city", "postcode", "zip", "state", "country"]],
  ["Work", ["company", "job_title", "employer", "work_address"]],
  ["Travel", ["passport_number", "passport_expiry", "frequent_flyer", "seat_preference", "dietary", "known_traveler"]],
];

export async function render(root) {
  const list = h("div.profile-list", skeleton(6));
  const keyIn = h("input#pf-key", { type: "text", placeholder: "Fact, e.g. passport_expiry", list: "pf-suggest", "aria-label": "Fact name", autocomplete: "off" });
  const valIn = h("input#pf-val", { type: "text", placeholder: "Value", "aria-label": "Value" });
  const add = button("Add", { kind: "primary", type: "submit", ico: "plus" });
  const form = h("form.profile-add", keyIn, valIn, add, h("datalist#pf-suggest", SUGGESTED.map((k) => h("option", { value: k }))));
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const k = keyIn.value.trim().toLowerCase().replace(/\s+/g, "_");
    if (!k || !valIn.value.trim()) { (k ? valIn : keyIn).focus(); return; }
    busy(add, async () => {
      try { const d = await put("/api/profile", { [k]: valIn.value.trim() }); keyIn.value = ""; valIn.value = ""; paint(list, d.facts); toast(`Saved ${humanKey(k).toLowerCase()}`, { kind: "ok" }); keyIn.focus(); }
      catch (err) { toastError(err); }
    });
  });
  root.append(
    h("header.view-head", h("div", h("h1", "Profile"), h("p.view-sub", "What Sentient types into forms for you. It stays on this Mac. Anything marked Found was inferred from your data: check it, and edit it to make it yours."))),
    h("section.panel", h("div.section-head", h("h2", "Add a fact")), form),
    list);
  try { paint(list, (await get("/api/profile")).facts); }
  catch (e) { clear(list).append(unavailableNote(e, "Your profile")); }
}

function paint(list, facts) {
  clear(list);
  if (!facts.length) {
    list.append(emptyState({ icon: "profile", title: "No facts yet", body: "Sentient fills this in from your mail and contacts overnight (your name, email, phone, address). Add anything else you want forms filled with, like a passport expiry or frequent-flyer number." }));
    return;
  }
  const byKey = new Map(facts.map((f) => [f.key, f]));
  const used = new Set();
  for (const [title, keys] of GROUPS) {
    const rows = keys.filter((k) => byKey.has(k)).map((k) => { used.add(k); return byKey.get(k); });
    if (rows.length) list.append(group(title, rows, list));
  }
  const rest = facts.filter((f) => !used.has(f.key));
  if (rest.length) list.append(group("Other", rest, list));
}

function group(title, rows, list) {
  return h("section.panel.profile-group", h("div.section-head", h("h2", title)), h("ul.group-list.facts", rows.map((f) => factRow(f, list))));
}

function factRow(f, list) {
  const li = h("li.fact-row");
  const view = () => {
    clear(li).append(
      h("span.fact-key", humanKey(f.key)),
      h("span.fact-val", f.value),
      f.source === "inferred" ? badge("Found", "accent", null) : badge("Yours", "neutral"),
      h("span.fact-tools",
        h("button.icon-btn", { type: "button", title: "Edit", "aria-label": `Edit ${humanKey(f.key)}`, onclick: edit }, icon("edit")),
        h("button.icon-btn", { type: "button", title: "Delete", "aria-label": `Delete ${humanKey(f.key)}`, onclick: remove }, icon("trash"))));
    li.title = f.source === "inferred" ? `Found in your data ${ago(f.updated)}. Editing it makes it yours.` : `Saved ${ago(f.updated)}`;
  };
  const edit = () => {
    const input = h("input.fact-input", { type: "text", value: f.value, "aria-label": humanKey(f.key) });
    const save = button(f.source === "inferred" ? "Confirm" : "Save", { small: true, kind: "primary" });
    const cancel = button("Cancel", { small: true, kind: "quiet", onclick: view });
    const doSave = () => busy(save, async () => {
      try { const d = await put("/api/profile", { [f.key]: input.value }); paint(list, d.facts); toast(input.value.trim() ? `Saved ${humanKey(f.key).toLowerCase()}` : `Removed ${humanKey(f.key).toLowerCase()}`, { kind: "ok" }); }
      catch (e) { toastError(e); }
    });
    save.addEventListener("click", doSave);
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") doSave(); if (e.key === "Escape") { e.stopPropagation(); view(); } });
    clear(li).append(h("span.fact-key", humanKey(f.key)), input, h("span.fact-tools", cancel, save));
    input.focus(); input.select();
  };
  const remove = async () => {
    try { const d = await del(`/api/profile/${encodeURIComponent(f.key)}`); paint(list, d.facts); toast(`Deleted ${humanKey(f.key).toLowerCase()}`, { kind: "ok" }); }
    catch (e) { toastError(e); }
  };
  li.addEventListener("dblclick", (e) => { if (!e.target.closest("button, input")) edit(); });
  view();
  return li;
}

// Sentient page observation: numbers the visible interactive elements of this frame with stable
// data-sentient-ref attributes (kept across observations of the same page) and returns a compact
// description of each, plus a bounded visible-text excerpt. Called once per frame by web.py.
(args) => {
  const start = (args && args.start) || 1;
  const maxEls = (args && args.max) || 150;
  const maxText = (args && args.maxText) || 4000;
  let next = start;
  const doc = document;
  const T = (s) => (s == null ? "" : String(s)).replace(/\s+/g, " ").trim();
  const SEL = [
    "a[href]", "button", "input", "select", "textarea", "summary",
    "[role=button]", "[role=link]", "[role=checkbox]", "[role=radio]", "[role=tab]", "[role=menuitem]",
    "[role=option]", "[role=switch]", "[role=combobox]", "[role=textbox]", "[role=searchbox]",
    "[contenteditable='']", "[contenteditable=true]", "[onclick]", "[tabindex='0']",
  ].join(",");
  const CLICKY = "a[href],button,[role=button],[role=link],[role=menuitem],[role=tab],summary";

  function shown(el) {
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || cs.visibility === "collapse") return false;
    if (el.closest("[hidden],[inert],[aria-hidden='true']")) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    if (parseFloat(cs.opacity) === 0) return false;
    return true;
  }

  function textOf(node) {
    // text of a label/container without the text of controls nested in it (select options etc.)
    if (!node) return "";
    const c = node.cloneNode(true);
    c.querySelectorAll("select,textarea,input,script,style,sentient-cursor").forEach((x) => x.remove());
    return T(c.innerText !== undefined && c.innerText !== "" ? c.innerText : c.textContent);
  }

  function nameOf(el, tag, type) {
    let t = el.getAttribute("aria-label");
    if (T(t)) return T(t);
    const lb = el.getAttribute("aria-labelledby");
    if (lb) {
      t = lb.split(/\s+/).map((id) => doc.getElementById(id)).filter(Boolean).map(textOf).join(" ");
      if (T(t)) return T(t);
    }
    if (el.labels && el.labels.length) {
      t = Array.from(el.labels).map(textOf).join(" ");
      if (T(t)) return T(t);
    }
    if (tag === "input" && ["submit", "button", "reset"].includes(type)) return T(el.value) || (type === "submit" ? "Submit" : type);
    if (tag === "input" && type === "image") return T(el.alt || el.value || "Submit");
    if (["button", "a", "summary"].includes(tag) || el.getAttribute("role") || el.hasAttribute("onclick") || el.isContentEditable) {
      t = textOf(el);
      if (t) return t.slice(0, 120);
      const img = el.querySelector("img[alt],svg[aria-label]");
      if (img) return T(img.getAttribute("alt") || img.getAttribute("aria-label"));
    }
    t = el.getAttribute("title") || el.getAttribute("placeholder");
    if (T(t)) return T(t);
    // a label-ish neighbour: <td>Email</td><td><input></td>, or <span>Email</span><input>
    const prev = el.previousElementSibling;
    if (prev && !prev.matches(SEL) && T(prev.innerText).length < 60 && T(prev.innerText)) return T(prev.innerText);
    const cell = el.closest("td,dd");
    if (cell && cell.previousElementSibling && T(cell.previousElementSibling.innerText).length < 60)
      return T(cell.previousElementSibling.innerText);
    return T(el.getAttribute("name") || el.id || "");
  }

  function roleOf(el, tag, type) {
    const r = el.getAttribute("role");
    if (r) return r;
    if (tag === "a") return "link";
    if (tag === "button" || tag === "summary") return "button";
    if (tag === "select") return el.multiple ? "listbox" : "select";
    if (tag === "textarea") return "textarea";
    if (tag === "input") {
      if (["submit", "button", "reset", "image"].includes(type)) return "button";
      if (type === "checkbox") return "checkbox";
      if (type === "radio") return "radio";
      if (type === "range") return "slider";
      if (type === "file") return "file";
      if (type === "search") return "searchbox";
      return "textbox";
    }
    if (el.isContentEditable) return "textbox";
    return "button";
  }

  function submitName(form) {
    const b = form.querySelector("button:not([type]),button[type=submit],input[type=submit],input[type=image]");
    if (!b) return "";
    return b.tagName.toLowerCase() === "input" ? T(b.value || b.alt || "Submit") : textOf(b);
  }

  const els = [];
  let total = 0;
  const nodes = doc.querySelectorAll(SEL);
  for (const el of nodes) {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute("type") || (tag === "button" ? "submit" : tag === "input" ? "text" : "")).toLowerCase();
    if (tag === "input" && type === "hidden") continue;
    let vis = shown(el);
    // custom checkboxes/radios: the real input is visually hidden but its label is visible
    let viaLabel = false;
    if (!vis && tag === "input" && (type === "checkbox" || type === "radio") && el.labels && el.labels.length
        && shown(el.labels[0])) { vis = true; viaLabel = true; }
    if (!vis) continue;
    // nested clickables (a <span onclick> inside a <button>) are the same target
    if (!["input", "select", "textarea"].includes(tag) && el.parentElement && el.parentElement.closest(CLICKY)) continue;
    if ((el.hasAttribute("onclick") || el.getAttribute("tabindex") === "0") && !el.matches(CLICKY) &&
        !el.getAttribute("role") && !el.isContentEditable && (el.querySelector(SEL) || textOf(el).length > 80)) continue;
    total++;
    if (els.length >= maxEls) continue;
    let ref = parseInt(el.getAttribute("data-sentient-ref") || "0", 10);
    if (!ref) { ref = next++; el.setAttribute("data-sentient-ref", String(ref)); }
    else if (ref >= next) next = ref + 1;
    const r = el.getBoundingClientRect();
    const d = { ref, tag, role: roleOf(el, tag, type), name: nameOf(el, tag, type) };
    if (tag === "input" || tag === "button") d.type = type;
    if (el.id) d.id = el.id;
    if (el.getAttribute("name")) d.attr_name = el.getAttribute("name");
    if (["textbox", "searchbox", "textarea", "combobox", "slider"].includes(d.role) && tag !== "select") {
      const v = el.isContentEditable ? T(el.innerText) : (el.value == null ? "" : String(el.value));
      d.value = type === "password" && v ? "••••••" : v.slice(0, 200);
      const ph = el.getAttribute("placeholder");
      if (ph) d.placeholder = T(ph).slice(0, 80);
    }
    if (tag === "select") {
      const opts = Array.from(el.options);
      d.options = opts.slice(0, 30).map((o) => T(o.label || o.text) || o.value);
      if (opts.length > 30) d.options_more = opts.length - 30;
      const sel = opts.filter((o) => o.selected).map((o) => T(o.label || o.text));
      d.value = el.multiple ? sel.join(", ") : (sel[0] || "");
    }
    if (d.role === "checkbox" || d.role === "radio" || d.role === "switch") {
      d.checked = tag === "input" ? !!el.checked : el.getAttribute("aria-checked") === "true";
      if (tag === "input" && type === "radio" && el.value && el.value !== "on") d.option_value = el.value;
    }
    if (el.disabled || el.getAttribute("aria-disabled") === "true") d.disabled = true;
    if (el.required || el.getAttribute("aria-required") === "true") d.required = true;
    if (tag === "input" && el.readOnly) d.readonly = true;
    if (tag === "a") d.href = el.href;
    if (tag === "input" && ["date", "datetime-local", "time", "month", "week"].includes(type) && el.min) d.min = el.min;
    const form = el.form || null;
    if (form) {
      d.form = { method: (form.getAttribute("method") || "get").toLowerCase(), action: form.action, submit_name: submitName(form) };
      if ((tag === "button" && type === "submit") || (tag === "input" && (type === "submit" || type === "image"))) d.submit = true;
    }
    if (viaLabel) d.via_label = true;
    d.in_view = r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth;
    els.push(d);
  }

  // visible text, bounded; dialogs / alerts / live regions first so they are never cut off
  const parts = [];
  doc.querySelectorAll("dialog[open],[role=dialog],[role=alertdialog],[role=alert],[aria-live=assertive]").forEach((n) => {
    if (shown(n)) { const t = textOf(n); if (t) parts.push("[" + (n.getAttribute("role") || n.tagName.toLowerCase()) + "] " + t); }
  });
  const body = doc.body;
  let text = "";
  if (body) {
    text = (body.innerText || "").replace(/[ \t ]+/g, " ").replace(/\n\s*\n+/g, "\n").trim();
    // dropdown options are already listed with their element; drop them from the text
    const opts = new Set();
    doc.querySelectorAll("select option").forEach((o) => { const t = T(o.text); if (t) opts.add(t); });
    if (opts.size) text = text.split("\n").filter((line) => !opts.has(T(line))).join("\n");
  }
  const alerts = parts.join("\n").slice(0, 800);
  return {
    next, total, elements: els, alerts,
    text: text.slice(0, maxText), text_len: text.length,
    title: doc.title || "", url: location.href,
    scroll: { y: Math.round(scrollY), h: Math.round(doc.documentElement.scrollHeight), vh: innerHeight },
  };
}

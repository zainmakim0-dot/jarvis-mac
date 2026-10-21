// Sentient virtual cursor: a violet comet with a soft halo that glides to each target.
// Injected with add_init_script, so it is re-created on every navigation; its last position is
// kept in sessionStorage so it continues from where it was. Purely visual: pointer-events none.
(() => {
  if (window.top !== window) return;          // only the top document draws the cursor
  if (window.__sentientCursor) return;
  const KEY = "__sentient_cursor_pos";
  const reduced = () => !!(window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches);
  let host = null, root = null, wrap = null, label = null, caret = null, pos = null, raf = 0, hideT = 0;
  try { pos = JSON.parse(sessionStorage.getItem(KEY) || "null"); } catch (e) { pos = null; }

  function save() { try { sessionStorage.setItem(KEY, JSON.stringify(pos)); } catch (e) {} }
  function home() {
    const w = window.innerWidth || 1280, h = window.innerHeight || 800;
    return { x: Math.round(w * 0.5), y: Math.round(h * 0.38) };
  }

  const CSS = `
    :host { all: initial; }
    .wrap { position: fixed; left: 0; top: 0; width: 0; height: 0; will-change: transform;
            transition: opacity .25s ease; }
    .halo { position: absolute; left: -26px; top: -26px; width: 52px; height: 52px; border-radius: 50%;
            background: radial-gradient(circle, rgba(167,139,250,.55) 0%, rgba(129,140,248,.25) 45%, rgba(99,102,241,0) 70%);
            animation: breathe 2.4s ease-in-out infinite; }
    svg.ptr { position: absolute; left: -3px; top: -2px; width: 30px; height: 34px; overflow: visible;
              filter: drop-shadow(0 0 6px rgba(139,92,246,.95)) drop-shadow(0 2px 6px rgba(49,46,129,.55)); }
    .caret { position: absolute; left: 24px; top: 20px; width: 2px; height: 18px; border-radius: 1px;
             background: #c4b5fd; box-shadow: 0 0 8px #8b5cf6; opacity: 0; }
    .caret.on { opacity: 1; animation: blink .9s steps(2, start) infinite; }
    .label { position: absolute; left: 30px; top: 30px; max-width: 300px; white-space: nowrap; overflow: hidden;
             text-overflow: ellipsis; padding: 6px 11px 6px 9px; border-radius: 999px;
             font: 500 12.5px/1.2 -apple-system, BlinkMacSystemFont, "SF Pro Text", "Helvetica Neue", sans-serif;
             letter-spacing: .01em; color: #f5f3ff;
             background: linear-gradient(135deg, rgba(76,29,149,.92), rgba(55,48,163,.92));
             border: 1px solid rgba(196,181,253,.45); box-shadow: 0 6px 22px rgba(49,46,129,.35), 0 0 14px rgba(139,92,246,.35);
             opacity: 0; transform: translateY(-3px); transition: opacity .2s ease, transform .2s ease; }
    .label.on { opacity: 1; transform: none; }
    .label::before { content: ""; display: inline-block; width: 7px; height: 7px; margin-right: 7px; border-radius: 50%;
                     background: #a78bfa; box-shadow: 0 0 8px #a78bfa; vertical-align: 0; }
    .spark { position: fixed; width: 9px; height: 9px; margin: -4.5px 0 0 -4.5px; border-radius: 50%; pointer-events: none;
             background: radial-gradient(circle, rgba(221,214,254,.95), rgba(139,92,246,.6) 55%, rgba(99,102,241,0) 75%);
             animation: fade .45s ease-out forwards; }
    .ripple { position: fixed; width: 14px; height: 14px; margin: -7px 0 0 -7px; border-radius: 50%; pointer-events: none;
              border: 2px solid rgba(167,139,250,.95); box-shadow: 0 0 12px rgba(139,92,246,.8);
              animation: ripple .6s cubic-bezier(.2,.7,.3,1) forwards; }
    @keyframes breathe { 0%,100% { transform: scale(.9); opacity: .75; } 50% { transform: scale(1.12); opacity: 1; } }
    @keyframes blink { to { visibility: hidden; } }
    @keyframes fade { from { opacity: .9; transform: scale(1); } to { opacity: 0; transform: scale(.2); } }
    @keyframes ripple { from { opacity: 1; transform: scale(.6); } to { opacity: 0; transform: scale(4.2); } }
    @media (prefers-reduced-motion: reduce) {
      .halo, .caret.on { animation: none; }
      .spark { display: none; }
      .ripple { animation-duration: .01s; }
    }`;

  const SVG = `<svg class="ptr" viewBox="0 0 30 34" aria-hidden="true">
      <defs>
        <linearGradient id="sg" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stop-color="#c4b5fd"/><stop offset=".45" stop-color="#8b5cf6"/><stop offset="1" stop-color="#4f46e5"/>
        </linearGradient>
      </defs>
      <path d="M3.2 2.4 C2.6 2 1.8 2.4 1.9 3.2 L4.6 29.6 C4.7 30.6 6 30.9 6.6 30.1 L12.6 22.3 L22.4 22.9
               C23.4 23 23.9 21.8 23.1 21.1 Z" fill="url(#sg)" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/>
      <circle cx="6.5" cy="9" r="1.6" fill="#fff" opacity=".85"/>
    </svg>`;

  function ensure() {
    if (host && host.isConnected) return true;
    const parent = document.documentElement;
    if (!parent) return false;
    host = document.createElement("sentient-cursor");
    host.setAttribute("aria-hidden", "true");
    host.style.cssText = "all:initial;position:fixed;left:0;top:0;width:0;height:0;pointer-events:none;z-index:2147483647;";
    root = host.attachShadow({ mode: "closed" });
    root.innerHTML = `<style>${CSS}</style><div class="wrap"><div class="halo"></div>${SVG}<div class="caret"></div><div class="label"></div></div>`;
    wrap = root.querySelector(".wrap");
    label = root.querySelector(".label");
    caret = root.querySelector(".caret");
    parent.appendChild(host);
    if (!pos) pos = home();
    place(pos.x, pos.y);
    return true;
  }

  function place(x, y) {
    if (!wrap) return;
    wrap.style.transform = `translate3d(${x}px, ${y}px, 0)`;
    // keep the label on screen near the right / bottom edges
    const w = window.innerWidth || 1280, h = window.innerHeight || 800;
    label.style.left = x > w - 300 ? "auto" : "30px";
    label.style.right = x > w - 300 ? "8px" : "auto";
    label.style.top = y > h - 60 ? "-34px" : "30px";
  }

  function spark(x, y) {
    if (!root || reduced()) return;
    const s = document.createElement("div");
    s.className = "spark";
    s.style.left = x + "px"; s.style.top = y + "px";
    root.appendChild(s);
    setTimeout(() => s.remove(), 500);
  }

  const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);   // easeInOutCubic

  function say(text) {
    if (!ensure()) return;
    clearTimeout(hideT);
    if (text) { label.textContent = text; label.classList.add("on"); }
    else label.classList.remove("on");
  }

  function glide(x, y, text, ms) {
    return new Promise((resolve) => {
      if (!ensure()) { resolve(false); return; }
      if (text !== undefined && text !== null) say(text);
      cancelAnimationFrame(raf);
      const from = { x: pos.x, y: pos.y };
      const dist = Math.hypot(x - from.x, y - from.y);
      let dur = ms == null ? Math.max(300, Math.min(520, 180 + dist * 0.45)) : ms;
      if (reduced() || dur <= 0 || dist < 1) {
        pos = { x, y }; place(x, y); save(); resolve(true); return;
      }
      let done = false, frame = 0;
      const t0 = performance.now();
      const finish = () => { if (done) return; done = true; pos = { x, y }; place(x, y); save(); resolve(true); };
      const step = (now) => {
        if (done) return;
        const t = Math.min(1, (now - t0) / dur), k = ease(t);
        const cx = from.x + (x - from.x) * k, cy = from.y + (y - from.y) * k;
        // a slight arc makes the motion read as deliberate rather than mechanical
        const arc = Math.sin(Math.PI * k) * Math.min(28, dist * 0.08);
        const px = cx - ((y - from.y) / (dist || 1)) * arc, py = cy + ((x - from.x) / (dist || 1)) * arc;
        pos = { x: px, y: py }; place(px, py);
        if ((frame++ & 1) === 0 && t < 0.95) spark(px + 4, py + 4);
        if (t < 1) raf = requestAnimationFrame(step); else finish();
      };
      raf = requestAnimationFrame(step);
      setTimeout(finish, dur + 160);    // rAF can be throttled (background tabs): never hang the agent
    });
  }

  function click() {
    if (!ensure()) return;
    const r = document.createElement("div");
    r.className = "ripple";
    r.style.left = pos.x + "px"; r.style.top = pos.y + "px";
    root.appendChild(r);
    setTimeout(() => r.remove(), 700);
  }

  function typing(on) { if (ensure()) caret.classList.toggle("on", !!on); }

  function hide(after) {
    clearTimeout(hideT);
    hideT = setTimeout(() => { if (label) label.classList.remove("on"); typing(false); }, after || 0);
  }

  window.__sentientCursor = { glide, click, typing, say, hide, ensure, position: () => pos && { x: pos.x, y: pos.y } };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", ensure, { once: true });
  else ensure();
  window.addEventListener("pagehide", save);
})();

"use strict";
/* WorkAgent viewer. Talks to the Python app through window.webkit.messageHandlers.wa (JS → Python)
   and window.WA.receive(message) (Python → JS). All element text comes from other apps (labels, OCR):
   it is always escaped before it is put into the page. */

const $ = (s, r = document) => r.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const post = (type, data = {}) => {
  try { window.webkit.messageHandlers.wa.postMessage(JSON.stringify({ type, ...data })); }
  catch (e) { console.log("→", type, data); }
};

const CATS = [
  ["button", "Buttons"], ["input", "Inputs"], ["link", "Links"],
  ["menu", "Menus"], ["row", "Rows"], ["other", "Other"], ["vision", "Image only"],
];
// What WorkAgent based its answer on; completes "From …" / "Likely, going by …" / "A guess, going by …"
const BASIS = {
  tooltip: "the app's own tooltip",
  accessibility: "its type and current state",
  context: "where it is",
  label: "the words on it",
  identifier: "the developer's name for it",
  icon: "its icon",
  image: "how it looks",
};
// Notes arrive as "Title: text". These are useful to everyone; the rest explain the reasoning and go under Details.
const FACTS = {
  "Tooltip": "Tooltip", "Current value": "Now", "Keyboard shortcut": "Shortcut", "Link": "Link", "Row text": "Row",
};
const SVGNS = "http://www.w3.org/2000/svg";

const S = {
  state: {}, doc: null, els: [], byId: new Map(), sel: null, details: false,
  cat: "all", q: "", boxes: true,
  vision: localStorage.getItem("opt-vision") !== "0",
  numbers: localStorage.getItem("opt-numbers") === "1",
  zoom: 1, fitZoom: 1, fitted: true, tx: 0, ty: 0, imgW: 1, imgH: 1,
  claude: null, claudeBusy: false, taskModels: null,
};

/* ------------------------------------------------------------------ messages from Python */
window.WA = {
  receive(msg) {
    switch (msg.type) {
      case "state": S.state = { ...S.state, ...msg }; renderHome(); renderSettings(); break;
      case "capture": openCapture(msg.doc, msg.claude || null, !!msg.explaining); break;
      case "view": showView(msg.name); break;
      case "settings": openSheet(msg.focus); break;
      case "claude": onClaude(msg); break;
      case "taskModels": S.taskModels = msg; renderModels(); break;
      case "toast": toast(msg.text); break;
    }
  },
};

/* ------------------------------------------------------------------ views */
function showView(name) {
  if (name === "viewer" && !S.doc) name = "home";
  $("#home").hidden = name !== "home";
  $("#viewer").hidden = name !== "viewer";
  $("#cursors").hidden = name !== "cursors";
  $("#model").hidden = name !== "model";
  if (name === "cursors") showCursors(); else stopDemo();
  if (name === "model") showModels();
  if (name === "viewer") requestAnimationFrame(refit);
  if (name === "home") post("recents");
}

function fmtWhen(iso) {
  if (!iso) return "";
  const d = new Date(iso.replace(/([+-]\d\d)(\d\d)$/, "$1:$2"));
  if (isNaN(d)) return iso;
  const now = new Date();
  const day = d.toDateString() === now.toDateString() ? "Today"
    : new Date(now - 864e5).toDateString() === d.toDateString() ? "Yesterday"
    : d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  return `${day}, ${d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })}`;
}

function renderHome() {
  const st = S.state;
  if (st.hotkey) for (const k of document.querySelectorAll(".hotkey")) k.textContent = st.hotkey;
  if (st.taskHotkey) for (const k of document.querySelectorAll(".task-hotkey")) k.textContent = st.taskHotkey;

  const bad = (html, pane) => `<li class="bad"><span>${html}</span>${pane ? `<button class="btn" data-pane="${pane}">Open System Settings</button>` : ""}</li>`;
  const notices = [];
  if (st.screen === false) notices.push(bad("<b>Screen Recording is off.</b> Captures will only show your wallpaper.", "screen"));
  if (st.ax === false) notices.push(bad("<b>Accessibility is off.</b> WorkAgent can't read names, menus or tooltips, so it has to guess from the picture.", "accessibility"));
  if (st.hotkeyError) notices.push(bad(esc(st.hotkeyError)));
  if (st.models && st.models.status === "error") notices.push(bad(esc(st.models.text)));
  if (st.models && st.models.status === "loading") notices.push(`<li><span>${esc(st.models.text)}</span></li>`);
  $("#notices").innerHTML = notices.join("");

  const rec = st.recents || [];
  $("#recents-empty").hidden = !st.recents || rec.length > 0;
  $("#show-folder").hidden = !rec.length;
  $("#recents").innerHTML = rec.map((r) => {
    const when = fmtWhen(r.captured_at);
    return `
    <button class="recent" data-id="${esc(r.id)}" title="${esc(`${r.count} elements`)}">
      <img src="workagent://app/capture/${encodeURIComponent(r.id)}/${r.thumb ? "thumb.jpg" : "screenshot.png"}" alt="" loading="lazy">
      <span class="app">${esc(r.app || when)}</span>${r.app ? `<span class="when">${esc(when)}</span>` : ""}
    </button>`;
  }).join("");
}

/* ------------------------------------------------------------------ cursor designs */
const Cur = { live: null, run: 0 };

function chosenCursor() {
  const id = S.state.cursor;
  return WACursors.designs.some((d) => d.id === id) ? id : WACursors.designs[0].id;
}

function showCursors() {
  if (!Cur.live) buildCursors();
  const radio = $(`#cur-tiles input[value="${chosenCursor()}"]`);
  radio.checked = true;
  playDemo(radio.value);
}

function buildCursors() {
  Cur.live = new WACursors.Cursor($("#cur-live"), { demo: true, width: 380 });
  $("#cur-tiles").innerHTML = WACursors.designs.map((d) => `
    <label class="cur-tile"><input type="radio" name="cursor" value="${d.id}" aria-describedby="about-${d.id}">
      <span class="pic"><span class="live"></span></span><b>${esc(d.name)}</b><span class="about" id="about-${d.id}">${esc(d.about)}</span></label>`).join("");
  for (const tile of document.querySelectorAll(".cur-tile")) {
    const c = new WACursors.Cursor($(".live", tile), { demo: true, paused: true, scale: 1.4, design: $("input", tile).value });
    const box = $(".pic", tile).getBoundingClientRect(), [x0, y0, x1, y1] = c.bounds();
    c.place(Math.round((box.width - x1 - x0) / 2), Math.round((box.height - y1 - y0) / 2));
    c.S.p = 1;
    c.frame();
    // Point at a tile and its cursor thinks; otherwise the tiles are still pictures.
    let rest = 0;
    tile.addEventListener("mouseenter", () => { clearTimeout(rest); c.opts.paused = false; c.think(); });
    tile.addEventListener("mouseleave", () => { c.idle(); rest = setTimeout(() => { c.opts.paused = true; c.stop(); }, 1800); });
  }
  $("#cur-tiles").addEventListener("change", (ev) => {
    S.state.cursor = ev.target.value;
    post("cursor", { id: ev.target.value });
    playDemo(ev.target.value);
  });
  $("#cur-replay").addEventListener("click", () => playDemo(chosenCursor()));
}

function stopDemo() {
  Cur.run++;
  if (Cur.live) { Cur.live.reset(); Cur.live.stop(); }
}

/* The whole thing once: called, asked, folded into the cursor, off to work. */
async function playDemo(id) {
  stopDemo();
  const run = Cur.run, c = Cur.live, stage = $("#cur-stage"), target = $(".cur-target");
  const wait = (s) => new Promise((done, stop) => setTimeout(() => (run === Cur.run ? done() : stop()), s * 1000));
  target.classList.remove("pressed");
  $("#cur-replay").hidden = true;
  c.setDesign(id);
  try {
    await wait(0.15);
    c.unfold(Math.round(Math.max(24, stage.clientWidth * 0.5 - 330)), 64);
    await wait(0.6);
    for (const ch of "Open my calendar") { c.text += ch; await wait(0.035); }
    await wait(0.45);
    c.fold();
    c.think();
    await wait(2.5);
    const s = stage.getBoundingClientRect(), b = target.getBoundingClientRect();
    c.move(b.left - s.left + b.width * 0.55, b.top - s.top + b.height * 0.6, 0.6);
    await wait(0.75);
    c.click();
    target.classList.add("pressed");
    await wait(0.9);
    c.done("Done");
    await wait(0.8);
    $("#cur-replay").hidden = false;
  } catch { /* another design was picked, or the view was left */ }
}

/* ------------------------------------------------------------------ model for tasks */
const gb = (bytes) => `${(bytes / 1e9).toFixed(bytes < 9.95e9 ? 1 : 0).replace(".0", "")} GB`;

/* "hf.co/someone/Gemma-4-12B-GGUF:Q4_K_M" → "Gemma 4 12B", "gpt-oss:20b" → "GPT-OSS 20B". The full name is shown below it. */
function modelName(full) {
  const [base, tag = ""] = full.split("/").pop().split(":");
  const size = (tag.match(/(?:^|-)(e?\d+(?:\.\d+)?[bm])(?=-|$)/i) || [])[1];
  let name = /^gpt-oss/i.test(base) ? base.replace(/^gpt-oss/i, "GPT\u2011OSS")
    : base.replace(/[-_]?gguf$/i, "").replace(/^([a-z]{3,})(\d)/i, "$1 $2").replace(/[-_]+/g, " ");
  name = name.split(" ").map((w) => (/^e?\d+(\.\d+)?[bm]$/i.test(w) ? w.toUpperCase() : /^[A-Z]{5,}$/.test(w) ? capital(w.toLowerCase()) : capital(w))).join(" ");
  return size && !name.toLowerCase().includes(size.toLowerCase()) ? `${name} ${size.toUpperCase()}` : name;
}

function showModels() {
  renderModels();
  post("taskModels");
}

function renderModels() {
  const list = $("#models"), blank = $("#models-blank"), t = S.taskModels;
  const focused = list.contains(document.activeElement) ? document.activeElement.value : null;
  const empty = !t || !!t.error || !t.models.length;
  blank.hidden = !empty;
  $("#models-note").hidden = empty || t.models.every((m) => m.sees);
  if (empty) {
    list.innerHTML = "";
    const again = `<div class="blank-actions"><button class="btn" data-models="again">Try again</button></div>`;
    blank.innerHTML = !t ? "<p>Looking for your models…</p>"
      : t.error ? `<h2>Can't reach your models</h2><p>${esc(t.error)}</p>${again}`
      : `<h2>No models yet</h2><p>Download one in Terminal, then come back here:</p><p><code>ollama pull ${esc(t.suggested)}</code></p>
         <div class="blank-actions"><button class="btn primary" data-models="copy">Copy command</button></div>`;
    return;
  }
  const current = t.models.find((m) => m.name === t.chosen || m.name === `${t.chosen}:latest`);
  const row = (value, on, rest) => `<label class="model"><input type="radio" name="model" value="${esc(value)}"${on ? " checked" : ""}>${rest}</label>`;
  const rows = [row("", !t.chosen, `<span class="wide"><b>Automatic</b><span class="full">Picks the best fit for this Mac. Right now, ${esc(modelName(t.auto))}</span></span>`)];
  if (t.chosen && !current) {
    rows.push(row(t.chosen, true, `<span class="wide"><b>${esc(modelName(t.chosen))}</b><span class="full gone">No longer installed. Choose another model.</span></span>`));
  }
  for (const m of t.models) {
    const share = m.size / t.memory, tight = share > 0.75;
    const says = share > 1 ? `${gb(m.size)}, too big to fit` : tight ? `${gb(m.size)}, a tight fit` : `${gb(m.size)} of ${Math.round(t.memory / 2 ** 30)} GB memory`;
    rows.push(row(m.name, m === current, `
      <span><b>${esc(modelName(m.name))}</b><span class="full" title="${esc(m.name)}">${esc(m.name)}</span></span>
      <span class="sees">${m.sees ? "Sees images" : "Text only"}</span>
      <span class="mem${tight ? " tight" : ""}"><span class="bar"><i style="width:${Math.min(100, share * 100).toFixed(1)}%"></i></span>${says}</span>`));
  }
  list.innerHTML = rows.join("");
  if (focused !== null) { const r = [...list.querySelectorAll("input")].find((i) => i.value === focused); if (r) r.focus(); }
}

$("#models").addEventListener("change", (ev) => {
  S.taskModels.chosen = ev.target.value;
  post("taskModel", { name: ev.target.value });
});
$("#models-blank").addEventListener("click", (ev) => {
  const b = ev.target.closest("[data-models]");
  if (!b) return;
  if (b.dataset.models === "copy") post("copy", { text: `ollama pull ${S.taskModels.suggested}`, what: "command" });
  else { S.taskModels = null; showModels(); }
});
// Back from Terminal or the Ollama app: there may be a new model.
window.addEventListener("focus", () => { if (!$("#model").hidden) post("taskModels"); });

/* ------------------------------------------------------------------ capture viewer */
function cssVarFor(cat) { return `var(--c-${cat || "other"})`; }

function capital(s) { return s.charAt(0).toUpperCase() + s.slice(1); }

function displayName(e) { return e.name || e.label || (e.kind === "element" ? "Unlabeled item" : capital(e.kind)); }

function markFor(e) { return `<svg class="mark${e.source === "vision" ? " vision" : ""}" style="--c:${cssVarFor(e.category)}" viewBox="0 0 12 10" aria-hidden="true"><rect x=".75" y=".75" width="10.5" height="8.5" rx="2"/></svg>`; }

/* Actions are one sentence, some with a full stop and some without: drop it, unless there are several sentences. */
function tidy(s) {
  s = String(s || "").trim();
  return s.endsWith(".") && !s.endsWith("..") && !s.includes(". ") ? s.slice(0, -1) : s;
}

/* The action without its closing "(…)" aside, for places with room for one line. */
function brief(s) {
  s = tidy(s);
  if (!s.endsWith(")")) return s;
  let depth = 0;
  for (let i = s.length - 1; i > 0; i--) {
    if (s[i] === ")") depth++;
    else if (s[i] === "(" && --depth === 0) return s.slice(0, i).trim() || s;
  }
  return s;
}

function openCapture(doc, claude, explaining) {
  S.doc = doc;
  S.els = doc.elements || [];
  S.byId = new Map(S.els.map((e) => [e.id, e]));
  S.q = ""; S.cat = "all";
  S.claude = claude; S.claudeBusy = explaining;
  $("#search").value = "";
  showHover(null);
  const [w, h] = doc.image_size || [doc.display.width * doc.display.scale, doc.display.height * doc.display.scale];
  S.imgW = w; S.imgH = h;
  const img = $("#shot");
  img.width = w; img.height = h;
  img.onload = () => drawCrop(S.byId.get(S.sel));
  img.src = `workagent://app/capture/${encodeURIComponent(doc.id)}/screenshot.png?${Date.now()}`;
  const svg = $("#overlay");
  svg.setAttribute("width", w); svg.setAttribute("height", h);
  svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
  for (const id of ["#spot-full", "#spot"]) { const r = $(id); r.setAttribute("width", w); r.setAttribute("height", h); }
  drawBoxes();
  renderFilters();
  renderList();
  select(null);
  $("#list").scrollTop = 0;
  S.fitted = true;
  showView("viewer");
}

function visibleEls() {
  return S.els.filter((e) => S.vision || e.source !== "vision");
}

function drawBoxes() {
  const g = $("#boxes");
  g.textContent = "";
  g.classList.toggle("hidden", !S.boxes);
  const els = visibleEls().slice().sort((a, b) => b.bbox.width * b.bbox.height - a.bbox.width * a.bbox.height);
  const frag = document.createDocumentFragment();
  for (const e of els) {
    const b = e.image_bbox_px;
    const r = document.createElementNS(SVGNS, "rect");
    r.setAttribute("x", b.x); r.setAttribute("y", b.y);
    r.setAttribute("width", Math.max(2, b.width)); r.setAttribute("height", Math.max(2, b.height));
    r.classList.toggle("vision", e.source === "vision");
    r.classList.toggle("sel", e.id === S.sel);
    r.style.setProperty("--c", cssVarFor(e.category));
    r.dataset.id = e.id;
    frag.appendChild(r);
  }
  if (S.numbers) {
    for (const e of els) {
      const t = document.createElementNS(SVGNS, "text");
      t.setAttribute("x", e.image_bbox_px.x + 2);
      t.setAttribute("y", e.image_bbox_px.y - 3);
      t.style.setProperty("--c", cssVarFor(e.category));
      t.textContent = e.id;
      frag.appendChild(t);
    }
  }
  g.appendChild(frag);
}

function matches(e) {
  if (S.cat !== "all" && e.category !== S.cat) return false;
  if (!S.q) return true;
  const hay = `${e.id} ${e.name || ""} ${e.label || ""} ${e.kind} ${e.app || ""} ${e.action || ""} ${e.help || ""} ${e.window_title || ""}`.toLowerCase();
  return S.q.split(/\s+/).every((w) => hay.includes(w));
}

function filtered() { return visibleEls().filter(matches); }

function renderFilters() {
  const els = visibleEls();
  const counts = {};
  for (const e of els) counts[e.category] = (counts[e.category] || 0) + 1;
  if (S.cat !== "all" && !counts[S.cat]) S.cat = "all";
  $("#cat").innerHTML = `<option value="all">All ${els.length}</option>` + CATS.filter(([k]) => counts[k])
    .map(([k, name]) => `<option value="${k}">${name} ${counts[k]}</option>`).join("");
  $("#cat").value = S.cat;
}

function renderList() {
  const items = filtered();
  if (!items.length) {
    const why = S.q ? `No match for “${esc($("#search").value.trim())}”${S.cat === "all" ? "" : " in this type"}` : "Nothing clickable was found";
    $("#list").innerHTML = `<li class="no-results">${why}</li>`;
    return;
  }
  $("#list").innerHTML = items.map((e) => {
    const action = brief(claudeAction(e) || e.action);
    return `
    <li class="item" role="option" data-id="${e.id}" aria-selected="${S.sel === e.id}">
      ${markFor(e)}<span class="nm">${esc(displayName(e))}</span><span class="id">${S.numbers ? e.id : ""}</span>
      ${action ? `<span class="ac${e.effect === "destructive" ? " destructive" : ""}">${esc(action)}</span>` : ""}
    </li>`;
  }).join("");
}

function claudeAction(e) {
  const c = S.claude && S.claude.actions && S.claude.actions[e.id];
  return c ? c[0] : "";
}

function kindLine(e) {
  const kind = e.kind === "element" ? "" : capital(e.kind);
  const known = !kind || kind === displayName(e);  // the name already says what it is
  if (!e.app) return known ? "Found in the picture" : kind;
  return known ? `In ${e.app}` : `${kind} in ${e.app}`;
}

function basis(e) {
  const on = BASIS[e.action_source], conf = e.confidence || 0;
  if (!on) return ["low", "A guess, with little to go on"];
  if (conf >= 0.8) return ["", `From ${on}`];
  return conf >= 0.5 ? ["", `Likely, going by ${on}`] : ["low", `A guess, going by ${on}`];
}

const dl = (rows) => rows.length ? `<dl class="facts">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd class="selectable">${esc(v)}</dd>`).join("")}</dl>` : "";

function renderDetail() {
  const box = $("#detail");
  const e = S.sel != null ? S.byId.get(S.sel) : null;
  box.classList.toggle("open", !!e);
  if (!e) {
    const said = S.claudeBusy ? "Reading the screenshot…" : S.claude && S.claude.summary;
    box.innerHTML = `<div class="d-hint">${said ? `<div class="claude"><b>Claude</b><span class="selectable">${esc(said)}</span></div>` : ""}
      Select an element to see what clicking it does. ↑ and ↓ step through the list.</div>`;
    return;
  }

  const facts = [], details = [];
  let careful = false;
  for (const n of e.notes || []) {
    const [, key, text] = n.match(/^([^:]+): (.+)$/s) || [null, "", n];
    if (key === "Careful") careful = true;
    else if (FACTS[key]) facts.push([FACTS[key], capital(text.replaceAll(" · ", ", "))]);
    else if (key === "Located in") details.push(["Where", capital([...new Set(text.split(" · "))].join(", "))]);
    else if (key.includes("icon")) details.push(["Icon", text]);
    else if (key === "Developer identifier") details.push(["Identifier", text]);
    else details.push(["Note", n]);
  }
  const b = e.bbox;
  if (e.confidence && e.action) details.unshift(["Confidence", `${Math.round(e.confidence * 100)}%`]);
  if (e.window_title) details.push(["Window", e.window_title]);
  details.push(["Top left", `${fmt(b.x)}, ${fmt(b.y)}`], ["Size", `${fmt(b.width)} × ${fmt(b.height)}`],
    ["Units", "Screen points, from the top-left corner of the main display"]);

  const menu = e.menu_items && e.menu_items.length ? `
    <details class="more" open>
      <summary>Menu items</summary>
      <ul class="menu-items">${e.menu_items.map((m) => {
        const off = m.includes("(disabled)");
        const [title, ...rest] = m.replace("  (disabled)", "").split("  ");
        return `<li class="${off ? "off" : ""}"><span>${esc(title)}</span><span class="sc">${esc(rest.join(" "))}</span></li>`;
      }).join("")}</ul>
    </details>` : "";
  const cl = S.claude && S.claude.actions && S.claude.actions[e.id];
  const claude = cl ? `<div class="claude"><b>Claude, ${esc(cl[1])} confidence</b><span class="selectable">${esc(tidy(cl[0]))}</span></div>`
    : S.claudeBusy ? `<div class="claude"><b>Claude</b>Reading the screenshot…</div>` : "";
  const [sure, why] = basis(e);
  const answer = e.action
    ? `<p class="d-action selectable">${esc(menu ? brief(e.action) : tidy(e.action))}</p><p class="d-why ${sure}">${esc(why)}</p>`
    : `<p class="d-why">This capture is from an older version that didn't describe clicks. Capture the screen again to find out what this does.</p>`;

  box.innerHTML = `
    <div class="d-body">
      <div class="d-head">
        <canvas id="crop" width="112" height="84"></canvas>
        <div class="d-title">
          <div class="d-name">${esc(displayName(e))}</div>
          <div class="d-kind">${markFor(e)}${esc(kindLine(e))}</div>
        </div>
      </div>
      ${answer}
      ${careful ? `<p class="d-careful">Removes or stops something. You may not be able to undo it.</p>` : ""}
      ${claude}
      ${dl(facts)}
      ${menu}
      <details class="more"${S.details ? " open" : ""} id="more-details"><summary>Details</summary>${dl(details)}</details>
    </div>
    <div class="d-point">
      <div><span>Click at</span><b class="selectable">${point(e)}</b></div>
      <button class="btn" data-copy="json" title="Copy everything about this element as JSON">Copy JSON</button>
      <button class="btn" data-copy="center" title="Copy the click point (⌘C)">Copy</button>
    </div>`;
  $("#more-details").addEventListener("toggle", (ev) => { S.details = ev.target.open; });
  drawCrop(e);
}

/* Whole points: that is as precise as a click gets, and what tools such as cliclick accept. */
const point = (e) => `${Math.round(e.center.x)}, ${Math.round(e.center.y)}`;
const fmt = (n) => (Math.round(n * 10) / 10).toString();

/* A close-up that always fills its frame: widen the element's box to the frame's shape. For very wide
   elements (rows, address bars) show the left end, where the icon and the label start. */
function drawCrop(e) {
  const img = $("#shot"), cv = $("#crop");
  if (!e || !cv || !img.complete || !img.naturalWidth) return;
  const b = e.image_bbox_px, pad = 6 * (S.doc.display.scale || 2), shape = cv.width / cv.height;
  const want = b.width + 2 * pad;
  let sh = b.height + 2 * pad;
  sh *= Math.min(2.5, Math.max(1, want / (sh * shape)));
  sh = Math.min(sh, S.imgH, S.imgW / shape);
  const sw = sh * shape;
  const clamp = (v, max) => Math.max(0, Math.min(max, v));
  const sx = clamp(want > sw ? b.x - pad : b.x + b.width / 2 - sw / 2, S.imgW - sw);
  const sy = clamp(b.y + b.height / 2 - sh / 2, S.imgH - sh);
  const ctx = cv.getContext("2d");
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(img, sx, sy, sw, sh, 0, 0, cv.width, cv.height);
}

/* ------------------------------------------------------------------ selection & spotlight */
function select(id, { reveal = false } = {}) {
  S.sel = id;
  for (const li of document.querySelectorAll("#list .item")) li.setAttribute("aria-selected", String(+li.dataset.id === id));
  for (const r of document.querySelectorAll("#boxes rect")) r.classList.toggle("sel", +r.dataset.id === id);
  const e = id != null ? S.byId.get(id) : null;
  const spot = $("#spot"), ring = $("#sel-ring"), hole = $("#spot-hole");
  if (e) {
    const b = e.image_bbox_px, p = 2 * (S.doc.display.scale || 2);
    for (const r of [hole, ring]) {
      r.setAttribute("x", b.x - p); r.setAttribute("y", b.y - p);
      r.setAttribute("width", b.width + 2 * p); r.setAttribute("height", b.height + 2 * p);
    }
    if (reveal) revealBox(e);
  }
  spot.classList.toggle("on", !!e); ring.classList.toggle("on", !!e);
  renderDetail();  // first: opening the detail panel changes how much of the list is visible
  const li = e && document.querySelector(`#list .item[data-id="${id}"]`);
  if (li) li.scrollIntoView({ block: "nearest" });
}

function revealBox(e) {
  const wrap = $("#stage-wrap").getBoundingClientRect();
  const b = e.image_bbox_px;
  const x1 = b.x * S.zoom + S.tx, y1 = b.y * S.zoom + S.ty;
  const x2 = (b.x + b.width) * S.zoom + S.tx, y2 = (b.y + b.height) * S.zoom + S.ty;
  const m = 40;
  if (x1 >= m && y1 >= m && x2 <= wrap.width - m && y2 <= wrap.height - m) return;
  S.tx = wrap.width / 2 - (b.x + b.width / 2) * S.zoom;
  S.ty = wrap.height / 2 - (b.y + b.height / 2) * S.zoom;
  clampPan(); applyTransform();
}

function step(dir) {
  const items = filtered();
  if (!items.length) return;
  let i = items.findIndex((e) => e.id === S.sel);
  i = i < 0 ? (dir > 0 ? 0 : items.length - 1) : Math.min(items.length - 1, Math.max(0, i + dir));
  select(items[i].id, { reveal: true });
}

function copyCenter(e) {
  if (!e) return;
  post("copy", { text: point(e), what: "coordinates" });
}

function copyJson(e) {
  if (!e) return;
  const keep = ["id", "kind", "name", "label", "action", "action_source", "confidence", "app", "role", "center", "bbox", "value", "url", "shortcut", "icon"];
  const o = {};
  for (const k of keep) if (e[k] !== undefined && e[k] !== "") o[k] = e[k];
  const cl = claudeAction(e);
  if (cl) o.claude_action = cl;
  post("copy", { text: JSON.stringify(o, null, 2), what: "JSON" });
}

/* ------------------------------------------------------------------ zoom & pan */
function applyTransform() {
  $("#stage").style.transform = `translate(${S.tx}px, ${S.ty}px) scale(${S.zoom})`;
  $("#overlay").style.setProperty("--px", 1 / S.zoom + "px");
  S.fitted = Math.abs(S.zoom / S.fitZoom - 1) < 0.005;
  // 100% is the size things have on the screen itself
  $("#zoom-val").textContent = S.fitted ? "Fit" : Math.round(S.zoom * (S.doc.display.scale || 2) * 100) + "%";
}

function fit() {
  const wrap = $("#stage-wrap");
  const W = wrap.clientWidth, H = wrap.clientHeight;
  if (!W || !H || !S.doc) return;
  S.fitZoom = Math.min((W - 32) / S.imgW, (H - 32) / S.imgH);
  S.zoom = S.fitZoom;
  S.tx = (W - S.imgW * S.zoom) / 2;
  S.ty = (H - S.imgH * S.zoom) / 2;
  applyTransform();
}

/* The window changed size: stay fitted, or keep the zoom the user chose. */
function refit() {
  if (S.fitted) { fit(); return; }
  const wrap = $("#stage-wrap");
  S.fitZoom = Math.min((wrap.clientWidth - 32) / S.imgW, (wrap.clientHeight - 32) / S.imgH);
  clampPan(); applyTransform();
}

function zoomAt(factor, cx, cy) {
  const z = Math.min(Math.max(S.zoom * factor, S.fitZoom * 0.5), Math.max(2, S.fitZoom * 8));
  const k = z / S.zoom;
  S.tx = cx - (cx - S.tx) * k;
  S.ty = cy - (cy - S.ty) * k;
  S.zoom = z;
  clampPan(); applyTransform();
}

function clampPan() {
  const wrap = $("#stage-wrap");
  const W = wrap.clientWidth, H = wrap.clientHeight, w = S.imgW * S.zoom, h = S.imgH * S.zoom;
  S.tx = w <= W ? (W - w) / 2 : Math.min(40, Math.max(W - w - 40, S.tx));
  S.ty = h <= H ? (H - h) / 2 : Math.min(40, Math.max(H - h - 40, S.ty));
}

function zoomCenter(f) {
  const wrap = $("#stage-wrap");
  zoomAt(f, wrap.clientWidth / 2, wrap.clientHeight / 2);
}

/* ------------------------------------------------------------------ hover card */
function showHover(e, mx, my) {
  const hc = $("#hovercard");
  if (!e) { hc.hidden = true; return; }
  hc.innerHTML = `<b>${esc(displayName(e))}</b><span>${esc(brief(claudeAction(e) || e.action) || kindLine(e))}</span>`;
  hc.hidden = false;
  const wrap = $("#stage-wrap").getBoundingClientRect();
  const w = hc.offsetWidth, h = hc.offsetHeight;
  let x = mx - wrap.left + 16, y = my - wrap.top + 18;
  if (x + w > wrap.width - 8) x = mx - wrap.left - w - 12;
  if (y + h > wrap.height - 8) y = my - wrap.top - h - 12;
  hc.style.left = Math.max(8, x) + "px"; hc.style.top = Math.max(8, y) + "px";
}

/* ------------------------------------------------------------------ Claude */
function onClaude(msg) {
  const here = S.doc && msg.id === S.doc.id;  // another capture may be open by the time Claude answers
  if (here) S.claudeBusy = msg.status === "working";
  if (msg.status === "done") {
    if (here) S.claude = msg.result;
    const n = msg.result && msg.result.actions ? Object.keys(msg.result.actions).length : 0;
    toast(`Claude described ${n} elements`);
  } else if (msg.status === "error") {
    toast(msg.error || "Claude could not explain this capture");
  }
  if (here) { renderDetail(); renderList(); }
}

/* ------------------------------------------------------------------ settings */
function openSheet(focus) {
  renderSettings();
  $("#sheet-backdrop").hidden = false;
  for (const v of document.querySelectorAll(".view")) v.inert = true;  // keep Tab inside the sheet
  $(focus === "claude" ? "#api-key" : ".sheet").focus();
}
function closeSheet() {
  $("#sheet-backdrop").hidden = true;
  for (const v of document.querySelectorAll(".view")) v.inert = false;
  $("#api-key").value = "";
}

function renderSettings() {
  const src = S.state.credentials;
  const text = {
    keychain: "Ready, using the key in your Keychain",
    env: "Ready, using ANTHROPIC_API_KEY",
    profile: "Ready, using your ant sign-in",
  }[src];
  const el = $("#cred-status");
  el.textContent = text || "Not set up";
  el.className = text ? "" : "none";
  $("#remove-key").hidden = src !== "keychain";
  $("#opt-vision").checked = S.vision;
  $("#opt-numbers").checked = S.numbers;
}

/* ------------------------------------------------------------------ toast */
let toastTimer = 0;
function toast(text) {
  const t = $("#toast");
  t.textContent = text;
  t.hidden = false;
  t.style.animation = "none"; void t.offsetWidth; t.style.animation = "";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), Math.max(1800, text.length * 60));  // errors are longer to read
}

/* ------------------------------------------------------------------ events */
document.addEventListener("click", (ev) => {
  const cmd = ev.target.closest("[data-cmd]");
  if (cmd) {
    const c = cmd.dataset.cmd;
    if (c === "zoomIn") zoomCenter(1.25);
    else if (c === "zoomOut") zoomCenter(0.8);
    else if (c === "fit") fit();
    else post(c);
    return;
  }
  const pane = ev.target.closest("[data-pane]");
  if (pane) { post("openPane", { pane: pane.dataset.pane }); return; }
  const rec = ev.target.closest(".recent");
  if (rec) { post("loadCapture", { id: rec.dataset.id }); return; }
  const item = ev.target.closest("#list .item");
  if (item) { select(+item.dataset.id, { reveal: true }); return; }
  const cp = ev.target.closest("[data-copy]");
  if (cp) { const e = S.byId.get(S.sel); cp.dataset.copy === "json" ? copyJson(e) : copyCenter(e); }
});

document.addEventListener("dblclick", (ev) => {
  const item = ev.target.closest("#list .item");
  if (item) copyCenter(S.byId.get(+item.dataset.id));
});

$("#search").addEventListener("input", (ev) => { S.q = ev.target.value.trim().toLowerCase(); renderList(); });
$("#cat").addEventListener("change", (ev) => { S.cat = ev.target.value; renderList(); });
function toggleBoxes() {
  S.boxes = !S.boxes;
  $("#show-boxes").setAttribute("aria-pressed", String(S.boxes));
  $("#boxes").classList.toggle("hidden", !S.boxes);
}
$("#show-boxes").addEventListener("click", toggleBoxes);
$("#opt-vision").addEventListener("change", (ev) => {
  S.vision = ev.target.checked; localStorage.setItem("opt-vision", S.vision ? "1" : "0");
  if (!S.doc) return;
  if (!S.vision && S.sel != null && S.byId.get(S.sel).source === "vision") select(null);
  drawBoxes(); renderFilters(); renderList();
});
$("#opt-numbers").addEventListener("change", (ev) => {
  S.numbers = ev.target.checked; localStorage.setItem("opt-numbers", S.numbers ? "1" : "0");
  if (S.doc) { drawBoxes(); renderList(); }
});
$("#close-sheet").addEventListener("click", closeSheet);
$("#sheet-backdrop").addEventListener("click", (ev) => { if (ev.target.id === "sheet-backdrop") closeSheet(); });
$("#save-key").addEventListener("click", () => {
  const k = $("#api-key").value.trim();
  if (!k) { toast("Paste an API key first"); return; }
  post("saveKey", { key: k });
  $("#api-key").value = "";
});
$("#remove-key").addEventListener("click", () => post("removeKey"));

// Stage: hover, click to select, drag to pan, scroll to pan, pinch / ⌘-scroll to zoom
const wrap = $("#stage-wrap");
let drag = null;
wrap.addEventListener("mousemove", (ev) => {
  if (drag) {
    const dx = ev.clientX - drag.x, dy = ev.clientY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
    if (drag.moved) { S.tx = drag.tx + dx; S.ty = drag.ty + dy; clampPan(); applyTransform(); showHover(null); }
    return;
  }
  const r = ev.target.closest && ev.target.closest("#boxes rect");
  const id = r ? +r.dataset.id : null;
  showHover(id != null ? S.byId.get(id) : null, ev.clientX, ev.clientY);
});
wrap.addEventListener("mouseleave", () => showHover(null));
wrap.addEventListener("mousedown", (ev) => {
  if (ev.button !== 0) return;
  drag = { x: ev.clientX, y: ev.clientY, tx: S.tx, ty: S.ty, moved: false, target: ev.target };
});
window.addEventListener("mouseup", (ev) => {
  if (!drag) return;
  const d = drag; drag = null;
  if (d.moved) return;
  const r = d.target.closest && d.target.closest("#boxes rect");
  if (r) select(+r.dataset.id);
  else if (d.target.closest && d.target.closest("#stage-wrap") && !d.target.closest(".stage-ctl")) select(null);
});
wrap.addEventListener("dblclick", (ev) => {
  const r = ev.target.closest("#boxes rect");
  if (r) copyCenter(S.byId.get(+r.dataset.id));
});
wrap.addEventListener("wheel", (ev) => {
  ev.preventDefault();
  const rect = wrap.getBoundingClientRect();
  if (ev.ctrlKey || ev.metaKey) zoomAt(Math.exp(-ev.deltaY * 0.01), ev.clientX - rect.left, ev.clientY - rect.top);
  else { S.tx -= ev.deltaX; S.ty -= ev.deltaY; clampPan(); applyTransform(); }
}, { passive: false });
let gestureZoom = 1;
wrap.addEventListener("gesturestart", (ev) => { ev.preventDefault(); gestureZoom = 1; });
wrap.addEventListener("gesturechange", (ev) => {
  ev.preventDefault();
  const rect = wrap.getBoundingClientRect();
  zoomAt(ev.scale / gestureZoom, ev.clientX - rect.left, ev.clientY - rect.top);
  gestureZoom = ev.scale;
});
window.addEventListener("resize", () => { if (!$("#viewer").hidden) refit(); });

document.addEventListener("keydown", (ev) => {
  const typing = ev.target.matches("input, textarea, select");
  if (ev.key === "Escape") {
    if (!$("#sheet-backdrop").hidden) { closeSheet(); return; }
    if (ev.target.id === "search" && ev.target.value) { ev.target.value = ""; S.q = ""; renderList(); return; }
    if (S.sel != null && !$("#viewer").hidden) { select(null); return; }
    post("close");
    return;
  }
  if (!$("#sheet-backdrop").hidden || $("#viewer").hidden) return;
  if (ev.metaKey && ev.key.toLowerCase() === "f") { ev.preventDefault(); $("#search").focus(); $("#search").select(); return; }
  if (ev.metaKey && ev.key === "0") { ev.preventDefault(); fit(); return; }
  if (ev.metaKey && (ev.key === "=" || ev.key === "+")) { ev.preventDefault(); zoomCenter(1.25); return; }
  if (ev.metaKey && ev.key === "-") { ev.preventDefault(); zoomCenter(0.8); return; }
  if (ev.metaKey && ev.key.toLowerCase() === "c" && !typing && S.sel != null && !String(getSelection())) { ev.preventDefault(); copyCenter(S.byId.get(S.sel)); return; }
  if (ev.target.matches("select")) return;
  if (ev.key === "ArrowDown") { ev.preventDefault(); step(1); return; }
  if (ev.key === "ArrowUp") { ev.preventDefault(); step(-1); return; }
  if (typing) return;
  if (ev.key === "Enter" && S.sel != null && !ev.target.matches("button, summary")) { copyCenter(S.byId.get(S.sel)); return; }
  if (ev.key.toLowerCase() === "b" && !ev.metaKey) toggleBoxes();
});

post("ready");

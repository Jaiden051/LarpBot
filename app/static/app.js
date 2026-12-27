"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
let settings = null;
let bots = [];
let botId = localStorage.getItem("larpbot.bot") || null;
let lastActivityId = 0;
let discordLoaded = false;
// Multi-server: `scope` is the server picked at the top (null = bot-wide settings).
let scope = null;
let guilds = [], channels = [], emojis = [], voiceState = [], feedStatus = {};
const scopeKey = () => `larpbot.scope.${botId}`;
const scoped = path => scope ? path + (path.includes("?") ? "&" : "?") + "guild=" + scope : path;
const inScope = gid => !scope || !gid || gid === scope;

// ---------- helpers ----------
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (v !== undefined && v !== null && v !== false) el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null) el.append(c instanceof Node ? c : document.createTextNode(c));
  return el;
}

// Per-bot paths like "/api/texts" are sent to "/api/bots/<current bot>/texts".
const GLOBAL_API = /^\/api\/(bots|meta|health|ai)(\/|$|\?)/;
async function api(method, path, body) {
  if (path.startsWith("/api/") && !GLOBAL_API.test(path)) path = `/api/bots/${botId}` + path.slice(4);
  const opts = { method, headers: {} };
  if (body instanceof FormData) opts.body = body;
  else if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    let msg = data.detail ?? res.statusText;
    if (Array.isArray(msg)) msg = msg.map(e => (e.msg || "").replace(/^Value error, /, "")).join("; ");
    throw new Error(msg);
  }
  return data;
}

let toastTimer;
function toast(msg, err = false) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (err ? " err" : ""); t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => (t.hidden = true), err ? 5000 : 1800);
}
const fail = e => toast(e.message || String(e), true);

function emojiNode(value) {
  const m = value.match(/^<(a?):(\w+):(\d+)>$/) || value.match(/^(a?):?(\w+):(\d+)$/);
  if (m) return h("img", { src: `https://cdn.discordapp.com/emojis/${m[3]}.${m[1] ? "gif" : "png"}?size=48`, alt: m[2], title: `:${m[2]}:` });
  return document.createTextNode(value);
}

// ---------- motion ----------
// <html class="reduce-motion"> turns every animation off. index.html sets it before the page draws, from the
// saved choice or, if there is none, the device's "reduce motion" setting. The switch in the footer saves a choice.
const root = document.documentElement;
const motionOn = () => !root.classList.contains("reduce-motion");
const deviceReduce = matchMedia("(prefers-reduced-motion: reduce)");
function setReduceMotion(on) {
  root.classList.toggle("reduce-motion", on); $("#reduce-motion").checked = on;
  if (on) $("#tile-status").classList.remove("show-b");
}
setReduceMotion(!motionOn());
$("#reduce-motion").addEventListener("change", e => {
  localStorage.setItem("larpbot.motion", e.target.checked ? "reduce" : "full");
  setReduceMotion(e.target.checked);
});
deviceReduce.addEventListener?.("change", () => { if (!localStorage.getItem("larpbot.motion")) setReduceMotion(deviceReduce.matches); });

// ---------- colors ----------
// <html data-accent="..."> picks the accent color and <html data-bg="black"> the AMOLED background (see style.css).
// index.html applies the saved choices before the page draws; these controls in the footer change and save them.
const ACCENTS = ["cobalt", "magenta", "emerald", "orange", "violet", "red"];
function setAccent(name) {
  if (!ACCENTS.includes(name)) name = "cobalt";
  if (name === "cobalt") delete root.dataset.accent; else root.dataset.accent = name;
  const r = document.querySelector(`#accent-picker input[value="${name}"]`); if (r) r.checked = true;
}
function setBlackBg(on) {
  if (on) root.dataset.bg = "black"; else delete root.dataset.bg;
  $("#amoled").checked = on;
  document.querySelector("meta[name=theme-color]").content = on ? "#000000" : "#1d1d1d";
}
setAccent(root.dataset.accent || "cobalt");
setBlackBg(root.dataset.bg === "black");
$("#accent-picker").addEventListener("change", e => {
  if (e.target.name !== "accent") return;
  localStorage.setItem("larpbot.accent", e.target.value); setAccent(e.target.value);
});
$("#amoled").addEventListener("change", e => {
  localStorage.setItem("larpbot.bg", e.target.checked ? "black" : "grey"); setBlackBg(e.target.checked);
});

// Replay an entrance animation by toggling a class. Only called on page load, bot switch and pane
// switch, never from the status/activity polls, so polling never replays anything.
const enterTimers = new WeakMap();
function playEnter(el, ms) {
  clearTimeout(enterTimers.get(el));
  el.classList.remove("enter");
  if (!motionOn()) return;
  void el.offsetWidth; // restart the animation
  el.classList.add("enter");
  enterTimers.set(el, setTimeout(() => el.classList.remove("enter"), ms));
}
function playPageEnter() {
  if (!motionOn() || $("#main").hidden) return;
  const tiles = $(".tiles"), box = tiles.getBoundingClientRect();
  let last = 0;
  // Windows 8 turnstile: tiles further right and lower start later.
  for (const t of tiles.children) {
    const r = t.getBoundingClientRect();
    const d = Math.min(420, Math.round((r.left - box.left) * 0.32 + (r.top - box.top) * 0.12));
    t.style.setProperty("--d", d + "ms"); last = Math.max(last, d);
  }
  const sections = [...$$(".hub > .panel"), $(".lists"), $(".stats-panel"), $(".activity-panel")];
  sections.forEach((el, i) => el.style.setProperty("--d", (last + 80 + i * 60) + "ms"));
  playEnter(tiles, last + 700);
  playEnter($("#main"), last + 80 + sections.length * 60 + 700);
}

// Live tile flip (rotate on the horizontal axis). The content changes while the tile is edge-on.
const flips = new WeakMap();
function flipTile(el, update) {
  const busy = flips.get(el);
  if (busy) { if (busy.swapped) update(); else busy.update = update; return; }
  if (!motionOn() || document.hidden || !el.animate) { update(); return; }
  const job = { update, swapped: false }; flips.set(el, job);
  const p = "perspective(800px) ";
  el.animate([{ transform: p + "rotateX(0)" }, { transform: p + "rotateX(90deg)" }], { duration: 200, easing: "cubic-bezier(.6,0,1,1)" })
    .finished.then(() => {
      job.swapped = true; job.update();
      return el.animate([{ transform: p + "rotateX(-90deg)" }, { transform: p + "rotateX(0)" }], { duration: 380, easing: "cubic-bezier(0,0,.2,1)" }).finished;
    })
    .catch(() => { if (!job.swapped) job.update(); })
    .finally(() => flips.delete(el));
}

// Press tilt: the part of a tile or button under your finger sinks in, like Windows Phone.
const TILT = "button.tile, label.tile, .gallery .tile, .btn, .chip.add, .pivot-item, .pivot-add, .subpivot button";
let pressedEl = null;
function release() { if (pressedEl) { pressedEl.classList.remove("pressed"); pressedEl = null; } }
document.addEventListener("pointerdown", e => {
  release();
  if (!motionOn() || e.button !== 0) return;
  const el = e.target.closest(TILT);
  if (!el || el.disabled) return;
  const r = el.getBoundingClientRect();
  const x = (e.clientX - r.left) / r.width - 0.5, y = (e.clientY - r.top) / r.height - 0.5;
  const max = Math.min(12, Math.max(3, 1600 / Math.max(r.width, r.height)));
  el.style.setProperty("--ry", (x * 2 * max).toFixed(2) + "deg");
  el.style.setProperty("--rx", (-y * 2 * max).toFixed(2) + "deg");
  el.classList.add("pressed"); pressedEl = el;
});
for (const ev of ["pointerup", "pointercancel", "dragstart"]) document.addEventListener(ev, release);
document.addEventListener("pointerout", e => { if (pressedEl && e.target === pressedEl && !pressedEl.contains(e.relatedTarget)) release(); });

// ---------- settings ----------
async function patch(changes, quiet = false) {
  const forBot = botId, forScope = scope;
  try {
    const saved = await api("PATCH", scoped("/api/settings"), changes);
    if (!quiet) toast("Saved");
    if (forBot !== botId || forScope !== scope) return; // another bot or server was picked while this saved
    settings = saved; renderTiles(); renderScope();
  }
  catch (e) { fail(e); renderSettings(); }
}

// ---------- live tiles ----------
const fmtNum = v => (v === undefined || v === null || v === "") ? "–" : String(+v);
let liveReady = false; // false while a bot's page is first drawn, so its tiles don't flip on arrival
function renderTiles() {
  if (!settings) return;
  for (const el of $$("[data-show]")) el.textContent = fmtNum(settings[el.dataset.show]);
  for (const el of $$("[data-count]")) {
    const v = String((settings[el.dataset.count] || []).length);
    if (el.textContent === v) continue;
    if (liveReady) flipTile(el.closest(".tile"), () => (el.textContent = v)); else el.textContent = v;
  }
}

// ---------- sub-pivot (response lists) ----------
function showPane(name) {
  if (!$(`#pane-${name}`)) name = "texts";
  const pane = $(`#pane-${name}`);
  if (pane.hidden && liveReady) playEnter(pane, 600);
  localStorage.setItem("larpbot.pane", name);
  for (const b of $$("#subpivot button")) {
    const on = b.dataset.pane === name;
    b.classList.toggle("active", on); b.setAttribute("aria-pressed", on);
  }
  for (const p of $$(".pane")) p.hidden = p.id !== `pane-${name}`;
}
for (const b of $$("#subpivot button")) b.addEventListener("click", () => showPane(b.dataset.pane));
for (const t of $$(".t-count")) t.addEventListener("click", () => {
  showPane(t.dataset.pane);
  $("#subpivot").scrollIntoView({ behavior: motionOn() ? "smooth" : "auto", block: "start" });
});
showPane(localStorage.getItem("larpbot.pane") || "texts");

function renderSettings() {
  $("#enabled").checked = settings.enabled;
  for (const el of $$(".setting")) {
    const v = settings[el.dataset.key];
    if (el.type === "checkbox") el.checked = v; else if (document.activeElement !== el) el.value = v;
  }
  $("#allowed_channels").value = settings.allowed_channels.join("\n");
  $("#blocked_channels").value = settings.blocked_channels.join("\n");
  $("#mirror_user_ids").value = settings.mirror_user_ids.join("\n");
  $("#voice_allowed_channels").value = settings.voice_allowed_channels.join("\n");
  $("#voice_blocked_channels").value = settings.voice_blocked_channels.join("\n");
  renderTexts(); renderImages(); renderReactions(); renderQA(); renderWatches(); renderSounds(); renderFeeds();
  renderTiles(); renderScope(); renderAI();
}

// In a server's scope, mark the settings it overrides and lock the ones that only exist bot-wide.
function renderCustom() {
  const custom = new Set(settings.overridden || []);
  for (const el of $$(".setting")) {
    const row = el.closest(".slider-row, .field-row, .check, .tile, .stack") || el;
    if (!row.classList.contains("tile")) {
      row.classList.toggle("custom", custom.has(el.dataset.key));
      row.title = custom.has(el.dataset.key) ? "Customized for this server" : "";
    }
    if (el.classList.contains("bot-wide")) {
      el.disabled = !!scope; row.title = scope ? "Applies to every server. Pick “all servers” at the top to change it." : "";
    }
  }
  for (const [id, key] of [["#allowed_channels", "allowed_channels"], ["#voice_allowed_channels", "voice_allowed_channels"],
    ["#mirror_user_ids", "mirror_user_ids"]]) $(id).closest(".panel, .pane, details").classList.toggle("custom-box", custom.has(key));
}

const debouncers = {};
for (const el of $$(".setting")) {
  const key = el.dataset.key;
  if (el.type === "checkbox") {
    el.addEventListener("change", () => {
      $$(`.setting[data-key="${key}"]`).forEach(o => (o.checked = el.checked)); // e.g. the voice tile and the voice panel
      patch({ [key]: el.checked });
    });
    continue;
  }
  if (el.tagName === "SELECT" || el.tagName === "TEXTAREA") { el.addEventListener("change", () => patch({ [key]: el.value })); continue; }
  el.addEventListener("input", () => {
    $$(`.setting[data-key="${key}"]`).forEach(o => { if (o !== el) o.value = el.value; });
    $$(`[data-show="${key}"]`).forEach(o => (o.textContent = el.value === "" ? "–" : String(+el.value)));
    clearTimeout(debouncers[key]);
    debouncers[key] = setTimeout(() => {
      if (el.value === "") return;
      patch({ [key]: el.step && el.step.includes(".") ? parseFloat(el.value) : parseInt(el.value, 10) });
    }, 450);
  });
}
$("#enabled").addEventListener("change", e => patch({ enabled: e.target.checked }));

const parseIds = s => s.split(/[\s,]+/).map(x => x.trim()).filter(Boolean);
$("#save-channels").addEventListener("click", () =>
  patch({ allowed_channels: parseIds($("#allowed_channels").value), blocked_channels: parseIds($("#blocked_channels").value) }));
$("#save-mirror").addEventListener("click", () => patch({ mirror_user_ids: parseIds($("#mirror_user_ids").value) }));
$("#save-voice-channels").addEventListener("click", () => patch({
  voice_allowed_channels: parseIds($("#voice_allowed_channels").value), voice_blocked_channels: parseIds($("#voice_blocked_channels").value) }));
$("#channel-picker").addEventListener("change", async e => {
  if (!e.target.value) return;
  try { await navigator.clipboard.writeText(e.target.value); toast("Channel ID copied"); }
  catch { toast(e.target.value); }
  $("#trigger-channel").value = e.target.value;
  e.target.value = "";
});

// ---------- rarity (texts + images) ----------
// Each option shows the share of picks this item would get with it, next to everything else in the list.
const RARITY = [[3, "often"], [1, "normal"], [0.3, "uncommon"], [0.1, "rare"], [0.01, "very rare"]];
const weightOf = item => item.weight ?? 1;
function fmtShare(p) {
  if (p >= 99.95) return "100%";
  if (p >= 10) return Math.round(p) + "%";
  return p < 0.01 ? "<0.01%" : +p.toPrecision(p < 1 ? 1 : 2) + "%";
}
function raritySelect(kind, item) {
  const sel = h("select", { class: "rarity", "data-id": item.id, "aria-label": "How often this gets picked", title: "How often this gets picked" });
  sel.addEventListener("change", async () => {
    try { Object.assign(item, await api("PUT", `/api/${kind}/${item.id}/weight`, { weight: +sel.value })); toast("Saved"); }
    catch (e) { fail(e); }
    refreshRarity(kind);
  });
  return sel;
}
function refreshRarity(kind) {
  const items = settings[kind], total = items.reduce((sum, i) => sum + weightOf(i), 0);
  for (const sel of $$(`#${kind} .rarity`)) {
    const item = items.find(i => i.id === sel.dataset.id); if (!item) continue;
    const w = weightOf(item);
    const levels = RARITY.some(([v]) => v === w) ? RARITY : [...RARITY, [w, `weight ${w}`]]; // set through the API
    sel.replaceChildren(...levels.map(([v, name]) => h("option", { value: v }, `${name} · ${fmtShare(100 * v / (total - w + v))}`)));
    sel.value = w;
    sel.classList.toggle("on", w !== 1);
  }
}

// ---------- texts ----------
function renderTexts() {
  const ul = $("#texts"); ul.replaceChildren();
  $("#texts-count").textContent = settings.texts.length; renderTiles();
  if (!settings.texts.length) ul.append(h("li", { class: "empty" }, "No responses yet."));
  for (const item of settings.texts) {
    const li = h("li", {});
    const view = () => {
      li.replaceChildren(
        h("div", { class: "txt-col" }, h("span", { class: "txt" }, item.text), raritySelect("texts", item)),
        h("button", { class: "btn small", onclick: edit }, "Edit"),
        h("button", { class: "btn small danger", onclick: () => remove("texts", item.id) }, "Delete"));
      refreshRarity("texts");
    };
    const edit = () => {
      const input = h("input", { value: item.text, maxlength: 2000 });
      const save = async () => {
        try { Object.assign(item, await api("PUT", `/api/texts/${item.id}`, { text: input.value })); toast("Saved"); view(); }
        catch (e) { fail(e); }
      };
      input.addEventListener("keydown", e => { if (e.key === "Enter") save(); if (e.key === "Escape") view(); });
      li.replaceChildren(input, h("button", { class: "btn small primary", onclick: save }, "Save"),
        h("button", { class: "btn small", onclick: view }, "Cancel"));
      input.focus();
    };
    view(); ul.append(li);
  }
  refreshRarity("texts");
}
$("#text-form").addEventListener("submit", async e => {
  e.preventDefault();
  try { settings.texts.push(await api("POST", "/api/texts", { text: $("#text-input").value })); $("#text-input").value = ""; renderTexts(); }
  catch (err) { fail(err); }
});

// ---------- images ----------
function renderImages() {
  const g = $("#images"); g.replaceChildren();
  $("#images-count").textContent = settings.images.length; renderTiles();
  if (!settings.images.length) g.append(h("div", { class: "empty" }, "No images yet."));
  for (const item of settings.images) {
    const src = item.kind === "url" ? item.value : `/uploads/${botId}/${encodeURIComponent(item.value)}`;
    const label = item.kind === "url" ? item.value : item.name || item.value;
    g.append(h("div", { class: "tile", title: label },
      h("a", { href: src, target: "_blank", rel: "noopener noreferrer" }, h("img", { src, alt: label, loading: "lazy", referrerpolicy: "no-referrer" })),
      h("span", { class: "badge" }, item.kind === "url" ? "URL" : "Upload"),
      h("button", { class: "btn small del", title: "Delete", onclick: () => remove("images", item.id) }, "✕"),
      h("div", { class: "meta" }, label), raritySelect("images", item)));
  }
  refreshRarity("images");
}
$("#image-form").addEventListener("submit", async e => {
  e.preventDefault();
  try { settings.images.push(await api("POST", "/api/images", { value: $("#image-input").value })); $("#image-input").value = ""; renderImages(); }
  catch (err) { fail(err); }
});
async function uploadFiles(files) {
  for (const f of files) {
    const fd = new FormData(); fd.append("file", f);
    try { settings.images.push(await api("POST", "/api/images/upload", fd)); toast(`Uploaded ${f.name}`); }
    catch (err) { fail(new Error(`${f.name}: ${err.message}`)); }
  }
  renderImages();
}
$("#image-file").addEventListener("change", e => { uploadFiles(e.target.files); e.target.value = ""; });
const dz = $("#dropzone");
dz.addEventListener("dragover", e => { e.preventDefault(); dz.classList.add("over"); });
dz.addEventListener("dragleave", () => dz.classList.remove("over"));
dz.addEventListener("drop", e => { e.preventDefault(); dz.classList.remove("over"); uploadFiles(e.dataTransfer.files); });

// ---------- reactions ----------
function renderReactions() {
  const c = $("#reactions"); c.replaceChildren();
  $("#reactions-count").textContent = settings.reactions.length; renderTiles();
  if (!settings.reactions.length) c.append(h("div", { class: "empty" }, "No reactions yet."));
  for (const item of settings.reactions)
    c.append(h("span", { class: "chip", title: item.emoji }, emojiNode(item.emoji),
      h("button", { title: "Delete", onclick: () => remove("reactions", item.id) }, "✕")));
}
async function addReaction(emoji) {
  try { settings.reactions.push(await api("POST", "/api/reactions", { emoji })); renderReactions(); toast("Added"); }
  catch (err) { fail(err); }
}
$("#reaction-form").addEventListener("submit", async e => {
  e.preventDefault(); await addReaction($("#reaction-input").value); $("#reaction-input").value = "";
});

// ---------- questions & answers ----------
const answerList = item => item.use_texts
  ? h("ul", {}, h("li", {}, h("em", {}, "Random line from text responses")))
  : h("ul", {}, item.answers.map(a => h("li", {}, a)));
const readAnswers = id => $(id).value.split("\n").map(a => a.trim()).filter(Boolean);
// The answers box is only needed when the "use text responses" switch is off.
function syncUseTexts(prefix) {
  const on = $(`#${prefix}-use-texts`).checked;
  $(`#${prefix}-answers`).hidden = on;
}
for (const p of ["qa", "watch"]) $(`#${p}-use-texts`).addEventListener("change", () => syncUseTexts(p));
let editingQA = null;
function renderQA() {
  const ul = $("#qa"); ul.replaceChildren();
  $("#qa-count").textContent = settings.qa.length; renderTiles();
  if (!settings.qa.length) ul.append(h("li", { class: "empty" }, "No questions yet."));
  for (const item of settings.qa) {
    ul.append(h("li", { class: item.id === editingQA ? "editing" : "" },
      h("div", { class: "qa-item" },
        h("div", { class: "q" }, item.question, h("span", { class: "tag" }, item.match)),
        answerList(item)),
      h("button", { class: "btn small", onclick: () => editQA(item) }, "Edit"),
      h("button", { class: "btn small danger", onclick: () => { if (editingQA === item.id) resetQAForm(); remove("qa", item.id); } }, "Delete")));
  }
}
function editQA(item) {
  editingQA = item.id;
  $("#qa-question").value = item.question; $("#qa-match").value = item.match;
  $("#qa-answers").value = item.answers.join("\n");
  $("#qa-use-texts").checked = !!item.use_texts; syncUseTexts("qa");
  $("#qa-submit").textContent = "Save changes"; $("#qa-cancel").hidden = false;
  renderQA(); $("#qa-question").focus();
}
function resetQAForm() {
  editingQA = null; $("#qa-form").reset(); syncUseTexts("qa");
  $("#qa-submit").textContent = "Add question"; $("#qa-cancel").hidden = true;
  renderQA();
}
$("#qa-cancel").addEventListener("click", resetQAForm);
$("#qa-form").addEventListener("submit", async e => {
  e.preventDefault();
  const body = { question: $("#qa-question").value, match: $("#qa-match").value,
    answers: readAnswers("#qa-answers"), use_texts: $("#qa-use-texts").checked };
  try {
    if (editingQA) {
      const saved = await api("PUT", `/api/qa/${editingQA}`, body);
      settings.qa = settings.qa.map(q => (q.id === saved.id ? saved : q)); toast("Saved");
    } else { settings.qa.push(await api("POST", "/api/qa", body)); toast("Added"); }
    resetQAForm();
  } catch (err) { fail(err); }
});

// ---------- watched pings ----------
let editingWatch = null;
function renderWatches() {
  const ul = $("#watches"); ul.replaceChildren();
  $("#watches-count").textContent = settings.watches.length; renderTiles();
  if (!settings.watches.length) ul.append(h("li", { class: "empty" }, "No one watched yet."));
  for (const item of settings.watches) {
    const who = item.user_id === "*" ? "Anyone" : item.user_id;
    ul.append(h("li", { class: item.id === editingWatch ? "editing" : "" },
      h("div", { class: "qa-item" },
        h("div", { class: "q" }, item.label || who, item.label ? h("span", { class: "tag" }, who) : null),
        answerList(item)),
      h("button", { class: "btn small", onclick: () => editWatch(item) }, "Edit"),
      h("button", { class: "btn small danger", onclick: () => { if (editingWatch === item.id) resetWatchForm(); remove("watches", item.id); } }, "Delete")));
  }
}
function editWatch(item) {
  editingWatch = item.id;
  $("#watch-user").value = item.user_id; $("#watch-label").value = item.label || "";
  $("#watch-answers").value = item.answers.join("\n");
  $("#watch-use-texts").checked = !!item.use_texts; syncUseTexts("watch");
  $("#watch-submit").textContent = "Save changes"; $("#watch-cancel").hidden = false;
  renderWatches(); $("#watch-user").focus();
}
function resetWatchForm() {
  editingWatch = null; $("#watch-form").reset(); syncUseTexts("watch");
  $("#watch-submit").textContent = "Add person"; $("#watch-cancel").hidden = true;
  renderWatches();
}
$("#watch-cancel").addEventListener("click", resetWatchForm);
$("#watch-form").addEventListener("submit", async e => {
  e.preventDefault();
  const body = { user_id: $("#watch-user").value.trim(), label: $("#watch-label").value.trim(),
    answers: readAnswers("#watch-answers"), use_texts: $("#watch-use-texts").checked };
  try {
    if (editingWatch) {
      const saved = await api("PUT", `/api/watches/${editingWatch}`, body);
      settings.watches = settings.watches.map(w => (w.id === saved.id ? saved : w)); toast("Saved");
    } else { settings.watches.push(await api("POST", "/api/watches", body)); toast("Added"); }
    resetWatchForm();
  } catch (err) { fail(err); }
});

async function remove(kind, id) {
  try {
    await api("DELETE", `/api/${kind}/${id}`);
    settings[kind] = settings[kind].filter(i => i.id !== id);
    ({ texts: renderTexts, images: renderImages, reactions: renderReactions, qa: renderQA, watches: renderWatches,
       sounds: renderSounds, feeds: renderFeeds })[kind]();
    toast("Deleted");
  } catch (e) { fail(e); }
}

// ---------- trigger ----------
for (const b of $$(".trigger")) b.addEventListener("click", async () => {
  const channel_id = $("#trigger-channel").value;
  if (!channel_id) return toast("Pick a channel first", true);
  $$(".trigger").forEach(x => (x.disabled = true));
  try { const r = await api("POST", "/api/trigger", { channel_id, action: b.dataset.action }); toast(`Done: ${r.result}`); pollActivity(); }
  catch (e) { fail(e); }
  finally { $$(".trigger").forEach(x => (x.disabled = false)); }
});

// ---------- bots ----------
const STATUS = {
  online: ["ok", "Online"], connecting: ["warn", "Connecting…"], reconnecting: ["warn", "Reconnecting…"],
  stopped: ["", "Stopped"], no_token: ["bad", "No token"], error: ["bad", "Error"],
};
const current = () => bots.find(b => b.id === botId);

function renderBots() {
  const nav = $("#bot-tabs"); nav.replaceChildren();
  for (const b of bots) {
    const [cls] = STATUS[b.status] || ["warn"];
    const active = b.id === botId;
    nav.append(h("button", { class: "pivot-item" + (active ? " active" : ""), onclick: () => selectBot(b.id),
      title: (STATUS[b.status] || [, b.status])[1], "aria-current": active ? "page" : null },
      b.name, h("span", { class: "dot " + cls, "aria-hidden": "true" })));
  }
  nav.append(h("button", { class: "pivot-add", onclick: openAdd }, "+ add bot"));
  // Keep the active tab visible by scrolling only the tab strip sideways. scrollIntoView() here also
  // scrolled the whole page back up to the header on every 5-second status poll.
  const act = nav.querySelector(".active");
  if (act && (act.offsetLeft < nav.scrollLeft || act.offsetLeft + act.offsetWidth > nav.scrollLeft + nav.clientWidth))
    nav.scrollLeft = Math.max(0, act.offsetLeft - 12);
  const none = !bots.length;
  $("#empty").hidden = !none; $("#main").hidden = none; $("#bot-actions").hidden = none;
  const b = current();
  const dot = $("#status-dot"), txt = $("#status-text"), banner = $("#banner"), av = $("#avatar");
  if (!b) {
    dot.className = "dot"; txt.textContent = none ? "No bots configured" : "";
    banner.hidden = true; av.hidden = true; return;
  }
  const [cls, label] = STATUS[b.status] || ["warn", b.status];
  dot.className = "dot " + cls;
  txt.textContent = b.status === "online" ? `Online as ${b.user} · ${b.guilds} server(s) · ${b.latency_ms ?? "?"} ms` : label;
  if (b.avatar) { if (av.getAttribute("src") !== b.avatar) av.src = b.avatar; av.hidden = false; } else av.hidden = true;
  $("#avatar-initial").textContent = b.avatar ? "" : (b.name || "?").trim().charAt(0).toUpperCase();
  const st = $("#tile-status");
  if (st.dataset.state && st.dataset.state !== cls && st.dataset.bot === b.id) flipTile(st, () => (st.dataset.state = cls));
  else st.dataset.state = cls;
  st.dataset.bot = b.id;
  if (b.status !== "online") st.classList.remove("show-b");
  $("#b-guilds").textContent = b.guilds ?? 0;
  $("#b-guilds-label").textContent = b.guilds === 1 ? "server" : "servers";
  $("#b-latency").textContent = `${b.user || ""} · ${b.latency_ms ?? "?"} ms`;
  $("#bot-state").textContent = label.toLowerCase();
  $("#bot-servers").textContent = b.status === "online" ? `in ${b.guilds} server${b.guilds === 1 ? "" : "s"} · ${b.latency_ms ?? "?"} ms` : "";
  const msg = b.status === "no_token" ? "This bot has no token yet. Use “Name & token…” to add one." : b.error;
  banner.hidden = !msg; banner.textContent = msg || "";
  $("#bot-name").textContent = b.name;
  $("#ai-used").textContent = `· ${b.ai_used ?? 0} used today`;
  $("#bot-token").textContent = b.has_token ? `token ${b.token_hint}` : "";
  $("#bot-user").textContent = b.user || "not connected";
  const running = ["online", "connecting", "reconnecting"].includes(b.status);
  $("#bot-start").hidden = running; $("#bot-stop").hidden = !running; $("#bot-restart").hidden = !running;
  $("#bot-start").disabled = !b.has_token;
  const inv = $("#bot-invite"); inv.hidden = !b.invite_url; if (b.invite_url) inv.href = b.invite_url;
  if (b.status === "online" && !discordLoaded) { discordLoaded = true; loadDiscordData(); }
}

async function pollBots() {
  try {
    bots = await api("GET", "/api/bots");
    if (!current() && bots.length) return selectBot(bots[0].id);
    renderBots();
    if (current()?.status === "online") pollVoice();
  } catch (e) {
    $("#status-dot").className = "dot bad"; $("#status-text").textContent = "Dashboard unreachable";
  }
}

async function selectBot(id) {
  botId = id; localStorage.setItem("larpbot.bot", id);
  lastActivityId = 0; discordLoaded = false; editingQA = null; editingWatch = null; editingFeed = null; liveReady = false;
  scope = localStorage.getItem(scopeKey()) || null;
  guilds = []; channels = []; emojis = []; voiceState = []; feedStatus = {};
  $("#scope").hidden = true; soundboard = []; $("#soundboard").replaceChildren(); renderVoice();
  $("#tile-status").classList.remove("show-b");
  $("#activity").replaceChildren(); $("#older-activity").hidden = true;
  $("#stats").replaceChildren(); $("#stats-totals").replaceChildren(); statsShown = "";
  $("#channel-picker").replaceChildren(h("option", { value: "" }, "Pick a channel to copy its ID…"));
  $("#channel-list").replaceChildren(); $("#server-emojis").replaceChildren(); $("#server-emojis-box").hidden = true;
  $("#trigger-channel").replaceChildren(h("option", { value: "" }, "Start the bot to pick a channel…"));
  for (const f of ["#qa-form", "#watch-form", "#text-form", "#image-form", "#reaction-form", "#feed-form"]) $(f).reset();
  $("#feed-submit").textContent = "Add feed"; $("#feed-cancel").hidden = true;
  $("#ai-try").reset(); $("#ai-try-reply").hidden = true;
  syncUseTexts("qa"); syncUseTexts("watch");
  $("#qa-submit").textContent = "Add question"; $("#qa-cancel").hidden = true;
  $("#watch-submit").textContent = "Add person"; $("#watch-cancel").hidden = true;
  renderBots();
  try {
    settings = await api("GET", scoped("/api/settings"));
    if (id !== botId) return; // another bot was picked while this one loaded
    renderSettings(); playPageEnter(); liveReady = true; pollActivity(); loadStats(); loadFeedStatus();
  }
  catch (e) { fail(e); }
}

async function botAction(path, msg) {
  try { await api("POST", `/api/bots/${botId}/${path}`); toast(msg); } catch (e) { fail(e); }
  pollBots();
}
$("#bot-start").addEventListener("click", () => botAction("start", "Starting…"));
$("#bot-stop").addEventListener("click", () => botAction("stop", "Stopped"));
$("#bot-restart").addEventListener("click", () => { discordLoaded = false; botAction("restart", "Restarting…"); });
$("#bot-delete").addEventListener("click", async () => {
  const b = current(); if (!b) return;
  if (!confirm(`Delete “${b.name}”? It stops, and its settings move to data/deleted/ in case you need them back.`)) return;
  try { await api("DELETE", `/api/bots/${b.id}`); toast("Deleted"); botId = null; } catch (e) { fail(e); }
  pollBots();
});

for (const btn of $$("[data-close]")) btn.addEventListener("click", () => btn.closest("dialog").close());

$("#bot-edit").addEventListener("click", () => {
  const b = current(); if (!b) return;
  $("#edit-name").value = b.name; $("#edit-token").value = ""; $("#edit-autostart").checked = b.autostart;
  $("#edit-dialog").showModal();
});
$("#edit-form").addEventListener("submit", async e => {
  e.preventDefault();
  const body = { name: $("#edit-name").value, autostart: $("#edit-autostart").checked };
  if ($("#edit-token").value.trim()) body.token = $("#edit-token").value.trim();
  try {
    await api("PATCH", `/api/bots/${botId}`, body); $("#edit-dialog").close();
    toast(body.token ? "Saved, connecting with the new token" : "Saved"); discordLoaded = false;
  } catch (err) { fail(err); }
  pollBots();
});

// ---------- backup, copy, restore ----------
// Tell the person about anything that didn't come over as it was.
function reportRestore(r) {
  const notes = [];
  if (r.paused_feeds) notes.push(`${r.paused_feeds} RSS feed(s) are paused, because another bot already posts them in the same channel.`);
  if (r.skipped.length) notes.push(`Left out because they weren't usable:\n${r.skipped.slice(0, 15).join("\n")}`
    + (r.skipped.length > 15 ? `\n…and ${r.skipped.length - 15} more` : ""));
  if (notes.length) alert(notes.join("\n\n"));
}
$("#bot-backup").addEventListener("click", () => {
  const b = current(); if (!b) return;
  $("#restore-form").reset();
  $("#backup-download").href = `/api/bots/${b.id}/backup`;
  $("#clone-name").value = `${b.name.slice(0, 55)} copy`;
  $("#backup-dialog").showModal();
});
$("#clone-form").addEventListener("submit", async e => {
  e.preventDefault();
  const btn = e.submitter; if (btn) btn.disabled = true;
  try {
    const created = await api("POST", `/api/bots/${botId}/clone`, { name: $("#clone-name").value.trim() });
    $("#backup-dialog").close(); toast("Copied. Give the new bot its own token to start it.");
    await pollBots(); await selectBot(created.id); reportRestore(created);
  } catch (err) { fail(err); }
  finally { if (btn) btn.disabled = false; }
});
$("#restore-form").addEventListener("submit", async e => {
  e.preventDefault();
  const b = current(), btn = e.submitter; if (!b) return;
  if (!confirm(`Replace everything in “${b.name}” with this backup? Its current setup is saved to data/backups/ first.`)) return;
  const fd = new FormData(); fd.append("file", $("#restore-file").files[0]);
  if (btn) btn.disabled = true;
  try {
    const r = await api("POST", `/api/bots/${b.id}/restore`, fd);
    $("#backup-dialog").close(); toast("Restored");
    if (b.id === botId) await selectBot(b.id);
    reportRestore(r);
  } catch (err) { fail(err); }
  finally { if (btn) btn.disabled = false; }
});

function openAdd() {
  $("#add-form").reset();
  $("#add-dialog").showModal(); $("#add-name").focus();
}
for (const el of $$(".add-bot")) el.addEventListener("click", openAdd);
$("#add-form").addEventListener("submit", async e => {
  e.preventDefault();
  const name = $("#add-name").value.trim(), token = $("#add-token").value.trim();
  const btn = $("#add-submit"); btn.disabled = true;
  try {
    const file = $("#add-backup").files[0];
    let created;
    if (file) {
      const fd = new FormData(); fd.append("file", file); fd.append("name", name); fd.append("token", token);
      created = await api("POST", "/api/bots/restore", fd);
    } else created = await api("POST", "/api/bots", { name, token, start: true });
    toast("Bot added");
    $("#add-dialog").close();
    await pollBots(); await selectBot(created.id);
    if (file) reportRestore(created);
  } catch (err) { fail(err); }
  finally { btn.disabled = false; }
});

// ---------- servers, channels + emojis from Discord ----------
async function loadDiscordData() {
  const forBot = botId;
  let g = [], c = [], e = [];
  try {
    [g, c, e] = await Promise.all([api("GET", "/api/discord/guilds"), api("GET", "/api/discord/channels"), api("GET", "/api/discord/emojis")]);
  } catch { discordLoaded = false; return; }
  if (forBot !== botId) return;
  guilds = g; channels = c; emojis = e;
  if (scope && !guilds.some(x => x.id === scope) && guilds.length) return setScope(null);
  renderScope(); renderPickers(); loadSoundboard(); renderFeeds(); pollVoice();
}

// The server picker only shows up once a bot is in two or more servers.
function renderScope() {
  const box = $("#scope"), nav = $("#guild-tabs");
  box.hidden = guilds.length < 2 && !scope;
  if (settings) renderCustom();
  if (box.hidden || !settings) return;
  const custom = settings.custom_guilds || {};
  const tab = (id, label, icon) => h("button", { class: (id || null) === scope ? "active" : "", "aria-pressed": (id || null) === scope,
      title: custom[id] ? `${custom[id]} customized setting(s)` : "", onclick: () => setScope(id || null) },
    icon === undefined ? null : icon ? h("img", { src: icon, alt: "", class: "gicon" }) : h("span", { class: "gicon" }, label.charAt(0).toUpperCase()),
    label, custom[id] ? h("span", { class: "count" }, "●") : null);
  nav.replaceChildren(tab("", "all servers"), ...guilds.map(x => tab(x.id, x.name, x.icon)));
  const g = guilds.find(x => x.id === scope);
  const note = $("#scope-note");
  if (!scope) note.replaceChildren("Bot-wide settings. Every server uses these unless you pick it above and change something there.");
  else {
    const n = (settings.overridden || []).length;
    note.replaceChildren(`Settings below apply to `, h("b", {}, g ? g.name : "this server"), " only. ",
      n ? `${n} setting${n === 1 ? " is" : "s are"} customized here (marked with a bar). ` : "Nothing is customized yet: it follows the bot-wide settings. ",
      ...(n ? [h("button", { class: "btn small", onclick: resetScope }, "use bot-wide settings")] : []));
  }
  $("#lists-shared").hidden = !scope;
}
async function setScope(id) {
  scope = id; if (id) localStorage.setItem(scopeKey(), id); else localStorage.removeItem(scopeKey());
  try { settings = await api("GET", scoped("/api/settings")); } catch (e) { return fail(e); }
  renderSettings(); renderPickers(); loadSoundboard(); renderVoice();
  lastActivityId = 0; pollActivity(); loadStats();
  if (liveReady) for (const el of [...$$(".hub > .panel"), $(".lists")]) playEnter(el, 600);
}
async function resetScope() {
  if (!scope || !confirm("Forget this server's custom settings and use the bot-wide ones?")) return;
  try { settings = await api("DELETE", `/api/settings/guilds/${scope}`); renderSettings(); toast("This server now uses the bot-wide settings"); }
  catch (e) { fail(e); }
}
const chanLabel = c => (scope ? "" : `${c.guild} › `) + (c.kind === "voice" ? "🔊" : "#") + c.name;
function renderPickers() {
  const text = channels.filter(c => c.kind !== "voice" && inScope(c.guild_id));
  const voice = channels.filter(c => c.kind === "voice" && inScope(c.guild_id));
  const picker = $("#channel-picker"), dl = $("#channel-list"), vj = $("#voice-join-channel");
  picker.replaceChildren(h("option", { value: "" }, "Pick a channel to copy its ID…")); dl.replaceChildren();
  for (const c of [...text, ...voice]) picker.append(h("option", { value: c.id }, chanLabel(c)));
  // Test-now channel: a dropdown of text channels, grouped by server when showing every server.
  const tc = $("#trigger-channel"), keep = tc.value;
  tc.replaceChildren(h("option", { value: "" }, text.length ? "Pick a channel…" : "Start the bot to pick a channel…"));
  const groups = new Map();
  for (const c of text) { if (!groups.has(c.guild_id)) groups.set(c.guild_id, []); groups.get(c.guild_id).push(c); }
  for (const [, list] of groups) {
    const opts = list.map(c => h("option", { value: c.id }, "#" + c.name));
    tc.append(h("optgroup", { label: list[0].guild }, opts));
  }
  if ([...tc.options].some(o => o.value === keep)) tc.value = keep;
  for (const c of text) dl.append(h("option", { value: c.id }, chanLabel(c)));
  vj.replaceChildren(h("option", { value: "" }, voice.length ? "Pick a voice channel…" : "No voice channels"), ...voice.map(c => h("option", { value: c.id }, chanLabel(c))));
  const em = emojis.filter(e => inScope(e.guild_id));
  $("#server-emojis-box").hidden = !em.length;
  $("#server-emojis").replaceChildren(...em.map(e =>
    h("button", { type: "button", class: "chip add", title: `:${e.name}: (${e.guild})`, "aria-label": `Add :${e.name}:`, onclick: () => addReaction(e.value) },
      h("img", { src: e.url, alt: "" }))));
}

// ---------- voice ----------
// Sounds play in one server at a time: the picked one, else the only one, else wherever the bot already is.
const playGuild = () => scope || (guilds.length === 1 ? guilds[0].id : voiceState[0]?.guild_id) || null;
async function pollVoice() {
  try { const v = await api("GET", "/api/voice"); if (JSON.stringify(v) !== JSON.stringify(voiceState)) { voiceState = v; renderVoice(); } }
  catch { /* status poll reports connectivity */ }
}
function renderVoice() {
  const here = voiceState.filter(v => inScope(v.guild_id));
  const ul = $("#voice-now");
  ul.replaceChildren(...here.map(v => h("li", {},
    h("span", {}, "in ", h("b", {}, "🔊" + v.channel), scope ? "" : ` (${v.guild})`, ` · ${v.people} ${v.people === 1 ? "person" : "people"}`, v.playing ? " · playing" : ""),
    h("button", { class: "btn small", onclick: () => voiceLeave(v.guild_id) }, "leave"))));
  if (!here.length) ul.append(h("li", { class: "empty" }, "Not in a voice channel right now."));
  const lbl = $("#voice-tile-label");
  lbl.textContent = here.length === 1 ? `voice · 🔊${here[0].channel}` : here.length ? `voice · ${here.length} servers` : "voice";
}
async function voiceLeave(gid) {
  try { voiceState = await api("POST", "/api/voice/leave", { guild_id: gid }); renderVoice(); toast("Left. It won't rejoin that server for 10 minutes."); }
  catch (e) { fail(e); }
}
$("#voice-join").addEventListener("click", async () => {
  const channel_id = $("#voice-join-channel").value;
  if (!channel_id) return toast("Pick a voice channel first", true);
  const btn = $("#voice-join"); btn.disabled = true;
  try { voiceState = await api("POST", "/api/voice/join", { channel_id }); renderVoice(); toast("Joined. It stays until everyone leaves."); }
  catch (e) { fail(e); }
  finally { btn.disabled = false; }
});
async function playSound(sound) {
  const guild_id = playGuild();
  if (!guild_id) return toast("Pick a server at the top first", true);
  try { const r = await api("POST", "/api/voice/play", { guild_id, sound }); toast(`Done: ${r.result}`); pollVoice(); pollActivity(); }
  catch (e) { fail(e); }
}
$("#play-random").addEventListener("click", () => playSound("random"));

// Which sounds are in the random rotation: settings.voice_muted_sounds lists the ones that aren't.
const isMuted = key => (settings.voice_muted_sounds || []).includes(key);
function rotationSwitch(key, label) {
  const input = h("input", { type: "checkbox", "aria-label": `Play ${label} at random` });
  input.checked = !isMuted(key);
  input.addEventListener("change", () => setMuted([key], !input.checked));
  return h("label", { class: "check rot", title: "In the random rotation" }, input);
}
async function setMuted(keys, mute) {
  const cur = new Set(settings.voice_muted_sounds || []);
  for (const k of keys) mute ? cur.add(k) : cur.delete(k);
  await patch({ voice_muted_sounds: [...cur] }, true);
  renderSounds(); renderSoundboard();
}
let previewAudio = null;
function renderSounds() {
  const ul = $("#sounds"); ul.replaceChildren();
  $("#sounds-count").textContent = settings.sounds.length; renderTiles();
  if (!settings.sounds.length) ul.append(h("li", { class: "empty" }, "No sounds yet."));
  for (const item of settings.sounds) {
    const src = `/uploads/${botId}/${encodeURIComponent(item.value)}`;
    ul.append(h("li", { class: isMuted(`upload:${item.id}`) ? "off" : "" },
      rotationSwitch(`upload:${item.id}`, item.name || item.value),
      h("span", { class: "txt" }, item.name || item.value),
      h("button", { class: "btn small", title: "Listen here in the browser", onclick: () => {
        if (previewAudio) previewAudio.pause(); previewAudio = new Audio(src); previewAudio.play().catch(fail); } }, "listen"),
      h("button", { class: "btn small primary", title: "Play it in Discord now", onclick: () => playSound(`upload:${item.id}`) }, "play"),
      h("button", { class: "btn small danger", onclick: () => remove("sounds", item.id) }, "Delete")));
  }
}
async function uploadSounds(files) {
  for (const f of files) {
    const fd = new FormData(); fd.append("file", f);
    try { settings.sounds.push(await api("POST", "/api/sounds/upload", fd)); toast(`Uploaded ${f.name}`); }
    catch (err) { fail(new Error(`${f.name}: ${err.message}`)); }
  }
  renderSounds();
}
$("#sound-file").addEventListener("change", e => { uploadSounds(e.target.files); e.target.value = ""; });
const sdz = $("#sound-dropzone");
sdz.addEventListener("dragover", e => { e.preventDefault(); sdz.classList.add("over"); });
sdz.addEventListener("dragleave", () => sdz.classList.remove("over"));
sdz.addEventListener("drop", e => { e.preventDefault(); sdz.classList.remove("over"); uploadSounds(e.dataTransfer.files); });

async function loadSoundboard() {
  const forBot = botId, gid = playGuild(), box = $("#soundboard"), hint = $("#soundboard-hint");
  if (!guilds.length) { box.replaceChildren(); hint.hidden = false; return; }
  let list = [];
  try { list = await api("GET", "/api/discord/sounds" + (gid ? `?guild=${gid}` : "")); } catch { return; }
  if (forBot !== botId) return;
  hint.hidden = !!gid;
  hint.textContent = "Pick a server at the top to see its own soundboard.";
  soundboard = list; renderSoundboard();
}
let soundboard = [];
function renderSoundboard() {
  const box = $("#soundboard");
  box.replaceChildren(...soundboard.map(x => h("li", { class: isMuted(x.key) ? "off" : "" },
    rotationSwitch(x.key, x.name),
    h("span", { class: "txt" }, x.emoji ? emojiNode(x.emoji) : "🔊", " ", x.name, " ",
      h("span", { class: "tag" }, x.kind === "board" ? "server" : "built-in")),
    h("button", { class: "btn small primary", title: "Play it in Discord now", onclick: () => playSound(x.key) }, "play"))));
  if (!soundboard.length && guilds.length) box.append(h("li", { class: "empty" }, "No soundboard sounds here."));
}
$("#sb-all-on").addEventListener("click", () => setMuted(soundboard.map(x => x.key), false));
$("#sb-all-off").addEventListener("click", () => setMuted(soundboard.map(x => x.key), true));

// ---------- ai replies ----------
let ai = null; // the AI service every bot shares; the API only ever sends the end of a saved key
const aiProvider = id => ai.providers.find(p => p.id === id);
async function loadAI() { try { ai = await api("GET", "/api/ai"); renderAI(); } catch (e) { fail(e); } }
function renderAI() {
  if (!ai) return;
  const p = aiProvider(ai.provider);
  $("#ai-service").textContent = p ? [p.name, p.model, p.key_hint && `key ${p.key_hint}`].filter(Boolean).join(" · ") : "none yet";
  $("#ai-setup").textContent = p ? "change" : "set up";
  $("#ai-problem").hidden = !(ai.problem && settings?.ai_enabled);
  $("#ai-problem").textContent = `${ai.problem} The bot uses its normal responses until then.`;
}
function aiResult(msg, bad = false) {
  const el = $("#ai-result"); el.hidden = !msg; el.textContent = msg || ""; el.className = bad ? "bad" : "";
}
function fillAIForm() {
  const p = aiProvider($("#ai-provider").value);
  $("#ai-url-row").hidden = !p.editable; $("#ai-url").value = p.url;
  $("#ai-key").value = ""; $("#ai-forget").checked = false; $("#ai-forget-row").hidden = !p.key_hint;
  $("#ai-key").placeholder = p.key_hint ? `Saved (${p.key_hint}). Leave empty to keep it` : p.key_optional ? "Only if your server needs one" : "Paste your API key";
  $("#ai-key-link").hidden = !p.key_url; if (p.key_url) $("#ai-key-link").href = p.key_url;
  $("#ai-model").value = p.model; $("#ai-model").placeholder = p.id === "ollama" ? "A model you've pulled, as shown by: ollama list" : "Model name";
  $("#ai-models").replaceChildren(); aiResult("");
}
$("#ai-provider").addEventListener("change", fillAIForm);
$("#ai-setup").addEventListener("click", async () => {
  await loadAI(); if (!ai) return;
  $("#ai-provider").replaceChildren(...ai.providers.map(p => h("option", { value: p.id }, p.name)));
  $("#ai-provider").value = ai.provider || ai.providers[0].id;
  fillAIForm(); $("#ai-dialog").showModal();
});
$("#ai-form").addEventListener("submit", async e => {
  e.preventDefault(); // stay open to show how the test went
  const btn = $("#ai-save"), provider = $("#ai-provider").value;
  btn.disabled = $("#ai-provider").disabled = true;
  try {
    ai = await api("PUT", "/api/ai", { provider, url: $("#ai-url").value, key: $("#ai-key").value,
      model: $("#ai-model").value, forget_key: $("#ai-forget").checked });
    fillAIForm(); renderAI(); aiResult("Saved. Testing…");
    const models = await api("GET", "/api/ai/models").catch(() => []); // only for suggestions
    $("#ai-models").replaceChildren(...models.map(m => h("option", { value: m })));
    if (!$("#ai-model").value && models.length) return aiResult(`Connected. Now pick a model: ${models.slice(0, 8).join(", ")}${models.length > 8 ? "…" : ""}`);
    await api("POST", "/api/ai/test");
    aiResult(`It works. ${aiProvider(provider).name} answered with ${$("#ai-model").value}.`);
  } catch (err) { aiResult(err.message, true); }
  finally { btn.disabled = $("#ai-provider").disabled = false; }
});
$("#ai-try").addEventListener("submit", async e => {
  e.preventDefault();
  const out = $("#ai-try-reply"), btn = $("#ai-try button"), forBot = botId;
  const show = (text, bad) => { if (forBot !== botId) return; out.hidden = false; out.textContent = text; out.classList.toggle("bad", bad); };
  btn.disabled = true; show("Thinking…", false);
  try { show((await api("POST", scoped("/api/ai-reply"), { message: $("#ai-try-input").value })).reply, false); pollBots(); }
  catch (err) { show(err.message, true); }
  finally { btn.disabled = false; }
});

// ---------- rss feeds ----------
let editingFeed = null;
const chanName = id => { const c = channels.find(x => x.id === id); return c ? chanLabel(c) : `#${id}`; };
const ago = ts => { if (!ts) return "not checked yet"; const m = Math.round((Date.now() / 1000 - ts) / 60); return m < 1 ? "checked just now" : `checked ${m} min ago`; };
async function loadFeedStatus() {
  try { const st = await api("GET", "/api/feeds/status"); if (JSON.stringify(st) !== JSON.stringify(feedStatus)) { feedStatus = st; renderFeeds(); } }
  catch { /* ignore */ }
}
function renderFeeds() {
  if (!settings) return;
  const ul = $("#feeds"); ul.replaceChildren();
  $("#feeds-count").textContent = settings.feeds.length; renderTiles();
  const shown = settings.feeds.filter(f => inScope(f.guild_id));
  if (!shown.length) ul.append(h("li", { class: "empty" }, scope && settings.feeds.length ? "No feeds post in this server." : "No feeds yet."));
  for (const item of shown) {
    const st = feedStatus[item.id] || {};
    ul.append(h("li", { class: (item.id === editingFeed ? "editing" : "") + (item.enabled ? "" : " off") },
      h("div", { class: "qa-item" },
        h("div", { class: "q" }, st.title || item.url, h("span", { class: "tag" }, chanName(item.channel_id)), item.enabled ? null : h("span", { class: "tag" }, "paused")),
        h("div", { class: "feed-meta" + (st.error ? " bad" : "") }, st.error ? `Error: ${st.error}` : ago(st.checked), " · ", h("a", { href: item.url, target: "_blank", rel: "noopener noreferrer" }, "feed"))),
      h("button", { class: "btn small", onclick: () => checkFeed(item) }, "check now"),
      h("button", { class: "btn small", onclick: () => saveFeed(item.id, { ...item, enabled: !item.enabled }) }, item.enabled ? "pause" : "resume"),
      h("button", { class: "btn small", onclick: () => editFeed(item) }, "Edit"),
      h("button", { class: "btn small danger", onclick: () => { if (editingFeed === item.id) resetFeedForm(); remove("feeds", item.id); } }, "Delete")));
  }
}
async function saveFeed(id, item) {
  const body = { url: item.url, channel_id: item.channel_id, template: item.template || "", enabled: item.enabled };
  const saved = await api("PUT", `/api/feeds/${id}`, body).catch(fail);
  if (saved) { settings.feeds = settings.feeds.map(f => (f.id === id ? saved : f)); renderFeeds(); }
  return saved;
}
async function checkFeed(item) {
  try {
    const r = await api("POST", `/api/feeds/${item.id}/check`);
    toast(r.error ? `Error: ${r.error}` : r.first ? "Feed works. New entries will be posted from now on." : `${r.new} new entr${r.new === 1 ? "y" : "ies"} posted`, !!r.error);
  } catch (e) { fail(e); }
  loadFeedStatus(); pollActivity();
}
function editFeed(item) {
  editingFeed = item.id;
  $("#feed-url").value = item.url; $("#feed-channel").value = item.channel_id; $("#feed-template").value = item.template || "";
  $("#feed-submit").textContent = "Save changes"; $("#feed-cancel").hidden = false;
  renderFeeds(); $("#feed-url").focus();
}
function resetFeedForm() {
  editingFeed = null; $("#feed-form").reset();
  $("#feed-submit").textContent = "Add feed"; $("#feed-cancel").hidden = true;
  renderFeeds();
}
$("#feed-cancel").addEventListener("click", resetFeedForm);
$("#feed-form").addEventListener("submit", async e => {
  e.preventDefault();
  const body = { url: $("#feed-url").value.trim(), channel_id: $("#feed-channel").value.trim(), template: $("#feed-template").value };
  const btn = $("#feed-submit"); btn.disabled = true;
  try {
    if (editingFeed) {
      const cur = settings.feeds.find(f => f.id === editingFeed);
      if (await saveFeed(editingFeed, { ...body, enabled: cur ? cur.enabled : true })) { toast("Saved"); resetFeedForm(); }
    } else {
      const added = await api("POST", "/api/feeds", body);
      const check = added.check; delete added.check;
      settings.feeds.push(added);
      if (check?.error) toast(`Added, but the feed didn't load: ${check.error}`, true);
      else toast(check ? `Added “${check.title}”. New entries will be posted from now on.` : "Added. It's checked once the bot is online.");
      resetFeedForm(); loadFeedStatus();
    }
  } catch (err) { fail(err); }
  finally { btn.disabled = false; }
});

// ---------- activity ----------
function setLatest(a, flip = false) {
  const show = () => {
    if (!a) { $("#latest").textContent = "Nothing yet"; $("#latest-when").textContent = ""; return; }
    $("#latest").textContent = a.detail;
    $("#latest-when").textContent = [fmtTime(a.ts), a.channel ? "#" + a.channel.replace(/^#/, "") : "", a.ok ? "" : "failed"].filter(Boolean).join(" · ");
  };
  if (flip) flipTile($("#latest").closest(".tile"), show); else show();
}
const fmtTime = ts => {
  const d = new Date(ts * 1000);
  return d.toDateString() === new Date().toDateString()
    ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })
    : d.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
};
const ACTIVITY_PAGE = 200; // entries the API sends at a time
let olderShown = false;    // "show older" was used, so stop trimming the list
function activityRow(a) {
  const where = [a.guild, a.channel].filter(Boolean).join(" › ");
  return h("li", { class: a.ok ? "" : "fail", "data-id": a.id },
    h("span", { class: "time" }, fmtTime(a.ts)),
    h("span", { class: "kind" }, a.kind + ({ manual: "*", mention: "@", qa: "?", mirror: "=", watch: "!", voice: "", rss: "", ai: "" }[a.source] || "")),
    h("span", {}, h("span", { class: "what" }, a.detail), where ? h("div", { class: "where" }, where) : null));
}
async function pollActivity() {
  const after = lastActivityId, forBot = botId, forScope = scope;
  try {
    const items = await api("GET", scoped(`/api/activity?after=${after}`));
    // Another bot or server was picked, or another poll already added these, while this one loaded.
    if (forBot !== botId || forScope !== scope || after !== lastActivityId) return;
    const ul = $("#activity"), older = $("#older-activity");
    const fresh = after === 0 || items.length >= ACTIVITY_PAGE; // a full page may have skipped some: start over
    if (fresh) { ul.replaceChildren(); setLatest(null); olderShown = false; older.hidden = items.length < ACTIVITY_PAGE; }
    if (items.length) {
      lastActivityId = items[items.length - 1].id;
      // Flip the "latest activity" tile once when something new arrives, but not when a bot's log first loads.
      setLatest(items[items.length - 1], !fresh && liveReady);
      loadStats();
    }
    for (const a of items) ul.prepend(activityRow(a));
    while (!olderShown && ul.children.length > ACTIVITY_PAGE) { ul.lastChild.remove(); older.hidden = false; }
    if (!ul.children.length) ul.append(h("li", { class: "empty" }, "Nothing yet. * = triggered from the dashboard, @ = answered a ping, ? = answered a question, = copied a reaction, ! = someone else was pinged."));
    else $$(".empty", ul).forEach(e => e.remove());
  } catch { /* status poll reports connectivity */ }
}
$("#older-activity").addEventListener("click", async e => {
  const btn = e.currentTarget, ul = $("#activity"), last = ul.lastElementChild?.dataset.id, forBot = botId, forScope = scope;
  if (!last) return;
  btn.disabled = true;
  try {
    const items = await api("GET", scoped(`/api/activity?before=${last}`));
    if (forBot !== botId || forScope !== scope || ul.lastElementChild?.dataset.id !== last) return;
    olderShown = true;
    ul.append(...items.reverse().map(activityRow));
    btn.hidden = items.length < ACTIVITY_PAGE;
  } catch (err) { fail(err); }
  finally { btn.disabled = false; }
});
$("#clear-activity").addEventListener("click", async () => {
  if (!confirm("Clear this bot's whole activity log, for every server? Its stats stay.")) return;
  try { await api("DELETE", "/api/activity"); lastActivityId = 0; $("#activity").replaceChildren(); pollActivity(); }
  catch (e) { fail(e); }
});

// ---------- stats ----------
const KIND_LABELS = { text: ["text", "texts"], image: ["image", "images"], reaction: ["reaction", "reactions"], ai: ["AI reply", "AI replies"],
  answer: ["question answered", "questions answered"], watch: ["watched ping", "watched pings"], mirror: ["copied reaction", "copied reactions"],
  voice: ["sound", "sounds"], rss: ["feed post", "feed posts"] };
let statsDays = +(localStorage.getItem("larpbot.stats") ?? 7);
let statsShown = ""; // the last answer drawn, so polls don't redraw the same numbers
async function loadStats() {
  const forBot = botId, forScope = scope, days = statsDays;
  for (const b of $$("#stats-period button")) {
    const on = +b.dataset.days === days;
    b.classList.toggle("active", on); b.setAttribute("aria-pressed", on);
  }
  try {
    const st = await api("GET", scoped(`/api/stats?days=${days}`));
    if (forBot !== botId || forScope !== scope || days !== statsDays) return;
    const key = JSON.stringify([forBot, forScope, st]);
    if (key !== statsShown) { statsShown = key; renderStats(st); }
  } catch { /* status poll reports connectivity */ }
}
function renderStats(st) {
  const figure = (n, label) => h("div", {}, h("span", { class: "num-big" }, n.toLocaleString()), h("span", { class: "t-label" }, label));
  $("#stats-totals").replaceChildren(...(st.total ? [figure(st.total, "in total"),
    ...Object.entries(st.kinds).map(([k, n]) => figure(n, (KIND_LABELS[k] || [k, k])[n === 1 ? 0 : 1]))] : []));
  // Each ranking is a list of bars, scaled to its own first row.
  const ranking = (title, rows, name) => rows.length ? h("section", {}, h("h3", { class: "caps" }, title),
    h("ol", { class: "bars" }, rows.map(r => {
      const el = h("li", {}, h("div", { class: "bar-row" }, h("span", { class: "bar-name" }, name(r)), h("span", { class: "bar-n" }, r.count.toLocaleString())),
        h("div", { class: "bar", "aria-hidden": "true" }));
      el.lastChild.style.width = 100 * r.count / rows[0].count + "%";
      return el;
    }))) : null;
  const image = r => {
    // Uploads are counted by ID, because restoring a backup gives their files new names.
    const upload = r.key.startsWith("upload:"), item = upload && settings?.images.find(i => `upload:${i.id}` === r.key);
    if (upload && !item) return r.label; // deleted since
    const src = upload ? `/uploads/${botId}/${encodeURIComponent(item.value)}` : r.key;
    const img = h("img", { src, alt: "", loading: "lazy", referrerpolicy: "no-referrer" });
    img.addEventListener("error", () => img.remove());
    return [img, r.label || r.key];
  };
  const blocks = [
    ranking("most used replies", st.replies, r => r.label),
    ranking("busiest channels", st.channels, r => (scope || !r.guild ? "" : `${r.guild} › `) + r.channel),
    ranking("images", st.images, image),
    ranking("reactions", st.reactions, r => emojiNode(r.key)),
    ranking("sounds", st.sounds, r => r.label || r.key),
  ].filter(Boolean);
  $("#stats").replaceChildren(...(blocks.length || st.total ? blocks : [h("div", { class: "empty" }, "Nothing counted in this period yet.")]));
}
for (const b of $$("#stats-period button")) b.addEventListener("click", () => {
  statsDays = +b.dataset.days; localStorage.setItem("larpbot.stats", statsDays); loadStats();
});
$("#reset-stats").addEventListener("click", async () => {
  if (!confirm("Reset this bot's stats to zero, for every server and period? This can't be undone. The activity log stays.")) return;
  try { await api("DELETE", "/api/stats"); toast("Stats reset"); loadStats(); } catch (e) { fail(e); }
});

// ---------- boot ----------
(async () => {
  loadAI();
  try { const m = await api("GET", "/api/meta"); $("#pw-banner").hidden = m.password_set; } catch {}
  await pollBots();
  if (botId && current() && !settings) await selectBot(botId); // pollBots may already have picked one
  setInterval(pollBots, 5000);
  setInterval(() => { if (current()) pollActivity(); }, 3000);
  setInterval(() => { if (current() && settings?.feeds.length) loadFeedStatus(); }, 30000);
  // The status tile is a live tile: while the bot is online it flips between the bot and its server count.
  setInterval(() => {
    const st = $("#tile-status"), b = current();
    if (b?.status === "online" && motionOn() && liveReady) flipTile(st, () => st.classList.toggle("show-b"));
  }, 7000);
})();

// Guess Who? guest page. One view object from the server, one pure render.
// Polls api/state every 2 s while the tab is visible. All URLs are relative:
// the page lives at /guess/<key>/ and must keep that prefix.
"use strict";

let view = null;          // last view from the server, or {phase: "ended"}
let adding = false;       // "I'm not on the list" opened
let busy = false;
let toast = "";
let seq = 0;              // bumped by every action; a poll started before it is stale
let polling = 0;

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function phaseOf(v) { return v && v.phase ? v.phase : "join"; }

function joinHtml(v, ui) {
  const choices = (v.choices || []).map((c) =>
    `<button data-action="join" data-id="${esc(c.id)}" ${ui.busy ? "disabled" : ""}>${esc(c.name)}</button>`).join("");
  let more = "";
  if (v.can_add) {
    more = ui.adding
      ? `<input type="text" id="new-name" placeholder="Your name" maxlength="40" autocomplete="off">
         <button class="primary" data-action="join-new" ${ui.busy ? "disabled" : ""}>Join</button>`
      : `<button data-action="add-name">I'm not on the list</button>`;
  }
  return `<div class="card"><h2>Who are you?</h2>${choices}${more}</div>`;
}

function lobbyHtml(v) {
  return `<div class="card round"><p>You're in, ${esc(v.you.name)}.</p>
    <p class="muted">Waiting for the first song.</p></div>`;
}

function roundHtml(v, ui) {
  const buttons = v.names.map((n) =>
    `<button data-action="guess" data-pick="${esc(n.id)}" aria-pressed="${n.id === v.my_guess ? "true" : "false"}" ${ui.busy ? "disabled" : ""}>${esc(n.name)}</button>`).join("");
  const mine = v.my_guess ? v.names.find((n) => n.id === v.my_guess) : null;
  const line = mine ? `<p>Your guess: ${esc(mine.name)} (tap another to change)</p>` : "";
  return `<div class="card"><div class="counter">Round ${esc(v.round)}</div>${buttons}${line}</div>`;
}

const RESULT = { right: "right", wrong: "wrong", own: "their song", none: "no guess" };

function scoreList(scores) {
  return `<ol class="scores">${scores.map((s) =>
    `<li>${esc(s.name)} <span class="muted">${esc(s.points)}</span></li>`).join("")}</ol>`;
}

function revealHtml(v) {
  const song = v.song;
  const cover = song && song.cover ? `<img class="cover" src="${esc(song.cover)}" alt="">` : `<div class="cover"></div>`;
  const info = song
    ? `<div><div class="title">${esc(song.title)}</div><div class="muted">${esc((song.artists || []).join(", "))}</div></div>` : "";
  const owners = v.owners.map(esc).join(" and ");
  const results = v.results.map((r) =>
    `<li>${esc(r.name)} <span class="muted">${esc(RESULT[r.result] || "")}</span></li>`).join("");
  return `<div class="card round">
    <div class="counter">Round ${esc(v.round)}</div>
    ${cover}${info}
    <div class="owner-name">It was ${owners}</div>
    <ul class="results">${results}</ul>
    ${scoreList(v.scores || [])}
    <p class="muted">Waiting for the host's Next.</p>
  </div>`;
}

function doneHtml(v) {
  return `<div class="card"><h2>That was everyone</h2>${scoreList(v.scores || [])}</div>`;
}

function endedHtml() {
  return `<div class="card round"><p>This game has ended.</p></div>`;
}

// ui: {adding, busy, toast}; defaults to the module state.
function guestHtml(v, ui) {
  ui = ui || { adding, busy, toast };
  const phase = phaseOf(v);
  const body = { join: joinHtml, lobby: lobbyHtml, round: roundHtml, reveal: revealHtml,
    done: doneHtml, ended: endedHtml }[phase];
  const you = v.you && phase !== "ended" ? `<span class="muted"> you: ${esc(v.you.name)}</span>` : "";
  const note = ui.toast ? `<div class="error">${esc(ui.toast)}</div>` : "";
  return `<h1>Guess Who?${you}</h1>${note}${body ? body(v, ui) : ""}`;
}

// ---- wiring ---------------------------------------------------------------

function render() {
  if (!view) return;
  const prev = document.getElementById("new-name");
  const typed = prev && prev.value;
  document.getElementById("app").innerHTML = guestHtml(view);
  const now = document.getElementById("new-name");
  if (now && typed) now.value = typed;
}

function ended() {
  view = { phase: "ended" };
  toast = "";
  clearInterval(polling);
  render();
}

// Returns the view, or null. Never calls .json() on an empty body: 404, 413
// and 429 carry none.
async function call(method, path, body, opts) {
  const mine = opts && opts.poll ? seq : ++seq;
  try {
    const r = await fetch(path, { method, headers: { "Content-Type": "application/json" },
      body: body ? JSON.stringify(body) : undefined });
    if (r.status === 404) { ended(); return null; }
    if (r.status === 429) { return null; }          // keep polling
    if (r.status === 413) { if (!opts || !opts.poll) toast = "That didn't go through — try again."; return null; }
    const data = await r.json().catch(() => ({}));
    if (!r.ok) { if (!opts || !opts.poll) toast = data.detail || `error ${r.status}`; return null; }
    if (mine !== seq) return null;                  // a newer action overtook this poll
    return data;
  } catch (e) {
    if (!opts || !opts.poll) toast = "network error";
    return null;
  }
}

async function act(method, path, body) {
  if (busy) return;
  busy = true; toast = ""; render();
  const data = await call(method, path, body);
  busy = false;
  if (data) { view = data; adding = false; }
  if (view && view.phase !== "ended") render();
}

async function poll() {
  if (busy || document.visibilityState !== "visible") return;
  if (view && view.phase === "ended") return;
  const data = await call("GET", "api/state", null, { poll: true });
  if (data && !busy) { view = data; render(); }
}

const actions = {
  join: (btn) => act("POST", "api/join", { player_id: btn.dataset.id }),
  "add-name": () => { adding = true; render(); const n = document.getElementById("new-name"); if (n && n.focus) n.focus(); },
  "join-new": () => {
    const name = ((document.getElementById("new-name") || {}).value || "").trim();
    if (!name) { toast = "Type your name."; render(); return; }
    return act("POST", "api/join", { new_name: name });
  },
  guess: (btn) => act("POST", "api/guess", { round: view.round, pick: btn.dataset.pick }),
};

document.addEventListener("click", (ev) => {
  const btn = ev.target.closest && ev.target.closest("[data-action]");
  if (!btn || btn.disabled) return;
  const fn = actions[btn.dataset.action];
  if (fn) fn(btn);
});

async function start() {
  await poll();
  if (!(view && view.phase === "ended")) polling = setInterval(poll, 2000);
}

if (typeof window !== "undefined" && window.addEventListener) {
  window.addEventListener("load", start);
  document.addEventListener("visibilitychange", poll);
}

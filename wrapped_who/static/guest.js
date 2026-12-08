// Guess Who? guest page. One view object from the server, one pure render.
// Polls api/state every 2 s while the tab is visible. All URLs are relative:
// the page lives at /guess/<key>/ and must keep that prefix.
"use strict";

let view = null;          // last view from the server, or {phase: "ended"}
let adding = false;       // "I'm not on the list" opened
let changing = false;     // "Change my songs" opened
let busy = false;
let toast = "";
let seq = 0;              // bumped by every action; a poll started before it is stale
let polling = 0;

// A request that hasn't answered in 8 s counts as a network error, so a hung
// POST can't leave the buttons disabled or a hung poll freeze the screen.
const FETCH_TIMEOUT_MS = 8000;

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

// Before the game: the phone may bring its own songs, as a playlist link.
function songsHtml(v, ui) {
  if (v.songs == null) return "";
  const dis = ui.busy ? "disabled" : "";
  const box = `<input type="text" id="song-link" inputmode="url" autocomplete="off"
      placeholder="https://open.spotify.com/playlist/…">
    <button class="primary" data-action="set-songs" ${dis}>${v.songs ? "Use these songs" : "Add my songs"}</button>
    <p class="muted">In Spotify: open your Your Top Songs 2026 (or any public playlist) → Share → Copy link, and paste it here.</p>`;
  if (!v.songs) return `<div class="card"><h2>Your songs</h2>
    <p>You have no songs in the game yet. Paste the link to your playlist:</p>${box}</div>`;
  const change = v.songs_locked ? `<p class="muted">The host added them.</p>`
    : ui.changing ? box : `<button data-action="change-songs">Change my songs</button>`;
  return `<div class="card"><h2>Your songs</h2><p>You have ${esc(v.songs)} songs in the game.</p>${change}</div>`;
}

function lobbyHtml(v, ui) {
  return `<div class="card round"><p>You're in, ${esc(v.you.name)}.</p>
    <p class="muted">Waiting for the first song.</p></div>${songsHtml(v, ui)}`;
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
  // Every owner may have been removed from the game since the round was built.
  const owners = (v.owners || []).length ? v.owners.map(esc).join(" and ") : "someone who left the game";
  const results = v.results.map((r) =>
    `<li>${esc(r.name)} <span class="muted">${esc(RESULT[r.result] || "")}</span></li>`).join("");
  return `<div class="card round">
    <div class="counter">Round ${esc(v.round)}</div>
    ${cover}${info}
    <div class="owner-name">It was ${owners}</div>
    <ul class="results">${results}</ul>
    <div class="owner-label">Scores</div>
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

// ui: {adding, changing, busy, toast}; defaults to the module state.
function guestHtml(v, ui) {
  ui = ui || { adding, changing, busy, toast };
  const phase = phaseOf(v);
  const body = { join: joinHtml, lobby: lobbyHtml, round: roundHtml, reveal: revealHtml,
    done: doneHtml, ended: endedHtml }[phase];
  const you = v.you && phase !== "ended" ? `<span class="muted"> you: ${esc(v.you.name)}</span>` : "";
  const note = ui.toast ? `<div class="error">${esc(ui.toast)}</div>` : "";
  return `<h1>Guess Who?${you}</h1>${note}${body ? body(v, ui) : ""}`;
}

// ---- wiring ---------------------------------------------------------------

const TEXT_BOXES = ["new-name", "song-link"];
let lastHtml = null;      // what #app currently shows; an identical render is skipped
let loadFailed = false;   // the first load has not produced a view yet
let inflight = false;     // one poll fetch at a time

function adopt(v) {
  // A toast belongs to the screen it was raised on.
  if (!view || view.phase !== v.phase || view.round !== v.round) toast = "";
  view = v;
  loadFailed = false;
}

function render() {
  let html;
  if (view) html = guestHtml(view);
  else if (loadFailed) html = `<h1>Guess Who?</h1><div class="error">Can't reach the game — retrying…</div>`;
  else return;
  if (html === lastHtml) return;        // nothing changed: leave the DOM, focus and keyboard alone
  const active = document.activeElement;
  const kept = {};
  for (const id of TEXT_BOXES) kept[id] = (document.getElementById(id) || {}).value;
  const typing = active && TEXT_BOXES.includes(active.id) ? active.id : null;
  const from = typing ? active.selectionStart : null, to = typing ? active.selectionEnd : null;
  document.getElementById("app").innerHTML = html;
  lastHtml = html;
  for (const id of TEXT_BOXES) {
    const box = document.getElementById(id);
    if (box && kept[id]) box.value = kept[id];
  }
  const now = typing ? document.getElementById(typing) : null;
  if (now) {
    if (now.focus) now.focus();
    if (now.setSelectionRange && from != null) now.setSelectionRange(from, to);
  }
}

function ended() {
  view = { phase: "ended" };
  toast = "";
  clearInterval(polling);
  render();
}

// `work(signal)` raced against FETCH_TIMEOUT_MS: past it the fetch is aborted
// and the promise rejects, even if the fetch ignores the signal.
function timed(work) {
  const ctrl = typeof AbortController === "function" ? new AbortController() : null;
  let timer = 0;
  const late = new Promise((_, reject) => {
    timer = setTimeout(() => { if (ctrl) ctrl.abort(); reject(new Error("timeout")); }, FETCH_TIMEOUT_MS);
  });
  return Promise.race([work(ctrl ? ctrl.signal : undefined), late]).finally(() => clearTimeout(timer));
}

const EMPTY_BODY = [404, 413, 429];

// Returns the view, or null. 404, 413 and 429 carry an empty body, so the
// body is only parsed for other statuses (and a parse failure is caught).
async function call(method, path, body, opts) {
  const isPoll = !!(opts && opts.poll);
  const mine = isPoll ? seq : ++seq;
  try {
    const { r, data } = await timed((signal) => fetch(path, { method, headers: { "Content-Type": "application/json" },
      body: body ? JSON.stringify(body) : undefined, signal })
      .then(async (r) => ({ r, data: EMPTY_BODY.includes(r.status) ? null : await r.json().catch(() => ({})) })));
    if (r.status === 404) { ended(); return null; }
    if (r.status === 429) { if (!isPoll) toast = "Too busy — try again in a moment"; return null; }
    if (r.status === 413) { if (!isPoll) toast = "That didn't go through — try again."; return null; }
    if (!r.ok) { if (!isPoll) toast = data.detail || `error ${r.status}`; return null; }
    if (mine !== seq) return null;                  // a newer action overtook this poll
    return data;
  } catch (e) {
    if (!isPoll) toast = "network error";
    if (isPoll && !view) loadFailed = true;
    return null;
  }
}

async function act(method, path, body) {
  if (busy) return;
  busy = true; toast = ""; render();
  const data = await call(method, path, body);
  busy = false;
  if (data) { adopt(data); adding = false; changing = false; }
  if (view && view.phase !== "ended") render();
}

async function poll() {
  if (inflight || busy || document.visibilityState !== "visible") return;
  if (view && view.phase === "ended") return;
  inflight = true;
  try {
    const data = await call("GET", "api/state", null, { poll: true });
    if (data && !busy) adopt(data);
  } finally {
    inflight = false;
  }
  if (!(view && view.phase === "ended")) render();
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
  "change-songs": () => { changing = true; render(); const b = document.getElementById("song-link"); if (b && b.focus) b.focus(); },
  "set-songs": () => {
    const link = ((document.getElementById("song-link") || {}).value || "").trim();
    if (!link) { toast = "Paste the link to your playlist."; render(); return; }
    return act("POST", "api/songs", { link });
  },
};

document.addEventListener("click", (ev) => {
  const btn = ev.target.closest && ev.target.closest("[data-action]");
  if (!btn || btn.disabled) return;
  const fn = actions[btn.dataset.action];
  if (fn) fn(btn);
});

// The phone keyboard's Go/Enter in the name box joins, like the Join button.
document.addEventListener("keydown", (ev) => {
  if (ev.key === "Enter" && ev.target && ev.target.id === "new-name") {
    if (ev.preventDefault) ev.preventDefault();
    actions["join-new"]();
  }
  if (ev.key === "Enter" && ev.target && ev.target.id === "song-link") {
    if (ev.preventDefault) ev.preventDefault();
    actions["set-songs"]();
  }
});

async function start() {
  await poll();
  if (!(view && view.phase === "ended")) polling = setInterval(poll, 2000);
}

if (typeof window !== "undefined" && window.addEventListener) {
  window.addEventListener("load", start);
  document.addEventListener("visibilitychange", poll);
}

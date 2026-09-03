// wrapped-who page. One state object from the server, one pure render.
// The only timer is the visible stopwatch; nothing polls.
"use strict";

let state = null;
let busy = false;
let toast = "";
let tick = 0;

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function fmtClock(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function screenFor(st) {
  if (!st.auth) return "login";
  const g = st.game;
  if (!g.rounds || g.rounds.length === 0) return "setup";
  if (g.cursor >= g.rounds.length) return "done";
  return g.revealed ? "reveal" : "round";
}

function trackFor(g, rnd) {
  for (const uid of rnd.owners) {
    const p = g.players[uid];
    if (!p) continue;
    const t = p.tracks.find((x) => x.id === rnd.track_id);
    if (t) return t;
  }
  return { title: "(unknown)", artists: [], cover: null };
}

function songs(n) { return `${n} song${n === 1 ? "" : "s"}`; }

// A Client ID is 32 letters and numbers; the server enforces the same shape.
const CID_RE = /^[A-Za-z0-9]{32}$/;

function cidHint(v) {
  if (!v) return "";
  return CID_RE.test(v) ? "Looks right — 32 characters." : "A Client ID is 32 letters and numbers.";
}

function loginHtml(st, isBusy) {
  return `<div class="card">
    <h2>Connect Spotify</h2>
    <ol class="setup-steps">
      <li>Create an app at <a href="https://developer.spotify.com/dashboard" target="_blank" rel="noopener">developer.spotify.com/dashboard</a>,
        tick <b>Web API</b>, and add this exact Redirect URI:
        <div class="row">
          <code id="redirect-uri">${esc(st.redirect_uri)}</code>
          <button class="small" data-action="copy-redirect">Copy</button>
        </div>
      </li>
      <li>Paste its Client ID:
        <div class="row">
          <input type="text" id="client-id" placeholder="Client ID" autocomplete="off" spellcheck="false">
        </div>
        <p id="client-id-hint" class="muted"></p>
      </li>
      <li>
        <button class="primary" data-action="login" ${isBusy ? "disabled" : ""}>Log in with Spotify</button>
        <p class="muted">You'll approve on Spotify's site and land straight back here.</p>
      </li>
    </ol>
  </div>`;
}

function setupHtml(st, isBusy) {
  const g = st.game;
  const pl = g.playlist;
  let playlist;
  if (!pl) {
    playlist = `<div class="card"><h2>Party playlist</h2>
      <input type="text" id="playlist-name" value="Wrapped party 2025">
      <button class="primary" data-action="create" ${isBusy ? "disabled" : ""}>Create shared playlist</button>
      <p class="muted">You own it; friends add their Wrapped songs to it.</p></div>`;
  } else {
    const warn = pl.collaborative ? "" : `<p class="error">Spotify did not make it collaborative — turn that on in the Spotify app.</p>`;
    const when = g.read_at ? `last read ${fmtAgo(g.read_at)}` : "not read yet";
    playlist = `<div class="card"><h2>${esc(pl.name)}</h2>
      <p class="link">${esc(pl.url)}</p>${warn}
      <div class="row"><button data-action="copy" ${isBusy ? "disabled" : ""}>Copy link</button>
      <button class="primary" data-action="read" ${isBusy ? "disabled" : ""}>Read playlist</button></div>
      <p class="muted">${esc(when)}${st.read ? ` · ${st.read.skipped} skipped` : ""}</p></div>`;
  }
  const ids = Object.keys(g.players);
  const rows = ids.map((uid) => {
    const p = g.players[uid];
    return `<div class="player">
      <input type="text" value="${esc(p.name)}" data-rename="${esc(uid)}" aria-label="Player name">
      <span class="muted">${songs(p.tracks.length)}</span>
      <button class="small" data-action="remove" data-uid="${esc(uid)}" aria-label="Remove">Remove</button>
    </div>`;
  }).join("");
  const roster = `<div class="card"><h2>Players</h2>
    ${ids.length ? `<div class="roster">${rows}</div>` : `<p class="muted">Nobody has added songs yet.</p>`}</div>`;
  // Friends only ever send a link; the host pastes what they sent. Links are
  // exact, titles are searched, and the result line says what matched.
  const a = st.added;
  const summary = a ? `<p class="muted">${esc(a.name)} · ${a.found} found${a.unmatched.length ? ` · not found: ${esc(a.unmatched.join(", "))}` : ""}</p>` : "";
  const add = `<div class="card"><h2>Add a friend</h2>
    <input type="text" id="friend-name" placeholder="Their name" autocomplete="off">
    <textarea id="friend-text" rows="5" placeholder="Paste their songs, one per line — song links or titles"></textarea>
    <button class="primary" data-action="add" ${isBusy ? "disabled" : ""}>Add their songs</button>
    <p class="muted">Links are exact. Titles are searched, about a call each — a minute per friend.</p>${summary}</div>`;
  const ready = ids.filter((u) => g.players[u].tracks.length).length >= 2 && !isBusy;
  const start = `<button class="primary huge" data-action="start" ${ready ? "" : "disabled"}>Start game</button>`;
  return playlist + roster + add + start;
}

function fmtAgo(ts) {
  const m = Math.round((Date.now() / 1000 - ts) / 60);
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`;
}

function roundHtml(st, isBusy) {
  const g = st.game;
  const n = g.cursor + 1;
  let trouble = "";
  // Render whenever the round isn't actually playing, not just when the
  // last response carried an error: a window `focus` refresh re-fetches
  // /api/state, which has no `error` key, and would otherwise erase this
  // card while the round is still unplayed (started_at stays null until a
  // play succeeds — see _play_current in app.py).
  if (!g.started_at) {
    if (st.error === "no_device") {
      trouble = `<div class="card"><p class="error">Spotify found no speaker to play on.</p>
        <p class="muted">Open Spotify on the speaker phone, play anything, then tap Retry.</p>
        <button class="primary" data-action="retry" ${isBusy ? "disabled" : ""}>Retry</button></div>`;
    } else if (st.error === "premium") {
      trouble = `<div class="card"><p class="error">Spotify says Premium is required to start playback from here.</p>
        <p class="muted">${esc(st.error_detail || "")}</p>
        <button data-action="retry" ${isBusy ? "disabled" : ""}>Retry</button></div>`;
    } else {
      trouble = `<div class="card"><p class="error">Nothing is playing — tap Retry.</p>
        <button class="primary" data-action="retry" ${isBusy ? "disabled" : ""}>Retry</button></div>`;
    }
  }
  const elapsed = g.started_at ? Date.now() / 1000 - g.started_at : 0;
  return `${trouble}<div class="card round">
    <div class="counter">Round ${n} of ${g.rounds.length}</div>
    <svg class="qmark" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="M9 9a3 3 0 1 1 4.5 2.6c-.9.5-1.5 1.2-1.5 2.4"/><circle cx="12" cy="17.5" r=".6" fill="currentColor"/><circle cx="12" cy="12" r="10.5"/>
    </svg>
    <div id="timer">${fmtClock(elapsed)}</div>
    <button class="primary huge" data-action="reveal" ${isBusy ? "disabled" : ""}>Reveal</button>
    <div class="row"><button class="small" data-action="skip" ${isBusy ? "disabled" : ""}>Skip</button>
    <button class="small" data-action="pause" ${isBusy ? "disabled" : ""}>Pause</button></div>
  </div>`;
}

function revealHtml(st, isBusy) {
  const g = st.game;
  const rnd = g.rounds[g.cursor];
  const t = trackFor(g, rnd);
  const owners = rnd.owners.map((u) => g.players[u] ? g.players[u].name : u);
  const cover = t.cover ? `<img class="cover" src="${esc(t.cover)}" alt="">` : `<div class="cover"></div>`;
  return `<div class="card round">
    <div class="counter">Round ${g.cursor + 1} of ${g.rounds.length}</div>
    ${cover}
    <div><div class="title">${esc(t.title)}</div><div class="muted">${esc(t.artists.join(", "))}</div></div>
    <div><div class="owner-label">${owners.length > 1 ? "Their song" : "Whose song"}</div>
    ${owners.map((o) => `<div class="owner-name">${esc(o)}</div>`).join("")}</div>
    <button class="primary huge" data-action="next" ${isBusy ? "disabled" : ""}>${g.cursor + 1 >= g.rounds.length ? "Finish" : "Next"}</button>
  </div>`;
}

function doneHtml(st, isBusy) {
  const g = st.game;
  const byOwner = {};
  const skipped = [];
  for (const rnd of g.rounds) {
    const t = trackFor(g, rnd);
    if (rnd.skipped) { skipped.push(t); continue; }
    for (const u of rnd.owners) (byOwner[u] = byOwner[u] || []).push(t);
  }
  const line = (t) => `<li>${esc(t.title)} <span class="muted">${esc(t.artists.join(", "))}</span></li>`;
  const groups = Object.keys(byOwner).map((u) => `<div class="group"><h3>${esc(g.players[u] ? g.players[u].name : u)}</h3><ul>${byOwner[u].map(line).join("")}</ul></div>`).join("");
  const skippedHtml = skipped.length ? `<div class="group"><h3 class="muted">not played</h3><ul>${skipped.map(line).join("")}</ul></div>` : "";
  return `<div class="card"><h2>That was everyone</h2>${groups}${skippedHtml}</div>
    <button class="primary huge" data-action="again" ${isBusy ? "disabled" : ""}>Play again</button>
    <button data-action="new" ${isBusy ? "disabled" : ""}>New game</button>`;
}

function screenHtml(st, isBusy) {
  const screen = screenFor(st);
  const body = { login: loginHtml, setup: setupHtml, round: roundHtml, reveal: revealHtml, done: doneHtml }[screen](st, isBusy);
  const banner = st.banner ? `<div class="banner">${esc(st.banner)}</div>` : "";
  const note = toast ? `<div class="error">${esc(toast)}</div>` : "";
  const footer = `<footer>calls today ${st.budget.spent} / ${st.budget.cap}</footer>`;
  return `<h1>wrapped-who</h1>${banner}${note}${body}${footer}`;
}

// ---- wiring ---------------------------------------------------------------

function setCidHint(v) {
  const el = document.getElementById("client-id-hint");
  if (el) el.textContent = cidHint(v);
}

function render() {
  if (!state) return;
  // A half-typed Client ID must survive the re-render a focus refresh causes —
  // screenHtml stays pure, so carrying it across is render's job, like the timer.
  const keep = {};
  for (const id of ["client-id", "friend-name", "friend-text"]) {
    const el = document.getElementById(id);
    if (el && el.value) keep[id] = el.value;
  }
  document.getElementById("app").innerHTML = screenHtml(state, busy);
  for (const id of Object.keys(keep)) {
    const el = document.getElementById(id);
    if (el) el.value = keep[id];
  }
  if (keep["client-id"]) setCidHint(keep["client-id"].trim());
  clearInterval(tick);
  if (screenFor(state) === "round" && state.game.started_at) {
    tick = setInterval(() => {
      const el = document.getElementById("timer");
      if (el) el.textContent = fmtClock(Date.now() / 1000 - state.game.started_at);
    }, 1000);
  }
}

async function request(method, path, body) {
  // One request in flight at a time; a second tap while busy is dropped.
  if (busy) return null;
  busy = true; toast = ""; render();
  try {
    const r = await fetch(path, { method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) { toast = data.detail || `error ${r.status}`; return null; }
    return data;
  } catch (e) {
    toast = "network error"; return null;
  } finally {
    busy = false; render();
  }
}

// Every game route answers with the whole state; adopt it as-is.
async function api(method, path, body) {
  const data = await request(method, path, body);
  if (data) { state = data; render(); }
  return data;
}

async function refresh() {
  const r = await fetch("/api/state");
  state = await r.json();
  render();
}

async function copyLink() {
  const url = state.game.playlist.url;
  try {
    if (navigator.share) await navigator.share({ title: state.game.playlist.name, url });
    else if (navigator.clipboard) { await navigator.clipboard.writeText(url); toast = "Link copied"; render(); }
  } catch (e) { /* user cancelled the share sheet */ }
}

async function copyRedirect() {
  const el = document.getElementById("redirect-uri");
  if (!el) return;
  try {
    if (navigator.clipboard) {
      await navigator.clipboard.writeText(el.textContent);
      toast = "Redirect URI copied"; render(); return;
    }
  } catch (e) { /* fall through to manual selection */ }
  // No clipboard (or it refused): select it so a long-press can copy by hand.
  const r = document.createRange(); r.selectNode(el);
  const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r);
}

const actions = {
  login: async () => {
    // /api/auth/start answers {auth_url}, not a state — hence request(), not api().
    // Blank is allowed: the server falls back to a Client ID it already stored.
    const id = ((document.getElementById("client-id") || {}).value || "").trim();
    if (id && !CID_RE.test(id)) { toast = cidHint(id); render(); return; }
    const r = await request("POST", "/api/auth/start", { client_id: id });
    if (r && r.auth_url) window.location.href = r.auth_url;
  },
  "copy-redirect": copyRedirect,
  add: async () => {
    const name = ((document.getElementById("friend-name") || {}).value || "").trim();
    const text = (document.getElementById("friend-text") || {}).value || "";
    if (!name) { toast = "Whose songs are these? Type their name."; render(); return; }
    if (!text.trim()) { toast = "Paste their songs first."; render(); return; }
    const r = await api("POST", "/api/players/add", { name, text });
    if (r) {
      // Added: clear the box for the next friend. (On failure the fields
      // survive the re-render — ten typed lines are not lost to a 429.)
      const n = document.getElementById("friend-name"), t = document.getElementById("friend-text");
      if (n) n.value = ""; if (t) t.value = "";
    }
  },
  create: () => api("POST", "/api/playlist", { name: (document.getElementById("playlist-name") || {}).value || "" }),
  read: () => api("POST", "/api/playlist/read"),
  copy: copyLink,
  remove: (btn) => api("DELETE", `/api/players/${encodeURIComponent(btn.dataset.uid)}`),
  start: () => api("POST", "/api/game/start"),
  reveal: () => api("POST", "/api/game/reveal"),
  next: () => api("POST", "/api/game/next"),
  skip: () => api("POST", "/api/game/skip"),
  retry: () => api("POST", "/api/game/retry"),
  pause: () => api("POST", "/api/game/pause"),
  again: () => api("POST", "/api/game/again"),
  new: () => api("POST", "/api/game/new"),
};

document.addEventListener("click", (ev) => {
  const btn = ev.target.closest && ev.target.closest("[data-action]");
  if (!btn || btn.disabled) return;
  const fn = actions[btn.dataset.action];
  if (fn) fn(btn);
});

document.addEventListener("change", (ev) => {
  const input = ev.target;
  if (input && input.dataset && input.dataset.rename) {
    api("PATCH", `/api/players/${encodeURIComponent(input.dataset.rename)}`, { name: input.value });
  }
});

// The hint updates only its own element's text — never a re-render, which
// would take the focus out of the field mid-typing.
document.addEventListener("input", (ev) => {
  if (ev.target && ev.target.id === "client-id") setCidHint(ev.target.value.trim());
});

if (typeof window !== "undefined" && window.addEventListener) {
  window.addEventListener("load", refresh);
  // Coming back to the tab re-reads local state only — no Spotify call.
  window.addEventListener("focus", refresh);
}

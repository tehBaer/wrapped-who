// Guess Who? page. One state object from the server, one pure render.
// Never poll Spotify. The page may poll the app's own /api/state: every 2 s,
// only in the lobby and during own-phones rounds, and only while visible.
"use strict";

let state = null;
let busy = false;
let toast = "";
let tick = 0;
let seq = 0;          // bumped by every action; a poll started before it is stale
let inflight = false; // one poll fetch at a time
let polling = 0;
let lastHtml = null;  // what #app shows; an identical render is skipped
let guestsOpen = false; // the Guests panel on own-phones round and reveal screens
let restartArmed = false; // Restart mid-game takes two taps; the first arms it for 4 s
let restartTimer = 0;
// Auto (own phones): when everyone has guessed, this page taps Reveal for the
// host, and AUTO_NEXT_MS later Next. It runs here, on the host's own open page,
// never on the server: no Spotify call happens without this page asking.
let autoOn = (() => { try { return localStorage.getItem("gw_auto") === "1"; } catch (e) { return false; } })();
let sliding = false;        // a finger on the songs slider: no repaint under it
const SONG_CONTROLS = ["songs-each", "songs-pick", "songs-from", "songs-to"];
let autoRevealedFor = -1;   // the round Auto last revealed (one try per round)
let autoNextFor = -1;       // the round whose Next is scheduled
let autoTimer = 0;
const AUTO_NEXT_MS = 10000;
const SONG_STEPS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 25, 30, 40, 50, 75, 100];

// The poll gives up after 8 s, so a hung one can't freeze the screen. Actions
// may legitimately take longer (Spotify calls are paced to 12 a minute and
// may wait out the window), so they get a long ceiling that only frees the
// buttons from a request that will never answer.
const POLL_TIMEOUT_MS = 8000;
const ACTION_TIMEOUT_MS = 150000;

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// Which songs of each list the next game plays: a stretch, song `from` to
// song `to`, picked with a two-handle slider; then all of it, or a few of it
// at random. Selects and sliders, no number box: no keyboard on a phone.
// Where the handles sit, as 0–1 of the track, for the green fill between them.
function rangeFill(a, b, max) {
  const f = (v) => (max > 1 ? (v - 1) / (max - 1) : 0).toFixed(4);
  return `--a:${f(a)};--b:${f(b)}`;
}

function rangeLabel(a, b) { return a === b ? `Song ${a} of each list` : `Songs ${a} to ${b} of each list`; }

function songsPicker(g, dis) {
  const from = g.songs_from || 1, to = g.songs_to || 10, n = g.songs_each || 10;
  const most = Math.max(0, ...Object.values(g.players).map((p) => (p.tracks || []).length));
  const max = Math.min(100, Math.max(most, to, 10));
  const random = g.songs_pick === "random";
  const steps = SONG_STEPS.includes(n) ? SONG_STEPS : [...SONG_STEPS, n].sort((a, b) => a - b);
  const short = most && most < to ? `<p class="muted">The longest list has ${most}.</p>` : "";
  return `<label class="muted" for="songs-from">Which songs</label>
    <div class="range" id="songs-range" style="${rangeFill(from, to, max)}"><input type="range" id="songs-from" min="1" max="${max}" step="1" value="${from}" aria-label="From song" ${dis}>
    <input type="range" id="songs-to" min="1" max="${max}" step="1" value="${to}" aria-label="To song" ${dis}></div>
    <p id="songs-range-label">${rangeLabel(from, to)}</p>${short}
    <select id="songs-pick" aria-label="All or some" ${dis}>
      <option value="top"${random ? "" : " selected"}>Play all of them</option>
      <option value="random"${random ? " selected" : ""}>Play some of them, at random</option></select>
    ${random ? `<label class="muted" for="songs-each">How many from each list</label>
    <select id="songs-each" ${dis}>${steps.map((k) =>
      `<option value="${k}"${k === n ? " selected" : ""}>${k}</option>`).join("")}</select>` : ""}`;
}

function autoToggle(isBusy, ui) {
  return `<button class="small" data-action="auto" aria-pressed="${ui.autoOn ? "true" : "false"}" ${isBusy ? "disabled" : ""}>Auto: ${ui.autoOn ? "on" : "off"}</button>`;
}

function restartButton(isBusy, ui) {
  return `<button class="small" data-action="restart" ${isBusy ? "disabled" : ""}>${ui.restartArmed ? "Tap again to restart" : "Restart"}</button>`;
}

function fmtClock(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function screenFor(st) {
  if (!st.auth) return "login";
  const g = st.game;
  if (g.lobby) return "lobby";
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

function ownPhones(g) { return g.mode === "own_phones"; }

// Player ids held by a guest phone (the host view lists ids, never cookies).
function heldIds(g) { return (g.guest && g.guest.devices) || []; }

function byName(g, ids) {
  return ids.map((id) => ({ id, name: g.players[id].name }))
    .sort((a, b) => a.name.toLowerCase() < b.name.toLowerCase() ? -1 : a.name.toLowerCase() > b.name.toLowerCase() ? 1 : 0);
}

// Owners still in the game; every one of them may have been removed since.
function ownerList(g, rnd) {
  return rnd.owners.filter((u) => g.players[u]).map((u) => g.players[u].name);
}

function ownersHtml(owners) {
  return owners.length ? owners.map((o) => `<div class="owner-name">${esc(o)}</div>`).join("")
    : `<div class="owner-name">someone who left the game</div>`;
}

function scoreList(scores) {
  return `<ol class="scores">${(scores || []).map((s) =>
    `<li>${esc(s.name)} <span class="muted">${esc(s.points)}</span></li>`).join("")}</ol>`;
}

function rightOf(gs) { return `${gs.right} of ${gs.played} right`; }

// A game saved before modes existed has mode null; it plays as one screen.
function oneScreen(g) { return !ownPhones(g); }
// Who can be the answer: players with songs. Someone who joined with "I'm not
// on the list" guesses but is never a button (as game.name_choices).
function answerIds(g) { return Object.keys(g.players).filter((id) => (g.players[id].tracks || []).length); }

function endedCard(isBusy) {
  return `<div class="card"><p class="error">The guest link has ended.</p>
    <button class="primary" data-action="link" ${isBusy ? "disabled" : ""}>New link</button></div>`;
}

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
      <input type="text" id="playlist-name" value="Guess Who?">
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
  const held = heldIds(g);
  const rows = ids.map((uid) => {
    const p = g.players[uid];
    const phone = held.includes(uid);
    return `<div class="player">
      <input type="text" value="${esc(p.name)}" data-rename="${esc(uid)}" aria-label="Player name">
      <span class="muted">${songs(p.tracks.length)}${p.from_phone ? " · added from a phone" : ""}${phone ? " · on a phone" : ""}</span>
      ${phone ? `<button class="small" data-action="free" data-id="${esc(uid)}" ${isBusy ? "disabled" : ""}>Free</button>` : ""}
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
    <textarea id="friend-text" rows="5" placeholder="Paste the link to their playlist (e.g. their Your Top Songs 2026) — or their songs, one per line (links or titles)"></textarea>
    <button class="primary" data-action="add" ${isBusy ? "disabled" : ""}>Add their songs</button>
    <p class="muted">Any public playlist works, theirs too (up to 100 songs). A playlist link keeps the whole list; "Which songs" below picks the part that plays. Titles are searched, about a call each.</p>${summary}</div>`;
  const ready = ids.filter((u) => g.players[u].tracks.length).length >= 2 && !isBusy;
  // Two ways to play: one screen starts now; own phones opens the lobby first.
  const start = `<div class="card"><h2>Start game</h2>
    ${songsPicker(g, isBusy ? "disabled" : "")}
    <button class="primary huge" data-action="start" data-mode="one_screen" ${ready ? "" : "disabled"}>One screen</button>
    <p class="muted">Everyone looks at this phone; you tap the name the room agrees on.</p>
    <button class="primary huge" data-action="lobby" ${ready ? "" : "disabled"}>Own phones</button>
    <p class="muted">Everyone guesses on their own phone through a link; points per person.</p></div>`;
  return playlist + roster + add + start;
}

function linkHtml(link, dis) {
  return `<img class="qr" src="${qrSrc(link)}" alt="QR code for the guest link">
        <p class="link">${esc(link)}</p>
        <button data-action="copy-guest" ${dis}>Copy / Share link</button>`;
}

function lobbyHtml(st, isBusy) {
  const g = st.game;
  const dis = isBusy ? "disabled" : "";
  const join = st.guest_link
    ? `<div class="card round"><h2>Join on your phones</h2>
        ${linkHtml(st.guest_link, dis)}</div>`
    : st.guest_link_ended ? endedCard(isBusy) : "";
  const held = heldIds(g);
  const rows = byName(g, Object.keys(g.players)).map((c) => {
    const p = g.players[c.id];
    const phone = held.includes(c.id);
    const status = phone ? "on a phone" : c.id === g.host_player ? "you" : p.joined ? "joined" : "not here yet";
    return `<div class="player"><span>${esc(c.name)}</span><span class="muted">${status}</span>
      ${phone ? `<button class="small" data-action="free" data-id="${esc(c.id)}" ${dis}>Free</button>` : ""}
      ${p.joined ? `<button class="small" data-action="remove" data-uid="${esc(c.id)}" ${dis}>Remove</button>` : ""}</div>`;
  }).join("");
  const freeAll = held.length ? `<button data-action="free-all" ${dis}>Free all names</button>
    <p class="muted">Every phone goes back to "Who are you?" and picks again.</p>` : "";
  const people = `<div class="card"><h2>Players</h2><div class="roster">${rows}</div>${freeAll}</div>`;
  const mine = byName(g, Object.keys(g.players).filter((id) => !held.includes(id))).map((c) =>
    `<button data-action="me" data-id="${esc(c.id)}" aria-pressed="${c.id === g.host_player ? "true" : "false"}" ${dis}>${esc(c.name)}</button>`).join("");
  const me = `<div class="card"><h2>I am:</h2>${mine}
    <p class="muted">Pick yourself to guess from this phone too.</p></div>`;
  return `${join}${people}${me}
    <div class="card">${songsPicker(g, dis)}</div>
    <button class="primary huge" data-action="start" data-mode="own_phones" ${dis}>Play</button>
    <button data-action="start" data-mode="one_screen" ${dis}>One screen instead</button>
    <p class="muted">Ends the guest link and starts the music.</p>
    <button data-action="back" ${dis}>Back</button>
    <p class="muted">Back to the setup; the link and the joined phones stay.</p>`;
}

// The QR's URL changes with the link (a short hash, never the key itself),
// so the browser may cache it and a re-render doesn't refetch or blank it.
function qrSrc(link) {
  let h = 0x811c9dc5;                     // FNV-1a, 32 bit
  for (let i = 0; i < link.length; i++) {
    h ^= link.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return `/api/guest/qr.svg?k=${h.toString(16)}`;
}

// Own phones, during the game: the link for a late joiner and Free for a
// phone that died. Built only from the link and the names phones hold, never
// from the round, so it is the same on every song (owner parity). An ended
// link shows its New link card above the round; New link opens this panel.
function guestsPanel(st, isBusy, ui) {
  const g = st.game;
  const dis = isBusy ? "disabled" : "";
  const toggle = `<button data-action="guests" aria-expanded="${ui.guestsOpen ? "true" : "false"}">${ui.guestsOpen ? "Hide guests" : "Guests"}</button>`;
  if (!ui.guestsOpen) return toggle;
  const link = st.guest_link ? linkHtml(st.guest_link, dis) : `<p class="muted">The guest link has ended.</p>`;
  const held = byName(g, heldIds(g).filter((id) => g.players[id]));
  const rows = held.map((c) => `<div class="player"><span>${esc(c.name)}</span><span class="muted">on a phone</span>
      <button class="small" data-action="free" data-id="${esc(c.id)}" ${dis}>Free</button></div>`).join("");
  return `<div class="card"><h2>Guests</h2>${link}
    ${rows ? `<div class="roster">${rows}</div><button data-action="free-all" ${dis}>Free all names</button>` : `<p class="muted">No phones have joined yet.</p>`}
    <p class="muted">Free a name when someone switches phones; they join again from the link.</p></div>${toggle}`;
}

function fmtAgo(ts) {
  const m = Math.round((Date.now() / 1000 - ts) / 60);
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`;
}

function roundHtml(st, isBusy, ui) {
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
      trouble = `<div class="card"><p class="error">Spotify couldn’t start the song on a speaker.</p>
        <p class="muted">Open Spotify on the phone or speaker you want to use, play anything there, then tap Retry.</p>
        <p class="muted">${esc(st.error_detail || "")}</p>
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
  const dis = isBusy ? "disabled" : "";
  const rnd = g.rounds[g.cursor];
  // Nothing below may depend on who owns this song (owner parity): the count
  // includes owners' decoys, and the buttons are the same every round.
  let names = "", count = "", reveal = "";
  if (ownPhones(g)) {
    if (st.guessed) {
      const q = st.guessed;
      // Everyone in: say so plainly, so the host knows to Reveal.
      count = q.of > 0 && q.guessed >= q.of
        ? `<div class="counter ready">Everyone has guessed — ready to reveal</div>`
        : `<div class="counter">${q.guessed} of ${q.of} have guessed</div>`;
    }
    if (g.host_player && g.players[g.host_player]) {
      const mine = (rnd.guesses || {})[g.host_player];
      names = `<div class="names">${byName(g, answerIds(g)).map((c) =>
        `<button data-action="guess" data-round="${n}" data-pick="${esc(c.id)}" aria-pressed="${c.id === mine ? "true" : "false"}" ${dis}>${esc(c.name)}</button>`).join("")}</div>`;
    }
    reveal = `<button class="primary huge" data-action="reveal" ${dis}>Reveal</button>`;
  } else {
    // One screen: the room agrees, the host taps; the tap is the reveal.
    names = `<div class="names">${byName(g, answerIds(g)).map((c) =>
      `<button data-action="pick" data-pick="${esc(c.id)}" ${dis}>${esc(c.name)}</button>`).join("")}</div>`;
  }
  const ended = ownPhones(g) && st.guest_link_ended ? endedCard(isBusy) : "";
  const panel = ownPhones(g) ? guestsPanel(st, isBusy, ui) : "";
  return `${trouble}${ended}<div class="card round">
    <div class="counter">Round ${n} of ${g.rounds.length}</div>${count}
    <svg class="qmark" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="M9 9a3 3 0 1 1 4.5 2.6c-.9.5-1.5 1.2-1.5 2.4"/><circle cx="12" cy="17.5" r=".6" fill="currentColor"/><circle cx="12" cy="12" r="10.5"/>
    </svg>
    <div id="timer">${fmtClock(elapsed)}</div>
    ${names}${reveal}
    <div class="row"><button class="small" data-action="skip" ${isBusy ? "disabled" : ""}>Skip</button>
    <button class="small" data-action="pause" ${isBusy ? "disabled" : ""}>Pause</button>
    ${restartButton(isBusy, ui)}</div>
    ${ownPhones(g) ? `<div class="row">${autoToggle(isBusy, ui)}</div>
    <p class="muted">${ui.autoOn ? "Reveals when everyone has guessed, and plays the next song 10 seconds later." : "Auto reveals when everyone has guessed, then moves on by itself."}</p>` : ""}
  </div>${panel}`;
}

function revealHtml(st, isBusy, ui) {
  const g = st.game;
  const rnd = g.rounds[g.cursor];
  const t = trackFor(g, rnd);
  const owners = ownerList(g, rnd);
  const cover = t.cover ? `<img class="cover" src="${esc(t.cover)}" alt="">` : `<div class="cover"></div>`;
  const who = ownersHtml(owners);
  let verdict, after = "";
  if (ownPhones(g)) {
    verdict = `<div><div class="owner-label">${owners.length > 1 ? "Their song" : "Whose song"}</div>${who}</div>`;
    const results = (st.results || []).map((r) =>
      `<li>${esc(r.name)} <span class="muted">${esc(RESULT[r.result] || "")}</span></li>`).join("");
    after = `<ul class="results">${results}</ul><div class="owner-label">Scores</div>${scoreList(st.scores || [])}`;
  } else {
    const right = rnd.group_pick != null && rnd.owners.includes(rnd.group_pick);
    verdict = right
      ? `<div><div class="verdict">Right!</div>${who}</div>`
      : `<div><div class="owner-label">It was</div>${who}</div>`;
    if (st.group_score) after = `<div class="muted">${rightOf(st.group_score)}</div>`;
  }
  const ended = ownPhones(g) && st.guest_link_ended ? endedCard(isBusy) : "";
  const panel = ownPhones(g) ? guestsPanel(st, isBusy, ui) : "";
  return `${ended}<div class="card round">
    <div class="counter">Round ${g.cursor + 1} of ${g.rounds.length}</div>
    ${cover}
    <div><div class="title">${esc(t.title)}</div><div class="muted">${esc(t.artists.join(", "))}</div></div>
    ${verdict}${after}
    <button class="primary huge" data-action="next" ${isBusy ? "disabled" : ""}>${g.cursor + 1 >= g.rounds.length ? "Finish" : "Next"}</button>
    <div class="row">${restartButton(isBusy, ui)}${ownPhones(g) ? autoToggle(isBusy, ui) : ""}</div>
    ${ownPhones(g) && ui.autoOn ? `<p class="muted">Next song in a few seconds.</p>` : ""}
  </div>${panel}`;
}

const RESULT = { right: "right", wrong: "wrong", own: "their song", none: "no guess" };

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
  const score = ownPhones(g)
    ? `<div class="card"><h2>Scores</h2>${scoreList(st.scores)}</div>`
    : oneScreen(g) && st.group_score ? `<div class="card"><h2>${rightOf(st.group_score)}</h2></div>` : "";
  return `${score}<div class="card"><h2>That was everyone</h2>${groups}${skippedHtml}</div>
    <button class="primary huge" data-action="again" ${isBusy ? "disabled" : ""}>Play again</button>
    <button data-action="restart" data-now="1" ${isBusy ? "disabled" : ""}>${ownPhones(g) ? "Back to the lobby" : "Back to setup"}</button>
    <p class="muted">To change the songs or who plays before the next game.</p>
    <button data-action="new" ${isBusy ? "disabled" : ""}>New game</button>`;
}

// ui: {guestsOpen}; defaults to the module state.
function screenHtml(st, isBusy, ui) {
  ui = ui || { guestsOpen, restartArmed, autoOn };
  const screen = screenFor(st);
  const body = { login: loginHtml, setup: setupHtml, lobby: lobbyHtml, round: roundHtml, reveal: revealHtml, done: doneHtml }[screen](st, isBusy, ui);
  const banner = st.banner ? `<div class="banner">${esc(st.banner)}</div>` : "";
  const note = toast ? `<div class="error">${esc(toast)}</div>` : "";
  const footer = `<footer>calls today ${st.budget.spent} / ${st.budget.cap}</footer>`;
  return `<h1>Guess Who?</h1>${banner}${note}${body}${footer}`;
}

// ---- wiring ---------------------------------------------------------------

function setCidHint(v) {
  const el = document.getElementById("client-id-hint");
  if (el) el.textContent = cidHint(v);
}

// The stopwatch text changes every second; it is not a change worth a re-render.
function sameScreen(a, b) {
  const t = (h) => h.replace(/(<div id="timer">)[^<]*/, "$1");
  return a != null && b != null && t(a) === t(b);
}

function render() {
  if (!state) return;
  syncPolling();
  // An open songs picker would close under a re-render (a guest joining);
  // its change blurs it, and the next poll paints what was held back.
  const picking = sliding || (document.activeElement && SONG_CONTROLS.includes(document.activeElement.id));
  if (picking) return;
  const html = screenHtml(state, busy);
  if (!sameScreen(html, lastHtml)) paint(html);
  autoStep();
  clearInterval(tick);
  if (screenFor(state) === "round" && state.game.started_at) {
    tick = setInterval(() => {
      const el = document.getElementById("timer");
      if (el) el.textContent = fmtClock(Date.now() / 1000 - state.game.started_at);
    }, 1000);
  }
}

function paint(html) {
  // A half-typed Client ID (or friend's songs) must survive the re-render a
  // refresh causes — screenHtml stays pure, so carrying it across is render's
  // job, like the timer. A focused field keeps its focus and cursor too.
  const keep = {};
  const active = document.activeElement;
  for (const id of ["client-id", "friend-name", "friend-text"]) {
    const el = document.getElementById(id);
    if (el && el.value) keep[id] = el.value;
  }
  const focused = active && active.id && ["client-id", "friend-name", "friend-text"].includes(active.id)
    ? { id: active.id, from: active.selectionStart, to: active.selectionEnd } : null;
  document.getElementById("app").innerHTML = html;
  lastHtml = html;
  for (const id of Object.keys(keep)) {
    const el = document.getElementById(id);
    if (el) el.value = keep[id];
  }
  if (focused) {
    const el = document.getElementById(focused.id);
    if (el && el.focus) el.focus();
    if (el && el.setSelectionRange && focused.from != null) el.setSelectionRange(focused.from, focused.to);
  }
  if (keep["client-id"]) setCidHint(keep["client-id"].trim());
}

// Auto's two steps, checked after every render (the lobby/round poll renders
// every 2 s). Reveal once everyone has guessed and the song is playing; on
// the reveal, Next AUTO_NEXT_MS later if the same round is still on screen.
function autoStep() {
  if (!autoOn || !state || !state.game || !ownPhones(state.game)) return;
  const g = state.game, screen = screenFor(state), cursor = g.cursor;
  if (screen === "round") {
    const q = state.guessed;
    const all = q && q.of > 0 && q.guessed >= q.of;
    if (all && g.started_at && !busy && autoRevealedFor !== cursor) {
      autoRevealedFor = cursor;
      actions.reveal();
    }
  } else if (screen === "reveal" && autoNextFor !== cursor) {
    autoNextFor = cursor;
    clearTimeout(autoTimer);
    const fire = () => {
      autoTimer = 0;
      if (!autoOn || !state || screenFor(state) !== "reveal" || state.game.cursor !== cursor) return;
      if (busy) { autoTimer = setTimeout(fire, 1000); return; }   // a tap is running: try again shortly
      actions.next();
    };
    autoTimer = setTimeout(fire, AUTO_NEXT_MS);
  }
}

// Poll only where something can change without a tap on this phone: the
// lobby (people joining) and own-phones rounds (guesses coming in).
function shouldPoll(st) {
  if (!st || !st.auth || !st.game) return false;
  const screen = screenFor(st);
  return screen === "lobby" || ((screen === "round" || screen === "reveal") && st.game.mode === "own_phones");
}

function syncPolling() {
  const want = shouldPoll(state) && document.visibilityState === "visible";
  if (want && !polling) polling = setInterval(refresh, 2000);
  else if (!want && polling) { clearInterval(polling); polling = 0; }
}

// `work(signal)` raced against `ms`: past it the fetch is aborted and the
// promise rejects, even if the fetch ignores the signal.
function timed(work, ms) {
  const ctrl = typeof AbortController === "function" ? new AbortController() : null;
  let timer = 0;
  const late = new Promise((_, reject) => {
    timer = setTimeout(() => { if (ctrl) ctrl.abort(); reject(new Error("timeout")); }, ms);
  });
  return Promise.race([work(ctrl ? ctrl.signal : undefined), late]).finally(() => clearTimeout(timer));
}

async function request(method, path, body) {
  // One request in flight at a time; a second tap while busy is dropped.
  if (busy) return null;
  busy = true; toast = ""; seq++; render();
  try {
    const { r, data } = await timed((signal) => fetch(path, { method, headers: { "Content-Type": "application/json" },
      body: body ? JSON.stringify(body) : undefined, signal })
      .then(async (r) => ({ r, data: await r.json().catch(() => ({})) })), ACTION_TIMEOUT_MS);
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

// Re-reads the app's own state (never Spotify). Used on load, on focus and
// by the poll. One at a time; dropped while an action runs; and its answer is
// thrown away if an action started after it did, so a slow poll can't undo a tap.
// /api/state never carries a playback error (start/retry/next add it to their
// own answer). Keep it while the same round is still unplayed, so a poll
// doesn't swap "no speaker" or the Premium note for the generic card.
function carryError(prev, next) {
  if (!prev || !prev.error || !next || !next.game || next.error) return next;
  if (prev.game.cursor !== next.game.cursor || next.game.started_at) return next;
  return { ...next, error: prev.error, error_detail: prev.error_detail };
}

async function refresh() {
  if (inflight || busy) return;
  inflight = true;
  const mine = seq;
  let data = null;
  try {
    data = await timed((signal) => fetch("/api/state", { signal })
      .then((r) => (r.ok ? r.json() : null)), POLL_TIMEOUT_MS);
  } catch (e) {
    /* a missed poll is retried in 2 s */
  } finally {
    inflight = false;
  }
  if (!data || mine !== seq || busy) return;
  state = carryError(state, data);
  render();
}

async function copyLink() {
  const url = state.game.playlist.url;
  try {
    if (navigator.share) await navigator.share({ title: state.game.playlist.name, url });
    else if (navigator.clipboard) { await navigator.clipboard.writeText(url); toast = "Link copied"; render(); }
  } catch (e) { /* user cancelled the share sheet */ }
}

async function copyGuest() {
  const url = state.guest_link;
  if (!url) return;
  try {
    if (navigator.share) await navigator.share({ title: "Guess Who?", url });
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
  start: (btn) => api("POST", "/api/game/start", { mode: btn.dataset.mode || "one_screen" }),
  lobby: () => api("POST", "/api/game/lobby"),
  // A new link mid-game opens the Guests panel, so its QR is on screen at once.
  link: async () => {
    const r = await api("POST", "/api/game/link");
    if (r) { guestsOpen = true; render(); }
  },
  guests: () => { guestsOpen = !guestsOpen; render(); },
  back: () => api("POST", "/api/game/back"),
  "copy-guest": copyGuest,
  me: (btn) => api("POST", "/api/game/me", { player_id: btn.dataset.id }),
  guess: (btn) => api("POST", "/api/game/guess", { round: Number(btn.dataset.round), pick: btn.dataset.pick }),
  pick: (btn) => api("POST", "/api/game/pick", { pick: btn.dataset.pick }),
  free: (btn) => api("DELETE", `/api/game/devices/${encodeURIComponent(btn.dataset.id)}`),
  reveal: () => api("POST", "/api/game/reveal"),
  next: () => api("POST", "/api/game/next"),
  skip: () => api("POST", "/api/game/skip"),
  retry: () => api("POST", "/api/game/retry"),
  pause: () => api("POST", "/api/game/pause"),
  again: () => api("POST", "/api/game/again"),
  "free-all": () => api("DELETE", "/api/game/devices"),
  auto: () => {
    autoOn = !autoOn;
    try { localStorage.setItem("gw_auto", autoOn ? "1" : "0"); } catch (e) { /* private mode: on for this visit */ }
    if (!autoOn) { clearTimeout(autoTimer); autoTimer = 0; }
    autoRevealedFor = autoNextFor = -1;   // turning it on acts on the round as it stands
    render();
  },
  restart: (btn) => {
    // Mid-game a stray tap would throw the scores away: the first tap arms it.
    if (btn.dataset.now || restartArmed) {
      restartArmed = false; clearTimeout(restartTimer);
      return api("POST", "/api/game/restart");
    }
    restartArmed = true; render();
    restartTimer = setTimeout(() => { restartArmed = false; render(); }, 4000);
  },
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
  } else if (input && input.id === "songs-each") {
    if (input.blur) input.blur();
    api("POST", "/api/game/songs", { songs_each: Number(input.value) });
  } else if (input && input.id === "songs-pick") {
    if (input.blur) input.blur();
    api("POST", "/api/game/songs", { pick: input.value });
  } else if (input && (input.id === "songs-from" || input.id === "songs-to")) {
    sliding = false;
    if (input.blur) input.blur();
    const a = document.getElementById("songs-from"), b = document.getElementById("songs-to");
    const from = Math.min(Number(a.value), Number(b.value)), to = Math.max(Number(a.value), Number(b.value));
    api("POST", "/api/game/songs", { first: from, last: to });
  }
});

// The hint updates only its own element's text — never a re-render, which
// would take the focus out of the field mid-typing.
document.addEventListener("input", (ev) => {
  const id = ev.target && ev.target.id;
  if (id === "songs-from" || id === "songs-to") {
    // The two handles can't cross: the one being moved stops at the other.
    sliding = true;
    const a = document.getElementById("songs-from"), b = document.getElementById("songs-to");
    if (Number(a.value) > Number(b.value)) { if (id === "songs-from") a.value = b.value; else b.value = a.value; }
    const label = document.getElementById("songs-range-label");
    if (label) label.textContent = rangeLabel(Number(a.value), Number(b.value));
    const track = document.getElementById("songs-range");
    if (track && track.setAttribute) track.setAttribute("style", rangeFill(Number(a.value), Number(b.value), Number(a.max)));
    return;
  }
  if (ev.target && ev.target.id === "client-id") setCidHint(ev.target.value.trim());
});

if (typeof window !== "undefined" && window.addEventListener) {
  window.addEventListener("load", refresh);
  // Coming back to the tab re-reads local state only — no Spotify call.
  window.addEventListener("focus", refresh);
  document.addEventListener("visibilitychange", () => {
    syncPolling();
    if (document.visibilityState === "visible") refresh();
  });
}

// Stub-DOM checks for app.js. Zero network, no server, no framework:
//     node tests/ui_harness.mjs
// app.js is evaluated in a vm context whose `document` and `fetch` are stubs;
// the checks call the pure `screenHtml(state, busy)` and inspect the string.
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const src = fs.readFileSync(path.resolve("wrapped_who/static/app.js"), "utf8");
const el = () => ({ innerHTML: "", textContent: "", hidden: false, addEventListener() {}, focus() {} });
const ctx = {
  document: { getElementById: () => el(), addEventListener() {}, querySelector: () => el() },
  window: { addEventListener() {}, location: { href: "" } },
  navigator: {},
  fetch: async () => ({ ok: true, status: 200, json: async () => ({}) }),
  setInterval: () => 0, clearInterval() {}, setTimeout: (f) => 0, console,
};
ctx.window.document = ctx.document;
vm.createContext(ctx);
vm.runInContext(src, ctx);
const { screenHtml, screenFor, fmtClock, cidHint, shouldPoll, carryError, qrSrc } = ctx;

let failures = 0;
function check(name, cond) {
  if (!cond) { failures++; console.error("FAIL", name); } else console.log("ok  ", name);
}

const base = { auth: true, user_id: "host", display_name: "Bjørn", budget: { spent: 3, cap: 300 },
  banner: null, redirect_uri: "https://x/auth/callback" };
const players = {
  host: { name: "Bjørn", tracks: [{ id: "t1", uri: "spotify:track:t1", title: "One", artists: ["A"], cover: null, duration_ms: 1 }] },
  u1: { name: "Anna", tracks: [{ id: "t2", uri: "spotify:track:t2", title: "Two", artists: ["B", "C"], cover: "https://i/c.jpg", duration_ms: 1 }] },
};
const emptyGame = { playlist: null, players: {}, read_at: null, rounds: [], cursor: 0, revealed: false, device_id: null, started_at: null };
const withPlaylist = { ...emptyGame, playlist: { id: "p1", name: "Party", url: "https://open.spotify.com/playlist/p1", collaborative: true } };
const roster = { ...withPlaylist, players };
const running = { ...roster, mode: "own_phones", host_player: null, lobby: false, guest: null,
  rounds: [{ track_id: "t2", owners: ["u1"], skipped: false, guesses: {}, group_pick: null },
           { track_id: "t1", owners: ["host"], skipped: false, guesses: {}, group_pick: null }], started_at: 1 };

// J: a player without songs (joined with "I'm not on the list") is never a
// button to guess — they can never be the answer.
{
  const withJ = { ...running, players: { ...players, j: { name: "Jacobi", tracks: [] } } };
  const own = screenHtml({ ...base, game: { ...withJ, host_player: "host" }, guessed: { guessed: 0, of: 3 } }, false);
  check("J1 own phones: no guess button for a player without songs", own.includes('data-pick="u1"') && !own.includes('data-pick="j"'));
  const one = screenHtml({ ...base, game: { ...withJ, mode: "one_screen" } }, false);
  check("J2 one screen: no pick button for a player without songs", one.includes('data-pick="u1"') && !one.includes('data-pick="j"'));
}

// L: signed out shows the login card and nothing else
const login = screenHtml({ ...base, auth: false, game: emptyGame }, false);
check("L1 login screen", screenFor({ ...base, auth: false, game: emptyGame }) === "login");
check("L2 login shows redirect uri", login.includes("https://x/auth/callback"));
check("L3 login has no Start", !login.includes('data-action="start"'));
// Onboarding follows sortify's shape: numbered steps, a real dashboard link,
// the redirect URI copyable rather than hand-transcribed on a phone.
check("L4 links to the dashboard in a new tab",
  login.includes('href="https://developer.spotify.com/dashboard"') && login.includes('rel="noopener"'));
check("L5 numbered steps", login.includes('<ol class="setup-steps">') && (login.match(/<li>/g) || []).length === 3);
check("L6 redirect uri is copyable", login.includes('data-action="copy-redirect"') && login.includes('id="redirect-uri"'));
check("L7 client id field and its hint slot", login.includes('id="client-id"') && login.includes('id="client-id-hint"'));
check("L8 hint slot starts empty", /id="client-id-hint" class="muted"><\/p>/.test(login));
check("L9 client id hints", cidHint("") === "" && cidHint("nope") === "A Client ID is 32 letters and numbers."
  && cidHint("a".repeat(32)) === "Looks right — 32 characters.");
check("L10 login disabled while busy",
  /data-action="login"[^>]*disabled/.test(screenHtml({ ...base, auth: false, game: emptyGame }, true)));

// S: setup
const s0 = screenHtml({ ...base, game: emptyGame }, false);
check("S1 no playlist → Create", s0.includes('data-action="create"') && !s0.includes('data-action="read"'));
const s1 = screenHtml({ ...base, game: withPlaylist }, false);
check("S2 playlist → link, Copy, Read", s1.includes("open.spotify.com/playlist/p1") && s1.includes('data-action="copy"') && s1.includes('data-action="read"'));
check("S3 one player → Start disabled", screenHtml({ ...base, game: { ...withPlaylist, players: { host: players.host } } }, false).match(/data-action="start"[^>]*disabled/));
check("S4 two players → Start enabled", !screenHtml({ ...base, game: roster }, false).match(/data-action="start"[^>]*disabled/));
check("S5 roster shows names and counts", screenHtml({ ...base, game: roster }, false).includes("Anna") && screenHtml({ ...base, game: roster }, false).includes("1 song"));
check("S6 busy disables Read", screenHtml({ ...base, game: withPlaylist }, true).match(/data-action="read"[^>]*disabled/));
check("S7 not collaborative → warning", screenHtml({ ...base, game: { ...withPlaylist, playlist: { ...withPlaylist.playlist, collaborative: false } } }, false).includes("collaborative"));

// R: round
const r = screenHtml({ ...base, game: running }, false);
check("R1 round screen", screenFor({ ...base, game: running }) === "round");
check("R2 round counter", r.includes("Round 1 of 2"));
check("R3 has Reveal, Skip, Pause", r.includes('data-action="reveal"') && r.includes('data-action="skip"') && r.includes('data-action="pause"'));
check("R4 no title leaks before reveal", !r.includes("Two") && !r.includes("Anna"));
check("R5 timer element present", r.includes('id="timer"'));
const noDev = screenHtml({ ...base, game: { ...running, started_at: null }, error: "no_device" }, false);
check("R6 no_device shows Retry card", noDev.includes('data-action="retry"') && noDev.includes("Open Spotify"));
// A window `focus` refresh re-fetches /api/state, which never carries an
// `error` key — the trouble card must still show up from started_at alone,
// or the host loses the only way back into an unplayed round.
const noErrorKey = screenHtml({ ...base, game: { ...running, started_at: null } }, false);
check("R7 unplayed round with no error key still shows Retry", noErrorKey.includes('data-action="retry"'));

// V: reveal
const rv = screenHtml({ ...base, game: { ...running, revealed: true } }, false);
check("V1 reveal screen", screenFor({ ...base, game: { ...running, revealed: true } }) === "reveal");
check("V2 shows title, artists, owner, cover", rv.includes("Two") && rv.includes("B, C") && rv.includes("Anna") && rv.includes("https://i/c.jpg"));
check("V3 Next present, disabled while busy", rv.includes('data-action="next"') && screenHtml({ ...base, game: { ...running, revealed: true } }, true).match(/data-action="next"[^>]*disabled/));
const shared = { ...running, rounds: [{ track_id: "t2", owners: ["u1", "host"], skipped: false }], revealed: true };
check("V4 two owners both named", (screenHtml({ ...base, game: shared }, false).match(/owner-name/g) || []).length === 2);

// D: done
const done = { ...running, cursor: 2, rounds: [running.rounds[0], { ...running.rounds[1], skipped: true }] };
const d = screenHtml({ ...base, game: done }, false);
check("D1 done screen", screenFor({ ...base, game: done }) === "done");
check("D2 grouped by owner, skipped listed", d.includes("Anna") && d.includes("not played") && d.includes("One"));
check("D3 Play again and New game", d.includes('data-action="again"') && d.includes('data-action="new"'));


// M: modes — one screen and own phones
const link = "https://mbp.tail916fc5.ts.net:8443/guess/KEY123/";
const m1 = screenHtml({ ...base, game: roster }, false);
check("M1 setup shows both mode buttons",
  /data-action="start" data-mode="one_screen"/.test(m1) && m1.includes('data-action="lobby"')
  && m1.includes("One screen") && m1.includes("Own phones"));
const lobbyGame = { ...roster, mode: "own_phones", lobby: true, host_player: null,
  guest: { key: "KEY123", devices: ["u1"], last_activity: 1 } };
const lobbySt = { ...base, game: lobbyGame, guest_link: link, guest_link_ended: false, guessed: null,
  scores: [], group_score: { right: 0, played: 0 }, results: null };
const m2 = screenHtml(lobbySt, false);
check("M2 lobby: QR img, link, Play, joined names",
  screenFor(lobbySt) === "lobby" && m2.includes('<img class="qr" src="/api/guest/qr.svg?k=') && m2.includes(link)
  && /data-action="start" data-mode="own_phones"[^>]*>Play</.test(m2) && m2.includes("Anna")
  && m2.includes('data-action="free" data-id="u1"') && m2.includes('data-action="copy-guest"')
  && m2.includes('data-action="me"'));
const m3 = screenHtml({ ...lobbySt, guest_link: null, guest_link_ended: true }, false);
check("M3 ended link: notice and New link, no QR",
  m3.includes("The guest link has ended.") && m3.includes('data-action="link"') && !m3.includes("qr.svg"));
const ownRound = { ...base, game: { ...running, host_player: "host" }, guest_link: link, guest_link_ended: false,
  guessed: { guessed: 2, of: 3 }, scores: [], group_score: { right: 0, played: 0 }, results: null };
const m4 = screenHtml(ownRound, false);
check("M4 own-phones round shows the guessed count", m4.includes("2 of 3 have guessed"));
check("M4b host's own buttons: everyone with songs, the host too, with Reveal",
  (m4.match(/data-action="guess"/g) || []).length === 2 && m4.includes('data-pick="u1"')
  && m4.includes('data-pick="host"') && m4.includes('data-action="reveal"'));
// Owner parity: round 1 is Anna's, round 2 the host's; apart from the counter
// and the clock, the host's screen must be byte-identical.
const strip = (h) => h.replace(/Round \d+ of \d+/, "").replace(/data-round="\d+"/g, "");
const m4r2 = screenHtml({ ...ownRound, game: { ...ownRound.game, cursor: 1 } }, false);
check("M4c owner parity on the host's round screen", strip(m4) === strip(m4r2));
const oneGame = { ...running, mode: "one_screen" };
const m5 = screenHtml({ ...base, game: oneGame, guessed: null, group_score: { right: 0, played: 0 } }, false);
check("M5 one-screen round: a button per player, no Reveal",
  (m5.match(/data-action="pick"/g) || []).length === Object.keys(players).length && !m5.includes('data-action="reveal"'));
check("M5b one-screen names sorted, every player",
  m5.indexOf('data-pick="u1"') < m5.indexOf('data-pick="host"'));
const oneRev = { ...oneGame, revealed: true, rounds: [{ ...oneGame.rounds[0], group_pick: "host" }, oneGame.rounds[1]] };
const m6 = screenHtml({ ...base, game: oneRev, group_score: { right: 1, played: 2 } }, false);
check("M6 one-screen reveal: verdict and group score", m6.includes("It was") && m6.includes("Anna") && m6.includes("1 of 2 right"));
const m6r = screenHtml({ ...base, game: { ...oneRev, rounds: [{ ...oneGame.rounds[0], group_pick: "u1" }, oneGame.rounds[1]] },
  group_score: { right: 2, played: 2 } }, false);
check("M6b right pick says Right!", m6r.includes("Right!"));
const ownRev = { ...ownRound, game: { ...ownRound.game, revealed: true },
  results: [{ id: "u1", name: "Anna", result: "own" }, { id: "host", name: "Bjørn", result: "right" }],
  scores: [{ id: "host", name: "Bjørn", points: 1 }, { id: "u1", name: "Anna", points: 0 }] };
const m7 = screenHtml(ownRev, false);
check("M7 own-phones reveal: their song, right, scores", /Anna[^<]*<span class="muted">their song/.test(m7)
  && m7.includes(">right<") && m7.includes('class="scores"'));
const evil = "<img src=x>";
const evilPlayers = { ...players, u1: { ...players.u1, name: evil } };
const m8a = screenHtml({ ...lobbySt, game: { ...lobbyGame, players: evilPlayers } }, false);
const m8b = screenHtml({ ...ownRev, game: { ...ownRev.game, players: evilPlayers },
  results: [{ id: "u1", name: evil, result: "own" }], scores: [{ id: "u1", name: evil, points: 0 }] }, false);
const m8c = screenHtml({ ...base, game: { ...oneRev, players: evilPlayers }, group_score: { right: 0, played: 1 } }, false);
check("M8 names escaped in lobby and reveal",
  [m8a, m8b, m8c].every((h) => !h.includes(evil) && h.includes("&lt;img src=x&gt;")));
const doneOwn = screenHtml({ ...ownRev, game: { ...ownRev.game, cursor: 2 } }, false);
const doneOne = screenHtml({ ...base, game: { ...oneGame, cursor: 2 }, group_score: { right: 1, played: 2 } }, false);
check("M9 done: full scores (own phones) or the group score (one screen)",
  doneOwn.includes('class="scores"') && doneOne.includes("1 of 2 right") && !doneOne.includes('class="scores"'));
check("P1 polls only in the lobby and own-phones rounds",
  shouldPoll(lobbySt) && shouldPoll(ownRound) && shouldPoll(ownRev)
  && !shouldPoll({ ...base, game: oneGame }) && !shouldPoll({ ...base, game: roster })
  && !shouldPoll({ ...base, auth: false, game: emptyGame }) && !shouldPoll({ ...ownRev, game: { ...ownRev.game, cursor: 2 } }));

// E: a poll must not swap the specific playback-error card for the generic one.
const failed = { ...ownRound, game: { ...ownRound.game, started_at: null }, error: "no_device", error_detail: "x" };
const polled = { ...ownRound, game: { ...ownRound.game, started_at: null } };
const kept = carryError(failed, polled);
check("E1 poll keeps the no_device card while the round is unplayed",
  kept.error === "no_device" && screenHtml(kept, false).includes("start the song on a speaker"));
const prem = carryError({ ...failed, error: "premium", error_detail: "Premium required" }, polled);
check("E2 poll keeps the premium card and its detail",
  screenHtml(prem, false).includes("Premium is required") && screenHtml(prem, false).includes("Premium required"));
check("E3 error dropped once the song plays or the round moves on",
  carryError(failed, { ...polled, game: { ...polled.game, started_at: 5 } }).error === undefined
  && carryError(failed, { ...polled, game: { ...polled.game, cursor: 1 } }).error === undefined);
const k1 = qrSrc("https://x/guess/AAA/"), k2 = qrSrc("https://x/guess/BBB/");
check("Q1 QR src is keyed on the link, without the key itself",
  k1.startsWith("/api/guest/qr.svg?k=") && k1 !== k2 && k1 === qrSrc("https://x/guess/AAA/") && !k1.includes("AAA")
  && m2.includes(`src="${qrSrc(link)}"`));
const lobbyOne = screenHtml(lobbySt, false);
check("Q2 One screen instead says what it does",
  lobbyOne.includes("Ends the guest link and starts the music"));

// GP: the Guests panel on own-phones round and reveal screens (late joiners, Free, New link).
const OPEN = { guestsOpen: true }, SHUT = { guestsOpen: false };
const gpGame = { ...running, host_player: "host", guest: { key: "KEY123", devices: ["u1"], last_activity: 1 } };
const gpRound = { ...ownRound, game: gpGame };
const gpShut = screenHtml(gpRound, false, SHUT);
check("GP1 closed: only the Guests toggle, no QR",
  gpShut.includes('data-action="guests"') && gpShut.includes(">Guests<") && !gpShut.includes("qr.svg")
  && !gpShut.includes('data-action="free"'));
check("GP1 default ui is closed", screenHtml(gpRound, false) === gpShut);
const gpOpen = screenHtml(gpRound, false, OPEN);
check("GP2 open on a round: QR, link, Copy/Share, Free for the held name, Hide",
  gpOpen.includes(`src="${qrSrc(link)}"`) && gpOpen.includes(link) && gpOpen.includes('data-action="copy-guest"')
  && gpOpen.includes('data-action="free" data-id="u1"') && gpOpen.includes("Hide guests"));
check("GP2 Free only for names a phone holds", !gpOpen.includes('data-action="free" data-id="host"'));
const gpRev = screenHtml({ ...gpRound, game: { ...gpGame, revealed: true }, results: [], scores: [] }, false, OPEN);
const panelOf = (h) => h.slice(h.indexOf('<div class="card"><h2>Guests</h2>'), h.indexOf("<footer>"));
check("GP3 open on the reveal too, the same panel",
  gpRev.includes('data-action="next"') && panelOf(gpRev).length > 0 && panelOf(gpRev) === panelOf(gpOpen));
// Owner parity: round 1 is Anna's (who holds a phone), round 2 the host's. With
// the panel open, the host's screen is byte-identical apart from the round number.
const gpOpen2 = screenHtml({ ...gpRound, game: { ...gpGame, cursor: 1 } }, false, OPEN);
check("GP4 owner parity with the panel open (owner's song vs not)", strip(gpOpen) === strip(gpOpen2));
const gpShut2 = screenHtml({ ...gpRound, game: { ...gpGame, cursor: 1 } }, false, SHUT);
check("GP4b owner parity with the panel closed", strip(gpShut) === strip(gpShut2));
const gpEnded = screenHtml({ ...gpRound, guest_link: null, guest_link_ended: true }, false, OPEN);
check("GP5 ended mid-game: New link card, panel says ended, no QR, Free still there",
  gpEnded.includes('data-action="link"') && gpEnded.includes("The guest link has ended.")
  && !gpEnded.includes("qr.svg") && gpEnded.includes('data-action="free" data-id="u1"'));
const gpOne = screenHtml({ ...base, game: { ...gpGame, mode: "one_screen" }, guessed: null,
  group_score: { right: 0, played: 0 } }, false, OPEN);
check("GP6 no Guests panel in one-screen mode", !gpOne.includes('data-action="guests"') && !gpOne.includes("qr.svg"));
check("GP6b no Guests panel in the lobby or setup",
  !screenHtml(lobbySt, false, OPEN).includes('data-action="guests"')
  && !screenHtml({ ...base, game: roster }, false, OPEN).includes('data-action="guests"'));
const gpEvil = screenHtml({ ...gpRound, game: { ...gpGame, players: evilPlayers } }, false, OPEN);
check("GP7 panel names escaped", !gpEvil.includes(evil) && gpEvil.includes("&lt;img src=x&gt;"));
const gpGone = screenHtml({ ...gpRound, game: { ...gpGame, guest: { ...gpGame.guest, devices: ["u1", "gone"] } } }, false, OPEN);
check("GP8 a held id no longer in the game is skipped, not a crash", !gpGone.includes('data-id="gone"'));
check("GP9 panel buttons disabled while busy",
  /data-action="free"[^>]*disabled/.test(screenHtml(gpRound, true, OPEN))
  && /data-action="copy-guest"[^>]*disabled/.test(screenHtml(gpRound, true, OPEN)));

// B: the lobby's way back to setup
check("B1 lobby has Back", /data-action="back"[^>]*>Back</.test(m2));
check("B1b Back disabled while busy", /data-action="back"[^>]*disabled/.test(screenHtml(lobbySt, true)));

// N: a game saved before modes (mode null) plays as one screen and shows the group score
const legacy = { ...running, mode: null, revealed: true,
  rounds: [{ ...running.rounds[0], group_pick: "u1" }, running.rounds[1]] };
const n1 = screenHtml({ ...base, game: legacy, group_score: { right: 1, played: 1 } }, false);
check("N1 mode null reveal shows the group score", n1.includes("1 of 1 right") && n1.includes("Right!"));
const n2 = screenHtml({ ...base, game: { ...legacy, cursor: 2 }, group_score: { right: 1, played: 1 } }, false);
check("N2 mode null done shows the group score", n2.includes("1 of 1 right"));

// O: every owner of the round removed from the game
const goneGame = { ...running, players: { host: players.host }, revealed: true, mode: "one_screen",
  rounds: [{ ...running.rounds[0], group_pick: "host" }, running.rounds[1]] };
const o1 = screenHtml({ ...base, game: goneGame, group_score: { right: 0, played: 1 } }, false);
check("O1 one screen: It was someone who left the game, no raw id",
  o1.includes("It was") && o1.includes("someone who left the game") && !o1.includes(">u1<"));
const o2 = screenHtml({ ...ownRev, game: { ...goneGame, mode: "own_phones", host_player: "host" } }, false);
check("O2 own phones: someone who left the game", o2.includes("someone who left the game") && !o2.includes(">u1<"));

// T: fetch timeouts, with a fetch that never answers and fake timers.
function bootHost() {
  const app = { innerHTML: "" };
  const calls = [], timeouts = [], listeners = {};
  const lc = {
    document: { getElementById: (id) => (id === "app" ? app : null),
      addEventListener(type, f) { (listeners[type] ||= []).push(f); },
      visibilityState: "visible", activeElement: null },
    window: { addEventListener() {}, location: { href: "" } },
    navigator: {},
    fetch: (url, opts) => new Promise((resolve) => calls.push({ url, opts, resolve })),
    setInterval: () => 1, clearInterval() {},
    setTimeout: (f, ms) => { timeouts.push({ f, ms, live: true }); return timeouts.length; },
    clearTimeout: (id) => { if (id) timeouts[id - 1].live = false; },
    AbortController, console,
  };
  vm.createContext(lc);
  vm.runInContext(src, lc);
  const live = () => timeouts.filter((t) => t.live);
  const fire = () => { for (const t of live()) { t.live = false; t.f(); } };
  return { lc, app, calls, live, fire, listeners };
}
const settle = () => new Promise((r) => setImmediate(r));
{
  const t = bootHost();
  const p = vm.runInContext("refresh()", t.lc); await settle();
  const ms = t.live().map((x) => x.ms);
  check("T1 the poll has a timeout of about 8 s", ms.length === 1 && ms[0] >= 5000 && ms[0] <= 10000);
  check("T1 the poll carries an abort signal", !!(t.calls[0].opts && t.calls[0].opts.signal));
  check("T1 a hung poll holds the next one off", vm.runInContext("inflight", t.lc) === true);
  t.fire(); await p; await settle();
  check("T1 after the timeout the poll is free again", vm.runInContext("inflight", t.lc) === false
    && t.calls[0].opts.signal.aborted === true);
}
{
  const t = bootHost();
  vm.runInContext(`state = ${JSON.stringify(gpRound)}`, t.lc);
  const p = vm.runInContext('request("POST", "/api/game/reveal")', t.lc); await settle();
  const ms = t.live().map((x) => x.ms);
  check("T2 an action has a ceiling, long enough for Spotify's pacing", ms.length === 1 && ms[0] >= 60000);
  check("T2 a hung action keeps the buttons disabled meanwhile",
    vm.runInContext("busy", t.lc) === true && /data-action="reveal"[^>]*disabled/.test(t.app.innerHTML));
  t.fire(); const out = await p; await settle();
  check("T2 after the ceiling: not busy, network error, buttons usable",
    out === null && vm.runInContext("busy", t.lc) === false && t.app.innerHTML.includes("network error")
    && !/data-action="reveal"[^>]*disabled/.test(t.app.innerHTML));
}
{ // New link mid-game opens the Guests panel so the fresh QR is on screen
  const t = bootHost();
  vm.runInContext(`state = ${JSON.stringify({ ...gpRound, guest_link: null, guest_link_ended: true })}`, t.lc);
  const p = vm.runInContext('actions.link()', t.lc); await settle();
  t.calls[0].resolve({ ok: true, status: 200, json: async () => gpRound }); await p; await settle();
  check("T3 New link opens the panel with the new QR",
    vm.runInContext("guestsOpen", t.lc) === true && t.app.innerHTML.includes(`src="${qrSrc(link)}"`));
  check("T3 the answered action cleared its timer", t.live().length === 0);
  vm.runInContext('actions.guests()', t.lc);
  check("T4 the toggle closes it again", vm.runInContext("guestsOpen", t.lc) === false && !t.app.innerHTML.includes("qr.svg"));
}

// F: footer and banner
check("F1 footer budget", r.includes("3 / 300"));
check("F2 banner when set", screenHtml({ ...base, banner: "in Spotify cooldown (~1h left)", game: roster }, false).includes("in Spotify cooldown"));
check("F3 clock", fmtClock(0) === "0:00" && fmtClock(65) === "1:05" && fmtClock(600) === "10:00");
check("F4 escapes html", !screenHtml({ ...base, game: { ...roster, players: { ...players, u1: { ...players.u1, name: "<b>x</b>" } } } }, false).includes("<b>x</b>"));

// A: add-a-friend — the host pastes what a friend sent; nothing is asked of
// the friend beyond sending it. Links are exact, titles are searched.
const setupA = screenHtml({ ...base, game: roster }, false);
check("A1 add card with name, paste box and Add", setupA.includes('id="friend-name"') && setupA.includes('id="friend-text"') && setupA.includes('data-action="add"'));
check("A2 add disabled while busy", /data-action="add"[^>]*disabled/.test(screenHtml({ ...base, game: roster }, true)));
const added = screenHtml({ ...base, game: roster, added: { name: "Kari <b>", key: "paste:kari", found: 9, unmatched: ["Voodoo Chile"], playlists: [] } }, false);
check("A3 added summary names, counts, lists misses, escaped", added.includes("Kari &lt;b&gt; · 9 found") && added.includes("not found: Voodoo Chile") && !added.includes("Kari <b>"));
check("A4 no summary without an add", !setupA.includes("found"));
check("A5 setup still ends with Start", setupA.lastIndexOf('data-action="start"') > setupA.lastIndexOf('data-action="add"'));
{
  // A from–to slider: two range inputs on one track, showing the game's stretch.
  const s5 = screenHtml({ ...base, game: { ...roster, songs_from: 5, songs_to: 15 } }, false);
  check("A6 setup: a from–to slider, 1 to 10 by default",
    /id="songs-from"[^>]*value="1"/.test(setupA) && /id="songs-to"[^>]*value="10"/.test(setupA)
    && setupA.includes("Songs 1 to 10 of each list") && !setupA.includes('id="friend-count"'));
  check("A6 the slider shows a chosen stretch, max at least its end",
    /id="songs-from"[^>]*value="5"/.test(s5) && /id="songs-to"[^>]*max="15"[^>]*value="15"/.test(s5)
    && s5.includes("Songs 5 to 15 of each list"));
  check("A6 a how-many picker only when picking at random",
    !setupA.includes('id="songs-each"')
    && screenHtml({ ...base, game: { ...roster, songs_pick: "random" } }, false).includes('id="songs-each"'));
}
{
  // Letting go of a handle posts the stretch; the handles can't cross.
  const t = bootHost();
  const a = { id: "songs-from", value: "5", dataset: {} }, b = { id: "songs-to", value: "15", dataset: {} };
  const label = { textContent: "" };
  t.lc.document.getElementById = (id) => (id === "songs-from" ? a : id === "songs-to" ? b
    : id === "songs-range-label" ? label : id === "app" ? t.app : null);
  a.value = "20";
  t.listeners.input[0]({ target: a });
  check("A10 a handle stops at the other", a.value === "15" && label.textContent === "Song 15 of each list"
    && vm.runInContext("sliding", t.lc) === true);
  a.value = "5";
  t.listeners.input[0]({ target: a });
  t.listeners.change[0]({ target: a }); await settle();
  const c = t.calls.find((x) => x.url === "/api/game/songs");
  check("A10 letting go posts first and last", c && JSON.parse(c.opts.body).first === 5
    && JSON.parse(c.opts.body).last === 15 && vm.runInContext("sliding", t.lc) === false);
}
{
  const t = bootHost();
  const fields = { "friend-name": { value: "Kari" }, "friend-text": { value: "spotify:playlist:p1" } };
  t.lc.document.getElementById = (id) => (id === "app" ? t.app : fields[id] || null);
  vm.runInContext("actions.add()", t.lc); await settle();
  const sent = JSON.parse(t.calls[0].opts.body);
  check("A7 Add sends name and text, no per-friend limit", sent.name === "Kari" && !("limit" in sent));
}
{
  // Changing the picker posts the new number; nothing else does.
  const t = bootHost();
  t.listeners.change[0]({ target: { id: "songs-each", value: "25", dataset: {} } }); await settle();
  const c = t.calls.find((x) => x.url === "/api/game/songs");
  check("A8 the picker posts songs_each", c && JSON.parse(c.opts.body).songs_each === 25);
}

{
  // An open songs picker is not repainted under the host's finger; once it
  // has lost focus, the held-back state paints.
  const t = bootHost();
  vm.runInContext("state = " + JSON.stringify(lobbySt), t.lc);
  t.lc.document.activeElement = { id: "songs-each" };
  vm.runInContext("render()", t.lc);
  check("A9 no repaint while the songs picker is open", t.app.innerHTML === "");
  t.lc.document.activeElement = null;
  vm.runInContext("render()", t.lc);
  check("A9 it paints once the picker is closed", t.app.innerHTML.includes('id="songs-from"'));
}

{ // between rounds: the host's reveal shows Scores for everyone, not a top five
  const sc = Array.from({ length: 7 }, (_, i) => ({ id: `p${i}`, name: `P${i}`, points: 7 - i }));
  const h = screenHtml({ ...base, game: { ...running, revealed: true }, results: [], scores: sc, guessed: null }, false);
  check("S2 host reveal: Scores heading and all seven players", h.includes(">Scores<") && (h.match(/<li>P\d/g) || []).length === 7);
}

{ // Top or random: a second picker, posting `pick`
  const top = screenHtml({ ...base, game: roster }, false);
  const rnd = screenHtml({ ...base, game: { ...roster, songs_pick: "random" } }, false);
  check("P1 songs-pick: all of them by default, some at random when set",
    /value="top" selected/.test(top) && /value="random" selected/.test(rnd)
    && top.includes("Play all of them") && rnd.includes("How many from each list"));
  const t = bootHost();
  t.listeners.change[0]({ target: { id: "songs-pick", value: "random", dataset: {} } }); await settle();
  const c = t.calls.find((x) => x.url === "/api/game/songs");
  check("P2 the pick picker posts pick", c && JSON.parse(c.opts.body).pick === "random");
}

// U: "everyone has guessed" and Auto (2026-12-07)
{
  const rs = (q, extra) => ({ ...base, game: { ...running, host_player: "host", ...(extra || {}) }, guessed: q,
    scores: [], results: [] });
  const ready = screenHtml(rs({ guessed: 3, of: 3 }), false);
  check("U1 everyone in: the host sees it plainly", ready.includes('class="counter ready"') && ready.includes("Everyone has guessed"));
  check("U1 not everyone: the count", screenHtml(rs({ guessed: 2, of: 3 }), false).includes("2 of 3 have guessed"));
  const off = screenHtml(rs({ guessed: 0, of: 3 }), false, { guestsOpen: false, restartArmed: false, autoOn: false });
  check("U2 own phones: an Auto toggle, off", off.includes('data-action="auto" aria-pressed="false"') && off.includes("Auto: off"));
  const one = screenHtml({ ...rs({ guessed: 0, of: 0 }), game: { ...running, mode: "one_screen" } }, false);
  check("U2 one screen: no Auto", !one.includes('data-action="auto"'));

  // Auto reveals once everyone has guessed, then Next 10 s later.
  const t = bootHost();
  vm.runInContext("autoOn = true", t.lc);
  vm.runInContext("state = " + JSON.stringify(rs({ guessed: 2, of: 3 })), t.lc);
  vm.runInContext("render()", t.lc); await settle();
  check("U3 not everyone yet: nothing sent", t.calls.length === 0);
  vm.runInContext("state = " + JSON.stringify(rs({ guessed: 3, of: 3 })), t.lc);
  vm.runInContext("render()", t.lc); await settle();
  check("U3 everyone: Auto taps Reveal", t.calls.length === 1 && t.calls[0].url === "/api/game/reveal");
  t.calls[0].resolve({ ok: true, status: 200, json: async () => rs(null, { revealed: true }) }); await settle(); await settle();
  const nextTimer = t.live().find((x) => x.ms === 10000);
  check("U4 on the reveal: Next is scheduled 10 s out", !!nextTimer && t.calls.length === 1);
  nextTimer.live = false; nextTimer.f(); await settle();
  check("U4 then Auto taps Next", t.calls.length === 2 && t.calls[1].url === "/api/game/next");

  const u = bootHost();
  vm.runInContext("state = " + JSON.stringify(rs({ guessed: 3, of: 3 })), u.lc);
  vm.runInContext("render()", u.lc); await settle();
  check("U5 Auto off: everyone in, nothing sent", u.calls.length === 0);
  const v = bootHost();
  vm.runInContext("autoOn = true", v.lc);
  vm.runInContext("state = " + JSON.stringify(rs({ guessed: 3, of: 3 }, { started_at: null })), v.lc);
  vm.runInContext("render()", v.lc); await settle();
  check("U6 no reveal while the song isn't playing", v.calls.length === 0);
  const w = bootHost();
  vm.runInContext("autoOn = true", w.lc);
  vm.runInContext("state = " + JSON.stringify(rs(null, { revealed: true })), w.lc);
  vm.runInContext("render()", w.lc); await settle();
  vm.runInContext("actions.auto()", w.lc);                     // turned off before the 10 s
  check("U7 turning Auto off cancels the scheduled Next", vm.runInContext("autoTimer", w.lc) === 0
    && vm.runInContext("autoOn", w.lc) === false);
}

// R: restart, free all names (2026-12-07)
{
  const roundSt = { ...base, game: { ...running, host_player: "host" }, guessed: { guessed: 0, of: 2 } };
  const r1 = screenHtml(roundSt, false, { guestsOpen: false, restartArmed: false });
  check("R1 round: a Restart button", r1.includes('data-action="restart"') && r1.includes(">Restart<"));
  const r2 = screenHtml(roundSt, false, { guestsOpen: false, restartArmed: true });
  check("R1 armed: it asks for a second tap", r2.includes("Tap again to restart"));
  const rev = screenHtml({ ...roundSt, game: { ...roundSt.game, revealed: true }, results: [], scores: [] }, false,
    { guestsOpen: false, restartArmed: false });
  check("R2 reveal: a Restart button", rev.includes('data-action="restart"'));
  const done = screenHtml({ ...roundSt, game: { ...roundSt.game, cursor: 2 }, scores: [] }, false);
  check("R3 done: back to the lobby in one tap", /data-action="restart" data-now="1"[^>]*>Back to the lobby/.test(done));

  const t = bootHost();
  vm.runInContext("actions.restart({ dataset: {} })", t.lc); await settle();
  check("R4 the first tap mid-game sends nothing", t.calls.length === 0 && vm.runInContext("restartArmed", t.lc) === true);
  vm.runInContext("actions.restart({ dataset: {} })", t.lc); await settle();
  check("R4 the second tap restarts", t.calls.length === 1 && t.calls[0].url === "/api/game/restart"
    && t.calls[0].opts.method === "POST" && vm.runInContext("restartArmed", t.lc) === false);
  const u = bootHost();
  vm.runInContext("actions.restart({ dataset: {} })", u.lc); u.fire(); await settle();
  check("R5 an armed Restart disarms on its own", vm.runInContext("restartArmed", u.lc) === false && u.calls.length === 0);
  const v = bootHost();
  vm.runInContext('actions.restart({ dataset: { now: "1" } })', v.lc); await settle();
  check("R6 done's button restarts in one tap", v.calls.length === 1 && v.calls[0].url === "/api/game/restart");

  const lob = screenHtml(lobbySt, false);                       // u1 is on a phone
  check("R7 lobby: Free all names when a phone holds one", lob.includes('data-action="free-all"'));
  check("R7 lobby: no Free all when no phone holds a name", !screenHtml({ ...lobbySt, game: { ...lobbyGame, guest: { ...lobbyGame.guest, devices: [] } } }, false)
    .includes('data-action="free-all"'));
  check("R7 lobby: the songs slider sits before Play", lob.indexOf('id="songs-from"') > 0
    && lob.indexOf('id="songs-from"') < lob.indexOf('data-mode="own_phones"'));
  const panel = screenHtml({ ...roundSt, game: { ...roundSt.game, guest: { devices: ["u1"] } }, guest_link: link }, false,
    { guestsOpen: true, restartArmed: false });
  check("R8 Guests panel: Free all names", panel.includes('data-action="free-all"'));
  const w = bootHost();
  vm.runInContext("actions['free-all']()", w.lc); await settle();
  check("R9 Free all sends DELETE /api/game/devices", w.calls[0].url === "/api/game/devices" && w.calls[0].opts.method === "DELETE");
}

// C: css — every button rule's touch target is at least 56px tall (Skip and
// Pause are tapped every round; a sub-56px rule here is a real defect, not a
// style choice — see task-8 fix round 1).
const css = fs.readFileSync(path.resolve("wrapped_who/static/style.css"), "utf8");
const buttonRules = css.match(/button[^{}]*\{[^}]*\}/g) || [];
const minHeights = buttonRules
  .map((rule) => rule.match(/min-height:\s*(\d+)px/))
  .filter(Boolean)
  .map((m) => Number(m[1]));
check("C1 button rules declare a min-height", minHeights.length > 0);
check("C2 every button min-height is at least 56px", minHeights.every((h) => h >= 56));

console.log(failures ? `${failures} failing` : "all checks passed");
process.exit(failures ? 1 : 0);

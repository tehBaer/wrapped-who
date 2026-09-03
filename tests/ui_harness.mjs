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
const { screenHtml, screenFor, fmtClock, cidHint } = ctx;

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
const running = { ...roster, rounds: [{ track_id: "t2", owners: ["u1"], skipped: false }, { track_id: "t1", owners: ["host"], skipped: false }], started_at: 1 };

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

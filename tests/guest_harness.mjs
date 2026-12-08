// Stub-DOM checks for guest.js. Zero network, no server:
//     node tests/guest_harness.mjs
// guest.js runs in a vm context with stub `document`/`fetch`; the checks call
// the pure `guestHtml(view)` and inspect the string.
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const src = fs.readFileSync(path.resolve("wrapped_who/static/guest.js"), "utf8");
const el = () => ({ innerHTML: "", textContent: "", hidden: false, addEventListener() {}, focus() {} });
const ctx = {
  document: { getElementById: () => el(), addEventListener() {}, visibilityState: "visible" },
  window: { addEventListener() {} },
  fetch: async () => ({ ok: true, status: 200, json: async () => ({}) }),
  setInterval: () => 0, clearInterval() {}, setTimeout: () => 0, console,
};
vm.createContext(ctx);
vm.runInContext(src, ctx);
const { guestHtml, phaseOf } = ctx;

let failures = 0;
function check(name, cond) {
  if (!cond) { failures++; console.error("FAIL", name); } else console.log("ok  ", name);
}

const EVIL = "<img src=x onerror=1>";
const names = [{ id: "a", name: "Anna" }, { id: "o", name: "Ola" }, { id: "p", name: "Per" }];
const join = { phase: "join", choices: [{ id: "a", name: "Anna" }, { id: "k", name: "Kari" }], can_add: true };
const round = { phase: "round", you: { id: "k", name: "Kari" }, names, round: 7, total: 58, my_guess: "o" };
const reveal = { ...round, phase: "reveal", my_guess: "o",
  song: { title: "Voodoo Child", artists: ["Hendrix", "X"], cover: "https://i.scdn.co/image/c" },
  owners: ["Ola"],
  results: [{ name: "Anna", result: "wrong" }, { name: "Kari", result: "right" },
            { name: "Ola", result: "own" }, { name: "Per", result: "none" }],
  scores: [{ id: "k", name: "Kari", points: 3 }, { id: "a", name: "Anna", points: 1 }] };
const done = { phase: "done", you: { id: "k", name: "Kari" }, names, round: 59, total: 58, my_guess: null,
  scores: [{ id: "k", name: "Kari", points: 9 }, { id: "a", name: "Anna", points: 5 }, { id: "o", name: "Ola", points: 2 }] };

// G1 join
const j = guestHtml(join);
check("G1 join lists every choice as a button",
  join.choices.every((c) => j.includes(`data-action="join" data-id="${c.id}"`) && j.includes(c.name)));
check("G1 join has I'm not on the list", j.includes("I&#39;m not on the list") || j.includes("I'm not on the list"));
check("G1 name field + Join appear after the control", guestHtml({ ...join }, { adding: true }).includes('id="new-name"'));
check("G1 no add control when can_add is false", !guestHtml({ ...join, can_add: false }).includes("not on the list"));
check("G1 phaseOf", phaseOf(join) === "join" && phaseOf(round) === "round" && phaseOf({ phase: "ended" }) === "ended");

// lobby
const lobby = guestHtml({ ...round, phase: "lobby", my_guess: null });
check("lobby text", lobby.includes("You&#39;re in, Kari.") || lobby.includes("You're in, Kari."));
check("lobby waiting", lobby.includes("Waiting for the first song."));

// G2 round
const r = guestHtml(round);
check("G2 one button per name", (r.match(/data-action="guess"/g) || []).length === 3);
check("G2 shared button markup (no inline style)", !/style=/.test(r) && !/ on\w+=/.test(r));
check("G2 my_guess pressed", /data-pick="o"[^>]*aria-pressed="true"/.test(r) || /aria-pressed="true"[^>]*data-pick="o"/.test(r));
check("G2 others not pressed", (r.match(/aria-pressed="true"/g) || []).length === 1);
check("G2 your guess line", r.includes("Your guess: Ola (tap another to change)"));
check("G2 round number", r.includes("Round 7"));
check("G2 no guess yet → no guess line", !guestHtml({ ...round, my_guess: null }).includes("Your guess"));

// G3 owner vs non-owner identical apart from names
const ownerView = { ...round, you: { id: "o", name: "Ola" },
  names: [{ id: "a", name: "Anna" }, { id: "k", name: "Kari" }, { id: "p", name: "Per" }], my_guess: null };
const nonOwner = { ...round, my_guess: null };
const mask = (html, ns) => ns.reduce((h, n) => h.split(n).join("N"), html);
const ownerIds = guestHtml(ownerView).replace(/data-pick="[^"]*"/g, "");
const nonIds = guestHtml(nonOwner).replace(/data-pick="[^"]*"/g, "");
check("G3 owner and non-owner round views identical but for names",
  mask(ownerIds, ["Anna", "Kari", "Per", "Ola"]) === mask(nonIds, ["Anna", "Ola", "Per", "Kari"]));

// G4 reveal
const v = guestHtml(reveal);
check("G4 It was + title", v.includes("It was Ola") && v.includes("Voodoo Child"));
check("G4 their song for own", /their song/.test(v));
check("G4 right/wrong/no guess", v.includes("right") && v.includes("wrong") && v.includes("no guess"));
check("G4 cover and artists", v.includes("https://i.scdn.co/image/c") && v.includes("Hendrix, X"));
check("G4 top scores exact lines in order",
  v.includes('<li>Kari <span class="muted">3</span></li><li>Anna <span class="muted">1</span></li>'));
check("G4 missing song does not throw", typeof guestHtml({ ...reveal, song: null }) === "string");
check("G4 two owners", guestHtml({ ...reveal, owners: ["Ola", "Per"] }).includes("It was Ola and Per"));
const gone = guestHtml({ ...reveal, owners: [] });
check("G4 every owner left: a sensible line, not a bare It was",
  gone.includes("It was someone who left the game") && !/It was\s*</.test(gone));

// G5 done
const d = guestHtml(done);
check("G5 every score in order", d.indexOf("Kari") < d.indexOf("Anna") && d.indexOf("Anna") < d.indexOf("Ola")
  && d.includes("9") && d.includes("5") && d.includes("2"));
check("G5 done shows no round number", !d.includes("Round"));

// G6 escaping
const bad = (n) => n.replace("Ola", EVIL).replace("Kari", EVIL);
const evilViews = {
  join: { ...join, choices: [{ id: "e", name: EVIL }] },
  round: { ...round, you: { id: "k", name: EVIL }, names: [{ id: "o", name: EVIL }] },
  reveal: { ...reveal, you: { id: "k", name: EVIL }, names: [{ id: "o", name: EVIL }], owners: [EVIL],
    results: [{ name: EVIL, result: "right" }], scores: [{ id: "x", name: EVIL, points: 1 }],
    song: { title: EVIL, artists: [EVIL], cover: null } },
  done: { ...done, you: { id: "k", name: EVIL }, scores: [{ id: "x", name: EVIL, points: 1 }] },
  lobby: { ...round, phase: "lobby", you: { id: "k", name: EVIL } },
};
for (const [k, view] of Object.entries(evilViews)) {
  const h = guestHtml(view);
  check(`G6 ${k} escaped`, h.includes("&lt;img") && !h.includes("<img src=x"));
}
check("G6 your guess line escaped", !guestHtml({ ...round, names: [{ id: "o", name: EVIL }] }).includes("<img src=x"));

// G7 ended
const e = guestHtml({ phase: "ended" });
check("G7 ended text, no buttons", e.includes("This game has ended.") && !e.includes("<button"));

// G8 html source
const html = fs.readFileSync(path.resolve("wrapped_who/static/guest.html"), "utf8");
check("G8 no rc-button", !html.includes("rc-button.js"));
check("G8 relative links", /src="guest\.js"/.test(html) && /href="style\.css"/.test(html));
check("G8 title", html.includes("<title>Guess Who?</title>"));
check("G8 no inline script or handlers", !/<script(?![^>]*\bsrc=)/.test(html) && !/ on\w+=/.test(html));


// L: lifecycle, with a fake fetch, fake timers and a counting #app element.
function boot() {
  const app = { _h: "", sets: 0, get innerHTML() { return this._h; }, set innerHTML(x) { this._h = x; this.sets++; } };
  const calls = [];
  const timers = [];
  const timeouts = [];
  const listeners = {};
  const lc = {
    document: { getElementById: (id) => (id === "app" ? app : null),
      addEventListener(type, f) { (listeners[type] ||= []).push(f); },
      visibilityState: "visible", activeElement: null },
    window: { addEventListener() {} },
    // Never settles on its own (a reply() settles it), and ignores the abort signal.
    fetch: (url, opts) => new Promise((resolve) => calls.push({ url, opts, resolve })),
    setInterval: (f) => { timers.push(f); return timers.length; },
    clearInterval: (id) => { if (id) timers[id - 1] = null; },
    setTimeout: (f, ms) => { timeouts.push({ f, ms, live: true }); return timeouts.length; },
    clearTimeout: (id) => { if (id) timeouts[id - 1].live = false; },
    AbortController, console,
  };
  vm.createContext(lc);
  vm.runInContext(src, lc);
  // Fire every pending timeout of `ms` (the clock reaching it).
  const fire = (ms) => { for (const t of timeouts) if (t.live && t.ms === ms) { t.live = false; t.f(); } };
  return { lc, app, calls, timers, timeouts, fire, listeners };
}
const reply = (c, status, body) => c.resolve({ ok: status < 300, status, json: async () => {
  if (body === undefined) throw new Error("empty body"); return body; } });
const tick = () => new Promise((r) => setImmediate(r));
const viewA = { ...round, my_guess: null };

{ // 404 ends the game and stops polling
  const t = boot();
  const p = vm.runInContext("poll()", t.lc);
  reply(t.calls[0], 404); await p;
  check("L1 404 renders ended", t.app.innerHTML.includes("This game has ended."));
  vm.runInContext("poll()", t.lc); await tick();
  check("L1 no more fetches after ended", t.calls.length === 1);
}
{ // 429 on a poll: no ended state, polling continues, no toast
  const t = boot();
  const p0 = vm.runInContext("poll()", t.lc); reply(t.calls[0], 200, viewA); await p0;
  const p = vm.runInContext("poll()", t.lc);
  reply(t.calls[1], 429); await p;
  check("L2 429 poll keeps the view, no ended, no toast",
    t.app.innerHTML.includes("Round 7") && !t.app.innerHTML.includes("ended") && !t.app.innerHTML.includes("Too busy"));
  const p2 = vm.runInContext("poll()", t.lc); await tick();
  check("L2 polling continues", t.calls.length === 3); reply(t.calls[2], 429); await p2;
}
{ // a 429 on a guess shows a toast
  const t = boot();
  const p0 = vm.runInContext("poll()", t.lc); reply(t.calls[0], 200, viewA); await p0;
  const g = vm.runInContext('actions.guess({dataset:{pick:"o"}})', t.lc); await tick();
  reply(t.calls[1], 429); await g;
  check("L3 429 on guess toasts", t.app.innerHTML.includes("Too busy"));
  check("L3 guess posts round and pick", JSON.parse(t.calls[1].opts.body).round === 7);
}
{ // an older poll response does not overwrite a newer view; one poll at a time
  const t = boot();
  const p0 = vm.runInContext("poll()", t.lc);
  const p1 = vm.runInContext("poll()", t.lc); await tick();
  check("L4 one poll in flight", t.calls.length === 1);
  const g = vm.runInContext('(view = ' + JSON.stringify(viewA) + ', actions.guess({dataset:{pick:"o"}}))', t.lc); await tick();
  reply(t.calls[1], 200, { ...viewA, my_guess: "o" }); await g;
  reply(t.calls[0], 200, viewA); await p0; await p1;
  check("L4 stale poll dropped", t.app.innerHTML.includes("Your guess: Ola"));
}
{ // unchanged view: innerHTML not reassigned; first-load failure message; toast clears on round change
  const t = boot();
  const p0 = vm.runInContext("poll()", t.lc); t.calls[0].resolve(Promise.reject(new Error("net"))); await p0;
  check("L5 first-load failure message", t.app.innerHTML.includes("Can&#39;t reach") || t.app.innerHTML.includes("Can't reach"));
  const p1 = vm.runInContext("poll()", t.lc); reply(t.calls[1], 200, viewA); await p1;
  check("L5 message gone once a view arrives", !t.app.innerHTML.includes("reach the game") && t.app.innerHTML.includes("Round 7"));
  const n = t.app.sets;
  const p2 = vm.runInContext("poll()", t.lc); reply(t.calls[2], 200, { ...viewA }); await p2;
  check("L5 unchanged view not re-rendered", t.app.sets === n);
  vm.runInContext('toast = "old"', t.lc);
  const p3 = vm.runInContext("poll()", t.lc); reply(t.calls[3], 200, { ...viewA, round: 8 }); await p3;
  check("L5 toast clears on round change", !t.app.innerHTML.includes("old") && t.app.innerHTML.includes("Round 8"));
}

{ // T: a fetch that never answers is given up after ~8 s, as a network error
  const t = boot();
  const p0 = vm.runInContext("poll()", t.lc); reply(t.calls[0], 200, viewA); await p0;
  const g = vm.runInContext('actions.guess({dataset:{pick:"o"}})', t.lc); await tick();
  check("T1 a hung guess keeps the buttons disabled meanwhile",
    vm.runInContext("busy", t.lc) === true && /data-action="guess"[^>]*disabled/.test(t.app.innerHTML));
  const pending = t.timeouts.filter((x) => x.live).map((x) => x.ms);
  check("T1 the request has a timeout of about 8 s", pending.length === 1 && pending[0] >= 5000 && pending[0] <= 10000);
  check("T1 the fetch carries an abort signal", !!(t.calls[1].opts && t.calls[1].opts.signal));
  t.fire(pending[0]); await g; await tick();
  check("T1 after the timeout: not busy, network error, buttons usable",
    vm.runInContext("busy", t.lc) === false && t.app.innerHTML.includes("network error")
    && !/data-action="guess"[^>]*disabled/.test(t.app.innerHTML));
  check("T1 the fetch was aborted", t.calls[1].opts.signal.aborted === true);
  const p1 = vm.runInContext("poll()", t.lc); await tick();
  check("T2 a hung poll holds the next one off meanwhile",
    vm.runInContext("inflight", t.lc) === true && (vm.runInContext("poll()", t.lc), t.calls.length === 3));
  t.fire(8000); await p1; await tick();
  check("T2 after the timeout the poll is free again and the view stays",
    vm.runInContext("inflight", t.lc) === false && t.app.innerHTML.includes("Round 7")
    && !t.app.innerHTML.includes("ended"));
  const p2 = vm.runInContext("poll()", t.lc); await tick();
  check("T2 the next poll goes out", t.calls.length === 4);
  reply(t.calls[3], 200, viewA); await p2;
  check("T3 an answered request clears its timer", t.timeouts.every((x) => !x.live));
}

{ // Enter (the phone keyboard's Go) in the name box joins with that name
  const t = boot();
  const keys = t.listeners.keydown;
  t.lc.document.getElementById = (id) => (id === "new-name" ? { value: " Ola " } : id === "app" ? t.app : null);
  keys[0]({ key: "Enter", target: { id: "new-name" }, preventDefault() {} }); await tick();
  check("K1 Enter in the name box posts a join", t.calls.length === 1 && t.calls[0].url === "api/join"
    && JSON.parse(t.calls[0].opts.body).new_name === "Ola");
  keys[0]({ key: "Enter", target: { id: "other" } }); await tick();
  check("K1 Enter elsewhere does nothing", t.calls.length === 1);
}

{ // between rounds: a Scores heading and every player's points
  const many = { ...reveal, scores: Array.from({ length: 7 }, (_, i) => ({ id: `p${i}`, name: `P${i}`, points: 7 - i })) };
  const h = guestHtml(many);
  check("S1 reveal: Scores heading and all seven players", h.includes(">Scores<") && (h.match(/<li>P\d/g) || []).length === 7);
}

{ // before the game: the phone brings its own songs as a playlist link
  const base = { ...round, phase: "lobby", my_guess: null };
  const none = guestHtml({ ...base, songs: 0 });
  check("L1 no songs yet: the paste box and Add my songs", none.includes('id="song-link"')
    && none.includes('data-action="set-songs"') && none.includes("Add my songs"));
  const some = guestHtml({ ...base, songs: 100 });
  check("L1 with songs: the count and Change, no box", some.includes("You have 100 songs")
    && some.includes('data-action="change-songs"') && !some.includes('id="song-link"'));
  const locked = guestHtml({ ...base, songs: 10, songs_locked: true });
  check("L1 a list the host added: no Change", !locked.includes("change-songs") && locked.includes("The host added them"));
  check("L1 Change opens the box", guestHtml({ ...base, songs: 100 }, { changing: true }).includes('id="song-link"'));
  check("L1 no songs field (game running): no songs card", !guestHtml(base).includes("Your songs"));
  check("L1 never in a round", !guestHtml({ ...round, songs: 0 }).includes("song-link"));
  const t = boot();
  const keys = t.listeners.keydown;
  t.lc.document.getElementById = (id) => (id === "song-link" ? { value: " https://open.spotify.com/playlist/x " } : id === "app" ? t.app : null);
  keys[0]({ key: "Enter", target: { id: "song-link" }, preventDefault() {} }); await tick();
  check("L2 Enter in the link box posts the link", t.calls.length === 1 && t.calls[0].url === "api/songs"
    && JSON.parse(t.calls[0].opts.body).link === "https://open.spotify.com/playlist/x");
}

console.log(failures ? `${failures} failing` : "all checks passed");
process.exit(failures ? 1 : 0);

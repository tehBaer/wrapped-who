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
check("G4 top scores", v.indexOf("Kari") < v.indexOf("Anna") && v.includes("3"));
check("G4 missing song does not throw", typeof guestHtml({ ...reveal, song: null }) === "string");
check("G4 two owners", guestHtml({ ...reveal, owners: ["Ola", "Per"] }).includes("It was Ola and Per"));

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

console.log(failures ? `${failures} failing` : "all checks passed");
process.exit(failures ? 1 : 0);

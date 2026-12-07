# Guess Who? — guests on their own phones, and scoring

*2026-12-07. Agreed in chat with Bjørn, step by step. Builds on
`2026-09-02-wrapped-who-design.md` (the game as it is) and the paste flow
from `2026-09-03-copylist-handoff.md`.*

## Why

The game is no longer for one cabin trip. Bjørn wants to play it again with
friends in the same room, at home and away. Today only he can touch the app:
it is reachable on his tailnet only, and the room just shouts. He wants
guests to take part from their own phones and to keep score, and he still
wants the old way, everyone looking at one screen, as a choice.

## What is decided (Bjørn's calls)

- **The host collects the songs, as today.** Friends send links or titles;
  he pastes them under their name ("Add a friend"), or they add to the
  shared playlist and he taps Read. Pasting a friend creates their player.
- **Two modes, chosen per game:**
  1. **One screen.** Everyone looks at the host's phone (or a TV), agrees on
     one name, and the host taps it. Then the answer shows.
  2. **Own phones.** Each guest opens a link on their own phone, picks who
     they are, and taps their guess for each song.
- **Points in own-phones mode:** one point for a right guess. **When the
  song is your own, your guess does not count** (no point, no miss). Only
  guesses on other people's songs score.
- **Played in the same room, at home and away.** So guests reach the game
  over the internet.
- **Approach A for reaching it:** only a small guest page goes online. The
  host's page, Spotify sign-in and everything else stay tailnet-only. The
  guest link works only while a game is running.

## Calls Claude made (Bjørn can overrule)

- **One-screen mode keeps a group score**, "14 of 20 right". The host taps
  the agreed name; that tap is the reveal. No per-person score in this mode.
- **The host is a player too** in own-phones mode. His phone stays the
  remote (plays, Reveal, Next, Skip, Pause) and also shows the guess
  buttons once he has picked who he is. Same rules as the guests.
- **Guesses can be changed until Reveal**, then they lock. No timer.
- **A song in two people's lists** (one round, two owners): a guess for
  either owner is right; neither owner scores on that round.
- **The owner's phone looks exactly like everyone else's** (Bjørn's call,
  2026-12-07). On their own song they see the same guess buttons and tap a
  name like everyone else, so nobody glancing at their phone can tell. That
  guess is simply ignored in the score. It counts in "5 of 7 have
  guessed", and nothing on any screen differs before Reveal: no hint, no
  missing buttons, no different wording or timing. After Reveal their line
  in the results reads "their song" instead of right or wrong.
- **You can't guess yourself**: your own name is not among your buttons.
- **Someone without songs can still play**: on the join screen, "I'm not on
  the list" lets them type a name. They become a player with no songs, who
  can score but is never the answer.
- **One phone per name.** The first phone to pick a name holds it (a cookie
  on that phone). The host can free a name from his roster if someone
  switches phones.
- **A waiting step before the first song.** In own-phones mode, Start game
  does not play straight away (today it does). Choosing "Own phones" opens
  a lobby: the QR code, a Copy/Share link, and the names as people join.
  When the room is in, the host taps **Play** and round 1 starts. Late
  joiners can still come in at any round.
- **The guest link ends by itself**: at New game, when the host switches
  to one-screen, and after 3 hours with no activity from anyone (a host or
  guest request). Then every guest request gets 404, and the host page says
  the link has ended and offers a new one. So a link left behind after a
  party does not stay live for days.
- **The host page checks for updates by itself** every 2 seconds, but only
  in the lobby and during own-phones rounds, so "5 of 7 have guessed" and
  new joiners show up live. It reads only the app's own state, never
  Spotify. The repo rule "do not add polling" was about the Spotify budget;
  reword it in CLAUDE.md to "never poll Spotify".
- **Scores show after every reveal** on all phones (a short top list), and
  in full on the Done screen.
- **Play again** keeps the joined players and resets the score. **New game**
  ends the guest link.

## What it looks like

Host, own-phones mode, a round:

```
Round 7 of 58            5 of 7 have guessed
            ?
          1:12
 Who is it?  [Anna] [Ola] [Kari] [Per] …
        [ Reveal ]
     [Skip]   [Pause]
```

Guest phone, a round:

```
Guess Who?                         you: Kari
Round 7
 [Anna]  [Ola]  [Per]  [Bjørn] …
 Your guess: Ola  (tap another to change)
```

After Reveal (all phones): cover, title, "It was Ola", who got it right,
and the top of the score list. Guests wait for the host's Next.

One-screen mode, a round: the name buttons are on the host's screen. One
tap shows the answer and "Right!" or "It was Ola", and the group score.

## How it is built

Follows the existing app and sortify's public-route pattern.

- **A second socket in the same process**, `127.0.0.1:8806`
  (`WRAPPED_WHO_GUEST_PORT`), like sortify's `SORTIFY_PUBLIC_PORT`. The port
  a request arrived on (`scope["server"]`) decides what it may reach, never
  a header. On 8806 only the guest routes exist; every host route answers
  404 there. Same process, so guests and host share one game and one lock.
- **Online through the existing Funnel port 8443**, a path mount next to
  `/tur`: `https://mbp.tail916fc5.ts.net:8443/guess` → `127.0.0.1:8806`.
  Funnel allows only 443, 8443 and 10000, and all three are taken, so a
  path on 8443 is the way in. Tailscale strips the mount prefix (turflukt's
  `public.py` behind `/tur` relies on this), so the app on 8806 sees
  `/<key>/…`, and the page must build its links with the `/guess` prefix
  itself. Port 8806 was free on 2026-12-07.
- **Port 8806 is reserved** from then on, as sortify's 8801 is: whatever
  listens there is on the internet. Write that into the repo's CLAUDE.md.
- **The guest link carries a game key**: 128 random bits
  (`secrets.token_urlsafe`), made when an own-phones game starts and thrown
  away at New game (and when the host switches the game to one-screen). Any
  guest request without the live key gets 404. So between games the online
  page answers nothing.
- **Guest routes** (all on 8806, all need the key, none calls Spotify):
  Paths below are as the visitor sees them; the app sees them without
  `/guess`.
  - `GET /guess/<key>`: the guest page (own small static page, without the
    shared Claude button, as on sortify's public pages).
  - `GET /guess/<key>/api/state`: the round number, whether it is revealed,
    the names to pick from, your own guess, the score list after a reveal,
    and the song only after a reveal. Never the answer before it.
  - `POST /guess/<key>/api/join` `{name}` or `{new_name}`: claim a name;
    sets a per-phone cookie (random, HttpOnly, Secure, SameSite=Strict,
    `Path=/guess`, a name of its own such as `gw_guest`). Browsers don't
    separate cookies by port, so without the path it would also go to
    sortify, turflukt and the host page on the same address.
  - `POST /guess/<key>/api/guess` `{round, pick}`: record or change the
    guess for the current round; refused after Reveal or for an old round.
- **Guest phones poll** `api/state` every 2 seconds while the page is in
  front. Zero Spotify calls, so the Spotify budget is untouched.
- **Limits on the public socket**: request bodies capped (1 KB), names
  trimmed to 40 characters and escaped on every page, at most 20 joined
  phones per game, a simple per-address request rate cap. Funnel passes the
  visitor's address in a header; use it only for the rate cap, never for
  access.
- **Game state** grows in `game.json`: `mode` ("one_screen" or
  "own_phones"), `guest_key`, `devices` (cookie → player id), and per round
  `guesses` (player id → picked player id) and, in one-screen mode,
  `group_pick`. Scores are worked out from the rounds, not stored, so a
  rule change re-scores old rounds the same way.
- **A lock around read-modify-write of the game.** Routes run in a thread
  pool; with guests guessing while the host taps Next, two writers would
  otherwise lose each other's changes.
- **Read playlist keeps players it didn't find there.** Today Read keeps
  only people who added to the shared playlist, which would drop pasted
  friends and anyone who joined with "I'm not on the list", and cut their
  phone off from their player. Read must replace only the playlist adders'
  songs and leave the others alone.
- **Scoring is pure logic in `game.py`**, tested like the rest: right guess
  = 1; owners of the round and skipped rounds don't count.
- **Host page**: a mode choice before Start game; the QR code and link in
  own-phones mode; "n of m have guessed"; the name buttons; scores on
  reveal and Done. QR code drawn on the server with a small pure-Python
  library in the venv (builder picks; `segno` has no dependencies).
- **The online switch needs Bjørn's yes** before `tailscale serve
  --https=8443 --set-path=/guess …` is run, per the security heads-up rule,
  and the decision is logged.

## Not doing

- No accounts or passwords for guests. The game key in the link is the
  only gate, and it dies with the game.
- No playing from guests' phones: the music plays only on the host's
  Spotify.
- No reading friends' own playlists (the copier stays unwired here).
- No live push (websockets); polling is enough for a room.
- No history of past games or all-time scores.

## Would make it a failure

- Anything on the public socket that can start playback, read Spotify, or
  reach the host's setup, even with a valid key.
- A guest phone that can see the answer before Reveal.
- The owner earning or losing points on their own song.
- Any difference before Reveal, on any phone or on the host's screen, that
  shows whose song it is: the owner's screen, the guessed-count, the order
  or set of buttons.
- The page answering anything between games, or a link that stays live
  long after the party.

## Left to the builder

- Exact page layout and styling (match the host page and its 56px touch
  targets), how the host frees a name, how the score list is laid out,
  the rate cap numbers, the QR library.
- Tests: the existing pytest and UI harness pattern, with a guest-page
  harness alongside; nothing in the tests calls Spotify or Tailscale.

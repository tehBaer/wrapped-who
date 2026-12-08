# Guess Who?

(The repo and the service are still called `wrapped-who`.)

Guess whose Spotify Wrapped song is playing. A room of friends, on one
screen or on their own phones.

1. **Sign in** once with your Spotify app's Client ID (the login card shows
   the redirect URI to register).
2. **Create shared playlist** — the app makes a collaborative playlist you
   own. Copy the link to your friends; each adds their Wrapped top songs.
3. **Read playlist** — the roster fills in, grouped by who added what.
   Rename anyone whose Spotify name is cryptic.
   Or skip the shared playlist: **Add a friend** with the link of any
   public playlist — their own Your Top Songs 2026, straight from Share →
   Copy link — and the whole list (up to 100) is kept. The app reads
   Spotify's public player page for it, which costs no API calls; covers
   come from one lookup per 50 songs. If that page can't be read (a private
   playlist, or Spotify changed the page), your own playlists still work
   the old way, so duplicating theirs into your account is the fallback.
   Song links or titles, one per line, work too.
4. **Which songs** (on the Start card and in the lobby): a slider with two
   handles picks the stretch of every list that plays — songs 1 to 10 by
   default, or say the 5th to the 15th. Then **play all of them**, or **some
   of them at random** (pick how many from each list). A song that is in two
   people's lists belongs to both. Pasted titles are only searched up to the
   end of the stretch.
5. **Start game** — pick a mode:
   - **One screen**: a song plays on your active Spotify device. Everyone
     looks at your phone (or a TV), agrees on a name, and you tap it. The
     tap shows the answer: "Right!" or "It was …", and a group score
     ("14 of 20 right"). Then **Next**.
   - **Own phones**: a lobby opens first, with a QR code and a link (Copy /
     Share). Guests open it on their own phones, pick their name (or "I'm
     not on the list" and type one), and wait. Before you tap Play, each phone can also bring its own
     songs: **Your songs** takes the link to their playlist (Your Top Songs
     2026 → Share → Copy link), and your roster shows them "added from a
     phone". Tap your own name under
     "I am:" to play from your phone too. When the room is in, tap **Play**
     (or **Back** to the setup; the link and the joined phones stay).
     Each round, everyone taps a guess on their own phone ("5 of 7 have
     guessed" shows live); you **Reveal**, everyone sees who it was, who got
     it right and the top scores, then **Next**.

### Own phones: the rules

- One point per right guess. Everyone's buttons show every name with songs,
  their own too. A guess on your own song never counts, so guess anything —
  your phone looks the same as everyone's and nobody can tell it's yours.
- One phone per name. If someone switches phones, tap **Free** next to
  their name in the lobby, the roster, or under **Guests** during the game,
  and they join again.
- Late joiners can come in at any round: **Guests** on the round and reveal
  screens shows the QR code and the link again.
- The guest link works only while the game runs: it ends at **New game**,
  when you switch to one screen, after 3 hours with nobody using it, and
  in any case 12 hours after it was made.
  The host page then says so and offers **New link**.
- **Play again** keeps the players and resets the scores.
- **Restart** (under each round; tap twice) throws the run away: scores
  gone, back to the lobby with the phones still joined, music paused. On
  the end screen, **Back to the lobby** does the same in one tap.
- When everyone has guessed, the host page says so in green. **Auto**
  (under each round, remembered on that phone) then taps Reveal for you and
  Next 10 seconds later. It runs on the host's open page, so keep it open.
- **Free all names** (in the lobby and under **Guests**) sends every phone
  back to "Who are you?", so everyone picks again.
- **Your songs** on a phone works only before Play, only for the name
  that phone holds, and never over a list you added (a phone can't replace
  a friend's real songs by claiming their name). 3 links a minute per name,
  10 per internet address, 60 an hour for the whole game. The phone never makes Spotify calls; covers for its songs are
  looked up when you tap Play (one call per 50 songs that will play).

## Run

- `systemctl --user restart wrapped-who` — bound to `127.0.0.1:8805`, reached
  over Tailscale at `https://mbp.tail916fc5.ts.net:10805`.
- The guest page listens on `127.0.0.1:8806` and is online through the
  Tailscale Funnel mount `https://mbp.tail916fc5.ts.net:8443/guess`. Only
  that small page is public; the host page stays tailnet-only.
- Tests: `.venv/bin/pytest -q`, `node tests/ui_harness.mjs` and
  `node tests/guest_harness.mjs`. Zero Spotify calls in any of them.

## Budget

Roughly 4 + N calls to set a game up (N friends, first read only) and three
calls per round: Spotify always has the next two songs queued, and Next reads
the queue, skips to the next song and queues one more. A 45-song game spends
about 140 of the day's 300. Guards: 300/day, 12 per minute, shared account cooldowns.
See `CLAUDE.md`.

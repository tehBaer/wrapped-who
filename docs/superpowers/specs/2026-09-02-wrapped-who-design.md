# wrapped-who — design

*2026-09-02. Approved in chat before this file was written.*

A party game for one phone. Friends hand over their Spotify Wrapped top-10
playlists; the game plays the pooled songs in random order through the host's
Spotify; everyone shouts whose song it is; the host taps Reveal. No scoring,
no accounts, no second screen.

## Decisions taken (and why)

| Question | Decision | Rejected |
| --- | --- | --- |
| How the song plays | The game starts it via the Web API on the host's active Spotify device | Deep-linking into the Spotify app (zero calls, but a round trip out of the game per song); Web Playback SDK (Premium, desktop browser, fragile on a phone) |
| Getting the lists in | One Spotify playlist link per friend; the first 10 tracks are read | Text paste (needs a search call per line and mismatches) |
| Screens | One host phone, guesses are shouted | Room codes and per-player phones (needs shared state and everyone on the tailnet) |
| Resolution | Reveal only, no points | Host ticks who was right; first-correct-wins |
| Clip length | Plays until the host taps Reveal | Fixed clip then pause; random seek |
| Where it lives | Its own service on the box, tailnet only | A view inside sortify (wrong tool, one budget in one process) |
| Host's list | In the pool like any friend's | Host only runs the game |
| Stack | Standalone Python service, sortify's shape, playlistener's client | A page in spotify-autoqueuer (spends from the one client ID that has never been penalised); a serverless page on the phone (no shared ledger) |

## Shape

- Path `~/kode/spotify/wrapped-who`. Python 3.11, FastAPI, uvicorn, httpx.
  One static page (`static/index.html`, `app.js`, `style.css`), no build step.
- `wrapped_who/` package: `app.py` (routes), `spotify.py` (client),
  `store.py` (JSON files under `data/`), `game.py` (pure game logic),
  `account_ledger.py` → symlink to `../../spotify-ledger/account_ledger.py`.
- systemd user unit `wrapped-who.service`, `ExecStart` the venv console
  script, bound to `127.0.0.1:8805`. `tailscale serve` on
  `https://mbp.tail916fc5.ts.net:10805` (tailnet only, no Funnel). Both ports
  were free on 2026-09-02.
- Own Spotify app in the developer dashboard (own client ID). Redirect URI
  `https://mbp.tail916fc5.ts.net:10805/auth/callback`, overridable with
  `WRAPPED_WHO_REDIRECT_URI`. Scopes: `playlist-read-private`,
  `playlist-read-collaborative`, `user-read-playback-state`,
  `user-modify-playback-state`.

## Spotify client (`spotify.py`)

A copy of playlistener's minimal client, not sortify's. PKCE login, tokens in
`data/tokens.json` (0600), refresh under a lock, cooldown persisted in the
tokens file and read from disk on every check so a restart never forgets one.

Guards, all local and all below the band where client IDs have tripped
(650–800/day):

| Guard | Value | Note |
| --- | --- | --- |
| `DAILY_CAP` | 300 | per-app cap passed to `AccountLedger.spend` |
| `WINDOW_CAP` | 12 / 60 s | rolling window, sleeps to comply |
| `QUIET_AFTER_COOLDOWN` | 6 h | no call at all this soon after any cooldown |
| Background calls | none | the app has no scheduled or proactive work |

`ACCOUNT_DAILY_CAP` in the ledger is 8000; per-app caps summed to 7180 before
this app and 7480 with it. The ledger's own test asserts that relationship —
the plan must run it after adding this app to the sum.

`classify_429` from the ledger splits rate limits (retry once after
`Retry-After` if ≤ 60 s) from quota trips (record the cooldown in the ledger,
stop). A cooldown recorded by any sibling app blocks every call here too.

Endpoints known to the client, and nothing else:

| Call | When | Cost |
| --- | --- | --- |
| `GET /playlists/{id}/items?limit=10` | adding a player | 1 per player |
| `GET /me/player/devices` | Start game, and Retry after a 404 | 1 |
| `PUT /me/player/play` `{uris:[one], device_id?}` | each round begins, Skip, Retry | 1 per round |
| `PUT /me/player/pause` | Done screen, or Pause during a round | 1 |
| `GET /me/player` | only behind an explicit "what is playing?" tap | 1 per tap |

Never polled. The round timer is the phone's clock from the moment the play
call returned 2xx/204.

## Data (`store.py`, `data/`)

| File | Holds | Lifetime |
| --- | --- | --- |
| `config.json` | `client_id` | hand-set once |
| `tokens.json` | access/refresh tokens, `scope`, `cooldown_until` | credential, 0600 |
| `usage.json` | `{day, count}` local ledger | must survive everything |
| `game.json` | the one current game | until New game |

All writes atomic (temp file + rename), the playlistener way. Tests get an
isolated `data/` via an env override set in `conftest.py` **before** the
package is imported, because binding the store to the live dir at import time
is how sortify's live data got clobbered once.

`game.json`:

```json
{
  "players": [
    {"name": "Bjørn", "playlist_id": "…",
     "tracks": [{"id": "…", "title": "…", "artists": ["…"], "cover": "https://…", "duration_ms": 0}]}
  ],
  "rounds": [{"track_id": "…", "owners": ["Bjørn", "Anna"]}],
  "cursor": 0,
  "revealed": false,
  "device_id": null,
  "started_at": null
}
```

Rounds are built once at Start game: distinct track ids across all players,
owners collected per id, order shuffled with `random.SystemRandom`. A song in
two lists is one round with two owners. "Play again" rebuilds `rounds` from
the same players (zero calls). Adding a player whose name already exists
replaces that player's tracks.

## Game logic (`game.py`, pure functions, no I/O)

- `parse_playlist_ref(text) -> id` — accepts `open.spotify.com/playlist/<id>`
  with or without query string, `spotify:playlist:<id>`, or a bare 22-char id.
  Anything else raises with a message the UI shows verbatim.
- `build_rounds(players, rng) -> list[round]` — dedupe, owners, shuffle.
- `advance(game) -> game`, `reveal(game) -> game`, `skip(game) -> game` —
  cursor moves; `skip` marks the round `skipped: true` so Done lists it under
  "not played".
- `is_done(game)`.

## Routes (`app.py`)

| Route | Does | Spotify calls |
| --- | --- | --- |
| `GET /` | the page | 0 |
| `GET /api/state` | auth status, cooldown banner text, budget spent, whole game | 0 |
| `POST /api/auth/start` `{client_id}` → `{url}`; `GET /auth/callback` | PKCE | token endpoint only |
| `POST /api/players` `{name, playlist}` | validate, fetch first 10, save | 1 |
| `DELETE /api/players/{name}` | remove | 0 |
| `POST /api/game/start` | build rounds, pick device, play round 0 | 2 |
| `POST /api/game/reveal` | set revealed | 0 |
| `POST /api/game/next` | advance, play | 1 |
| `POST /api/game/skip` | mark skipped, advance, play | 1 |
| `POST /api/game/retry` | devices, then play current round | 2 |
| `POST /api/game/pause` | pause | 1 |
| `POST /api/game/again` | reshuffle same players, play round 0 | 1 (+1 if no device cached) |
| `POST /api/game/new` | wipe `game.json` | 0 |
| `GET /api/player/now` | currently playing, explicit tap only | 1 |

Device choice at Start: the first device with `is_active`, else the first
device at all, else `null` (the play call then goes without `device_id` and
Spotify picks). A 404 "no active device" from the play call comes back as
`{error: "no_device"}` and the UI shows the Retry instructions; nothing is
retried automatically.

Every response that touched Spotify carries `budget: {spent, cap}` so the page
can show it in the footer. A cooldown makes every playback route answer 429
with the banner text; roster edits, Reveal, and New game keep working.

## Screens (`static/`, phone first)

1. **Setup** — name, playlist link, Add. Roster below: name, `10 songs`,
   remove. Import errors inline under the form. **Start game** enabled at two
   or more players. A one-time login card sits above this until authorised.
2. **Round** — "Round 7 of 58", a large question mark, `m:ss` since play
   started, one full-width **Reveal**. Small row: Skip · Pause.
3. **Reveal** — cover, title, artists, the owner's name as the largest text on
   the screen (two names stacked when shared), one full-width **Next**.
   Next starts the following song before the screen changes; a spinner on the
   button covers the round trip.
4. **Done** — songs grouped by owner, skipped ones under "not played",
   **Play again** (same players) and **New game**.

Persistent: a footer with `calls today 42 / 300`, and a red banner when the
account is in cooldown or the quiet period, with time remaining. No emoji in
the UI; stroke-style SVG icons if any icon is needed at all.

Every user action posts, gets the whole game back, and re-renders from it.
No client-side timers except the visible stopwatch. No polling of anything.

## Errors

| Case | Behaviour |
| --- | --- |
| Not logged in | login card, nothing else enabled |
| Playlist private / not found / not a playlist | inline message from the API error, player not added |
| Playlist has fewer than 10 tracks | added with what it has; the roster says `4 songs` |
| Playlist empty | refused with a message |
| No active device (404) | Retry card: "Open Spotify on the speaker phone, play anything, tap Retry" |
| Premium required (403 on play) | message names the cause; the round can still be Revealed and Skipped |
| Rate 429 | one wait-and-retry inside the client if `Retry-After ≤ 60 s` |
| Quota 429 | cooldown recorded in the shared ledger, banner, playback routes refuse |
| Token refresh fails | login card returns, game file untouched |

## Testing

- `pytest -q`, zero live calls. A fake HTTP layer records requests and
  serves canned playlist/device/play responses.
- `game.py`: link parsing (four forms, three rejections), dedupe with shared
  owners, shuffle uses the injected RNG, advance/reveal/skip/done, replay
  keeps players and reshuffles.
- `spotify.py`: window cap sleeps, daily cap refuses, cooldown from the
  ledger blocks, rate vs quota 429 handling, no call when in quiet period.
- `app.py`: add/remove/replace players, start picks the active device, 404
  maps to `no_device` and no retry happens, cooldown makes playback 429 while
  reveal still works, resume from a mid-game `game.json` after restart.
- A short stub-DOM harness (`tests/ui_harness.mjs`, like sortify's) for the
  state machine: which screen renders for which game state, Next disabled
  while a request is in flight.
- The ledger's own test (`spotify-ledger/test_account_ledger.py`) is re-run
  after the app-cap sum is updated.

## Out of scope for v1

Scoring, multiple phones, text import, fixed-length clips, random seek, more
than one saved game, playlist folders, anything scheduled or background.

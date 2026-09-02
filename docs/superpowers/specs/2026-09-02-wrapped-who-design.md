# wrapped-who — design

*2026-09-02. Approved in chat before this file was written; revised the same
day after the Development Mode playlist wall surfaced (see "Getting the
lists in").*

A party game for one phone. The app creates one shared playlist; friends add
their Spotify Wrapped top-10 songs to it before the party; the game plays the
pooled songs in random order through the host's Spotify; everyone shouts
whose song it is; the host taps Reveal. No scoring, no accounts, no second
screen.

## Decisions taken (and why)

| Question | Decision | Rejected |
| --- | --- | --- |
| How the song plays | The game starts it via the Web API on the host's active Spotify device | Deep-linking into the Spotify app (zero calls, but a round trip out of the game per song); Web Playback SDK (Premium, desktop browser, fragile on a phone) |
| Getting the lists in | The app creates one collaborative playlist the host owns; friends add their songs; the game groups tracks by who added them | Per-friend playlist links (**does not work**: a Development Mode app gets 403 on the items of any playlist owned by someone else, measured 2026-08-16 by playlistener, and Wrapped's own lists are Spotify-owned algorithmic playlists, closed to dev-mode apps since late 2024); text paste plus search (10 calls per friend, mismatches) |
| Screens | One host phone, guesses are shouted | Room codes and per-player phones (needs shared state and everyone on the tailnet) |
| Resolution | Reveal only, no points | Host ticks who was right; first-correct-wins |
| Clip length | Plays until the host taps Reveal | Fixed clip then pause; random seek |
| Where it lives | Its own service on the box, tailnet only | A view inside sortify (wrong tool, one budget in one process) |
| Host's list | In the pool like any friend's: the host adds their own songs to the shared playlist too | Host only runs the game |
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
  `playlist-read-collaborative`, `playlist-modify-private`,
  `user-read-playback-state`, `user-modify-playback-state`.

## Spotify client (`spotify.py`)

A copy of playlistener's minimal client, not sortify's, with `httpx` in place
of urllib because the app is a long-lived server with a venv anyway. PKCE
login, tokens in `data/tokens.json` (0600), refresh under a lock, cooldown
persisted in the tokens file and read from disk on every check so a restart
never forgets one.

Guards, all local and all below the band where client IDs have tripped
(650–800/day):

| Guard | Value | Note |
| --- | --- | --- |
| `DAILY_CAP` | 300 | per-app cap passed to `AccountLedger.spend` |
| `WINDOW_CAP` | 12 / 60 s | rolling window, sleeps to comply |
| `MIN_CALL_SPACING` | 0.3 s | between consecutive calls |
| `QUIET_AFTER_COOLDOWN` | 6 h | no call at all this soon after any cooldown |
| Background calls | none | the app has no scheduled or proactive work |

`ACCOUNT_DAILY_CAP` in the ledger is 8000; per-app caps summed to 7180 before
this app and 7480 with it. The ledger README lists the per-app caps — the
plan updates that table.

`classify_429` from the ledger splits rate limits (retry once after
`Retry-After` if ≤ 60 s) from quota trips (record the cooldown in the ledger,
stop). A cooldown recorded by any sibling app blocks every call here too.

Endpoints known to the client, and nothing else:

| Call | When | Cost |
| --- | --- | --- |
| `GET /me` | first login only, to learn the host's user id | 1, cached in tokens |
| `POST /me/playlists` `{name, public:false, collaborative:true, description}` | Create party playlist | 1 |
| `GET /playlists/{id}` `fields=id,name,collaborative,public` | right after create, to read `collaborative` back | 1 |
| `PUT /playlists/{id}` `{collaborative:true, public:false}` | only if the create did not honour the flag | 0 or 1 |
| `GET /playlists/{id}/items?limit=100&fields=…` | Read playlist (paged; 100 per page) | 1 per 100 songs |
| `GET /users/{id}` `fields=display_name` | once per new adder id at Read time | 1 per friend, first read only |
| `GET /me/player/devices` | Start game, and Retry after a 404 | 1 |
| `PUT /me/player/play` `{uris:[one], device_id?}` | each round begins, Skip, Retry | 1 per round |
| `PUT /me/player/pause` | Done screen, or Pause during a round | 1 |
| `GET /me/player` | only behind an explicit "what is playing?" tap | 1 per tap |

Item fields requested: `items(added_by(id),is_local,item(id,uri,name,duration_ms,artists(name),album(images))),next`.
`added_by.id` is populated for other users on a playlist this account owns —
spotify-backup's crawl of the live library holds ids like `freezer1002`
against 80 items, so the grouping data is there without a probe.

Whether the create honours `collaborative:true` is unverified (sortify found
the same for `public`); the read-back plus conditional PUT settles it without
a probe, and the first real creation logs the answer. `GET /users/{id}` may
be withheld by Development Mode for other users — a non-200 falls back to
the id as the display name, which the host can rename in the roster. A
game's setup therefore costs at most 4 + N calls for N friends, once.

Never polled. The round timer is the phone's clock from the moment the play
call returned 2xx/204.

## Data (`store.py`, `data/`)

| File | Holds | Lifetime |
| --- | --- | --- |
| `config.json` | `client_id` | hand-set once via the login card |
| `tokens.json` | access/refresh tokens, `scope`, `user_id`, `cooldown_until` | credential, 0600 |
| `usage.json` | `{day, count}` local ledger | must survive everything |
| `game.json` | the one current game | until New game |

All writes atomic (temp file + rename), the playlistener way. Tests get an
isolated `data/` via `WRAPPED_WHO_DATA` set in `conftest.py` **before** the
package is imported, and an isolated `SPOTIFY_ACCOUNT_LEDGER`, because
binding the store to the live dir at import time is how sortify's live data
got clobbered once.

`game.json`:

```json
{
  "playlist": {"id": "…", "name": "Wrapped party 2025", "url": "https://open.spotify.com/playlist/…", "collaborative": true},
  "players": {
    "bjorntehbear": {"name": "Bjørn", "tracks": [
      {"id": "…", "uri": "spotify:track:…", "title": "…", "artists": ["…"], "cover": "https://…", "duration_ms": 0}
    ]}
  },
  "read_at": 1756800000.0,
  "rounds": [{"track_id": "…", "owners": ["bjorntehbear", "soppis96"], "skipped": false}],
  "cursor": 0,
  "revealed": false,
  "device_id": null,
  "started_at": null
}
```

`players` is keyed by the adder's Spotify user id; `name` starts as the
display name from `GET /users/{id}` (or the id) and is editable. A Read after
the first keeps every existing `name` and replaces `tracks`; ids no longer
present in the playlist are dropped. Local files (`is_local`) and items with
no `id` are skipped and counted in the Read response so the host sees why a
friend shows 9 songs.

Rounds are built at Start game: distinct track ids across all players,
owners collected per id, order shuffled with `random.SystemRandom`. A song in
two lists is one round with two owners. "Play again" rebuilds `rounds` from
the same players (zero calls). "New game" wipes `game.json` but leaves the
Spotify playlist alone — the host deletes that in Spotify if they want to.

## Game logic (`game.py`, pure functions, no I/O)

- `group_items(items, names) -> dict[user_id, player]` — from raw API items
  to the `players` map; returns `(players, skipped_count)`.
- `build_rounds(players, rng) -> list[round]` — dedupe, owners, shuffle.
- `advance(game) -> game`, `reveal(game) -> game`, `skip(game) -> game` —
  cursor moves; `skip` marks the round `skipped: true` so Done lists it under
  "not played".
- `is_done(game)`.
- `playlist_url(id) -> str`.

## Routes (`app.py`)

| Route | Does | Spotify calls |
| --- | --- | --- |
| `GET /` | the page | 0 |
| `GET /api/state` | auth status, cooldown banner text, budget spent, whole game | 0 |
| `POST /api/auth/start` `{client_id}` → `{auth_url}`; `GET /auth/callback` | PKCE; callback also fetches `/me` once | token endpoint + 1 |
| `POST /api/playlist` `{name}` | create, read back, PUT if needed; save into game | 2 or 3 |
| `POST /api/playlist/read` | page items, look up new adder ids, regroup | 1 per 100 + 1 per new id |
| `PATCH /api/players/{user_id}` `{name}` | rename | 0 |
| `DELETE /api/players/{user_id}` | drop from this game (returns on next Read) | 0 |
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
can show it in the footer. A cooldown makes every Spotify-touching route
answer 429 with the banner text; renames, Reveal, and New game keep working.

## Screens (`static/`, phone first)

1. **Setup** — three cards, top to bottom:
   - *Playlist*: before one exists, a name field (prefilled "Wrapped party
     2025") and **Create**. After, the name, the link, a **Copy link** button
     (Web Share API where the phone offers it, clipboard otherwise), and
     **Read playlist** with "last read 5 min ago".
   - *Players*: one row per adder — an editable name, `10 songs`, remove.
     "2 local files skipped" under the list when the Read skipped any.
   - **Start game**, enabled at two or more players with songs.
   A one-time login card sits above all of this until authorised.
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
| Create returns `collaborative: false` after the PUT too | playlist kept, a warning under the link: "Spotify did not make it collaborative — turn that on in the Spotify app" |
| Read finds an item without `id` or with `is_local` | skipped, counted, shown |
| Read finds nobody | roster empty, message "Nobody has added songs yet" |
| `GET /users/{id}` non-200 | name falls back to the id, no error shown |
| No active device (404) | Retry card: "Open Spotify on the speaker phone, play anything, tap Retry" |
| Premium required (403 on play) | message names the cause; the round can still be Revealed and Skipped |
| Rate 429 | one wait-and-retry inside the client if `Retry-After ≤ 60 s` |
| Quota 429 | cooldown recorded in the shared ledger, banner, Spotify-touching routes refuse |
| Token refresh fails | login card returns, game file untouched |

## Testing

- `pytest -q`, zero live calls. A fake transport records requests and
  serves canned playlist/items/users/device/play responses.
- `game.py`: grouping by adder with names, local and id-less items skipped
  and counted, a Read keeping renamed players, dedupe with shared owners,
  shuffle uses the injected RNG, advance/reveal/skip/done, replay keeps
  players and reshuffles.
- `spotify.py`: window cap sleeps, daily cap refuses, cooldown from the
  ledger blocks, rate vs quota 429 handling, no call when in quiet period,
  refresh rotation keeps the old refresh token when none comes back.
- `app.py`: create with read-back (PUT only when needed), Read pages and
  looks up only new ids, start picks the active device, 404 maps to
  `no_device` and no retry happens, cooldown makes playback 429 while reveal
  still works, resume from a mid-game `game.json` after restart.
- A short stub-DOM harness (`tests/ui_harness.mjs`, like sortify's) for the
  state machine: which screen renders for which game state, Next disabled
  while a request is in flight, Read disabled while in flight.

## Out of scope for v1

Scoring, multiple phones, text import, fixed-length clips, random seek, more
than one saved game, deleting the Spotify playlist from the app, anything
scheduled or background.

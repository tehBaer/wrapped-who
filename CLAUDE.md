# Guess Who? (wrapped-who) — rules for Claude

The Spotify API budget rules in `~/kode/spotify/sortify/CLAUDE.md` apply here
in full. Short version: never call api.spotify.com by hand, never run a bulk
operation on your own initiative, never clear a cooldown, and no test may
reach the network.

- **Never poll Spotify.** Every Spotify call is a tap on the host's phone:
  no warmups, scheduled reads or background Spotify work. The page may poll
  the app's own `/api/state` (the host page every 2 s in the lobby and
  during own-phones rounds, guest phones every 2 s while visible); neither
  touches Spotify.
- Guards live in `wrapped_who/spotify.py`: `DAILY_CAP` 300, `WINDOW_CAP`
  12/60s, `QUIET_AFTER_COOLDOWN` 6h. Its share is listed in
  `~/kode/spotify/spotify-ledger/README.md`; change both together.
- `wrapped_who/account_ledger.py` is a symlink to the shared ledger. Do not
  copy it in.
- Development Mode wall (measured by playlistener 2026-08-16): the items of
  a playlist owned by someone else answer 403. That is why the app creates
  the playlist and reads `added_by`. Do not "fix" it with API reads of
  friends' playlists. Friends' playlists come in through Spotify's public
  player page instead (`wrapped_who/public_playlist.py`, decided 2026-12-08,
  spec `docs/superpowers/specs/2026-12-08-public-playlist-page-design.md`):
  a web page, not the API, fetched only when the host taps Add, never from
  the guest port. It is unofficial; when it changes, Add falls back to the
  API read of the host's own playlists. No test may fetch it: the conftest
  swaps the reader out.
- Server: `systemctl --user restart wrapped-who`, loopback `:8805`, tailnet
  `https://mbp.tail916fc5.ts.net:10805`. Tests: `.venv/bin/pytest -q`,
  `node tests/ui_harness.mjs` and `node tests/guest_harness.mjs`, all green
  before any commit.
- **Port 8806 is reserved** for the guest app (`WRAPPED_WHO_GUEST_PORT`):
  whatever listens there is on the internet. Never run a dev server on it.
  It is served online through the Tailscale Funnel mount
  `https://mbp.tail916fc5.ts.net:8443/guess` → `127.0.0.1:8806`; Tailscale
  strips `/guess`, so the guest page builds its own links with that prefix.
  Port 8443 is shared with `/` (8830) and `/tur` (8851), all public. To
  change a path there use `tailscale funnel --bg --https=8443 --set-path=…`,
  never `tailscale serve`: `serve` turns Funnel off for the whole port and
  takes the other two pages offline (happened 2026-12-07, about a minute).
  Opened 2026-12-07 with Bjørn's yes (decision `2026-12-07-wrapped-who-1`).
- The guest app (`wrapped_who/guest_app.py`) has **no host routes by
  design** and makes no Spotify API calls. One exception, accepted
  2026-12-08 (decision `2026-12-08-wrapped-who-1`): before the game starts,
  a phone may set its own name's songs from a public playlist link
  (`POST /<key>/api/songs`), which makes the box read Spotify's public
  player page. Only the phone's own name, only while there are no rounds,
  never over a list the host added (`guests.songs_settable`); 3 a minute
  per name, 10 per address, 60 per game an hour, in a bounded map. Covers for those songs are
  looked up on the host's Start, never from the guest port. Every host route answers 404 on the
  guest port; the port a connection arrived on decides, never a header.
  Keep it that way: nothing on 8806 may start playback, read Spotify or
  reach the host's setup.

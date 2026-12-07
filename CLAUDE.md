# Guess Who? (wrapped-who) — rules for Claude

The Spotify API budget rules in `~/kode/spotify/sortify/CLAUDE.md` apply here
in full. Short version: never call api.spotify.com by hand, never run a bulk
operation on your own initiative, never clear a cooldown, and no test may
reach the network.

- This app has **no background work**. Every call is a tap on the host's
  phone. Do not add polling, warmups or scheduled reads.
- Guards live in `wrapped_who/spotify.py`: `DAILY_CAP` 300, `WINDOW_CAP`
  12/60s, `QUIET_AFTER_COOLDOWN` 6h. Its share is listed in
  `~/kode/spotify/spotify-ledger/README.md`; change both together.
- `wrapped_who/account_ledger.py` is a symlink to the shared ledger. Do not
  copy it in.
- Development Mode wall (measured by playlistener 2026-08-16): the items of
  a playlist owned by someone else answer 403. That is why the app creates
  the playlist and reads `added_by`. Do not "fix" it with links to friends'
  playlists.
- Server: `systemctl --user restart wrapped-who`, loopback `:8805`, tailnet
  `https://mbp.tail916fc5.ts.net:10805`. Tests: `.venv/bin/pytest -q` and
  `node tests/ui_harness.mjs`, both green before any commit.

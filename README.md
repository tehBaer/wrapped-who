# Guess Who?

(The repo and the service are still called `wrapped-who`.)

Guess whose Spotify Wrapped song is playing. One phone, a room of friends.

1. **Sign in** once with your Spotify app's Client ID (the login card shows
   the redirect URI to register).
2. **Create shared playlist** — the app makes a collaborative playlist you
   own. Copy the link to your friends; each adds their Wrapped top songs.
3. **Read playlist** — the roster fills in, grouped by who added what.
   Rename anyone whose Spotify name is cryptic.
4. **Start game** — a song plays on your active Spotify device. Everyone
   shouts. **Reveal**, then **Next**.

## Run

- `systemctl --user restart wrapped-who` — bound to `127.0.0.1:8805`, reached
  over Tailscale at `https://mbp.tail916fc5.ts.net:10805`.
- Tests: `.venv/bin/pytest -q` and `node tests/ui_harness.mjs`. Zero Spotify
  calls in either.

## Budget

Roughly 4 + N calls to set a game up (N friends, first read only) and one
call per round. Guards: 300/day, 12 per minute, shared account cooldowns.
See `CLAUDE.md`.

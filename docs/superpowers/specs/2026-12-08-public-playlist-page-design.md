# Friends' playlists through Spotify's public player page

Date: 2026-12-08. Size: a small change.

## Why

Spotify's Development Mode refuses to read playlists owned by someone else
(403). So far the host has duplicated every friend's Top Songs list into
his own account and pasted the copy. That took too long at the last party.

## What changes

- **Add a friend** with any playlist link (a friend's own "Your Top Songs
  2026" included) now reads Spotify's public player page,
  `https://open.spotify.com/embed/playlist/<id>`. That page carries the
  playlist's songs, in order, up to 100. Only the song ids are taken from it.
- Those ids then go through the existing exact lookup (`tracks_by_ids`,
  50 per call), so covers, artists and lengths come out exactly as they do
  for pasted song links. Cost: 2 API calls for a 100-song list.
- **Fallback:** if the page can't be read (no answer, a private playlist, or
  Spotify changed the page), the app tries the old way: the API read, which
  works for the host's own playlists. If both fail, the message says to
  check that the playlist is public, or to duplicate it.

## Rules it keeps

- The page is fetched only when the host taps Add. Nothing in the
  background, nothing from the guest port.
- The playlist id is the parsed 22-character id. The fetch goes to that one
  fixed address, with a 10 s timeout and a 3 MB cap on the reply.
- The page fetch doesn't count against the Spotify API budget, and it is
  not an API call. The `tracks_by_ids` lookups are, and go through the
  usual guards.
- No test reaches the network: the fetch is injected, and the tests feed it
  saved page text.

## Approaches considered

- **A. Public player page (chosen by Bjørn).** It's fast and spends no
  quota on reading the list. But it's unofficial, so it may break without
  warning, and then the fallback and the error message take over.
- B. The box's desktop-client copier: reliable, but takes 1–4 minutes per
  list and depends on screen automation. It's kept as the backup plan.
- C. Friends paste songs on their phones: more work for the guests, and one
  search call per title.

## Left to the builder

- Where the page parser lives (a small module of its own) and how it
  reports a page it doesn't understand.
- README and CLAUDE.md wording. The "don't fix it with links to friends'
  playlists" line now means "not through the API".

## Addendum, same day: guests paste their own link

Bjørn asked for friends to paste their own playlist link on their phones,
and said yes after a heads-up (decision `2026-12-08-wrapped-who-1`).
`POST /<key>/api/songs` on the guest app:

- only before the game starts (no rounds), and only for the name the phone
  holds; it replaces that name's list, but only a list with no songs or one
  a phone set: a list the host added can't be replaced by whoever claims
  the name (review finding);
- 3 page reads per name a minute, 10 per address a minute (so switching
  names doesn't escape it), 60 per game an hour; a refused request adds
  nothing to the rate map, which is bounded;
- a host's re-Read of the shared playlist keeps songs a phone set;
- no Spotify API call from the guest port: the songs are stored with no
  cover, and the player is marked `covers_pending`. On the host's Start and
  Play again, the songs that will play are looked up (one call per 50), and
  each gets its cover or "" so it's never asked twice;
- the host's roster says "added from a phone".

## Unverified

Tested on two of Spotify's own public playlists (50 and 100 of 150 songs
shown). A friend's personal "Your Top Songs 2026" link hasn't been tried
yet. The first real paste will show whether it works.

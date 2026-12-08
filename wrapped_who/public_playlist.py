"""The songs of any public playlist, from Spotify's public player page.

Development Mode refuses the API read of a playlist someone else owns
(403), which is why friends' lists used to be duplicated by hand. The
public player page (`open.spotify.com/embed/playlist/<id>`) shows anyone's
public playlist, songs in order, up to 100 — a Top Songs list whole. It is
a web page, not the API: no token, no quota, nothing in the ledger.

It is also unofficial and can change without warning. Anything the parser
doesn't recognise is PageUnreadable, and the caller falls back to the API
read (which works for the host's own playlists). Fetched only on a tap:
the host's Add, or a phone's "Your songs" before the game starts (guest
port, rate-limited, decision 2026-12-08-wrapped-who-1). Never in the
background.
"""

from __future__ import annotations

import json
import re
import time

import httpx

EMBED_URL = "https://open.spotify.com/embed/playlist/{}"
TIMEOUT = 10.0       # per network step (connect, each read)
DEADLINE = 15.0      # the whole fetch: a reply that dribbles in still stops
MAX_BYTES = 3_000_000  # the live page was 86 kB for 50 songs
# A generic browser name: the page answers plain clients the same, and the
# request says nothing about who is asking.
USER_AGENT = "Mozilla/5.0"

_ID = re.compile(r"^[A-Za-z0-9]{22}$")
_NEXT_DATA = re.compile(r'<script[^>]*\bid="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
_TRACK_URI = re.compile(r"^spotify:track:([A-Za-z0-9]{22})$")
# Artists are joined with a comma and a no-break space; a plain comma is part
# of a name ("Tyler, The Creator").
_ARTIST_SEP = ", "


class PageUnreadable(Exception):
    """The page couldn't be fetched or wasn't what the parser knows."""


def fetch_embed(playlist_id: str, transport: httpx.BaseTransport | None = None) -> str:
    if not _ID.match(playlist_id or ""):
        raise PageUnreadable("not a playlist id")
    try:
        with httpx.Client(transport=transport, timeout=TIMEOUT, follow_redirects=False,
                          headers={"User-Agent": USER_AGENT}) as client:
            with client.stream("GET", EMBED_URL.format(playlist_id)) as r:
                if r.status_code != 200:
                    raise PageUnreadable(f"page answered {r.status_code}")
                body = bytearray()
                started = time.monotonic()
                for chunk in r.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_BYTES:
                        raise PageUnreadable("page too large")
                    if time.monotonic() - started > DEADLINE:
                        raise PageUnreadable("page too slow")
    except (httpx.HTTPError, httpx.StreamError) as exc:
        raise PageUnreadable(f"page fetch failed: {type(exc).__name__}") from None
    return body.decode("utf-8", errors="replace")


def parse_embed(html: str) -> list[dict]:
    """Raw tracks in page order, shaped like the API's track objects (no
    cover: the page has none per song), so game.track_from_item reads them."""
    m = _NEXT_DATA.search(html)
    if not m:
        raise PageUnreadable("no page data")
    try:
        data = json.loads(m.group(1))
        track_list = data["props"]["pageProps"]["state"]["data"]["entity"]["trackList"]
    except (ValueError, KeyError, TypeError, RecursionError):
        raise PageUnreadable("page data not as expected") from None
    if not isinstance(track_list, list):
        raise PageUnreadable("page data not as expected")
    out: list[dict] = []
    for e in track_list:
        if not isinstance(e, dict) or e.get("entityType", "track") != "track":
            continue
        hit = _TRACK_URI.match(str(e.get("uri") or ""))
        if not hit:
            continue
        artists = [a.strip() for a in str(e.get("subtitle") or "").split(_ARTIST_SEP) if a.strip()]
        try:
            duration = int(e.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0
        out.append({"id": hit.group(1), "uri": f"spotify:track:{hit.group(1)}",
                    "name": str(e.get("title") or "(untitled)"),
                    "artists": [{"name": a} for a in artists],
                    "duration_ms": duration, "album": {"images": []}})
    return out


def playlist_tracks(playlist_id: str, transport: httpx.BaseTransport | None = None) -> list[dict]:
    return parse_embed(fetch_embed(playlist_id, transport=transport))

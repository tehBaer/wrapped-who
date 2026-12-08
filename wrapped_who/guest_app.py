"""The public guest app: what friends' phones reach over the internet.

Served on its own socket (127.0.0.1:8806, `WRAPPED_WHO_GUEST_PORT`); the
dispatcher in app.py picks this app by the port a connection arrived on, so
the host's routes do not exist here at all. Funnel mounts it at /guess and
Tailscale strips that prefix, so paths here are /<key>/...

Nothing here calls Spotify's API, starts playback or shows the answer
before Reveal. The one outside fetch: a phone that pastes a public playlist
link before the game starts makes the box read Spotify's public player page
for it (public_playlist.py; accepted 2026-12-08, decision
2026-12-08-wrapped-who-1) — lobby only, the phone's own name only,
rate-limited per phone and per game. Every request needs the live game key; anything else, and any path
not listed, is a 404 with an empty body.

Never imports app.py at module level (app.py imports this module for the
dispatcher): `_app()` imports it lazily, so tests that monkeypatch
`app.store` or `app._now` reach this module too.
"""

from __future__ import annotations

import collections
import logging
import os
import secrets
import threading
import unicodedata

import anyio
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import game as g
from . import guests
from .public_playlist import PageUnreadable
from .store import GAME_LOCK

log = logging.getLogger("uvicorn.error")

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
COOKIE = "gw_guest"
COOKIE_PATH = "/guess"          # the path the browser sees; never sent to sortify, turflukt or the host page
MAX_BODY = 1024
RATE_LIMIT = 1200               # requests per address (a party shares one public IP: 20 phones x 30 polls)
RATE_WINDOW = 60.0              # seconds
JOINED = guests.JOINED           # set on players the guest page created ("I'm not on the list")
RATE_MAX_ADDRESSES = 4096       # the rate map forgets the least recently seen address beyond this
SONGS_PER_PHONE = 3             # page reads one name may start per SONGS_PHONE_WINDOW
SONGS_PHONE_WINDOW = 60.0
SONGS_PER_ADDRESS = 10          # ... and one address (a phone switching names; a party shares one)
SONGS_PER_GAME = 60             # page reads all phones together may start per SONGS_GAME_WINDOW
SONGS_GAME_WINDOW = 3600.0
SONGS_MAX = 100                 # a Top Songs list, whole
_PAGE_FILES = {"": "guest.html", "guest.js": "guest.js", "style.css": "style.css"}

# Sent with every guest response. The key is in the URL, so no Referer may
# carry it to a cover-image host; the page is never framed.
_HEADERS = [
    (b"referrer-policy", b"no-referrer"),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"cache-control", b"no-store"),
    (b"content-security-policy",
     b"default-src 'self'; img-src 'self' https: data:; style-src 'self' 'unsafe-inline'; "
     b"frame-ancestors 'none'; base-uri 'none'; form-action 'none'"),
]


def _app():
    from . import app
    return app


def _store():
    return _app().store


def _now() -> float:
    return _app()._now()


def _key_live(game: dict, key: str, now: float) -> bool:
    """The live key, compared in constant time; an ended key is no key."""
    if not guests.guest_live(game, now):
        return False
    return secrets.compare_digest(key.encode(), game["guest"]["key"].encode())


def _gate(key: str) -> bool:
    return _key_live(_store().game(), key, _now())


# ---- rate cap ---------------------------------------------------------------

_rate_lock = threading.Lock()
_rate: collections.OrderedDict[str, collections.deque] = collections.OrderedDict()


# "<key>", "<key> name <player>" and "<key> addr <address>" -> read times. Kept
# in order of last use and bounded like _rate; an entry is made only for a
# read that was allowed, so refused requests add nothing.
_songs_reads: collections.OrderedDict[str, collections.deque] = collections.OrderedDict()


def reset_rate_limit() -> None:
    """Forget every address's recent requests (tests call this per test)."""
    with _rate_lock:
        _rate.clear()
        _songs_reads.clear()


def _take_songs_read(key: str, pid: str, address: str, now: float) -> bool:
    """Count one page read for this name, this address and the game; False
    (and nothing counted) when any allowance is used up."""
    limits = ((f"{key} name {pid}", SONGS_PER_PHONE, SONGS_PHONE_WINDOW),
              (f"{key} addr {address}", SONGS_PER_ADDRESS, SONGS_PHONE_WINDOW),
              (key, SONGS_PER_GAME, SONGS_GAME_WINDOW))
    with _rate_lock:
        for slot, cap, window in limits:
            stamps = _songs_reads.get(slot)
            if stamps is None:
                continue
            while stamps and now - stamps[0] >= window:
                stamps.popleft()
            if len(stamps) >= cap:
                return False
        for slot, cap, window in limits:
            stamps = _songs_reads.get(slot)
            if stamps is None:
                stamps = _songs_reads[slot] = collections.deque()
            _songs_reads.move_to_end(slot)
            stamps.append(now)
        while len(_songs_reads) > RATE_MAX_ADDRESSES:
            _songs_reads.popitem(last=False)
        return True


def _address(scope) -> str:
    """For the rate cap only, never for access: the address the nearest proxy
    (Funnel) added, i.e. the last X-Forwarded-For entry, else the peer."""
    for name, value in scope.get("headers") or []:
        if name == b"x-forwarded-for":
            last = value.decode("latin-1").split(",")[-1].strip()
            if last:
                return last[:64]
    client = scope.get("client")
    return client[0] if client else "-"


def _over_rate(address: str, now: float) -> bool:
    """O(1) amortised per request: the map is kept in order of last use, and
    past RATE_MAX_ADDRESSES the least recently seen address is forgotten."""
    with _rate_lock:
        stamps = _rate.get(address)
        if stamps is None:
            stamps = _rate[address] = collections.deque(maxlen=RATE_LIMIT + 1)
            while len(_rate) > RATE_MAX_ADDRESSES:
                _rate.popitem(last=False)
        else:
            _rate.move_to_end(address)
        while stamps and now - stamps[0] >= RATE_WINDOW:
            stamps.popleft()
        stamps.append(now)
        return len(stamps) > RATE_LIMIT


# ---- the guard in front of every route --------------------------------------


async def _plain(send, status: int) -> None:
    """A bare status with an empty body (404, 413, 429)."""
    headers = [(b"content-length", b"0")] + _HEADERS
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": b""})


class _Guard:
    """Rate cap, then the key gate, then the body cap — all before routing
    or body parsing. Without the live key the answer is an empty 404 whatever
    the request carries; nothing between games says anything else."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                names = {h[0] for h in _HEADERS}
                message = {**message, "headers": [h for h in message.get("headers", [])
                                                  if h[0].lower() not in names] + _HEADERS}
            await send(message)

        if _over_rate(_address(scope), _now()):
            await _plain(send, 429)
            return

        key = scope["path"].lstrip("/").split("/", 1)[0] if scope["path"].startswith("/") else ""
        if not key or not await anyio.to_thread.run_sync(_gate, key):
            await _plain(send, 404)
            return

        for name, value in scope.get("headers") or []:
            if name == b"content-length":
                try:
                    too_big = int(value) > MAX_BODY
                except ValueError:
                    too_big = True
                if too_big:
                    await _plain(send, 413)
                    return
        chunks, size = [], 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return                                      # client went away
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > MAX_BODY:
                await _plain(send, 413)
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)

        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send_with_headers)


guest_app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
guest_app.add_middleware(_Guard)


@guest_app.exception_handler(StarletteHTTPException)
async def _http_error(_: Request, exc: StarletteHTTPException):
    if exc.status_code in (404, 405):
        return Response(status_code=404)
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


@guest_app.exception_handler(RequestValidationError)
async def _bad_body(_: Request, __: RequestValidationError):
    return JSONResponse({"detail": "that request didn't make sense — reload the page"}, status_code=422)


# ---- routes -------------------------------------------------------------------


class Join(BaseModel):
    player_id: str | None = None
    new_name: str | None = None


class Guess(BaseModel):
    round: int
    pick: str


class Songs(BaseModel):
    link: str


def _live_game(key: str) -> dict:
    """The game, or a 404 if the key ended since the gate let the request in.
    Call with GAME_LOCK held when the game will be saved."""
    game = _store().game()
    if not _key_live(game, key, _now()):
        raise HTTPException(404)
    return game


def _player(game: dict, request: Request) -> str | None:
    """The player this phone holds, if its cookie is known and the player still exists."""
    cookie = request.cookies.get(COOKIE)
    if not cookie:
        return None
    pid = game["guest"]["devices"].get(cookie)
    return pid if pid in game["players"] else None


@guest_app.get("/{key}")
def page_redirect(key: str):
    # Relative, so the browser keeps the /guess prefix it sees and we don't.
    return RedirectResponse(f"{key}/", status_code=307)


def _page_file(name: str):
    path = os.path.join(STATIC, _PAGE_FILES[name])
    if not os.path.isfile(path):
        raise HTTPException(404)
    return FileResponse(path)


@guest_app.get("/{key}/")
def page(key: str):
    return _page_file("")


@guest_app.get("/{key}/guest.js")
def page_js(key: str):
    return _page_file("guest.js")


@guest_app.get("/{key}/style.css")
def page_css(key: str):
    return _page_file("style.css")


@guest_app.get("/{key}/api/state")
def state(key: str, request: Request):
    # A poll: never touches the key, so phones left open don't keep it alive.
    game = _live_game(key)
    return guests.guest_view(game, _player(game, request), _now())


def _clean_name(raw: str | None) -> str:
    """NFKC, no invisible format characters (zero-width, bidi controls),
    trimmed to 40 characters. Stored raw otherwise: the page escapes it."""
    text = unicodedata.normalize("NFKC", raw or "")
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return text.strip()[:40].strip()


def _held(game: dict, pid: str) -> bool:
    return pid in game["guest"]["devices"].values() or pid == game.get("host_player")


def _leave(game: dict, pid: str) -> None:
    """A phone stops being `pid`. Its guess on the open round goes, so the
    next phone to take the name doesn't inherit it. A player the guest page
    made (no songs) and nobody holds any more is removed with its guesses,
    so a mistyped name leaves no ghost on every phone's buttons."""
    rnd = g.current_round(game)
    if rnd is not None and not game["revealed"]:
        rnd["guesses"].pop(pid, None)
    player = game["players"].get(pid)
    if player is None or not player.get(JOINED) or player["tracks"] or _held(game, pid):
        return
    del game["players"][pid]
    for i, r in enumerate(game["rounds"]):
        r["guesses"].pop(pid, None)
        if i == game["cursor"] and not game["revealed"]:
            # Picks of the gone name on the open round go too, so those phones pick again.
            r["guesses"] = {k: v for k, v in r["guesses"].items() if v != pid}


@guest_app.post("/{key}/api/join")
def join(key: str, body: Join, request: Request, response: Response):
    with GAME_LOCK:
        game = _live_game(key)        # a fresh copy: nothing changed here is saved on a refusal
        devices = game["guest"]["devices"]
        players = game["players"]
        old_pid = devices.pop(request.cookies.get(COOKIE) or "", None)
        if body.player_id is not None:
            pid, name = body.player_id, None
        else:
            name = _clean_name(body.new_name)
            if not name:
                raise HTTPException(422, "type your name, or pick it from the list")
            pid = g.player_key(name)
            mine = players.get(old_pid) if old_pid else None
            if mine and (pid == old_pid or _clean_name(mine["name"]).casefold() == name.casefold()):
                pid, name = old_pid, None           # typed the name this phone already holds
        if old_pid is not None and old_pid != pid:
            _leave(game, old_pid)
        if name is None:
            if pid not in players:
                raise HTTPException(409, "that name isn't in the game — pick one from the list")
            if _held(game, pid):
                raise HTTPException(409, "that name is already taken on another phone")
        else:
            if pid in players or any(_clean_name(p["name"]).casefold() == name.casefold()
                                     for p in players.values()):
                raise HTTPException(409, "that name is taken — pick it from the list")
            if sum(1 for p in players.values() if p.get(JOINED)) >= guests.MAX_PHONES:
                raise HTTPException(409, "no more new names in this game — pick one from the list")
        if len(devices) >= guests.MAX_PHONES:
            raise HTTPException(409, "the game is full — ask the host to free a name")
        if name is not None:
            players[pid] = {"name": name, "tracks": [], JOINED: True}
        cookie = secrets.token_urlsafe(24)
        devices[cookie] = pid
        now = _now()
        guests.touch(game, now)
        _store().save_game(game)
        view = guests.guest_view(game, pid, now)
    response.set_cookie(COOKIE, cookie, httponly=True, secure=True, samesite="strict", path=COOKIE_PATH)
    return view


@guest_app.post("/{key}/api/guess")
def guess(key: str, body: Guess, request: Request):
    with GAME_LOCK:
        game = _live_game(key)
        pid = _player(game, request)
        if pid is None:
            raise HTTPException(409, "pick who you are first")
        try:
            g.record_guess(game, pid, body.round, body.pick)
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        now = _now()
        guests.touch(game, now)
        _store().save_game(game)
        return guests.guest_view(game, pid, now)


_SONGS_CLOSED = "the game has started — songs can only change before it starts"
_SONGS_HOSTS = "the host added your songs — ask the host to change them"
_SONGS_UNREADABLE = ("couldn't read that playlist — check that it's public on Spotify, "
                     "or send the link to the host")


@guest_app.post("/{key}/api/songs")
def set_songs(key: str, body: Songs, request: Request):
    """The phone's own songs, from the link to a public playlist (their Your
    Top Songs 2026). Before the game starts only, and only on a name with no
    songs or with songs a phone set: a list the host added (a friend's real
    Wrapped) can't be replaced by whoever claims the name. No Spotify API
    call: covers come on the host's Start."""
    parsed = g.parse_paste(body.link[:500])
    if len(parsed["playlists"]) != 1 or parsed["tracks"] or parsed["queries"]:
        raise HTTPException(422, "paste the link to a Spotify playlist (Share → Copy link)")
    playlist_id = parsed["playlists"][0]
    with GAME_LOCK:
        game = _live_game(key)
        pid = _player(game, request)
        if pid is None:
            raise HTTPException(409, "pick who you are first")
        if game["rounds"]:
            raise HTTPException(409, _SONGS_CLOSED)
        if not guests.songs_settable(game["players"][pid]):
            raise HTTPException(409, _SONGS_HOSTS)
    if not _take_songs_read(key, pid, _address(request.scope), _now()):
        raise HTTPException(429, "too many links at once — try again in a minute")
    # The fetch runs with no lock held: a slow page never stalls the game.
    try:
        raws = _app().page_reader(playlist_id)
    except PageUnreadable as exc:
        log.info("guest songs: public page of %s unreadable: %s", playlist_id, exc)
        raws = []
    except Exception:  # an unofficial page: whatever it does, say so plainly
        log.exception("guest songs: public page of %s broke the reader", playlist_id)
        raws = []
    tracks: list[dict] = []
    seen: set[str] = set()
    for raw in raws:
        track = g.track_from_item({"item": raw})
        if track and track["id"] not in seen and len(tracks) < SONGS_MAX:
            seen.add(track["id"])
            tracks.append(track)
    if not tracks:
        raise HTTPException(422, _SONGS_UNREADABLE)
    with GAME_LOCK:
        game = _live_game(key)
        if _player(game, request) != pid:
            raise HTTPException(409, "pick who you are first")
        if game["rounds"]:
            raise HTTPException(409, _SONGS_CLOSED)
        player = game["players"][pid]
        if not guests.songs_settable(player):
            raise HTTPException(409, _SONGS_HOSTS)
        player.update({"tracks": tracks, "covers_pending": True, "from_phone": True})
        now = _now()
        guests.touch(game, now)
        _store().save_game(game)
        return guests.guest_view(game, pid, now)

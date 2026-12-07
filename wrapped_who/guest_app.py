"""The public guest app: what friends' phones reach over the internet.

Served on its own socket (127.0.0.1:8806, `WRAPPED_WHO_GUEST_PORT`); the
dispatcher in app.py picks this app by the port a connection arrived on, so
the host's routes do not exist here at all. Funnel mounts it at /guess and
Tailscale strips that prefix, so paths here are /<key>/...

Nothing here calls Spotify, starts playback or shows the answer before
Reveal. Every request needs the live game key; anything else, and any path
not listed, is a 404 with an empty body.

Never imports app.py at module level (app.py imports this module for the
dispatcher): `_app()` imports it lazily, so tests that monkeypatch
`app.store` or `app._now` reach this module too.
"""

from __future__ import annotations

import collections
import os
import secrets
import threading

import anyio
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import game as g
from . import guests
from .store import GAME_LOCK

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
COOKIE = "gw_guest"
COOKIE_PATH = "/guess"          # the path the browser sees; never sent to sortify, turflukt or the host page
MAX_BODY = 1024
RATE_LIMIT = 120                # requests per address
RATE_WINDOW = 60.0              # seconds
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
_rate: dict[str, collections.deque] = {}


def reset_rate_limit() -> None:
    """Forget every address's recent requests (tests call this per test)."""
    with _rate_lock:
        _rate.clear()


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
    with _rate_lock:
        if len(_rate) > 4096:          # drop addresses that have gone quiet
            for addr in [a for a, q in _rate.items() if not q or now - q[-1] >= RATE_WINDOW]:
                del _rate[addr]
        stamps = _rate.setdefault(address, collections.deque(maxlen=RATE_LIMIT + 1))
        while stamps and now - stamps[0] >= RATE_WINDOW:
            stamps.popleft()
        stamps.append(now)
        return len(stamps) > RATE_LIMIT


# ---- the guard in front of every route --------------------------------------


async def _plain(send, status: int, body: bytes = b"", content_type: bytes = b"application/json") -> None:
    headers = [(b"content-length", str(len(body)).encode())] + _HEADERS
    if body:
        headers.append((b"content-type", content_type))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class _Guard:
    """Rate cap, body cap, then the key gate — before any routing or body
    parsing, so a wrong key is a 404 whatever the request looks like."""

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
            await _plain(send, 429, b'{"detail":"too many requests \xe2\x80\x94 wait a minute"}')
            return

        for name, value in scope.get("headers") or []:
            if name == b"content-length":
                try:
                    too_big = int(value) > MAX_BODY
                except ValueError:
                    too_big = True
                if too_big:
                    await _plain(send, 413, b'{"detail":"too large"}')
                    return
        chunks, size = [], 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return                                      # client went away
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > MAX_BODY:
                await _plain(send, 413, b'{"detail":"too large"}')
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)

        key = scope["path"].lstrip("/").split("/", 1)[0] if scope["path"].startswith("/") else ""
        if not key or not await anyio.to_thread.run_sync(_gate, key):
            await _plain(send, 404)
            return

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


@guest_app.post("/{key}/api/join")
def join(key: str, body: Join, request: Request, response: Response):
    with GAME_LOCK:
        game = _live_game(key)
        devices = game["guest"]["devices"]
        old = request.cookies.get(COOKIE)
        if old in devices:
            del devices[old]                        # this phone switches names
        if body.player_id is not None:
            pid = body.player_id
            if pid not in game["players"]:
                raise HTTPException(409, "that name isn't in the game — pick one from the list")
            if pid in devices.values() or pid == game.get("host_player"):
                raise HTTPException(409, "that name is already taken on another phone")
        else:
            name = (body.new_name or "").strip()[:40]
            if not name:
                raise HTTPException(422, "type your name, or pick it from the list")
            pid = g.player_key(name)
            if pid in game["players"] or any(p["name"].strip().casefold() == name.casefold()
                                             for p in game["players"].values()):
                raise HTTPException(409, "that name is taken — pick it from the list")
        if len(devices) >= guests.MAX_PHONES:
            raise HTTPException(409, "the game is full — ask the host to free a name")
        if body.player_id is None:
            game["players"][pid] = {"name": name, "tracks": []}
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

"""Routes. Every action answers with the whole state so the page re-renders
from one object; every Spotify-touching route reports the budget it left.

Runs as one process under a systemd user unit, loopback only; tailscale
serve puts TLS in front of it on :10805.
"""

from __future__ import annotations

import html
import logging
import os
import random
import re
import time

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import game as g
from .spotify import DAILY_CAP, REDIRECT_URI, AuthNeeded, Cooldown, Spotify, SpotifyError
from .store import GAME_LOCK, Store

log = logging.getLogger("uvicorn.error")

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9]{32}$")

store = Store()
sp = Spotify(store)
app = FastAPI(title="Guess Who?")


# ---- state & errors -------------------------------------------------------


def _state(**extra) -> dict:
    tokens = store.tokens()
    return {
        "auth": sp.authed(),
        "user_id": sp.user_id(),
        "display_name": tokens.get("display_name"),
        "redirect_uri": REDIRECT_URI,
        "budget": {"spent": sp.spent_today(), "cap": DAILY_CAP},
        "banner": sp.block_reason(),
        "game": store.game(),
        **extra,
    }


@app.exception_handler(Cooldown)
async def _cooldown(_: Request, exc: Cooldown):
    return JSONResponse({"detail": str(exc)}, status_code=429)


@app.exception_handler(AuthNeeded)
async def _auth_needed(_: Request, exc: AuthNeeded):
    return JSONResponse({"detail": str(exc)}, status_code=401)


@app.exception_handler(SpotifyError)
async def _spotify_error(_: Request, exc: SpotifyError):
    status = exc.status if 400 <= exc.status < 600 else 502
    return JSONResponse({"detail": exc.message, "status": exc.status}, status_code=status)


def _require_auth() -> None:
    if not sp.authed():
        raise AuthNeeded("sign in to Spotify first")


@app.get("/api/state")
def state():
    return _state()


# ---- auth -----------------------------------------------------------------


class AuthStart(BaseModel):
    client_id: str = ""


def _auth_page(status: int, msg: str) -> HTMLResponse:
    body = (
        "<!doctype html><meta charset=utf-8>"
        '<meta name=viewport content="width=device-width,initial-scale=1">'
        "<title>Guess Who?</title>"
        '<body style="font-family:system-ui,sans-serif;background:#121212;color:#ededed;'
        'max-width:26rem;margin:0 auto;padding:2rem;text-align:center">'
        f'<h2 style="font-size:1.15rem;font-weight:500;line-height:1.4">{msg}</h2>'
        '<p style="margin-top:1.75rem"><a style="color:#08210f;background:#1db954;'
        "text-decoration:none;padding:.65rem 1.3rem;border-radius:999px;font-weight:500;"
        'display:inline-block" href="/">Back to the game</a></p></body>'
    )
    return HTMLResponse(body, status_code=status)


@app.post("/api/auth/start")
def auth_start(body: AuthStart):
    typed = body.client_id.strip()
    if typed and not CLIENT_ID_RE.match(typed):
        raise HTTPException(400, "that doesn't look like a Client ID — it's 32 letters and numbers")
    client_id = typed or (store.config().get("client_id") or "")
    if not client_id:
        raise HTTPException(400, "paste the Client ID from your Spotify dashboard app")
    return {"auth_url": sp.start_auth(client_id)}


@app.get("/auth/callback")
def auth_callback(code: str | None = None, state: str | None = None, error: str | None = None):
    if error == "access_denied":
        return _auth_page(400, "You cancelled the Spotify connection.")
    if error:
        return _auth_page(400, f"Spotify returned an error: {html.escape(error)}. If it mentions the "
                               f"redirect URI, paste this exact value into your dashboard app: "
                               f"{html.escape(REDIRECT_URI)}")
    if not code or not state:
        return _auth_page(400, "That sign-in link was incomplete. Please start again.")
    try:
        sp.finish_auth(code, state)
    except SpotifyError as exc:
        log.warning("auth callback failed: %s", exc)
        return _auth_page(400, "Couldn't complete the Spotify sign-in. Please start again.")
    except Cooldown as exc:
        # finish_auth's own /me lookup goes through request(), which raises
        # Cooldown (not SpotifyError) during a quota trip or rate cooldown —
        # without this, that path returned raw JSON instead of the same
        # friendly page every other failure here gets.
        log.warning("auth callback hit cooldown: %s", exc)
        return _auth_page(400, f"Spotify sign-in can't finish right now: {html.escape(str(exc))}")
    return RedirectResponse("/", status_code=303)


# ---- playlist & players ---------------------------------------------------


class PlaylistCreate(BaseModel):
    name: str = "Guess Who?"


class PlayerRename(BaseModel):
    name: str


@app.post("/api/playlist")
def playlist_create(body: PlaylistCreate):
    _require_auth()
    game = store.game()
    if game["playlist"]:
        raise HTTPException(409, "this game already has a playlist — start a New game first")
    name = body.name.strip() or "Guess Who?"
    created = sp.create_playlist(name)
    game["playlist"] = {"id": created["id"], "name": created["name"],
                        "url": g.playlist_url(created["id"]),
                        "collaborative": created["collaborative"]}
    store.save_game(game)
    return _state()


@app.post("/api/playlist/read")
def playlist_read():
    _require_auth()
    with GAME_LOCK:
        game = store.game()
        if not game["playlist"]:
            raise HTTPException(409, "create the playlist first")
        entries = sp.playlist_items(game["playlist"]["id"])
        tokens = store.tokens()
        names: dict[str, str] = {}
        if tokens.get("user_id"):
            names[tokens["user_id"]] = tokens.get("display_name") or tokens["user_id"]
        # Look up only ids the roster has never named — a repeat read is one call.
        for entry in entries:
            uid = (entry.get("added_by") or {}).get("id")
            # Only adders with at least one playable item get a lookup — a friend
            # whose sole entry is a local file is skipped entirely, and a call to
            # name them would be a call for nothing.
            if uid and uid not in names and uid not in game["players"] \
                    and g.track_from_item(entry) is not None:
                names[uid] = sp.user_display_name(uid) or uid
        players, skipped = g.group_items(entries, names, existing=game["players"])
        # Pasted and joined players have no adder on the playlist; keep them.
        players.update({k: v for k, v in game["players"].items()
                        if k.startswith(g.PASTE_PREFIX)})
        game.update({"players": players, "read_at": time.time(),
                     "rounds": [], "cursor": 0, "revealed": False, "started_at": None})
        store.save_game(game)
        return _state(read={"skipped": skipped, "players": len(players)})


@app.patch("/api/players/{user_id}")
def player_rename(user_id: str, body: PlayerRename):
    game = store.game()
    if user_id not in game["players"]:
        raise HTTPException(404, "no such player")
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "a name is needed")
    game["players"][user_id]["name"] = name[:40]
    store.save_game(game)
    return _state()


@app.delete("/api/players/{user_id}")
def player_delete(user_id: str):
    game = store.game()
    if user_id not in game["players"]:
        raise HTTPException(404, "no such player")
    del game["players"][user_id]
    store.save_game(game)
    return _state()


COPIER = os.environ.get("WRAPPED_WHO_COPIER",
                        os.path.expanduser("~/wwshots/cliptest/copylist.py"))
COPIER_PYTHON = os.environ.get("WRAPPED_WHO_COPIER_PYTHON",
                               "/home/mbp2016/kode/spotify/sortify/.venv/bin/python")
COPY_TIMEOUT = 420  # the measured copy took 261s; the client alone can take 80s to paint


def copy_playlist_ids(playlist_id: str, limit: int) -> list[str]:
    """A friend's playlist, read by the box's own desktop client.

    The API refuses other users' playlists in Development Mode; the host's
    client can open anything shared with them. copylist.py drives it —
    select all, copy — and prints the track ids in display order. Zero
    API calls; a few minutes; the client-ui lock keeps it from racing the
    folder tooling. Failure is one plain line for the host, never a retry.
    """
    import json
    import subprocess
    try:
        r = subprocess.run([COPIER_PYTHON, COPIER, playlist_id, str(limit)],
                           capture_output=True, text=True, timeout=COPY_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "the box gave up reading that playlist after 7 minutes — "
                                 "paste the songs instead")
    try:
        data = json.loads(r.stdout or "{}")
    except ValueError:
        data = {}
    if r.returncode or not isinstance(data.get("ids"), list):
        log.warning("copier failed rc=%s out=%r err=%r", r.returncode, r.stdout[-200:], r.stderr[-300:])
        raise HTTPException(502, "the box couldn't read that playlist"
                                 f"{': ' + data['error'] if data.get('error') else ''} — paste the songs instead")
    return data["ids"]


copier = copy_playlist_ids  # tests swap in a fake


class PlayerAdd(BaseModel):
    name: str
    text: str
    limit: int = 10


@app.post("/api/players/add")
def player_add(body: PlayerAdd):
    """The host pastes what a friend sent; the friend does nothing else.

    Track links are exact and cost one batch call per 50. Titles are
    searched, one call each, and only until the list is full — a top-10
    with three links costs 1 + 7 calls. Misses are returned, not hidden,
    so a wrong version is caught before it becomes a round. Nothing is
    added to any Spotify playlist: the songs land in the game under the
    friend's name, which is what makes them theirs.
    """
    _require_auth()
    name = body.name.strip()[:40]
    if not name:
        raise HTTPException(400, "whose songs are these? a name is needed")
    parsed = g.parse_paste(body.text)
    if not parsed["tracks"] and not parsed["queries"]:
        if parsed["playlists"]:
            raise HTTPException(400, "playlist links can't be read yet — paste the songs "
                                     "themselves, as links or titles, one per line")
        raise HTTPException(400, "paste their songs first — one per line")
    limit = max(1, min(body.limit, 100))
    found: list[dict] = []
    seen: set[str] = set()
    unmatched: list[str] = []

    def keep(raw: dict) -> None:
        track = g.track_from_item({"item": raw})
        if track and track["id"] not in seen and len(found) < limit:
            seen.add(track["id"])
            found.append(track)

    if parsed["tracks"]:
        for raw in sp.tracks_by_ids(parsed["tracks"][:limit]):
            keep(raw)
    for query in parsed["queries"]:
        if len(found) >= limit:
            break
        hit = sp.search_track(query)
        if hit:
            keep(hit)
        else:
            unmatched.append(query)
    game = store.game()
    key = g.player_key(name)
    game["players"][key] = {"name": name, "tracks": found}
    # A changed roster invalidates any rounds already built, as a Read does.
    game.update({"rounds": [], "cursor": 0, "revealed": False, "started_at": None})
    store.save_game(game)
    return _state(added={"name": name, "key": key, "found": len(found),
                         "unmatched": unmatched, "playlists": parsed["playlists"]})


# ---- game -----------------------------------------------------------------

_rng = random.SystemRandom()


def _play_current(game: dict) -> dict:
    """Start the current round's song. Returns the state, with `error` set
    to "no_device" or "premium" when Spotify refused — never retried here,
    the host taps Retry."""
    rnd = g.current_round(game)
    if rnd is None:
        raise HTTPException(409, "the game is over")
    track = g.track_for_round(game, rnd)
    try:
        sp.play(track["uri"], game.get("device_id"))
    except SpotifyError as exc:
        if exc.status in (403, 404):
            game["started_at"] = None
            store.save_game(game)
            return _state(error="no_device" if exc.status == 404 else "premium",
                          error_detail=exc.message)
        raise
    game["started_at"] = time.time()
    store.save_game(game)
    return _state()


def _pick_device(game: dict) -> None:
    devices = sp.devices()
    active = [d for d in devices if d.get("is_active")] or devices
    game["device_id"] = active[0].get("id") if active else None


def _started_game() -> dict:
    game = store.game()
    if not game["rounds"]:
        raise HTTPException(409, "no game running — press Start game")
    return game


@app.post("/api/game/start")
def game_start():
    _require_auth()
    game = store.game()
    players = {uid: p for uid, p in game["players"].items() if p["tracks"]}
    if len(players) < 2:
        raise HTTPException(409, "at least two players with songs are needed")
    game["rounds"] = g.build_rounds(players, _rng)
    game.update({"cursor": 0, "revealed": False, "started_at": None})
    _pick_device(game)
    store.save_game(game)
    return _play_current(game)


@app.post("/api/game/reveal")
def game_reveal():
    game = _started_game()
    store.save_game(g.reveal(game))
    return _state()


def _after_move(game: dict) -> dict:
    if g.is_done(game):
        store.save_game(game)
        # The game is over either way the pause goes; a failed pause (no
        # active device, a cooldown, a network blip) must not turn the whole
        # response into an error and strand the client on the last reveal.
        try:
            sp.pause()
        except (SpotifyError, Cooldown) as exc:
            log.info("pause after last round failed (harmless, game is over): %s", exc)
        return _state(done=True)
    return _play_current(game)


@app.post("/api/game/next")
def game_next():
    _require_auth()
    game = _started_game()
    if g.is_done(game):
        raise HTTPException(409, "the game is over")
    return _after_move(g.advance(game))


@app.post("/api/game/skip")
def game_skip():
    _require_auth()
    game = _started_game()
    if g.is_done(game):
        raise HTTPException(409, "the game is over")
    return _after_move(g.skip(game))


@app.post("/api/game/retry")
def game_retry():
    _require_auth()
    game = _started_game()
    _pick_device(game)
    store.save_game(game)
    return _play_current(game)


@app.post("/api/game/pause")
def game_pause():
    _require_auth()
    sp.pause()
    return _state()


@app.post("/api/game/again")
def game_again():
    _require_auth()
    game = store.game()
    players = {uid: p for uid, p in game["players"].items() if p["tracks"]}
    if len(players) < 2:
        raise HTTPException(409, "at least two players with songs are needed")
    game["rounds"] = g.build_rounds(players, _rng)
    game.update({"cursor": 0, "revealed": False, "started_at": None})
    if not game.get("device_id"):
        _pick_device(game)
    store.save_game(game)
    return _play_current(game)


@app.post("/api/game/new")
def game_new():
    store.clear_game()
    return _state()


@app.get("/api/player/now")
def player_now():
    _require_auth()
    return _state(now=sp.now_playing())


# ---- static ---------------------------------------------------------------

app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"))


def main() -> None:
    uvicorn.run(
        "wrapped_who.app:app",
        host=os.environ.get("WRAPPED_WHO_HOST", "127.0.0.1"),
        port=int(os.environ.get("WRAPPED_WHO_PORT", "8805")),
    )

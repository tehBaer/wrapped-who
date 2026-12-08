"""Routes. Every action answers with the whole state so the page re-renders
from one object; every Spotify-touching route reports the budget it left.

Runs as one process under a systemd user unit, loopback only; tailscale
serve puts TLS in front of it on :10805. With `WRAPPED_WHO_GUEST_PORT` set,
the same process also listens on that port (8806) for the public guest app;
`root` picks the app by the port a connection arrived on, never a header.
"""

from __future__ import annotations

import copy
import html
import io
import logging
import os
import random
import re
import socket
import time
from typing import Literal

import segno
import uvicorn
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import game as g
from . import guests
from . import public_playlist
from .public_playlist import PageUnreadable
from .guest_app import guest_app
from .spotify import DAILY_CAP, REDIRECT_URI, AuthNeeded, Cooldown, Spotify, SpotifyError
from .store import GAME_LOCK, Store

log = logging.getLogger("uvicorn.error")

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9]{32}$")

GUEST_ORIGIN = os.environ.get("WRAPPED_WHO_GUEST_ORIGIN",
                              "https://mbp.tail916fc5.ts.net:8443/guess").rstrip("/")

_guest_port = os.environ.get("WRAPPED_WHO_GUEST_PORT", "").strip()
GUEST_PORT: int | None = int(_guest_port) if _guest_port else None

store = Store()
sp = Spotify(store)


def _now() -> float:
    """The guest-key clock. Module-level so one monkeypatch moves it for both
    sockets: the guest app calls `app._now()` at request time."""
    return time.time()


def _activity(request: Request) -> None:
    """Every change the host makes (any non-GET on this app) keeps a live
    guest link alive. Polling GETs never do, and an ended link stays ended:
    only New link (or Lobby / Own phones) makes a fresh one."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    with GAME_LOCK:
        game = store.game()
        now = _now()
        if guests.guest_live(game, now):
            guests.touch(game, now)
            store.save_game(game)


# The dependency applies to every route of the host app, and only to it: the
# guest app (its own FastAPI) does its own touching.
app = FastAPI(title="Guess Who?", dependencies=[Depends(_activity)])


# ---- state & errors -------------------------------------------------------


def _host_view(game: dict) -> dict:
    """The game as the host page sees it: a copy, with the phones' cookie
    values replaced by the player ids they hold. Cookies never leave the server."""
    view = copy.deepcopy(game)
    if view.get("guest"):
        view["guest"]["devices"] = sorted(set(view["guest"]["devices"].values()))
    return view


def _results(game: dict) -> list[dict] | None:
    """Per player for the round on screen, only once it is revealed:
    "own" (their song), "right", "wrong" or "none". Sorted by name."""
    if not game["revealed"] or game["lobby"] or g.is_done(game):
        return None
    rnd = g.current_round(game)
    if rnd is None:
        return None
    return sorted(({"id": pid, "name": game["players"][pid]["name"], "result": res}
                   for pid, res in g.round_results(game, rnd).items()),
                  key=lambda r: r["name"].casefold())


def _state(**extra) -> dict:
    tokens = store.tokens()
    game = store.game()
    now = _now()
    running = bool(game["rounds"]) and not game["lobby"] and not g.is_done(game)
    return {
        "auth": sp.authed(),
        "user_id": sp.user_id(),
        "display_name": tokens.get("display_name"),
        "redirect_uri": REDIRECT_URI,
        "budget": {"spent": sp.spent_today(), "cap": DAILY_CAP},
        "banner": sp.block_reason(),
        "game": _host_view(game),
        "guest_link": guests.guest_link(GUEST_ORIGIN, game, now),
        "guest_link_ended": bool(game["guest"]) and not guests.guest_live(game, now),
        "guessed": g.guessed_count(game) if running else None,
        "scores": g.scores(game),
        "group_score": g.group_score(game),
        "results": _results(game),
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


@app.get("/api/guest/qr.svg")
def guest_qr():
    """The live guest link as a QR code, for the lobby. 404 when no link is
    live. Host socket only: the guest app has no such route. The page asks
    for it as `?k=<hash of the link>`, so a new link is a new URL and the
    image may be cached privately; `k` itself is not needed here."""
    link = guests.guest_link(GUEST_ORIGIN, store.game(), _now())
    if not link:
        raise HTTPException(404, "no live guest link")
    # Not svg_inline(): that drops xmlns, and an <img> won't draw an SVG
    # without it. White light modules, so it reads on the dark page.
    buf = io.BytesIO()
    segno.make(link).save(buf, kind="svg", scale=6, xmldecl=False, light="#fff")
    return Response(buf.getvalue(), media_type="image/svg+xml",
                    headers={"Cache-Control": "private, max-age=10800"})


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
    taken = "this game already has a playlist — start a New game first"
    with GAME_LOCK:
        if store.game()["playlist"]:
            raise HTTPException(409, taken)
    name = body.name.strip() or "Guess Who?"
    created = sp.create_playlist(name)
    with GAME_LOCK:
        game = store.game()
        if game["playlist"]:
            raise HTTPException(409, taken)
        game["playlist"] = {"id": created["id"], "name": created["name"],
                            "url": g.playlist_url(created["id"]),
                            "collaborative": created["collaborative"]}
        store.save_game(game)
    return _state()


@app.post("/api/playlist/read")
def playlist_read():
    _require_auth()
    # Spotify first, without the lock: a slow read must not stall guesses.
    with GAME_LOCK:
        game = store.game()
        if not game["playlist"]:
            raise HTTPException(409, "create the playlist first")
        playlist_id = game["playlist"]["id"]
        known = set(game["players"])
    entries = sp.playlist_items(playlist_id)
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
        if uid and uid not in names and uid not in known \
                and g.track_from_item(entry) is not None:
            names[uid] = sp.user_display_name(uid) or uid
    # Then merge into the game as it is now, not as it was before the calls.
    with GAME_LOCK:
        game = store.game()
        if (game["playlist"] or {}).get("id") != playlist_id:
            raise HTTPException(409, "the playlist changed while reading — read again")
        players, skipped = g.group_items(entries, names, existing=game["players"])
        # Pasted and joined players have no adder on the playlist; keep them,
        # and keep songs a phone set (they aren't on the playlist either).
        players.update({k: v for k, v in game["players"].items()
                        if k.startswith(g.PASTE_PREFIX) or v.get("from_phone")})
        game.update({"players": players, "read_at": time.time(),
                     "rounds": [], "cursor": 0, "revealed": False, "started_at": None})
        store.save_game(game)
    return _state(read={"skipped": skipped, "players": len(players)})


@app.patch("/api/players/{user_id}")
def player_rename(user_id: str, body: PlayerRename):
    with GAME_LOCK:
        game = store.game()
        if user_id not in game["players"]:
            raise HTTPException(404, "no such player")
        name = body.name.strip()
        if not name:
            raise HTTPException(400, "a name is needed")
        game["players"][user_id]["name"] = name[:40]
        store.save_game(game)
    return _state()


def _free_name(game: dict, player_id: str) -> None:
    """Drop every phone holding `player_id`; that phone sees the join screen.
    Its guess on the open round goes, so whoever takes the name next doesn't
    inherit it. The player stays, songs or not: they pick it again, or the
    host removes it."""
    guest = game.get("guest")
    if guest and player_id in guest["devices"].values():
        guest["devices"] = {c: pid for c, pid in guest["devices"].items() if pid != player_id}
        rnd = g.current_round(game)
        if rnd is not None and not game["revealed"]:
            rnd.setdefault("guesses", {}).pop(player_id, None)


@app.delete("/api/players/{user_id}")
def player_delete(user_id: str):
    with GAME_LOCK:
        game = store.game()
        if user_id not in game["players"]:
            raise HTTPException(404, "no such player")
        del game["players"][user_id]
        _free_name(game, user_id)
        if game.get("host_player") == user_id:
            game["host_player"] = None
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
page_reader = public_playlist.playlist_tracks  # tests swap in a fake; never the network


class PlayerAdd(BaseModel):
    name: str
    text: str
    limit: int | None = None   # a cap on the whole list; None: see player_add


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
    only_playlist = bool(parsed["playlists"]) and not parsed["tracks"] and not parsed["queries"]
    if not parsed["tracks"] and not parsed["queries"] and not only_playlist:
        raise HTTPException(400, "paste their songs first — one per line")
    # Playlists and track links cost the same whatever their length, so the
    # whole list (up to 100) is kept and "songs each" picks from its top at
    # Play. Titles cost a search each: they stop at the game's songs each.
    limit = max(1, min(body.limit, 100)) if body.limit is not None else 100
    with GAME_LOCK:
        title_cap = min(limit, store.game().get("songs_to") or 10)
    found: list[dict] = []
    seen: set[str] = set()
    unmatched: list[str] = []

    def keep_entry(entry: dict) -> None:
        track = g.track_from_item(entry)
        if track and track["id"] not in seen and len(found) < limit:
            seen.add(track["id"])
            found.append(track)

    def keep(raw: dict) -> None:
        keep_entry({"item": raw})

    from_page = False
    if only_playlist:
        playlist_id = parsed["playlists"][0]
        # Any public playlist, a friend's own Top Songs included: Spotify's
        # public player page lists its songs (public_playlist.py). No quota.
        try:
            page = page_reader(playlist_id)
        except PageUnreadable as exc:
            log.info("public page of playlist %s unreadable: %s", playlist_id, exc)
            page = []
        except Exception:  # an unofficial page: whatever it does, fall back
            log.exception("public page of playlist %s broke the reader", playlist_id)
            page = []
        if page:
            page_ids: list[str] = []
            for raw in page:
                if raw["id"] not in page_ids:
                    page_ids.append(raw["id"])
            page_ids = page_ids[:limit]
            # Covers (and exact names) from the catalogue lookup, 50 per call.
            # Best effort: when it is refused or resting, the page's data stands.
            exact: dict[str, dict] = {}
            try:
                exact = {t["id"]: t for t in sp.tracks_by_ids(page_ids) if t.get("id")}
            except (SpotifyError, Cooldown, AuthNeeded) as exc:
                log.info("cover lookup for playlist %s skipped: %s", playlist_id, exc)
            from_page = True
            by_id = {raw["id"]: raw for raw in page}
            for track_id in page_ids:
                keep(exact.get(track_id) or by_id[track_id])
        else:
            # The page didn't help (private, empty, or Spotify changed it): the
            # API reads the host's own playlists, never other people's. One call.
            try:
                entries = sp.playlist_items(playlist_id, max_pages=1)
            except SpotifyError as exc:
                if exc.status in (403, 404):
                    raise HTTPException(400, "can't read that playlist — check that it's public on "
                                             "Spotify, or duplicate it into your own Spotify and "
                                             "paste the link of your copy")
                raise
            for entry in entries:
                keep_entry(entry)
        if not found:
            raise HTTPException(400, "that playlist has no songs the game can play")
    if parsed["tracks"]:
        for raw in sp.tracks_by_ids(parsed["tracks"][:limit]):
            keep(raw)
    for query in parsed["queries"]:
        if len(found) >= title_cap:
            break
        hit = sp.search_track(query)
        if hit:
            keep(hit)
        else:
            unmatched.append(query)
    if not found:
        # A player without songs can't be a round or an answer: don't add one.
        raise HTTPException(400, "none of those songs were found — check the links or titles")
    key = g.player_key(name)
    with GAME_LOCK:
        game = store.game()
        game["players"][key] = {"name": name, "tracks": found}
        if from_page:
            game["players"][key]["covers_pending"] = True
        # A changed roster invalidates any rounds already built, as a Read does.
        game.update({"rounds": [], "cursor": 0, "revealed": False, "started_at": None})
        store.save_game(game)
    return _state(added={"name": name, "key": key, "found": len(found),
                         "unmatched": unmatched, "playlists": parsed["playlists"]})


# ---- game -----------------------------------------------------------------
#
# Locking (no Spotify call while GAME_LOCK is held): every load-then-save of
# the game happens under the lock, and every Spotify call happens outside it.
# A route that needs both locks, saves, unlocks, calls Spotify, then — if the
# answer must be stored — locks again, reloads, applies only that answer and
# saves. So a slow Spotify call never stalls the guests' guesses, and a save
# never writes back a stale copy over a guess recorded in the meantime.

_rng = random.SystemRandom()


game_api = APIRouter(prefix="/api/game")


def _players_with_songs(game: dict) -> dict:
    """409 when fewer than two players have songs — before anything changes."""
    players = {uid: p for uid, p in game["players"].items() if p["tracks"]}
    if len(players) < 2:
        raise HTTPException(409, "at least two players with songs are needed")
    return players


def _new_rounds(game: dict) -> None:
    """Fresh rounds (empty guesses, no group pick) from every player with songs."""
    game["rounds"] = g.build_rounds(_players_with_songs(game), _rng,
                                    first=game.get("songs_from") or 1,
                                    last=game.get("songs_to") or 10,
                                    pick=game.get("songs_pick") or "top",
                                    per_player=(game.get("songs_each") or 10)
                                    if game.get("songs_pick") == "random" else None)
    game.update({"cursor": 0, "revealed": False, "started_at": None, "lobby": False})


def _fill_round_covers() -> None:
    """Covers for this run's songs that came from a public player page
    (players marked covers_pending), which has none. Best effort, one call
    per 50 songs, only songs that will play; each song looked up gets its
    cover or "" (none), so it is never asked again. No lock held while asking."""
    with GAME_LOCK:
        game = store.game()
        ids: list[str] = []
        for rnd in game["rounds"]:
            for pid in rnd["owners"]:
                player = game["players"].get(pid) or {}
                if not player.get("covers_pending"):
                    continue
                for t in player["tracks"]:
                    if t["id"] == rnd["track_id"] and t.get("cover") is None and t["id"] not in ids:
                        ids.append(t["id"])
    if not ids:
        return
    try:
        found = {raw["id"]: raw for raw in sp.tracks_by_ids(ids) if raw.get("id")}
    except (SpotifyError, Cooldown, AuthNeeded) as exc:
        log.info("cover lookup at start skipped: %s", exc)
        return
    covers = {}
    for track_id in ids:
        exact = g.track_from_item({"item": found[track_id]}) if track_id in found else None
        covers[track_id] = (exact or {}).get("cover") or ""
    with GAME_LOCK:
        game = store.game()
        for player in game["players"].values():
            if player.get("covers_pending"):
                for t in player["tracks"]:
                    if t.get("cover") is None and t["id"] in covers:
                        t["cover"] = covers[t["id"]]
        store.save_game(game)


def _ensure_guest(game: dict) -> None:
    """Keep a live guest key; replace an ended (or missing) one with a new
    key and no phones."""
    now = _now()
    if not guests.guest_live(game, now):
        game["guest"] = guests.new_guest(now)


def _started_game() -> dict:
    game = store.game()
    if not game["rounds"]:
        raise HTTPException(409, "no game running — press Start game")
    return game


def _pick_device() -> None:
    """Ask Spotify for a device (no lock held), then store only that answer."""
    devices = sp.devices()
    # The playing device first; else a phone or computer (where the host has
    # Spotify open) before an asleep smart speaker, which answers 403.
    rank = lambda d: (not d.get("is_active"),
                      (d.get("type") or "").lower() not in ("smartphone", "computer"))
    best = min(devices, key=rank) if devices else None
    device_id = best.get("id") if best else None
    with GAME_LOCK:
        game = store.game()
        game["device_id"] = device_id
        store.save_game(game)


def _set_started(cursor: int, track_id: str, started_at: float | None) -> None:
    """Store when the song started — only if the same round is still current."""
    with GAME_LOCK:
        game = store.game()
        rnd = g.current_round(game)
        if game["cursor"] == cursor and rnd is not None and rnd["track_id"] == track_id:
            game["started_at"] = started_at
            store.save_game(game)


def _play_current(on_active: bool = False) -> dict:
    """Start the current round's song. Returns the state, with `error` set
    to "no_device" or "premium" when Spotify refused — the host taps Retry.
    The caller must not hold GAME_LOCK.

    `on_active` (Next and Skip): play on whatever is already playing, without
    naming a device — naming it again on every song made the phone's Spotify
    stop. Only if Spotify then says no device is active is the stored one named."""
    with GAME_LOCK:
        game = store.game()
        rnd = g.current_round(game)
        if rnd is None:
            raise HTTPException(409, "the game is over")
        track = g.track_for_round(game, rnd)
        cursor, device_id = game["cursor"], game.get("device_id")
    try:
        if on_active:
            try:
                sp.play(track["uri"], None)
            except SpotifyError as exc:
                if exc.status != 404 or not device_id:
                    raise
                sp.play(track["uri"], device_id)
        else:
            sp.play(track["uri"], device_id)
    except SpotifyError as exc:
        if exc.status in (403, 404):
            _set_started(cursor, rnd["track_id"], None)
            # Spotify answers 403 for more than Premium: an asleep or
            # restricted speaker gives 403 too. Only its own words decide.
            premium = exc.status == 403 and "premium" in (exc.message or "").lower()
            return _state(error="premium" if premium else "no_device",
                          error_detail=exc.message)
        raise
    _set_started(cursor, rnd["track_id"], time.time())
    _top_up_queue(cursor)
    return _state()


QUEUE_AHEAD = 2      # songs kept in Spotify's queue, so Next is a skip, not a fresh play


def _ahead(cursor: int) -> list[tuple[str, str]]:
    """(track id, uri) of the next QUEUE_AHEAD rounds after `cursor`."""
    with GAME_LOCK:
        game = store.game()
        out = []
        for rnd in game["rounds"][cursor + 1:cursor + 1 + QUEUE_AHEAD]:
            try:
                out.append((rnd["track_id"], g.track_for_round(game, rnd)["uri"]))
            except (KeyError, StopIteration, TypeError):
                continue
        return out


def _top_up_queue(cursor: int, queue: list[str] | None = None) -> None:
    """Add whatever of the next two songs Spotify's queue lacks. Best effort:
    the song already plays, so a failure here is only logged; the next Next
    then falls back to a fresh play."""
    try:
        if queue is None:
            queue = sp.player_queue()["queue"]
        for track_id, uri in _ahead(cursor):
            if track_id not in queue:
                sp.add_to_queue(uri)
                queue = [*queue, track_id]
    except (SpotifyError, Cooldown, AuthNeeded) as exc:
        log.info("queueing the next songs failed (the song plays): %s", exc)


SKIP_THROUGH = 4     # leftovers from an earlier run skipped through, at most


def _advance_playback() -> dict:
    """Next and Skip: the round's song is already waiting in Spotify's queue,
    so skip to it — no fresh play, which made the phone's Spotify stop. If
    the song already plays (the last one ended on its own) nothing is
    skipped; if it isn't queued at all, a fresh play on the active device.
    Then the queue is topped up to two again. No lock is held here."""
    with GAME_LOCK:
        game = store.game()
        cursor = game["cursor"]
        rnd = g.current_round(game)
        if rnd is None:
            raise HTTPException(409, "the game is over")
        target = rnd["track_id"]
    try:
        player = sp.player_queue()
    except SpotifyError as exc:
        log.info("reading the queue failed, playing afresh: %s", exc)
        return _play_current(on_active=True)
    queue = player["queue"]
    if player["current"] != target:
        if target not in queue[:SKIP_THROUGH]:
            return _play_current(on_active=True)
        steps = queue.index(target) + 1
        try:
            for _ in range(steps):
                sp.skip_next()
        except SpotifyError as exc:
            log.info("skipping to the queued song failed, playing afresh: %s", exc)
            return _play_current(on_active=True)
        queue = queue[steps:]
    _set_started(cursor, target, time.time())
    _top_up_queue(cursor, queue)
    return _state()


class GameStart(BaseModel):
    mode: Literal["one_screen", "own_phones"] = "one_screen"


class HostPlayer(BaseModel):
    player_id: str


class HostGuess(BaseModel):
    round: int
    pick: str


class GroupPick(BaseModel):
    pick: str


@game_api.post("/lobby")
def game_lobby():
    """Own phones: the waiting step. Makes (or keeps) the guest link and
    plays nothing; Play is `start` with mode own_phones."""
    with GAME_LOCK:
        game = store.game()
        _players_with_songs(game)
        game.update({"mode": "own_phones", "lobby": True, "rounds": [], "cursor": 0,
                     "revealed": False, "started_at": None})
        _ensure_guest(game)
        store.save_game(game)
    return _state()


@game_api.post("/back")
def game_back():
    """From the lobby back to setup, without starting the music. The guest
    link (with its phones) and the host's own player stay, so a fix on the
    setup screen and "Own phones" again bring the room back to the same link."""
    with GAME_LOCK:
        game = store.game()
        if not game.get("lobby"):
            raise HTTPException(409, "not in the lobby")
        game["lobby"] = False
        store.save_game(game)
    return _state()


@game_api.post("/start")
def game_start(body: GameStart | None = None):
    # No body (the old page) is one screen.
    _require_auth()
    mode = body.mode if body else "one_screen"
    with GAME_LOCK:
        game = store.game()
        _new_rounds(game)
        game["mode"] = mode
        if mode == "one_screen":
            guests.end_guest(game)
        else:
            _ensure_guest(game)
        store.save_game(game)
    _pick_device()
    _fill_round_covers()
    return _play_current()


@game_api.post("/link")
def game_link():
    """A new guest link when the old one has ended (a live one is kept)."""
    with GAME_LOCK:
        game = store.game()
        if game.get("mode") != "own_phones":
            raise HTTPException(409, "the guest link is only for Own phones")
        _ensure_guest(game)
        store.save_game(game)
    return _state()


@game_api.post("/me")
def game_me(body: HostPlayer):
    """Which player the host is, so his phone can guess too."""
    with GAME_LOCK:
        game = store.game()
        if body.player_id not in game["players"]:
            raise HTTPException(404, "no such player")
        if body.player_id in ((game.get("guest") or {}).get("devices") or {}).values():
            raise HTTPException(409, "a phone already has that name — free it first")
        game["host_player"] = body.player_id
        store.save_game(game)
    return _state()


@game_api.post("/guess")
def game_guess(body: HostGuess):
    with GAME_LOCK:
        game = store.game()
        if not game.get("host_player"):
            raise HTTPException(409, "pick who you are first")
        try:
            g.record_guess(game, game["host_player"], body.round, body.pick)
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        store.save_game(game)
    return _state()


@game_api.post("/pick")
def game_pick(body: GroupPick):
    """One screen: the name the room agreed on. The tap is the reveal."""
    with GAME_LOCK:
        game = _started_game()
        if game.get("mode") == "own_phones":
            raise HTTPException(409, "in Own phones everyone guesses on their own phone")
        try:
            g.set_group_pick(game, body.pick)
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        store.save_game(game)
    return _state()


class SongsEach(BaseModel):
    songs_each: int | None = None
    pick: Literal["top", "random"] | None = None
    first: int | None = None
    last: int | None = None


@game_api.post("/songs")
def game_songs(body: SongsEach):
    """How many songs of each list the next game uses, and whether they are
    the top ones or picked at random from the whole list."""
    if body.songs_each is not None and not 1 <= body.songs_each <= 100:
        raise HTTPException(400, "songs each must be 1 to 100")
    with GAME_LOCK:
        game = store.game()
        if body.first is not None or body.last is not None:
            first = body.first if body.first is not None else game.get("songs_from") or 1
            last = body.last if body.last is not None else game.get("songs_to") or 10
            if not 1 <= first <= last <= 100:
                raise HTTPException(400, "pick a stretch from song 1 to song 100, the first before the last")
            game["songs_from"], game["songs_to"] = first, last
        if body.songs_each is not None:
            game["songs_each"] = body.songs_each
        if body.pick is not None:
            game["songs_pick"] = body.pick
        store.save_game(game)
    return _state()


@game_api.post("/restart")
def game_restart():
    """Throw the run away: rounds and scores gone, back to the lobby (own
    phones, phones stay joined) or the setup (one screen). Nothing plays.
    Needs no sign-in: it must work even if Spotify's has lapsed."""
    with GAME_LOCK:
        game = store.game()
        if not game["rounds"] and not game.get("lobby"):
            raise HTTPException(409, "no game to restart")
        # Pause even if the last play failed: the song before may still run.
        was_playing = bool(game["rounds"]) and not g.is_done(game)
        own = game.get("mode") == "own_phones"
        game.update({"rounds": [], "cursor": 0, "revealed": False, "started_at": None, "lobby": own})
        if own:
            _ensure_guest(game)
        store.save_game(game)
    if was_playing:
        try:
            sp.pause()
        except (SpotifyError, Cooldown, AuthNeeded) as exc:
            log.info("pause on restart failed (harmless): %s", exc)
    return _state()


@game_api.delete("/devices")
def game_free_all():
    """Free every name held by a phone: each phone gets the join screen."""
    with GAME_LOCK:
        game = store.game()
        for pid in sorted(set(((game.get("guest") or {}).get("devices") or {}).values())):
            _free_name(game, pid)
        store.save_game(game)
    return _state()


@game_api.delete("/devices/{player_id}")
def game_free_device(player_id: str):
    """Free a name held by a phone, so its owner can join from another one."""
    with GAME_LOCK:
        game = store.game()
        _free_name(game, player_id)
        store.save_game(game)
    return _state()


@game_api.post("/reveal")
def game_reveal():
    with GAME_LOCK:
        game = _started_game()
        store.save_game(g.reveal(game))
    return _state()


def _move(step) -> dict:
    _require_auth()
    with GAME_LOCK:
        game = _started_game()
        if g.is_done(game):
            raise HTTPException(409, "the game is over")
        step(game)
        store.save_game(game)
        done = g.is_done(game)
    if done:
        # The game is over either way the pause goes; a failed pause (no
        # active device, a cooldown, a network blip) must not turn the whole
        # response into an error and strand the client on the last reveal.
        try:
            sp.pause()
        except (SpotifyError, Cooldown) as exc:
            log.info("pause after last round failed (harmless, game is over): %s", exc)
        return _state(done=True)
    return _advance_playback()


@game_api.post("/next")
def game_next():
    return _move(g.advance)


@game_api.post("/skip")
def game_skip():
    return _move(g.skip)


@game_api.post("/retry")
def game_retry():
    _require_auth()
    with GAME_LOCK:
        _started_game()
    _pick_device()
    return _play_current()


@game_api.post("/pause")
def game_pause():
    _require_auth()
    sp.pause()
    return _state()


@game_api.post("/again")
def game_again():
    """Same players, new order, scores reset; mode, guest link and the
    host's own player are kept."""
    _require_auth()
    with GAME_LOCK:
        game = store.game()
        _new_rounds(game)
        # A game saved before modes existed (mode None) has always played as one screen.
        game["mode"] = game.get("mode") or "one_screen"
        need_device = not game.get("device_id")
        store.save_game(game)
    if need_device:
        _pick_device()
    _fill_round_covers()
    return _play_current()


@game_api.post("/new")
def game_new():
    # Clearing the game ends the guest link with it.
    with GAME_LOCK:
        store.clear_game()
    return _state()


app.include_router(game_api)


@app.get("/api/player/now")
def player_now():
    _require_auth()
    return _state(now=sp.now_playing())


# ---- static ---------------------------------------------------------------

app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"))


async def root(scope, receive, send):
    """ASGI entry for both sockets. A connection that arrived on the guest
    port gets the guest app and nothing else; everything else (and lifespan)
    gets the host app. The port comes from the socket, not from any header."""
    server = scope.get("server") or (None, None)
    if scope["type"] != "lifespan" and GUEST_PORT is not None and server[1] == GUEST_PORT:
        await guest_app(scope, receive, send)
    else:
        await app(scope, receive, send)


def _listen(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.set_inheritable(True)
    return sock


def _config() -> uvicorn.Config:
    """No `server: uvicorn` header and no access log: the guest socket is on
    the internet, and an access line would write the live guest key (it is in
    every guest path) and visitors' addresses to the journal. The host socket
    shares the process, so it loses its access lines too."""
    return uvicorn.Config(root, server_header=False, access_log=False)


def main() -> None:
    host_port = int(os.environ.get("WRAPPED_WHO_PORT", "8805"))
    if GUEST_PORT is not None and GUEST_PORT == host_port:
        raise SystemExit("WRAPPED_WHO_GUEST_PORT must differ from the host port")
    socks = [_listen(os.environ.get("WRAPPED_WHO_HOST", "127.0.0.1"), host_port)]
    if GUEST_PORT is not None:
        # Loopback only: Funnel's /guess mount is the one way in from outside.
        socks.append(_listen("127.0.0.1", GUEST_PORT))
    uvicorn.Server(_config()).run(sockets=socks)

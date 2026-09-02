"""Routes. Every action answers with the whole state so the page re-renders
from one object; every Spotify-touching route reports the budget it left.

Runs as one process under a systemd user unit, loopback only; tailscale
serve puts TLS in front of it on :10805.
"""

from __future__ import annotations

import html
import logging
import os
import re

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .spotify import DAILY_CAP, REDIRECT_URI, AuthNeeded, Cooldown, Spotify, SpotifyError
from .store import Store

log = logging.getLogger("uvicorn.error")

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9]{32}$")

store = Store()
sp = Spotify(store)
app = FastAPI(title="wrapped-who")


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
        "<title>wrapped-who</title>"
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
    return RedirectResponse("/", status_code=303)


# ---- playlist & players (Task 6) ------------------------------------------


class PlaylistCreate(BaseModel):
    name: str = "Wrapped party 2025"


@app.post("/api/playlist")
def playlist_create(body: PlaylistCreate):
    _require_auth()
    blocked = sp.block_reason()
    if blocked:
        raise Cooldown(blocked)
    raise HTTPException(501, "not yet")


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

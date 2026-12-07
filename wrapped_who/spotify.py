"""Minimal Spotify client: PKCE auth, hard budget guards, the few endpoints
the game needs. A copy of playlistener's client on httpx.

Read `~/kode/spotify/sortify/CLAUDE.md` before touching the caps below. Every
number is set from observed damage: sibling projects earned 18h45m, ~24h and
~23h dev-mode bans. Two client IDs have tripped in the 650–800 calls/day
band; this app guards at 300. Quota is counted per developer account since
Jul 2026, so this app spends from the same pool as sortify, playlistener,
spotify-backup and spotify-autoqueuer through the shared account ledger.

Nothing here runs on its own: every call is a tap on the host's phone.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import threading
import time
import urllib.parse
from collections import deque

import httpx

from .account_ledger import (ACCOUNT_DAILY_CAP, AccountLedger, InCooldown,
                             LedgerFull, classify_429, quota_cooldown_until)
from .store import Store

log = logging.getLogger("uvicorn.error")

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
APP_NAME = "wrapped-who"

# Must byte-match a Redirect URI registered in the Spotify dashboard app.
REDIRECT_URI = os.environ.get(
    "WRAPPED_WHO_REDIRECT_URI", "https://mbp.tail916fc5.ts.net:10805/auth/callback"
)
SCOPES = " ".join([
    "playlist-read-private",
    "playlist-read-collaborative",
    "playlist-modify-private",      # create the party playlist
    "user-read-playback-state",     # devices
    "user-modify-playback-state",   # play / pause
])

DAILY_CAP = 300
WINDOW_CAP = 12          # calls per rolling 60 s
MIN_CALL_SPACING = 0.3   # seconds between consecutive calls
# After any cooldown ends, stay silent this much longer. Resuming the instant
# one lifted is what earned the 2026-08-13 ban 70 minutes later.
QUIET_AFTER_COOLDOWN = 6 * 3600

# Feb-2026 dev-mode API: playlist entries are "items" containing an "item".
# `added_by(id)` is what the whole game keys on — measured populated for other
# users on a playlist this account owns (spotify-backup's crawl, Aug 2026).
ITEM_FIELDS = ("items(added_by(id),is_local,item(id,uri,name,duration_ms,"
               "artists(name),album(images))),next")
PLAYLIST_DESCRIPTION = "Add your Spotify Wrapped top songs"


class AuthNeeded(Exception):
    pass


class Cooldown(Exception):
    """Raised instead of calling when the account is resting. Not an error."""


class SpotifyError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message
        super().__init__(f"Spotify API {status}: {message}")


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def build_auth_url(client_id: str, challenge: str, state: str) -> str:
    return AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPES,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
        "state": state,
    })


def _fmt_duration(seconds: float) -> str:
    seconds = int(max(seconds, 0))
    hrs, rem = divmod(seconds, 3600)
    return f"~{hrs}h {rem // 60}m" if hrs else f"~{max(rem // 60, 1)} min"


def _parse_retry_after(value: str | None, default: int = 2) -> int:
    """Retry-After is usually delta-seconds, but RFC 7231 also permits an
    HTTP-date, which int() rejects with ValueError. Fall back to `default`
    rather than let a 429 handler crash on a header we can't parse."""
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _error_message(body: bytes) -> str:
    try:
        err = json.loads(body).get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
    except (ValueError, AttributeError):
        pass
    return body.decode(errors="replace")[:300]


class Spotify:
    def __init__(self, store: Store, transport: httpx.BaseTransport | None = None):
        self.store = store
        self.ledger = AccountLedger(APP_NAME)
        self.http = httpx.Client(timeout=25, transport=transport)
        self._window: deque[float] = deque()
        self._last_call = 0.0
        self._lock = threading.Lock()
        # Separate from _lock (which guards token refresh) so the two can never
        # nest or deadlock. Serializes the whole pace-and-record section below —
        # a check-then-append on a plain deque across threads (Task 4 wires
        # FastAPI sync routes, which Starlette runs in a threadpool) is how two
        # requests could both see room under WINDOW_CAP and both proceed.
        # Serializing here costs nothing real: this app makes at most one call
        # per tap on one phone.
        self._pace_lock = threading.Lock()

    # ---- state ------------------------------------------------------------

    def authed(self) -> bool:
        return bool(self.store.tokens().get("refresh_token"))

    def user_id(self) -> str | None:
        return self.store.tokens().get("user_id")

    def spent_today(self) -> int:
        usage = self.store.usage()
        return int(usage.get("count", 0)) if usage.get("day") == time.strftime("%Y-%m-%d") else 0

    def own_cooldown_until(self) -> float:
        # Re-read from disk every time: a fresh process must not forget one.
        return float(self.store.tokens().get("cooldown_until", 0) or 0)

    def cooldown_until(self) -> float:
        return max(self.own_cooldown_until(), self.ledger.cooldown()[0])

    def quiet_until(self) -> float:
        # This applies QUIET_AFTER_COOLDOWN after ANY cooldown — a brief rate
        # limit (seconds) gets the same 6h quiet period as a quota trip, so
        # one 429 mid-party can lock every Spotify-touching route (play,
        # skip, reveal's owner lookups are none, but retry/again/new all go
        # through the client) for the rest of the night with no way out in
        # the UI. The 6h number was inherited from sortify/spotify-autoqueuer,
        # where it silences *background* jobs after a cooldown — this app has
        # no background job, only a tap on the host's phone, so the rationale
        # that earned the 6h doesn't obviously transfer. A reviewer flagged
        # this; the ruling was: it's a guard, guards don't move without the
        # account owner's decision, so it's left as-is. Whether to narrow this
        # to quota trips only (leaving rate limits to their own short cooldown)
        # is an open question for the account's owner, not a judgment call for
        # whoever is debugging a dead app at a party.
        cd = self.cooldown_until()
        return cd + QUIET_AFTER_COOLDOWN if cd else 0.0

    def block_reason(self) -> str | None:
        """Why this app must not call right now — None means it may."""
        now = time.time()
        if now < self.cooldown_until():
            until, source, reason = self.ledger.cooldown()
            whose = ""
            if until > self.own_cooldown_until() and source:
                kind = "daily quota" if reason == "quota" else "rate limit"
                whose = f" (account-wide {kind}, recorded by {source})"
            return f"in Spotify cooldown{whose} ({_fmt_duration(self.cooldown_until() - now)} left)"
        if now < self.quiet_until():
            return f"post-cooldown quiet period ({_fmt_duration(self.quiet_until() - now)} left)"
        if self.spent_today() >= DAILY_CAP:
            return f"daily budget spent ({DAILY_CAP} calls) — resting until midnight"
        return None

    def _spend(self) -> None:
        today = time.strftime("%Y-%m-%d")
        usage = self.store.usage()
        if usage.get("day") != today:
            usage = {"day": today, "count": 0}
        if usage["count"] >= DAILY_CAP:
            raise Cooldown(f"daily budget spent ({DAILY_CAP} calls) — resting until midnight")
        # Everything that reads or mutates the pacing state (_window, _last_call)
        # is one critical section: prune, cap-check, sleep-to-comply, the
        # MIN_CALL_SPACING wait, then the append/assignment that records this
        # call. Held for the whole span so no other thread's call can slip
        # through the window-cap check while this one is waiting.
        with self._pace_lock:
            now = time.time()
            while self._window and now - self._window[0] > 60:
                self._window.popleft()
            if len(self._window) >= WINDOW_CAP:
                time.sleep(max(0.0, 60 - (now - self._window[0]) + 0.05))
            wait = self._last_call + MIN_CALL_SPACING - time.time()
            if wait > 0:
                time.sleep(wait)
            now = time.time()
            self._window.append(now)
            self._last_call = now
        try:
            self.ledger.spend(app_cap=DAILY_CAP, account_cap=ACCOUNT_DAILY_CAP)
        except InCooldown as exc:
            raise Cooldown(str(exc)) from None
        except LedgerFull as exc:
            raise Cooldown(str(exc)) from None
        usage["count"] += 1
        self.store.save_usage(usage)

    # ---- auth -------------------------------------------------------------

    def start_auth(self, client_id: str) -> str:
        verifier, challenge = pkce_pair()
        state = secrets.token_urlsafe(16)
        tokens = self.store.tokens()
        tokens.update({"client_id": client_id, "pending": {"verifier": verifier, "state": state}})
        self.store.save_tokens(tokens)
        self.store.save_config({**self.store.config(), "client_id": client_id})
        return build_auth_url(client_id, challenge, state)

    def finish_auth(self, code: str, state: str) -> None:
        tokens = self.store.tokens()
        pending = tokens.get("pending")
        if not pending:
            raise SpotifyError(400, "no sign-in in progress — start again")
        if state != pending["state"]:
            raise SpotifyError(400, "sign-in state mismatch — start again")
        resp = self.http.post(TOKEN_URL, data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "client_id": tokens["client_id"],
            "code_verifier": pending["verifier"],
        })
        if resp.status_code != 200:
            raise SpotifyError(resp.status_code, _error_message(resp.content))
        tokens.pop("pending", None)
        self._store_tokens(resp.json(), tokens)
        # One call, once per login: the host's user id names the playlist owner
        # and lets the roster label the host's own songs.
        me = self.request("GET", "/me") or {}
        if me.get("id"):
            self.store.save_tokens({**self.store.tokens(), "user_id": me["id"],
                                    "display_name": me.get("display_name") or me["id"]})

    def _store_tokens(self, payload: dict, base: dict | None = None) -> None:
        tokens = base if base is not None else self.store.tokens()
        tokens["access_token"] = payload["access_token"]
        tokens["expires_at"] = time.time() + int(payload.get("expires_in", 3600)) - 60
        if payload.get("scope"):
            tokens["scope"] = payload["scope"]
        # Spotify rotates refresh tokens; a response without one means keep the
        # old one — overwriting it with None would lock us out permanently.
        if payload.get("refresh_token"):
            tokens["refresh_token"] = payload["refresh_token"]
        self.store.save_tokens(tokens)

    def _access_token(self) -> str:
        with self._lock:
            tokens = self.store.tokens()
            if not tokens.get("refresh_token"):
                raise AuthNeeded("not signed in to Spotify")
            if tokens.get("access_token") and time.time() < float(tokens.get("expires_at", 0)):
                return tokens["access_token"]
            resp = self.http.post(TOKEN_URL, data={
                "grant_type": "refresh_token",
                "refresh_token": tokens["refresh_token"],
                "client_id": tokens["client_id"],
            })
            if resp.status_code != 200:
                raise AuthNeeded(f"token refresh failed ({resp.status_code}) — sign in again")
            self._store_tokens(resp.json(), tokens)
            return tokens["access_token"]

    # ---- requests ---------------------------------------------------------

    def request(self, method: str, path: str, params: dict | None = None,
                json: dict | None = None) -> dict | None:
        blocked = self.block_reason()
        if blocked:
            raise Cooldown(blocked)
        url = path if path.startswith("http") else API + path
        for attempt in range(3):
            self._spend()
            try:
                resp = self.http.request(
                    method, url, params=params, json=json,
                    headers={"Authorization": f"Bearer {self._access_token()}"},
                )
            except httpx.HTTPError as exc:
                # Timeout, DNS failure, tailnet blip — nothing Spotify said,
                # so it isn't a SpotifyError from Spotify's own response;
                # give the host a plain message instead of a bare 500.
                raise SpotifyError(502, "couldn't reach Spotify") from exc
            if resp.status_code == 401 and attempt == 0:
                if b"Permissions missing" in resp.content:
                    raise SpotifyError(401, "token lacks a scope — sign in again")
                self.store.save_tokens({**self.store.tokens(), "expires_at": 0})
                continue
            if resp.status_code == 429:
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                kind = classify_429(resp.content, retry_after)
                # Spec: "one wait-and-retry inside the client if Retry-After
                # <= 60s" — exactly one retry, so this only fires on the
                # first attempt (attempt == 0), never a second time.
                if kind == "rate" and retry_after <= 60 and attempt < 1:
                    time.sleep(retry_after)
                    continue
                now = time.time()
                until = (quota_cooldown_until(now, retry_after)
                         if kind == "quota" else now + retry_after)
                self.store.save_tokens({**self.store.tokens(), "cooldown_until": until})
                self.ledger.note_cooldown(until, reason=kind)
                label = "daily quota spent" if kind == "quota" else "rate limit hit"
                raise Cooldown(f"{label} — cooldown {_fmt_duration(until - now)}. "
                               "Let it rest; retrying extends it.")
            if resp.status_code >= 400:
                raise SpotifyError(resp.status_code, _error_message(resp.content))
            if resp.status_code == 204 or not resp.content.strip():
                return None
            try:
                return resp.json()
            except ValueError:
                # Player commands sometimes answer 200 with a body that isn't
                # JSON; the command worked, there is just nothing to read.
                return None
        raise Cooldown("rate limited, gave up")

    # ---- endpoints ----------------------------------------------------------

    def create_playlist(self, name: str) -> dict:
        """Create the party playlist, collaborative and private. 2 or 4 calls:
        create + read-back normally, plus a PUT and a second read-back only
        when the create did not honour `collaborative`.

        Whether the CREATE honours `collaborative` is unverified for this
        API vintage (sortify found `public` similarly unverified), so the
        flag is read back and, only if it did not stick, set with a PUT
        (`PUT /playlists/{id}` is the path sortify verified on 2026-08-31).
        The first real creation logs which branch ran.
        """
        created = self.request("POST", "/me/playlists", json={
            "name": name, "public": False, "collaborative": True,
            "description": PLAYLIST_DESCRIPTION,
        }) or {}
        playlist_id = created.get("id")
        if not playlist_id:
            raise SpotifyError(502, "playlist created without an id")
        flags = self._playlist_flags(playlist_id)
        if not flags.get("collaborative"):
            log.info("create_playlist: collaborative not honoured on create; setting via PUT")
            self.request("PUT", f"/playlists/{playlist_id}",
                         json={"collaborative": True, "public": False})
            flags = self._playlist_flags(playlist_id)
        else:
            log.info("create_playlist: collaborative honoured on create")
        return {"id": playlist_id, "name": flags.get("name") or name,
                "collaborative": bool(flags.get("collaborative"))}

    def _playlist_flags(self, playlist_id: str) -> dict:
        return self.request("GET", f"/playlists/{playlist_id}",
                            params={"fields": "id,name,collaborative,public"}) or {}

    def playlist_items(self, playlist_id: str, max_pages: int = 5) -> list[dict]:
        """Raw entries, 100 per call. 5 pages = 500 songs, far past any party."""
        items: list[dict] = []
        page = self.request("GET", f"/playlists/{playlist_id}/items",
                            params={"limit": 100, "fields": ITEM_FIELDS}) or {}
        pages = 1
        while True:
            items.extend(page.get("items") or [])
            nxt = page.get("next")
            if not nxt or pages >= max_pages:
                return items
            page = self.request("GET", nxt) or {}
            pages += 1

    def user_display_name(self, user_id: str) -> str | None:
        """None on any failure: Development Mode may withhold other users'
        profiles, and a missing name is not worth an error — the roster
        shows the id and the host renames."""
        try:
            profile = self.request("GET", f"/users/{urllib.parse.quote(user_id)}") or {}
        except SpotifyError as exc:
            log.info("user_display_name(%s): %s", user_id, exc)
            return None
        return profile.get("display_name") or None

    def tracks_by_ids(self, ids: list[str]) -> list[dict]:
        """Raw track objects for known ids, in the order asked, 50 per call.
        The catalogue, not anyone's playlist — Development Mode allows it.
        Ids Spotify can't resolve come back as null and are dropped."""
        out: list[dict] = []
        for i in range(0, len(ids), 50):
            chunk = ids[i:i + 50]
            data = self.request("GET", "/tracks", params={"ids": ",".join(chunk)}) or {}
            out.extend(t for t in (data.get("tracks") or []) if t)
        return out

    def search_track(self, query: str) -> dict | None:
        """Best match for a pasted title, or None. One call per query — the
        host sees what matched before it counts."""
        data = self.request("GET", "/search", params={
            "q": query, "type": "track", "limit": 1, "market": "NO"}) or {}
        items = (data.get("tracks") or {}).get("items") or []
        return items[0] if items else None

    def devices(self) -> list[dict]:
        return (self.request("GET", "/me/player/devices") or {}).get("devices") or []

    def play(self, uri: str, device_id: str | None = None) -> None:
        params = {"device_id": device_id} if device_id else None
        self.request("PUT", "/me/player/play", params=params, json={"uris": [uri]})

    def pause(self) -> None:
        self.request("PUT", "/me/player/pause")

    def player_queue(self) -> dict:
        """What plays now and the queue after it, as track ids. Spotify may
        play a relinked copy of a track; its original id is used then, so it
        matches the id the game stored."""
        data = self.request("GET", "/me/player/queue") or {}

        def tid(item):
            if not isinstance(item, dict):
                return None
            return (item.get("linked_from") or {}).get("id") or item.get("id")
        return {"current": tid(data.get("currently_playing")),
                "queue": [tid(i) for i in data.get("queue") or []]}

    def add_to_queue(self, uri: str) -> None:
        self.request("POST", "/me/player/queue", params={"uri": uri})

    def skip_next(self) -> None:
        self.request("POST", "/me/player/next")

    def now_playing(self) -> dict | None:
        return self.request("GET", "/me/player")

"""The guest key: a short-lived link that lets friends join from their phones.

Pure functions over the game dict. The key lives while the host is active and
ends after KEY_IDLE_SECONDS without activity. Never imports app.py.
"""

from __future__ import annotations

import secrets

KEY_IDLE_SECONDS = 3 * 3600
MAX_PHONES = 20


def new_guest(now: float) -> dict:
    return {"key": secrets.token_urlsafe(16), "last_activity": now, "devices": {}}


def guest_live(game: dict, now: float) -> bool:
    guest = game.get("guest")
    return bool(guest) and now - guest["last_activity"] < KEY_IDLE_SECONDS


def touch(game: dict, now: float) -> None:
    if game.get("guest"):
        game["guest"]["last_activity"] = now


def end_guest(game: dict) -> None:
    game["guest"] = None
    game["host_player"] = None


def guest_link(origin: str, game: dict, now: float) -> str | None:
    if not guest_live(game, now):
        return None
    return f"{origin}/{game['guest']['key']}/"

"""The guest key: a short-lived link that lets friends join from their phones.

Pure functions over the game dict. The key lives while the host is active and
ends after KEY_IDLE_SECONDS without activity. Never imports app.py.
"""

from __future__ import annotations

import secrets

from . import game as g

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


def _phase(game: dict) -> str:
    if game.get("lobby") or not game["rounds"]:
        return "lobby"
    if g.is_done(game):
        return "done"
    return "reveal" if game["revealed"] else "round"


def guest_view(game: dict, player_id: str | None, now: float) -> dict:
    """What one phone may see. Before Reveal nothing in it depends on who
    owns the song: no owner ids, no owner names as owners, no track fields,
    so an owner's phone gets the same answer as everyone else's apart from
    "you", "names" and their own guess."""
    guest = game.get("guest") or {}
    devices = guest.get("devices") or {}
    if player_id is None or player_id not in game["players"]:
        held = set(devices.values())
        if game.get("host_player"):
            held.add(game["host_player"])
        choices = sorted(({"id": pid, "name": p["name"]} for pid, p in game["players"].items()
                          if pid not in held),
                         key=lambda c: c["name"].casefold())
        return {"phase": "join", "choices": choices, "can_add": len(devices) < MAX_PHONES}
    phase = _phase(game)
    rnd = g.current_round(game) if phase in ("round", "reveal") else None
    view = {
        "phase": phase,
        "you": {"id": player_id, "name": game["players"][player_id]["name"]},
        "names": g.name_choices(game, player_id),
        "round": game["cursor"] + 1,
        "total": len(game["rounds"]),
        "my_guess": rnd["guesses"].get(player_id) if rnd else None,
    }
    if phase == "reveal":
        try:
            track = g.track_for_round(game, rnd)
            song = {"title": track["title"], "artists": track["artists"], "cover": track["cover"]}
        except KeyError:
            song = None
        results = g.round_results(game, rnd)
        view.update({
            "song": song,
            "owners": g.owner_names(game, rnd),
            "results": sorted(({"name": game["players"][pid]["name"], "result": res}
                               for pid, res in results.items()),
                              key=lambda r: r["name"].casefold()),
            "scores": g.scores(game)[:5],
        })
    elif phase == "done":
        view["scores"] = g.scores(game)
    return view

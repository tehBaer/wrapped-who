"""The guest key: a short-lived link that lets friends join from their phones.

Pure functions over the game dict. The key lives while the host is active and
ends after KEY_IDLE_SECONDS without activity, and in any case KEY_MAX_AGE_SECONDS
after it was made: activity (a join from anyone holding the link) cannot keep
it alive for ever. Never imports app.py.
"""

from __future__ import annotations

import secrets

from . import game as g

KEY_IDLE_SECONDS = 3 * 3600
KEY_MAX_AGE_SECONDS = 12 * 3600
MAX_PHONES = 20                  # phones holding a name, and players the guest page made
JOINED = "joined"                # set on players the guest page created ("I'm not on the list")


def songs_settable(player: dict) -> bool:
    """A phone may set a name's songs when it has none, or when a phone set
    them; never over a list the host added."""
    return not player["tracks"] or bool(player.get("from_phone"))


def new_guest(now: float) -> dict:
    return {"key": secrets.token_urlsafe(16), "created": now, "last_activity": now, "devices": {}}


def _created(guest: dict) -> float:
    """When the key was made. A guest stored before `created` existed counts
    from its last activity (and `touch` pins that, see below)."""
    return guest.get("created", guest["last_activity"])


def guest_live(game: dict, now: float) -> bool:
    guest = game.get("guest")
    return (bool(guest) and now - guest["last_activity"] < KEY_IDLE_SECONDS
            and now - _created(guest) < KEY_MAX_AGE_SECONDS)


def touch(game: dict, now: float) -> None:
    guest = game.get("guest")
    if guest:
        # An old guest without `created` gets one before activity moves on,
        # so its ceiling is fixed from here and touching can't push it.
        guest.setdefault("created", guest["last_activity"])
        guest["last_activity"] = now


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
        # Join refuses a typed name when either cap is reached; offer it only when it can work.
        made = sum(1 for p in game["players"].values() if p.get(JOINED))
        return {"phase": "join", "choices": choices,
                "can_add": len(devices) < MAX_PHONES and made < MAX_PHONES}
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
    if phase == "lobby" and not game["rounds"]:
        # Their own count only, and only before the game: the lobby offers the
        # paste box. Mid-game every phone's view stays alike.
        view["songs"] = len(game["players"][player_id]["tracks"])
        view["songs_locked"] = not songs_settable(game["players"][player_id])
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
            "scores": g.scores(game),               # everyone, between every round
        })
    elif phase == "done":
        view["scores"] = g.scores(game)
    return view

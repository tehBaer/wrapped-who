"""Pure game logic. No I/O, no Spotify, no clock — everything is passed in.

The game dict shape is `store.EMPTY_GAME`; these functions mutate the dict
they are given and hand it back so a route can `save_game(advance(game))`.
"""

from __future__ import annotations

import re

PLAYLIST_URL = "https://open.spotify.com/playlist/"

# Spotify ids are 22 base-62 characters. Links may carry an /intl-xx/ segment
# and a ?si= tail; URIs are bare.
_ID = r"([A-Za-z0-9]{22})"
_TRACK_LINK = re.compile(r"(?:open\.spotify\.com/(?:intl-[a-z]+/)?track/|spotify:track:)" + _ID)
_PLAYLIST_LINK = re.compile(r"(?:open\.spotify\.com/(?:intl-[a-z]+/)?playlist/|spotify:playlist:)" + _ID)
_NUMBERING = re.compile(r"^\s*(?:\d+\s*[.):-]|[-*•])\s*")
PASTE_PREFIX = "paste:"


def playlist_url(playlist_id: str) -> str:
    return PLAYLIST_URL + playlist_id


def track_from_item(entry: dict) -> dict | None:
    """One playlist entry reduced to what the game shows and plays.

    Local files have no playable uri and often no id; an item without an id
    is one Spotify could not resolve (removed, region-locked). Both are
    skipped and counted by the caller so the host sees why a friend shows
    nine songs rather than ten.
    """
    item = entry.get("item") or {}
    if entry.get("is_local") or not item.get("id"):
        return None
    images = (item.get("album") or {}).get("images") or []
    return {
        "id": item["id"],
        "uri": item.get("uri") or f"spotify:track:{item['id']}",
        "title": item.get("name") or "(untitled)",
        "artists": [a.get("name") for a in (item.get("artists") or []) if a.get("name")],
        "cover": images[0].get("url") if images else None,
        "duration_ms": int(item.get("duration_ms") or 0),
    }


def parse_paste(text: str) -> dict:
    """Sort a pasted blob into what it holds, in order, without duplicates.

    Returns {"tracks": [id], "playlists": [id], "queries": [str]}. A line
    with a track link is exact; a playlist link is noted so the caller can
    say why it can't be read; anything else is a song to search for, with
    "1." / "- " numbering stripped so a copied top-10 list pastes as-is.
    """
    tracks: list[str] = []
    playlists: list[str] = []
    queries: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        hit = _TRACK_LINK.search(line)
        if hit:
            if hit.group(1) not in tracks:
                tracks.append(hit.group(1))
            continue
        hit = _PLAYLIST_LINK.search(line)
        if hit:
            if hit.group(1) not in playlists:
                playlists.append(hit.group(1))
            continue
        q = _NUMBERING.sub("", line).strip()
        if q and q not in queries:
            queries.append(q)
    return {"tracks": tracks, "playlists": playlists, "queries": queries}


def player_key(name: str) -> str:
    """Roster key for a pasted friend: stable for the same name, so pasting
    again replaces their list instead of adding a second copy of them."""
    slug = "".join(ch for ch in name.lower() if ch.isalnum())[:24]
    return PASTE_PREFIX + (slug or "friend")


def group_items(entries: list[dict], names: dict[str, str],
                existing: dict | None = None) -> tuple[dict, int]:
    """(players, skipped). Players keyed by the adder's Spotify user id.

    A name already chosen for a player in `existing` wins over the looked-up
    display name: the host renamed them on purpose. A player absent from the
    playlist now is dropped — `existing` only contributes names.
    """
    players: dict[str, dict] = {}
    skipped = 0
    for entry in entries:
        user_id = (entry.get("added_by") or {}).get("id")
        track = track_from_item(entry)
        if not user_id or track is None:
            skipped += 1
            continue
        if user_id not in players:
            kept = ((existing or {}).get(user_id) or {}).get("name")
            players[user_id] = {"name": kept or names.get(user_id) or user_id, "tracks": []}
        if all(t["id"] != track["id"] for t in players[user_id]["tracks"]):
            players[user_id]["tracks"].append(track)
    return players, skipped


def build_rounds(players: dict, rng) -> list[dict]:
    """Distinct tracks across all players, owners collected, order shuffled.

    A song in two friends' lists is one round with two owners — the reveal
    names both. `rng` is injected (random.SystemRandom in the app) so a test
    can pin the order.
    """
    owners: dict[str, list[str]] = {}
    order: list[str] = []
    for user_id, player in players.items():
        for track in player["tracks"]:
            if track["id"] not in owners:
                owners[track["id"]] = []
                order.append(track["id"])
            owners[track["id"]].append(user_id)
    rounds = [{"track_id": tid, "owners": owners[tid], "skipped": False} for tid in order]
    rng.shuffle(rounds)
    return rounds


def is_done(game: dict) -> bool:
    return game["cursor"] >= len(game["rounds"])


def current_round(game: dict) -> dict | None:
    return None if is_done(game) else game["rounds"][game["cursor"]]


def track_for_round(game: dict, round_: dict) -> dict:
    """The track object for a round, tried across every owner in order.

    A player can be deleted mid-game (`DELETE /api/players/{id}`), which
    would otherwise turn an upcoming round for that owner into a KeyError —
    a 500 on the host's phone. The client's own `trackFor` (app.js) already
    falls back across the remaining owners for exactly this reason; this
    mirrors it so the server is no more brittle than the page it serves.
    Raises KeyError only when no listed owner remains or none of the
    remaining owners still carry the track: a hand-edited or truncated game
    file, and a loud failure beats playing nothing.
    """
    for user_id in round_["owners"]:
        owner = game["players"].get(user_id)
        if owner is None:
            continue
        for track in owner["tracks"]:
            if track["id"] == round_["track_id"]:
                return track
    raise KeyError(round_["track_id"])


def owner_names(game: dict, round_: dict) -> list[str]:
    return [game["players"][uid]["name"] for uid in round_["owners"] if uid in game["players"]]


def reveal(game: dict) -> dict:
    game["revealed"] = True
    return game


def advance(game: dict) -> dict:
    game["cursor"] = min(game["cursor"] + 1, len(game["rounds"]))
    game["revealed"] = False
    game["started_at"] = None
    return game


def skip(game: dict) -> dict:
    rnd = current_round(game)
    if rnd is not None:
        rnd["skipped"] = True
    return advance(game)

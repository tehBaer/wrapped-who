"""On-disk state: config, tokens, the local call ledger, and the one game.

Four files because they have different lifetimes and blast radii.
`tokens.json` is a credential and is written 0600. `usage.json` must survive
everything — losing it resets the day's recorded spend and would let a
restart spend the daily budget a second time, which is how sibling projects
earned multi-hour bans. `game.json` is the party; losing it costs a re-read.

Every write goes through `_atomic` so a crash mid-write cannot leave a
half-serialised ledger that reads back as zero calls spent.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading

DATA_DIR = os.environ.get(
    "WRAPPED_WHO_DATA",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data"),
)

# Every route that loads and then saves the game holds this for the whole route,
# so two phones answering at once cannot overwrite each other's change.
GAME_LOCK = threading.RLock()

EMPTY_GAME: dict = {
    "playlist": None,      # {"id", "name", "url", "collaborative"}
    "players": {},         # user_id -> {"name", "tracks": [...]}
    "read_at": None,
    "rounds": [],          # [{"track_id", "owners", "skipped", "guesses", "group_pick"}]
    "cursor": 0,
    "revealed": False,
    "device_id": None,
    "started_at": None,
    "mode": None,          # "one_screen" | "own_phones"
    "lobby": False,
    "guest": None,         # {"key", "last_activity", "devices": {cookie: player_id}}
    "host_player": None,
    "songs_from": 1,       # the stretch of each list a game uses: song number from…
    "songs_to": 10,        # …to (1-based, both included, 1–100)
    "songs_pick": "top",   # "top": all of that stretch; "random": songs_each of it at random
    "songs_each": 10,      # how many at random (1–100)
}


def _atomic(path: str, payload: dict, mode: int | None = None) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True, ensure_ascii=False)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _read(path: str, default: dict) -> dict:
    try:
        with open(path) as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else copy.deepcopy(default)
    except (FileNotFoundError, json.JSONDecodeError):
        return copy.deepcopy(default)


class Store:
    def __init__(self, data_dir: str = DATA_DIR):
        self.dir = data_dir
        os.makedirs(self.dir, exist_ok=True)

    def _p(self, name: str) -> str:
        return os.path.join(self.dir, name)

    def config(self) -> dict:
        return _read(self._p("config.json"), {})

    def save_config(self, cfg: dict) -> None:
        _atomic(self._p("config.json"), cfg)

    def tokens(self) -> dict:
        return _read(self._p("tokens.json"), {})

    def save_tokens(self, tokens: dict) -> None:
        _atomic(self._p("tokens.json"), tokens, mode=0o600)

    def usage(self) -> dict:
        return _read(self._p("usage.json"), {})

    def save_usage(self, usage: dict) -> None:
        _atomic(self._p("usage.json"), usage)

    def game(self) -> dict:
        # Merge over EMPTY_GAME so a file from an older shape still has every key,
        # and give rounds saved before guests their per-round keys too.
        game = {**copy.deepcopy(EMPTY_GAME), **_read(self._p("game.json"), {})}
        for rnd in game["rounds"]:
            rnd.setdefault("guesses", {})
            rnd.setdefault("group_pick", None)
        return game

    def save_game(self, game: dict) -> None:
        _atomic(self._p("game.json"), game)

    def clear_game(self) -> None:
        _atomic(self._p("game.json"), copy.deepcopy(EMPTY_GAME))

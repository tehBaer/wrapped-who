import json
import os
import stat

from wrapped_who.store import EMPTY_GAME, Store


def test_defaults_when_files_missing(store):
    assert store.config() == {}
    assert store.tokens() == {}
    assert store.usage() == {}
    assert store.game() == EMPTY_GAME


def test_round_trip_and_atomic_write(store):
    store.save_game({**EMPTY_GAME, "cursor": 3})
    assert store.game()["cursor"] == 3
    leftovers = [f for f in os.listdir(store.dir) if f.endswith(".tmp")]
    assert leftovers == []


def test_tokens_are_private(store):
    store.save_tokens({"refresh_token": "r"})
    mode = stat.S_IMODE(os.stat(os.path.join(store.dir, "tokens.json")).st_mode)
    assert mode == 0o600


def test_clear_game_restores_empty(store):
    store.save_game({**EMPTY_GAME, "cursor": 9})
    store.clear_game()
    assert store.game() == EMPTY_GAME


def test_corrupt_file_reads_as_default(store):
    with open(os.path.join(store.dir, "game.json"), "w") as fh:
        fh.write("{not json")
    assert store.game() == EMPTY_GAME


def test_empty_game_is_never_shared(store):
    g = store.game()
    g["players"]["x"] = {}
    assert store.game() == EMPTY_GAME


def test_old_game_file_gets_new_keys_as_defaults(store):
    old = {k: v for k, v in EMPTY_GAME.items()
           if k not in ("mode", "lobby", "guest", "host_player")}
    old["cursor"] = 4
    with open(os.path.join(store.dir, "game.json"), "w") as fh:
        json.dump(old, fh)
    g = store.game()
    assert g["cursor"] == 4
    assert (g["mode"], g["lobby"], g["guest"], g["host_player"]) == (None, False, None, None)
    g["players"]["x"] = {}
    assert store.game()["players"] == {}


def test_game_lock_is_reentrant():
    from wrapped_who.store import GAME_LOCK
    with GAME_LOCK:
        with GAME_LOCK:
            pass


def test_old_shape_rounds_get_guesses_and_group_pick(store):
    old = {k: v for k, v in EMPTY_GAME.items()
           if k not in ("mode", "lobby", "guest", "host_player")}
    old["rounds"] = [{"track_id": "t1", "owners": ["a"], "skipped": False},
                     {"track_id": "t2", "owners": ["b"], "skipped": False,
                      "guesses": {"a": "b"}, "group_pick": "b"}]
    with open(os.path.join(store.dir, "game.json"), "w") as fh:
        json.dump(old, fh)
    r1, r2 = store.game()["rounds"]
    assert r1["guesses"] == {} and r1["group_pick"] is None
    assert r2["guesses"] == {"a": "b"} and r2["group_pick"] == "b"

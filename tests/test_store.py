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

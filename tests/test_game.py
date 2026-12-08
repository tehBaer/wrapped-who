import random

import pytest

from wrapped_who import game as g
from wrapped_who.store import EMPTY_GAME


def item(track_id, added_by="u1", is_local=False, name=None, cover=True):
    return {
        "added_by": {"id": added_by} if added_by else None,
        "is_local": is_local,
        "item": {
            "id": track_id,
            "uri": f"spotify:track:{track_id}",
            "name": name or f"Song {track_id}",
            "duration_ms": 200000,
            "artists": [{"name": "Artist"}],
            "album": {"images": [{"url": "https://i/cover.jpg"}] if cover else []},
        } if track_id else None,
    }


def test_playlist_url():
    assert g.playlist_url("abc") == "https://open.spotify.com/playlist/abc"


def test_track_from_item_shape():
    t = g.track_from_item(item("t1"))
    assert t == {"id": "t1", "uri": "spotify:track:t1", "title": "Song t1",
                 "artists": ["Artist"], "cover": "https://i/cover.jpg", "duration_ms": 200000}


def test_track_from_item_skips_local_and_idless():
    assert g.track_from_item(item("t1", is_local=True)) is None
    assert g.track_from_item(item(None)) is None
    assert g.track_from_item(item("t2", cover=False))["cover"] is None


def test_group_items_by_adder_with_names_and_fallback():
    players, skipped = g.group_items(
        [item("t1", "u1"), item("t2", "u1"), item("t3", "u2"), item("t4", "u3")],
        names={"u1": "Anna", "u2": "Ben"},
    )
    assert skipped == 0
    assert players["u1"]["name"] == "Anna" and [t["id"] for t in players["u1"]["tracks"]] == ["t1", "t2"]
    assert players["u2"]["name"] == "Ben"
    assert players["u3"]["name"] == "u3"


def test_group_items_counts_skips_and_dedupes_within_player():
    players, skipped = g.group_items(
        [item("t1", "u1"), item("t1", "u1"), item("t2", "u1", is_local=True), item("t3", None)],
        names={},
    )
    assert skipped == 2
    assert [t["id"] for t in players["u1"]["tracks"]] == ["t1"]


def test_group_items_keeps_existing_rename():
    existing = {"u1": {"name": "Anna B", "tracks": []}}
    players, _ = g.group_items([item("t1", "u1")], names={"u1": "anna"}, existing=existing)
    assert players["u1"]["name"] == "Anna B"


def test_build_rounds_dedupes_with_shared_owners_and_uses_rng():
    players = {
        "u1": {"name": "A", "tracks": [g.track_from_item(item("t1")), g.track_from_item(item("t2"))]},
        "u2": {"name": "B", "tracks": [g.track_from_item(item("t2")), g.track_from_item(item("t3"))]},
    }
    class Reverse:
        def shuffle(self, xs): xs.reverse()
    rounds = g.build_rounds(players, Reverse())
    assert [r["track_id"] for r in rounds] == ["t3", "t2", "t1"]
    assert rounds[1]["owners"] == ["u1", "u2"]
    assert all(r["skipped"] is False for r in rounds)


def test_cursor_moves_and_done():
    players = {"u1": {"name": "A", "tracks": [g.track_from_item(item("t1")), g.track_from_item(item("t2"))]}}
    game = {**EMPTY_GAME, "players": players}
    game["rounds"] = g.build_rounds(players, random.Random(1))
    assert not g.is_done(game)
    first = g.current_round(game)
    assert g.track_for_round(game, first)["id"] == first["track_id"]
    assert g.owner_names(game, first) == ["A"]
    g.reveal(game)
    assert game["revealed"] is True
    g.advance(game)
    assert game["cursor"] == 1 and game["revealed"] is False
    g.skip(game)
    assert game["rounds"][1]["skipped"] is True
    assert g.is_done(game) and g.current_round(game) is None


def test_track_for_round_missing_player_raises():
    game = {**EMPTY_GAME, "rounds": [{"track_id": "zz", "owners": ["u9"], "skipped": False}]}
    with pytest.raises(KeyError):
        g.track_for_round(game, game["rounds"][0])


def test_track_for_round_falls_back_to_a_later_owner_still_present():
    # A round with two owners; the first owner was deleted mid-game
    # (DELETE /api/players/{id}) but the second still has the track — the
    # server must find it there rather than 500 on the missing first owner,
    # matching the client's own trackFor fallback in app.js.
    players = {"u2": {"name": "B", "tracks": [g.track_from_item(item("t1"))]}}
    game = {**EMPTY_GAME, "players": players,
            "rounds": [{"track_id": "t1", "owners": ["u1", "u2"], "skipped": False}]}
    assert g.track_for_round(game, game["rounds"][0])["id"] == "t1"


def test_track_for_round_raises_when_no_remaining_owner_has_it():
    game = {**EMPTY_GAME, "players": {},
            "rounds": [{"track_id": "t1", "owners": ["u1", "u2"], "skipped": False}]}
    with pytest.raises(KeyError):
        g.track_for_round(game, game["rounds"][0])


# --- guesses and scoring ---------------------------------------------------

from wrapped_who.game import (  # noqa: E402
    group_score, guessed_count, joined_ids, name_choices, played_rounds,
    record_guess, round_results, scores, set_group_pick,
)


def _game(players, owners_by_track, cursor=0, revealed=False):
    rounds = [{"track_id": t, "owners": o, "skipped": False, "guesses": {}, "group_pick": None}
              for t, o in owners_by_track]
    return {"players": players, "rounds": rounds, "cursor": cursor, "revealed": revealed,
            "guest": {"key": "k", "last_activity": 0, "devices": {"c1": "a", "c2": "b"}},
            "host_player": "h"}


SONG = [{"id": "x"}]
P = {"h": {"name": "Bjørn", "tracks": SONG}, "a": {"name": "anna", "tracks": SONG},
     "b": {"name": "Ben", "tracks": SONG}}


def test_players_without_songs_can_guess_but_are_never_a_choice():
    # Someone who joined with "I'm not on the list" can never be the answer,
    # so nobody gets their name as a button, and nobody can pick them.
    players = {**P, "j": {"name": "Jacobi", "tracks": []}}
    game = _game(players, [("t1", ["a"])])
    assert [c["id"] for c in name_choices(game, "j")] == ["a", "b", "h"]   # they still guess
    assert "j" not in [c["id"] for c in name_choices(game, "b")]
    assert "j" not in [c["id"] for c in name_choices(game, None)]
    record_guess(game, "j", 1, "a")
    with pytest.raises(ValueError):
        record_guess(game, "b", 1, "j")
    with pytest.raises(ValueError):
        set_group_pick(game, "j")


def test_owner_guess_is_ignored_others_score():
    game = _game(P, [("t1", ["a"])])
    record_guess(game, "a", 1, "b")          # decoy
    record_guess(game, "b", 1, "a")          # right
    record_guess(game, "h", 1, "b")          # wrong
    game["revealed"] = True
    assert round_results(game, game["rounds"][0]) == {"h": "wrong", "a": "own", "b": "right"}
    # points desc, then name casefold: "anna" < "bjørn"
    assert [(s["id"], s["points"]) for s in scores(game)] == [("b", 1), ("a", 0), ("h", 0)]


def test_shared_song_either_owner_right_neither_owner_scores():
    game = _game(P, [("t1", ["a", "b"])])
    record_guess(game, "h", 1, "b"); record_guess(game, "a", 1, "b"); game["revealed"] = True
    assert round_results(game, game["rounds"][0]) == {"h": "right", "a": "own", "b": "own"}


def test_guess_for_old_round_refused():
    game = _game(P, [("t1", ["a"]), ("t2", ["b"])], cursor=1)
    with pytest.raises(ValueError):
        record_guess(game, "h", 1, "a")
    assert game["rounds"][1]["guesses"] == {}


def test_guess_refused_after_reveal_and_for_unknown():
    game = _game(P, [("t1", ["a"])], revealed=True)
    with pytest.raises(ValueError):
        record_guess(game, "h", 1, "a")
    game["revealed"] = False
    for args in [("h", 1, "zz"), ("zz", 1, "a")]:
        with pytest.raises(ValueError):
            record_guess(game, *args)


def test_guess_can_change_until_reveal():
    game = _game(P, [("t1", ["a"])])
    record_guess(game, "h", 1, "b"); record_guess(game, "h", 1, "a")
    assert game["rounds"][0]["guesses"] == {"h": "a"}


def test_name_choices_same_for_owner_and_others():
    game = _game(P, [("t1", ["a"])])
    # Everyone sees every name, their own too: the owner's list is everyone's list.
    assert [c["id"] for c in name_choices(game, "a")] == ["a", "b", "h"]
    assert [c["id"] for c in name_choices(game, "b")] == ["a", "b", "h"]


def test_a_player_may_guess_their_own_name_and_it_never_scores():
    game = _game(P, [("t1", ["a"]), ("t2", ["b"])])
    record_guess(game, "a", 1, "a")          # own song, own name: "own", no point
    game["revealed"] = True
    assert next(s for s in scores(game) if s["id"] == "a")["points"] == 0
    game["revealed"] = False; game["cursor"] = 1
    record_guess(game, "a", 2, "a")          # someone else's song, own name: just wrong
    game["revealed"] = True
    assert next(s for s in scores(game) if s["id"] == "a")["points"] == 0


def test_guessed_count_includes_owner_decoy():
    game = _game(P, [("t1", ["a"])])
    record_guess(game, "a", 1, "b")
    assert guessed_count(game) == {"guessed": 1, "of": 3}


def test_skipped_rounds_dont_score_and_group_score():
    game = _game(P, [("t1", ["a"]), ("t2", ["b"]), ("t3", ["h"])], cursor=2)
    game["rounds"][0]["group_pick"] = "a"; game["rounds"][1]["skipped"] = True
    set_group_pick(game, "a")                 # current round t3, wrong
    assert game["revealed"] is True
    assert group_score(game) == {"right": 1, "played": 2}
    assert [r["track_id"] for r in played_rounds(game)] == ["t1", "t3"]


def test_set_group_pick_refused_when_done_or_unknown():
    game = _game(P, [("t1", ["a"])], cursor=1)
    with pytest.raises(ValueError):
        set_group_pick(game, "a")
    game["cursor"] = 0
    with pytest.raises(ValueError):
        set_group_pick(game, "zz")
    assert game["revealed"] is False


def test_one_screen_game_without_guest_or_host_player():
    for extra in ({}, {"guest": None, "host_player": None}):
        game = {k: v for k, v in _game(P, [("t1", ["a"])]).items()
                if k not in ("guest", "host_player")}
        game.update(extra)
        assert joined_ids(game) == []
        assert guessed_count(game) == {"guessed": 0, "of": 0}
        assert [c["id"] for c in name_choices(game, None)] == ["a", "b", "h"]


def test_joined_ids_dedupes_and_drops_deleted_players():
    game = _game(P, [("t1", ["a"])])
    game["guest"]["devices"] = {"c1": "a", "c2": "a", "c3": "gone"}
    game["host_player"] = "a"
    assert joined_ids(game) == ["a"]


def test_build_rounds_takes_each_players_top_n_only():
    players = {
        "u1": {"name": "A", "tracks": [g.track_from_item(item(t)) for t in ("t1", "t2", "t3")]},
        "u2": {"name": "B", "tracks": [g.track_from_item(item(t)) for t in ("t4", "t1")]},
    }
    rounds = g.build_rounds(players, random.Random(1), per_player=1)
    assert sorted(r["track_id"] for r in rounds) == ["t1", "t4"]
    # t1 is A's #1 and B's #2: it is in both lists, so both own it, whatever
    # part of each list the game plays (2026-12-08: one rule for every mode).
    assert next(r for r in rounds if r["track_id"] == "t1")["owners"] == ["u1", "u2"]


def test_build_rounds_random_picks_n_from_each_whole_list():
    mk = lambda t: g.track_from_item(item(t))
    players = {"u1": {"name": "A", "tracks": [mk(f"a{i}") for i in range(10)] + [mk("both")]},
               "u2": {"name": "B", "tracks": [mk("both"), mk("b1"), mk("b2")]}}
    seen = set()
    for seed in range(30):
        rounds = g.build_rounds(players, random.Random(seed), per_player=2, pick="random")
        ids = [r["track_id"] for r in rounds]
        a_ids = [t for t in ids if t.startswith("a")]
        assert len(ids) == len(set(ids)) and len(a_ids) <= 2
        seen.update(a_ids)
        both = next((r for r in rounds if r["track_id"] == "both"), None)
        if both:      # in both whole lists: both own it, whoever's pick brought it in
            assert sorted(both["owners"]) == ["u1", "u2"]
    assert len(seen) > 4          # not just the top two: picks come from the whole list


def test_build_rounds_top_is_the_default():
    mk = lambda t: g.track_from_item(item(t))
    players = {"u1": {"name": "A", "tracks": [mk("t1"), mk("t2"), mk("t3")]}}
    ids = {r["track_id"] for r in g.build_rounds(players, random.Random(1), per_player=2)}
    assert ids == {"t1", "t2"}


def test_build_rounds_plays_the_chosen_stretch_of_every_list():
    mk = lambda t: g.track_from_item(item(t))
    players = {"u1": {"name": "A", "tracks": [mk(f"a{i}") for i in range(1, 21)]},
               "u2": {"name": "B", "tracks": [mk(f"b{i}") for i in range(1, 8)]}}
    rounds = g.build_rounds(players, random.Random(1), first=5, last=15)
    ids = sorted(r["track_id"] for r in rounds)
    assert ids == sorted([f"a{i}" for i in range(5, 16)] + ["b5", "b6", "b7"])   # B's list is shorter


def test_build_rounds_random_within_the_stretch():
    mk = lambda t: g.track_from_item(item(t))
    players = {"u1": {"name": "A", "tracks": [mk(f"a{i}") for i in range(1, 31)]}}
    for seed in range(20):
        rounds = g.build_rounds(players, random.Random(seed), per_player=3, pick="random", first=10, last=20)
        nums = [int(r["track_id"][1:]) for r in rounds]
        assert len(nums) == 3 and all(10 <= n <= 20 for n in nums)

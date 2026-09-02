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

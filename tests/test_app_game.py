import pytest
from fastapi.testclient import TestClient

import wrapped_who.app as appmod
from tests.fakes import FakeSpotify
from tests.test_game import item
from wrapped_who.spotify import SpotifyError


@pytest.fixture
def client(monkeypatch, tmp_path):
    from wrapped_who.store import Store
    monkeypatch.setattr(appmod, "store", Store(str(tmp_path / "data")))
    fake = FakeSpotify(items=[item("t1", "host"), item("t2", "u1"), item("t2", "u2")],
                       names={"u1": "Anna", "u2": "Ben"})
    monkeypatch.setattr(appmod, "sp", fake)
    appmod.store.save_tokens({"refresh_token": "r", "user_id": "host", "display_name": "Bjørn"})
    c = TestClient(appmod.app)
    c.post("/api/playlist", json={})
    c.post("/api/playlist/read")
    fake.calls.clear()
    return c, fake


def plays(fake):
    return [c for c in fake.calls if c[0] == "play"]


def test_start_builds_rounds_picks_device_and_plays(client):
    c, fake = client
    body = c.post("/api/game/start").json()
    game = body["game"]
    assert sorted(r["track_id"] for r in game["rounds"]) == ["t1", "t2"]
    shared = next(r for r in game["rounds"] if r["track_id"] == "t2")
    assert sorted(shared["owners"]) == ["u1", "u2"]
    assert game["cursor"] == 0 and game["revealed"] is False
    assert game["device_id"] == "d1" and game["started_at"] is not None
    assert fake.calls[0] == ("devices",)
    assert plays(fake) == [("play", f"spotify:track:{game['rounds'][0]['track_id']}", "d1")]
    assert "error" not in body


def test_start_needs_two_players(client):
    c, fake = client
    c.delete("/api/players/u2")
    c.delete("/api/players/u1")
    assert c.post("/api/game/start").status_code == 409
    assert fake.calls == []


def test_start_with_no_devices_plays_without_device_id(client):
    c, fake = client
    fake._devices = []
    body = c.post("/api/game/start").json()
    assert body["game"]["device_id"] is None
    assert plays(fake)[0][2] is None


def test_no_device_404_is_reported_not_retried(client):
    c, fake = client
    fake.play_error = SpotifyError(404, "Player command failed: No active device found")
    body = c.post("/api/game/start").json()
    assert body["error"] == "no_device"
    assert body["game"]["started_at"] is None
    assert len(plays(fake)) == 1
    fake.play_error = None
    body = c.post("/api/game/retry").json()
    assert "error" not in body and body["game"]["started_at"] is not None
    tail = [x for x in fake.calls if x[0] in ("devices", "play")][-2:]
    assert tail == [("devices",), ("play", plays(fake)[-1][1], "d1")]


def test_premium_403_is_reported(client):
    c, fake = client
    fake.play_error = SpotifyError(403, "Player command failed: Premium required")
    assert c.post("/api/game/start").json()["error"] == "premium"


def test_other_403_is_a_speaker_problem_not_premium(client):
    # An asleep speaker answers 403 "Restriction violated" — not a Premium issue.
    c, fake = client
    fake.play_error = SpotifyError(403, "Player command failed: Restriction violated")
    body = c.post("/api/game/start").json()
    assert body["error"] == "no_device"
    assert body["error_detail"] == "Player command failed: Restriction violated"


def test_reveal_next_skip_and_done(client):
    c, fake = client
    c.post("/api/game/start")
    assert c.post("/api/game/reveal").json()["game"]["revealed"] is True
    body = c.post("/api/game/next").json()
    assert body["game"]["cursor"] == 1 and body["game"]["revealed"] is False
    assert len(plays(fake)) == 1 and ("skip_next",) in fake.calls   # Next skips to the queued song
    body = c.post("/api/game/skip").json()
    assert body["game"]["rounds"][1]["skipped"] is True
    assert body["game"]["cursor"] == 2 and body["done"] is True
    assert len(plays(fake)) == 1                      # nothing to play past the end
    assert fake.calls[-1] == ("pause",)               # done pauses once


def test_pause_failure_at_end_of_game_still_returns_done(client):
    # The game is over either way the pause goes; a failing pause (no
    # active device, a cooldown) must not turn the response into an error
    # and strand the client on the last reveal screen.
    c, fake = client
    c.post("/api/game/start")
    c.post("/api/game/next")
    fake.pause_error = SpotifyError(404, "Player command failed: No active device found")
    r = c.post("/api/game/next")
    assert r.status_code == 200
    body = r.json()
    assert body["done"] is True and body["game"]["cursor"] == 2
    assert fake.calls[-1] == ("pause",)


def test_next_past_the_end_is_409(client):
    c, _ = client
    c.post("/api/game/start")
    c.post("/api/game/next")
    c.post("/api/game/next")
    assert c.post("/api/game/next").status_code == 409


def test_pause_and_now(client):
    c, fake = client
    c.post("/api/game/start")
    assert c.post("/api/game/pause").status_code == 200
    assert c.get("/api/player/now").json()["now"]["is_playing"] is True
    assert fake.calls[-2:] == [("pause",), ("now_playing",)]


def test_again_reshuffles_same_players_without_devices_call(client):
    c, fake = client
    c.post("/api/game/start")
    c.post("/api/game/next")
    c.post("/api/game/next")
    fake.calls.clear()
    body = c.post("/api/game/again").json()
    assert body["game"]["cursor"] == 0 and len(body["game"]["rounds"]) == 2
    assert fake.calls[0][0] == "play" and ("devices",) not in fake.calls


def test_new_wipes_game_but_not_tokens(client):
    c, _ = client
    c.post("/api/game/start")
    game = c.post("/api/game/new").json()["game"]
    assert game["playlist"] is None and game["players"] == {}
    assert appmod.store.tokens()["refresh_token"] == "r"


def test_cooldown_blocks_playback_but_not_reveal(client):
    c, fake = client
    c.post("/api/game/start")
    fake.block = "in Spotify cooldown (~1h left)"
    assert c.post("/api/game/reveal").status_code == 200
    assert c.post("/api/game/next").status_code == 429


def test_resume_after_restart_reads_game_file(client):
    c, _ = client
    c.post("/api/game/start")
    c.post("/api/game/reveal")
    s = c.get("/api/state").json()
    assert s["game"]["revealed"] is True and s["game"]["cursor"] == 0


def test_device_choice_prefers_playing_then_phone_over_asleep_speaker(client):
    c, fake = client
    fake._devices = [{"id": "ada", "is_active": False, "type": "Speaker", "name": "ADA"},
                     {"id": "ph", "is_active": False, "type": "Smartphone", "name": "Phone"}]
    assert c.post("/api/game/start").json()["game"]["device_id"] == "ph"
    fake._devices.append({"id": "tv", "is_active": True, "type": "TV", "name": "TV"})
    c.post("/api/game/retry")
    assert appmod.store.game()["device_id"] == "tv"


def test_next_plays_on_the_active_device_without_naming_it(client):
    # The fallback when the song isn't queued: naming the device on every
    # song made the phone's Spotify stop (2026-12-07).
    c, fake = client
    c.post("/api/game/start")
    fake.queued = []
    fake.calls.clear()
    c.post("/api/game/next")
    assert [p[2] for p in plays(fake)] == [None]


def test_next_names_the_device_only_when_none_is_active(client):
    c, fake = client
    c.post("/api/game/start")
    fake.queued = []
    fake.calls.clear()
    real_play = fake.play
    def first_404(uri, device_id=None):
        if device_id is None:
            fake.calls.append(("play", uri, None))
            raise SpotifyError(404, "Player command failed: No active device found")
        return real_play(uri, device_id)
    fake.play = first_404
    body = c.post("/api/game/next").json()
    assert [p[2] for p in plays(fake)] == [None, "d1"]
    assert "error" not in body and body["game"]["started_at"] is not None


# ---- two songs queued (2026-12-07: Next with a fresh play kept stopping Spotify)


@pytest.fixture
def five(monkeypatch, tmp_path):
    """Five rounds in a known order: s0..s4."""
    from wrapped_who.store import Store
    monkeypatch.setattr(appmod, "store", Store(str(tmp_path / "data")))
    fake = FakeSpotify()
    monkeypatch.setattr(appmod, "sp", fake)
    appmod.store.save_tokens({"refresh_token": "r", "user_id": "host", "display_name": "Bjørn"})
    mk = lambda t: {"id": t, "uri": f"spotify:track:{t}", "title": t, "artists": [], "cover": None}
    g0 = appmod.store.game()
    g0["players"] = {"a": {"name": "A", "tracks": [mk("s0"), mk("s2"), mk("s4")]},
                     "b": {"name": "B", "tracks": [mk("s1"), mk("s3")]}}
    appmod.store.save_game(g0)

    class InOrder:
        def shuffle(self, xs): xs.sort(key=lambda r: r["track_id"])
    monkeypatch.setattr(appmod, "_rng", InOrder())
    return TestClient(appmod.app), fake


def kinds(fake):
    return [c[0] if c[0] != "add_to_queue" else ("add", c[1]) for c in fake.calls]


def test_start_plays_the_first_and_queues_the_next_two(five):
    c, fake = five
    c.post("/api/game/start")
    assert fake.current == "s0" and fake.queued == ["s1", "s2"]


def test_next_skips_to_the_queued_song_and_keeps_two_queued(five):
    c, fake = five
    c.post("/api/game/start")
    fake.calls.clear()
    body = c.post("/api/game/next").json()
    assert plays(fake) == []                                   # no fresh play
    assert kinds(fake) == ["player_queue", "skip_next", ("add", "s3")]
    assert fake.current == "s1" and fake.queued == ["s2", "s3"]
    assert body["game"]["started_at"] is not None and "error" not in body
    c.post("/api/game/skip")                                   # Skip moves the same way
    assert fake.current == "s2" and fake.queued == ["s3", "s4"]


def test_near_the_end_fewer_are_queued_and_the_end_pauses(five):
    c, fake = five
    c.post("/api/game/start")
    for _ in range(4):
        c.post("/api/game/next")
    assert fake.current == "s4" and fake.queued == []
    fake.calls.clear()
    c.post("/api/game/next")
    assert fake.calls == [("pause",)]


def test_song_that_ended_on_its_own_is_not_skipped_past(five):
    # The round ran longer than the song: Spotify already moved to the queued one.
    c, fake = five
    c.post("/api/game/start")
    fake.skip_next()                                           # the song ended
    fake.calls.clear()
    c.post("/api/game/next")
    assert "skip_next" not in kinds(fake) and fake.current == "s1"
    assert fake.queued == ["s2", "s3"]


def test_leftover_songs_from_an_earlier_run_are_skipped_through(five):
    c, fake = five
    fake.queued = ["old1", "old2"]
    c.post("/api/game/start")
    assert fake.queued == ["old1", "old2", "s1", "s2"]
    c.post("/api/game/next")
    assert fake.current == "s1" and fake.queued == ["s2", "s3"]


def test_next_falls_back_to_a_fresh_play_when_the_song_is_not_queued(five):
    c, fake = five
    c.post("/api/game/start")
    fake.queued = []                                           # someone cleared it on the phone
    fake.calls.clear()
    c.post("/api/game/next")
    assert [p[1] for p in plays(fake)] == ["spotify:track:s1"] and fake.current == "s1"
    assert fake.queued == ["s2", "s3"]


def test_a_queue_error_after_the_song_started_is_not_an_error(five):
    from wrapped_who.spotify import SpotifyError
    c, fake = five
    def broken(uri):
        raise SpotifyError(502, "couldn't reach Spotify")
    fake.add_to_queue = broken
    body = c.post("/api/game/start").json()
    assert "error" not in body and body["game"]["started_at"] is not None and fake.current == "s0"

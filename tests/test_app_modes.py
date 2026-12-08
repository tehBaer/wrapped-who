import threading

import pytest
from fastapi.testclient import TestClient

import wrapped_who.app as appmod
from tests.fakes import FakeSpotify
from tests.test_game import item
from wrapped_who import game as gm
from wrapped_who.store import GAME_LOCK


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


def _phone(player_id, cookie="c1"):
    g = appmod.store.game()
    g["guest"]["devices"][cookie] = player_id
    appmod.store.save_game(g)


# ---- the brief's tests ------------------------------------------------------


def test_lobby_makes_link_and_does_not_play(client):
    c, fake = client
    s = c.post("/api/game/lobby").json()
    assert s["game"]["lobby"] is True and s["game"]["mode"] == "own_phones"
    assert s["guest_link"].startswith("https://mbp.tail916fc5.ts.net:8443/guess/")
    assert s["guest_link"].endswith("/") and plays(fake) == []


def test_start_own_phones_keeps_key_one_screen_ends_it(client):
    c, fake = client
    link = c.post("/api/game/lobby").json()["guest_link"]
    s = c.post("/api/game/start", json={"mode": "own_phones"}).json()
    assert s["guest_link"] == link and s["game"]["lobby"] is False and len(plays(fake)) == 1
    s = c.post("/api/game/start", json={"mode": "one_screen"}).json()
    assert s["guest_link"] is None and s["game"]["guest"] is None


def test_state_never_shows_cookie_values(client):
    c, _ = client
    c.post("/api/game/lobby")
    g = appmod.store.game(); g["guest"]["devices"] = {"secretcookie": "u1"}; appmod.store.save_game(g)
    body = c.get("/api/state").text
    assert "secretcookie" not in body and '"u1"' in body


def test_host_guess_and_group_pick(client):
    c, _ = client
    c.post("/api/game/lobby"); c.post("/api/game/me", json={"player_id": "host"})
    c.post("/api/game/start", json={"mode": "own_phones"})
    s = c.post("/api/game/guess", json={"round": 1, "pick": "u1"}).json()
    assert s["guessed"] == {"guessed": 1, "of": 1}
    assert c.post("/api/game/guess", json={"round": 2, "pick": "u1"}).status_code == 409
    c.post("/api/game/start", json={"mode": "one_screen"})
    s = c.post("/api/game/pick", json={"pick": "u1"}).json()
    assert s["game"]["revealed"] is True and s["group_score"]["played"] == 1


def test_link_ends_after_3h_idle_and_can_be_renewed(client, monkeypatch):
    c, _ = client
    t = [1000.0]; monkeypatch.setattr(appmod, "_now", lambda: t[0])
    old = c.post("/api/game/lobby").json()["guest_link"]
    t[0] += 3 * 3600
    s = c.get("/api/state").json()
    assert s["guest_link"] is None and s["guest_link_ended"] is True
    assert c.post("/api/game/link").json()["guest_link"] not in (None, old)


def test_polling_state_does_not_keep_link_alive(client, monkeypatch):
    c, _ = client
    t = [1000.0]; monkeypatch.setattr(appmod, "_now", lambda: t[0])
    c.post("/api/game/lobby")
    for _ in range(4):
        t[0] += 3600; c.get("/api/state")
    assert c.get("/api/state").json()["guest_link"] is None


def test_new_game_ends_link(client):
    c, _ = client
    c.post("/api/game/lobby")
    assert c.post("/api/game/new").json()["guest_link"] is None


# ---- further behaviour from the brief's interface list ------------------------


def test_lobby_needs_two_players_with_songs(client):
    c, fake = client
    c.delete("/api/players/u2"); c.delete("/api/players/u1")
    assert c.post("/api/game/lobby").status_code == 409
    assert appmod.store.game()["guest"] is None and fake.calls == []


def test_start_without_body_is_one_screen(client):
    c, _ = client
    s = c.post("/api/game/start").json()
    assert s["game"]["mode"] == "one_screen" and s["guest_link"] is None
    assert s["guest_link_ended"] is False and s["scores"] and s["group_score"] == {"right": 0, "played": 0}


def test_post_touches_live_guest_but_does_not_revive_an_ended_one(client, monkeypatch):
    c, _ = client
    t = [1000.0]; monkeypatch.setattr(appmod, "_now", lambda: t[0])
    c.post("/api/game/lobby")
    c.post("/api/game/start", json={"mode": "own_phones"})
    t[0] += 2 * 3600
    c.post("/api/game/reveal")                      # host activity keeps the link alive
    t[0] += 2 * 3600
    assert c.get("/api/state").json()["guest_link"] is not None
    t[0] += 3 * 3600
    s = c.post("/api/game/reveal").json()            # too late: the link stays ended
    assert s["guest_link"] is None and s["guest_link_ended"] is True


def test_link_is_409_in_one_screen_and_keeps_a_live_key(client):
    c, _ = client
    c.post("/api/game/start", json={"mode": "one_screen"})
    assert c.post("/api/game/link").status_code == 409
    link = c.post("/api/game/lobby").json()["guest_link"]
    assert c.post("/api/game/link").json()["guest_link"] == link


def test_renewed_link_drops_old_phones(client, monkeypatch):
    c, _ = client
    t = [1000.0]; monkeypatch.setattr(appmod, "_now", lambda: t[0])
    c.post("/api/game/lobby"); _phone("u1")
    t[0] += 3 * 3600
    assert c.post("/api/game/link").json()["game"]["guest"]["devices"] == []


def test_lobby_again_keeps_live_key_and_clears_rounds(client):
    c, fake = client
    link = c.post("/api/game/lobby").json()["guest_link"]
    c.post("/api/game/start", json={"mode": "own_phones"})
    s = c.post("/api/game/lobby").json()
    assert s["guest_link"] == link and s["game"]["rounds"] == [] and s["game"]["lobby"] is True
    assert s["guessed"] is None


def test_me_refuses_a_name_held_by_a_phone(client):
    c, _ = client
    c.post("/api/game/lobby"); _phone("u1")
    assert c.post("/api/game/me", json={"player_id": "u1"}).status_code == 409
    assert c.post("/api/game/me", json={"player_id": "nobody"}).status_code == 404
    assert c.post("/api/game/me", json={"player_id": "u2"}).json()["game"]["host_player"] == "u2"


def test_guess_needs_host_player_and_reports_rule_text(client):
    c, _ = client
    c.post("/api/game/lobby")
    c.post("/api/game/start", json={"mode": "own_phones"})
    r = c.post("/api/game/guess", json={"round": 1, "pick": "u1"})
    assert r.status_code == 409
    c.post("/api/game/me", json={"player_id": "host"})
    r = c.post("/api/game/guess", json={"round": 1, "pick": "host"})
    assert r.status_code == 200                       # your own name is a guess like any other


def test_pick_is_one_screen_only(client):
    c, _ = client
    c.post("/api/game/lobby")
    c.post("/api/game/start", json={"mode": "own_phones"})
    assert c.post("/api/game/pick", json={"pick": "u1"}).status_code == 409
    c.post("/api/game/start", json={"mode": "one_screen"})
    c.post("/api/game/reveal")
    r = c.post("/api/game/pick", json={"pick": "u1"})
    assert r.status_code == 409 and r.json()["detail"] == "round already revealed"


def test_guessed_count_only_while_a_round_runs(client):
    c, _ = client
    assert c.post("/api/game/lobby").json()["guessed"] is None
    c.post("/api/game/me", json={"player_id": "host"}); _phone("u1")
    s = c.post("/api/game/start", json={"mode": "own_phones"}).json()
    assert s["guessed"] == {"guessed": 0, "of": 2}
    c.post("/api/game/next")
    assert c.post("/api/game/next").json()["guessed"] is None      # done


def test_free_a_name(client):
    c, _ = client
    c.post("/api/game/lobby"); _phone("u1", "c1"); _phone("u2", "c2")
    s = c.delete("/api/game/devices/u1").json()
    assert s["game"]["guest"]["devices"] == ["u2"]
    assert appmod.store.game()["guest"]["devices"] == {"c2": "u2"}


def test_delete_player_drops_phone_and_host_player(client):
    c, _ = client
    c.post("/api/game/lobby"); _phone("u1")
    c.post("/api/game/me", json={"player_id": "u2"})
    c.delete("/api/players/u1"); c.delete("/api/players/u2")
    g = appmod.store.game()
    assert g["guest"]["devices"] == {} and g["host_player"] is None


def test_again_keeps_mode_guest_and_host_player_with_fresh_guesses(client):
    c, _ = client
    link = c.post("/api/game/lobby").json()["guest_link"]
    c.post("/api/game/me", json={"player_id": "host"}); _phone("u1")
    c.post("/api/game/start", json={"mode": "own_phones"})
    c.post("/api/game/guess", json={"round": 1, "pick": "u1"})
    s = c.post("/api/game/again").json()
    assert s["guest_link"] == link and s["game"]["mode"] == "own_phones"
    assert s["game"]["host_player"] == "host" and s["game"]["guest"]["devices"] == ["u1"]
    assert all(r["guesses"] == {} and r["group_pick"] is None for r in s["game"]["rounds"])


class _PinnedOrder:
    """An rng whose shuffle puts the rounds in a fixed track order."""
    def __init__(self, order):
        self.order = order

    def shuffle(self, rounds):
        rounds.sort(key=lambda r: self.order.index(r["track_id"]))


@pytest.mark.parametrize("order, points", [(["t1", "t2"], 1), (["t2", "t1"], 0)])
def test_scores_in_state(client, monkeypatch, order, points):
    # Round 1 is the host's t1 (u1 guesses right and scores) or u1's own t2
    # (u1's guess is "own" and never scores).
    c, _ = client
    monkeypatch.setattr(appmod, "_rng", _PinnedOrder(order))
    c.post("/api/game/lobby"); c.post("/api/game/me", json={"player_id": "u1"})
    c.post("/api/game/start", json={"mode": "own_phones"})
    assert [r["track_id"] for r in appmod.store.game()["rounds"]] == order
    c.post("/api/game/guess", json={"round": 1, "pick": "host" if order[0] == "t1" else "u2"})
    s = c.post("/api/game/reveal").json()
    assert next(x for x in s["scores"] if x["id"] == "u1")["points"] == points


def test_old_shape_game_still_answers_state(client):
    # A game saved by the build before guests: rounds without guesses/group_pick.
    c, _ = client
    old = {k: v for k, v in appmod.store.game().items()
           if k not in ("mode", "lobby", "guest", "host_player")}
    old.update({"rounds": [{"track_id": "t1", "owners": ["host"], "skipped": False},
                           {"track_id": "t2", "owners": ["u1", "u2"], "skipped": False}],
                "cursor": 1, "revealed": True})
    appmod.store.save_game(old)
    r = c.get("/api/state")
    assert r.status_code == 200
    assert r.json()["group_score"] == {"right": 0, "played": 0}
    assert c.post("/api/game/next").json()["done"] is True


def test_any_host_change_keeps_the_link_alive(client, monkeypatch):
    c, _ = client
    t = [1000.0]; monkeypatch.setattr(appmod, "_now", lambda: t[0])
    c.post("/api/game/lobby")
    t[0] += 3 * 3600 - 60
    assert c.patch("/api/players/u1", json={"name": "Anna B"}).status_code == 200
    t[0] += 2 * 3600
    assert c.get("/api/state").json()["guest_link"] is not None
    t[0] += 1800                                       # 2.5 h after the rename
    assert c.delete("/api/players/u2").json()["guest_link"] is not None
    t[0] += 2 * 3600
    assert c.get("/api/state").json()["guest_link"] is not None
    t[0] += 3600                                       # GETs alone never do
    c.get("/api/state")
    assert c.get("/api/state").json()["guest_link"] is None


# ---- R4: no Spotify call while the game lock is held ---------------------------


def _lock_free_elsewhere() -> bool:
    """True when another thread can take GAME_LOCK now (an RLock is re-entrant
    for its holder, so the check must come from a different thread)."""
    got = []

    def probe():
        ok = GAME_LOCK.acquire(timeout=1)
        got.append(ok)
        if ok:
            GAME_LOCK.release()
    t = threading.Thread(target=probe); t.start(); t.join()
    return got[0]


def test_spotify_calls_run_outside_the_lock_and_a_concurrent_guess_survives(client):
    c, fake = client
    held = []
    for name in ("play", "pause", "devices", "playlist_items", "user_display_name",
                 "player_queue", "add_to_queue", "skip_next"):
        real = getattr(fake, name)

        def wrapped(*a, _real=real, _name=name, **kw):
            if not _lock_free_elsewhere():
                held.append(_name)
            return _real(*a, **kw)
        setattr(fake, name, wrapped)

    fake.names["u9"] = "New"
    fake.items.append(item("t9", "u9"))
    c.post("/api/playlist/read")
    c.post("/api/game/lobby"); _phone("u1")
    c.post("/api/game/start", json={"mode": "own_phones"})
    c.post("/api/game/retry")

    # A guest guesses on the new round while the host's Next is inside
    # Spotify's skip to the queued song.
    real_play, real_skip = fake.play, fake.skip_next

    def guest_guesses():
        def guest():
            with GAME_LOCK:
                game = appmod.store.game()
                gm.record_guess(game, "u1", game["cursor"] + 1, "u9")
                appmod.store.save_game(game)
        t = threading.Thread(target=guest); t.start(); t.join(timeout=2)
        assert not t.is_alive(), "guest write blocked: the route held GAME_LOCK during a Spotify call"

    def skip_with_guest_guess():
        guest_guesses()
        return real_skip()
    fake.skip_next = skip_with_guest_guess

    s = c.post("/api/game/next").json()
    fake.skip_next = real_skip
    assert s["game"]["started_at"] is not None
    assert s["game"]["rounds"][1]["guesses"] == {"u1": "u9"}
    assert appmod.store.game()["rounds"][1]["guesses"] == {"u1": "u9"}

    fake.play = real_play
    c.post("/api/game/again")
    for _ in range(len(appmod.store.game()["rounds"])):
        r = c.post("/api/game/skip")
        assert r.status_code == 200
        if r.json().get("done"):
            break
    assert r.json().get("done") is True
    assert held == []
    names = {x[0] for x in fake.calls}
    assert {"play", "pause", "devices", "playlist_items", "user_display_name"} <= names


# ---- task 6: QR and per-player results ---------------------------------------


def test_qr_only_with_live_link(client):
    c, fake = client
    assert c.get("/api/guest/qr.svg").status_code == 404
    c.post("/api/game/lobby")
    r = c.get("/api/guest/qr.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    # An <img> only draws an SVG that names its namespace.
    assert 'xmlns="http://www.w3.org/2000/svg"' in r.text
    # The page keys the src on the link, so it may cache: a re-render doesn't refetch.
    assert r.headers.get("cache-control") == "private, max-age=10800"
    assert c.get("/api/guest/qr.svg?k=abc123").status_code == 200
    c.post("/api/game/new")
    assert c.get("/api/guest/qr.svg?k=abc123").status_code == 404
    assert c.get("/api/guest/qr.svg").status_code == 404
    assert fake.calls == []   # the QR never reaches Spotify


def test_results_only_for_the_revealed_round(client):
    c, _ = client
    c.post("/api/game/lobby"); c.post("/api/game/me", json={"player_id": "host"})
    s = c.post("/api/game/start", json={"mode": "own_phones"}).json()
    assert s["results"] is None
    owners = s["game"]["rounds"][0]["owners"]
    pick = owners[0] if "host" not in owners else "u1"
    c.post("/api/game/guess", json={"round": 1, "pick": pick})
    assert c.get("/api/state").json()["results"] is None   # nothing before Reveal
    s = c.post("/api/game/reveal").json()
    res = {r["id"]: r["result"] for r in s["results"]}
    for pid in owners:
        assert res[pid] == "own"
    if "host" not in owners:
        assert res["host"] == "right"
    names = [r["name"] for r in s["results"]]
    assert names == sorted(names, key=str.casefold)
    assert c.post("/api/game/next").json()["results"] is None


# ---- final review fixes ---------------------------------------------------------


def test_back_from_lobby_keeps_the_link_and_the_phones(client):
    c, fake = client
    link = c.post("/api/game/lobby").json()["guest_link"]
    _phone("u1"); c.post("/api/game/me", json={"player_id": "host"})
    s = c.post("/api/game/back").json()
    assert s["game"]["lobby"] is False and s["game"]["rounds"] == []
    assert s["guest_link"] == link and s["game"]["guest"]["devices"] == ["u1"]
    assert s["game"]["host_player"] == "host" and "u1" in s["game"]["players"]
    assert fake.calls == []
    # Own phones again: the same key, the same phones.
    s = c.post("/api/game/lobby").json()
    assert s["guest_link"] == link and s["game"]["lobby"] is True
    assert s["game"]["guest"]["devices"] == ["u1"]


def test_back_is_only_from_the_lobby(client):
    c, _ = client
    assert c.post("/api/game/back").status_code == 409
    c.post("/api/game/lobby")
    c.post("/api/game/start", json={"mode": "own_phones"})
    r = c.post("/api/game/back")
    assert r.status_code == 409 and appmod.store.game()["rounds"]


def test_back_after_the_link_ended_lets_own_phones_make_a_new_one(client, monkeypatch):
    c, _ = client
    t = [1000.0]; monkeypatch.setattr(appmod, "_now", lambda: t[0])
    old = c.post("/api/game/lobby").json()["guest_link"]
    t[0] += 3 * 3600
    assert c.post("/api/game/back").json()["game"]["lobby"] is False
    assert c.post("/api/game/lobby").json()["guest_link"] not in (None, old)


def test_legacy_mode_none_plays_as_one_screen_and_again_sets_it(client):
    c, _ = client
    c.post("/api/game/start", json={"mode": "one_screen"})
    g = appmod.store.game(); g["mode"] = None; appmod.store.save_game(g)
    s = c.post("/api/game/pick", json={"pick": "u1"}).json()
    assert s["group_score"]["played"] == 1
    s = c.post("/api/game/again").json()
    assert s["game"]["mode"] == "one_screen" and s["guest_link"] is None


def test_host_link_ends_12h_after_it_was_made_despite_activity(client, monkeypatch):
    c, _ = client
    t = [1000.0]; monkeypatch.setattr(appmod, "_now", lambda: t[0])
    link = c.post("/api/game/lobby").json()["guest_link"]
    for _ in range(11):
        t[0] += 3600
        assert c.patch("/api/players/u1", json={"name": "Anna"}).json()["guest_link"] == link
    t[0] += 3600
    s = c.patch("/api/players/u1", json={"name": "Anna"}).json()
    assert s["guest_link"] is None and s["guest_link_ended"] is True


def test_main_config_hides_server_header_and_access_log(monkeypatch):
    cfg = appmod._config()
    assert cfg.app is appmod.root
    assert cfg.server_header is False and cfg.access_log is False


# ---- restart, free all, songs each (2026-12-07) -----------------------------


def test_free_all_names(client):
    c, _ = client
    c.post("/api/game/lobby"); _phone("u1", "c1"); _phone("u2", "c2")
    c.post("/api/game/me", json={"player_id": "host"})
    s = c.delete("/api/game/devices").json()
    assert s["game"]["guest"]["devices"] == []
    assert appmod.store.game()["guest"]["devices"] == {}
    assert s["game"]["host_player"] == "host"              # the host's own name isn't a phone


def test_restart_own_phones_goes_back_to_lobby_scores_gone_music_paused(client):
    c, fake = client
    c.post("/api/game/lobby"); _phone("u1", "c1")
    link = c.post("/api/game/start", json={"mode": "own_phones"}).json()["guest_link"]
    g0 = appmod.store.game()                       # a right guess, so there is a score to lose
    rnd = g0["rounds"][0]
    guesser = next(p for p in ("u1", "u2", "host") if p not in rnd["owners"])
    rnd["guesses"][guesser] = rnd["owners"][0]
    appmod.store.save_game(g0)
    c.post("/api/game/reveal")
    assert any(x["points"] for x in c.get("/api/state").json()["scores"])
    c.post("/api/game/next")
    fake.calls.clear()
    s = c.post("/api/game/restart").json()
    g = s["game"]
    assert g["lobby"] is True and g["rounds"] == [] and g["cursor"] == 0
    assert g["started_at"] is None and g["revealed"] is False
    assert s["guest_link"] == link and g["guest"]["devices"] == ["u1"]   # phones stay joined
    assert all(x["points"] == 0 for x in s["scores"])
    assert ("pause",) in fake.calls and plays(fake) == []


def test_restart_one_screen_goes_back_to_setup(client):
    c, fake = client
    c.post("/api/game/start", json={"mode": "one_screen"})
    g = c.post("/api/game/restart").json()["game"]
    assert g["lobby"] is False and g["rounds"] == [] and ("pause",) in fake.calls


def test_restart_pauses_even_when_the_last_play_failed(client):
    from wrapped_who.spotify import SpotifyError
    c, fake = client
    fake.play_error = SpotifyError(404, "No active device found")
    c.post("/api/game/start", json={"mode": "one_screen"})        # started_at stays None
    fake.calls.clear()
    c.post("/api/game/restart")
    assert ("pause",) in fake.calls


def test_restart_from_done_needs_no_pause_and_works_without_sign_in(client):
    c, fake = client
    c.post("/api/game/start", json={"mode": "one_screen"})
    c.post("/api/game/next"); c.post("/api/game/next")              # done
    fake._authed = False
    fake.calls.clear()
    r = c.post("/api/game/restart")
    assert r.status_code == 200 and r.json()["game"]["rounds"] == [] and fake.calls == []


def test_restart_survives_a_lapsed_sign_in_on_pause(client):
    from wrapped_who.spotify import AuthNeeded
    c, fake = client
    c.post("/api/game/start", json={"mode": "one_screen"})
    fake.pause_error = AuthNeeded("sign in again")
    r = c.post("/api/game/restart")
    assert r.status_code == 200 and r.json()["game"]["rounds"] == []


def test_restart_with_no_game_is_refused(client):
    c, _ = client
    assert c.post("/api/game/restart").status_code == 409


def test_restart_survives_a_failed_pause(client):
    from wrapped_who.spotify import SpotifyError
    c, fake = client
    c.post("/api/game/start", json={"mode": "one_screen"})
    fake.pause_error = SpotifyError(404, "no active device")
    r = c.post("/api/game/restart")
    assert r.status_code == 200 and r.json()["game"]["rounds"] == []


def test_free_all_drops_open_guesses_keeps_names(client):
    c, _ = client
    c.post("/api/game/lobby")
    g0 = appmod.store.game()
    g0["players"]["paste:jacobi"] = {"name": "Jacobi", "tracks": [], "joined": True}
    appmod.store.save_game(g0)
    _phone("u1", "c1"); _phone("paste:jacobi", "c2")
    c.post("/api/game/start", json={"mode": "own_phones"})
    g0 = appmod.store.game()
    g0["rounds"][0]["guesses"] = {"u1": "u2", "paste:jacobi": "u2", "host": "u2"}
    appmod.store.save_game(g0)
    c.delete("/api/game/devices")
    g1 = appmod.store.game()
    assert g1["guest"]["devices"] == {}
    assert "paste:jacobi" in g1["players"]                           # still on the list to pick again
    assert g1["rounds"][0]["guesses"] == {"host": "u2"}               # freed phones' open guesses go


def test_songs_each_is_stored_and_bounded(client):
    c, _ = client
    assert appmod.store.game()["songs_each"] == 10
    assert c.post("/api/game/songs", json={"songs_each": 3}).json()["game"]["songs_each"] == 3
    assert c.post("/api/game/songs", json={"songs_each": 0}).status_code == 400
    assert c.post("/api/game/songs", json={"songs_each": 101}).status_code == 400


def test_songs_each_caps_each_players_rounds(client):
    c, _ = client
    g = appmod.store.game()
    mk = lambda tid: {"id": tid, "uri": f"spotify:track:{tid}", "title": tid, "artists": [], "cover": None}
    g["players"] = {"a": {"name": "A", "tracks": [mk(f"a{i}") for i in range(6)]},
                    "b": {"name": "B", "tracks": [mk(f"b{i}") for i in range(2)]}}
    appmod.store.save_game(g)
    c.post("/api/game/songs", json={"first": 1, "last": 4})
    rounds = c.post("/api/game/start", json={"mode": "one_screen"}).json()["game"]["rounds"]
    assert sorted(r["track_id"] for r in rounds) == ["a0", "a1", "a2", "a3", "b0", "b1"]


def test_songs_pick_is_stored_and_checked(client):
    c, _ = client
    assert appmod.store.game()["songs_pick"] == "top"
    s = c.post("/api/game/songs", json={"pick": "random"}).json()["game"]
    assert s["songs_pick"] == "random" and s["songs_each"] == 10        # the number is left alone
    assert c.post("/api/game/songs", json={"pick": "sideways"}).status_code == 422
    assert c.post("/api/game/songs", json={"songs_each": 4}).json()["game"]["songs_pick"] == "random"


def test_songs_range_is_stored_checked_and_used(client):
    c, _ = client
    g0 = appmod.store.game()
    assert (g0["songs_from"], g0["songs_to"]) == (1, 10)
    s = c.post("/api/game/songs", json={"first": 5, "last": 15}).json()["game"]
    assert (s["songs_from"], s["songs_to"]) == (5, 15)
    for bad in ({"first": 0, "last": 5}, {"first": 6, "last": 5}, {"first": 1, "last": 101}):
        assert c.post("/api/game/songs", json=bad).status_code == 400
    g0 = appmod.store.game()
    mk = lambda tid: {"id": tid, "uri": f"spotify:track:{tid}", "title": tid, "artists": [], "cover": None}
    g0["players"] = {"a": {"name": "A", "tracks": [mk(f"a{i}") for i in range(1, 21)]},
                     "b": {"name": "B", "tracks": [mk(f"b{i}") for i in range(1, 21)]}}
    appmod.store.save_game(g0)
    c.post("/api/game/songs", json={"first": 2, "last": 3})
    rounds = c.post("/api/game/start", json={"mode": "one_screen"}).json()["game"]["rounds"]
    assert sorted(r["track_id"] for r in rounds) == ["a2", "a3", "b2", "b3"]
    c.post("/api/game/restart")
    c.post("/api/game/songs", json={"pick": "random", "songs_each": 1})
    rounds = c.post("/api/game/start", json={"mode": "one_screen"}).json()["game"]["rounds"]
    assert len(rounds) == 2 and all(r["track_id"][1:] in ("2", "3") for r in rounds)

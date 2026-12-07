"""The public guest app (127.0.0.1:8806 in production, behind Funnel at /guess).

Guest clients go through `_TailscaleStrip`, which does what Tailscale does in
production: the browser sees /guess/<key>/..., the app sees /<key>/...  That
keeps the cookie (Path=/guess) round-tripping as it would on a real phone.
"""

import asyncio

import pytest
from fastapi.testclient import TestClient

import wrapped_who.app as appmod
from tests.fakes import FakeSpotify
from tests.test_game import item
from wrapped_who import guest_app as guestmod
from wrapped_who import guests as gs
from wrapped_who.guest_app import guest_app


class _TailscaleStrip:
    """Test-only ASGI shim: drop a leading /guess, as Tailscale's path mount does."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = scope["path"]
            if path == "/guess" or path.startswith("/guess/"):
                scope = dict(scope)
                scope["path"] = path[len("/guess"):] or "/"
                raw = scope.get("raw_path") or path.encode()
                scope["raw_path"] = raw[len(b"/guess"):] or b"/"
        await self.inner(scope, receive, send)


def _guest_client():
    return TestClient(_TailscaleStrip(guest_app), base_url="https://testserver/guess")


@pytest.fixture
def game(monkeypatch, tmp_path):
    from wrapped_who.store import Store
    monkeypatch.setattr(appmod, "store", Store(str(tmp_path / "data")))
    fake = FakeSpotify(items=[item("t1", "host"), item("t2", "u1"), item("t2", "u2")],
                       names={"u1": "Anna", "u2": "Ben"})
    monkeypatch.setattr(appmod, "sp", fake)
    appmod.store.save_tokens({"refresh_token": "r", "user_id": "host", "display_name": "Bjørn"})
    guestmod.reset_rate_limit()
    c = TestClient(appmod.app)
    c.post("/api/playlist", json={})
    c.post("/api/playlist/read")
    c.post("/api/game/lobby")
    assert c.post("/api/game/start", json={"mode": "own_phones"}).status_code == 200
    fake.calls.clear()
    key = appmod.store.game()["guest"]["key"]
    return c, _guest_client(), key


# ---- the brief's tests (guest clients through the /guess shim, ruling R6) ----


def test_join_guess_and_no_answer_before_reveal(game):
    c, gc, key = game
    assert gc.post(f"/{key}/api/join", json={"player_id": "u1"}).status_code == 200
    v = gc.get(f"/{key}/api/state").json()
    assert v["phase"] == "round" and v["you"]["id"] == "u1"
    assert [n["id"] for n in v["names"]] == [n["id"] for n in sorted(        # own name included
        [{"id": "u1", "name": "Anna"}, {"id": "u2", "name": "Ben"}, {"id": "host", "name": "Bjørn"}],
        key=lambda n: n["name"].casefold())]
    raw = gc.get(f"/{key}/api/state").text
    for leak in ("owners", "track", "title", "spotify:track", "t2", "t1"):
        assert leak not in raw
    assert gc.post(f"/{key}/api/guess", json={"round": 1, "pick": "u2"}).status_code == 200


def test_owner_view_identical_before_reveal(game):
    c, gc, key = game
    # u1 and u2 own t2; host owns t1. Whatever round is current, compare an owner's view
    # with a non-owner's view, ignoring "you" and "names".
    a = _guest_client(); a.post(f"/{key}/api/join", json={"player_id": "u1"})
    b = _guest_client(); b.post(f"/{key}/api/join", json={"player_id": "u2"})
    h = _guest_client(); h.post(f"/{key}/api/join", json={"player_id": "host"})
    va, vb, vh = (x.get(f"/{key}/api/state").json() for x in (a, b, h))
    strip = lambda v: {k: x for k, x in v.items() if k not in ("you", "names")}
    assert strip(va) == strip(vb) == strip(vh)
    # The same after each of them has guessed (the owner's guess is a decoy).
    a.post(f"/{key}/api/guess", json={"round": 1, "pick": "host"})
    b.post(f"/{key}/api/guess", json={"round": 1, "pick": "host"})
    h.post(f"/{key}/api/guess", json={"round": 1, "pick": "u1"})
    va, vb, vh = (x.get(f"/{key}/api/state").json() for x in (a, b, h))
    strip = lambda v: {k: x for k, x in v.items() if k not in ("you", "names", "my_guess")}
    assert strip(va) == strip(vb) == strip(vh)


def test_reveal_shows_results_with_their_song(game):
    c, gc, key = game
    owner = appmod.store.game()["rounds"][0]["owners"][0]
    gc.post(f"/{key}/api/join", json={"player_id": owner})
    c.post("/api/game/reveal")
    v = gc.get(f"/{key}/api/state").json()
    name = appmod.store.game()["players"][owner]["name"]
    assert v["phase"] == "reveal" and v["song"]["title"]
    assert {"name": name, "result": "own"} in v["results"] and "scores" in v


def test_reload_keeps_identity_and_guess(game):
    c, gc, key = game
    gc.post(f"/{key}/api/join", json={"player_id": "u1"})
    gc.post(f"/{key}/api/guess", json={"round": 1, "pick": "u2"})
    v = gc.get(f"/{key}/api/state").json()      # same cookie jar = reloaded page
    assert v["you"]["id"] == "u1" and v["my_guess"] == "u2"


def test_cookie_flags(game):
    c, gc, key = game
    r = gc.post(f"/{key}/api/join", json={"player_id": "u1"})
    sc = r.headers["set-cookie"]
    for part in ("gw_guest=", "HttpOnly", "Secure", "SameSite=strict", "Path=/guess"):
        assert part.lower() in sc.lower()


def test_name_taken_and_new_name(game):
    c, gc, key = game
    gc.post(f"/{key}/api/join", json={"player_id": "u1"})
    other = _guest_client()
    assert other.post(f"/{key}/api/join", json={"player_id": "u1"}).status_code == 409
    assert other.post(f"/{key}/api/join", json={"new_name": "Kari"}).status_code == 200
    assert "paste:kari" in appmod.store.game()["players"]


def test_join_name_trimmed(game):
    c, gc, key = game
    gc.post(f"/{key}/api/join", json={"new_name": "<b>" + "x" * 200})
    names = [p["name"] for p in appmod.store.game()["players"].values()]
    assert any(n.startswith("<b>") and len(n) == 40 for n in names)   # stored raw, escaped on display


def test_removed_player_phone_rejoins(game):
    c, gc, key = game
    gc.post(f"/{key}/api/join", json={"player_id": "u1"})
    c.delete("/api/players/u1")
    assert gc.get(f"/{key}/api/state").json()["phase"] == "join"


def test_wrong_or_ended_key_is_404_and_empty(game, monkeypatch):
    c, gc, key = game
    assert gc.get("/nope/api/state").status_code == 404
    c.post("/api/game/new")
    r = gc.get(f"/{key}/api/state"); assert r.status_code == 404 and r.text == ""
    assert gc.get(f"/{key}/").status_code == 404


def test_no_host_routes_on_guest_socket(game):
    c, gc, key = game
    raw = TestClient(guest_app, base_url="https://testserver")   # no prefix strip at all
    for client in (gc, raw):
        for m, p in [("GET", "/api/state"), ("POST", "/api/game/next"), ("GET", "/"),
                     ("POST", "/api/auth/start"), ("GET", "/docs"), ("GET", "/openapi.json")]:
            r = client.request(m, p)
            assert r.status_code == 404 and r.text == ""


def test_dispatch_by_port(monkeypatch):
    monkeypatch.setattr(appmod, "GUEST_PORT", 8806)
    seen = []
    async def fake_guest(s, r, se): seen.append("guest")
    async def fake_host(s, r, se): seen.append("host")
    monkeypatch.setattr(appmod, "guest_app", fake_guest); monkeypatch.setattr(appmod, "app", fake_host)
    asyncio.run(appmod.root({"type": "http", "server": ("127.0.0.1", 8806)}, None, None))
    asyncio.run(appmod.root({"type": "http", "server": ("127.0.0.1", 8805),
                             "headers": [(b"x-forwarded-port", b"8806")]}, None, None))
    assert seen == ["guest", "host"]


def test_limits(game):
    c, gc, key = game
    r = gc.post(f"/{key}/api/join", content=b"{" + b" " * 2000 + b"}",
                headers={"content-type": "application/json"})
    assert r.status_code == 413 and r.text == ""
    # Ruling R8: 1200 per 60 s per address — a party's phones share one public IP.
    codes = [gc.get(f"/{key}/api/state", headers={"x-forwarded-for": "9.9.9.9"}) for _ in range(1201)]
    assert codes[-1].status_code == 429 and codes[-1].text == ""
    assert all(r.status_code == 200 for r in codes[:1200])


def test_guest_routes_make_no_spotify_calls(game):
    c, gc, key = game
    fake = appmod.sp; fake.calls.clear()
    gc.post(f"/{key}/api/join", json={"player_id": "u1"})
    gc.get(f"/{key}/api/state"); gc.post(f"/{key}/api/guess", json={"round": 1, "pick": "u2"})
    assert fake.calls == []


# ---- extra cases from the rulings -------------------------------------------


def test_dispatch_without_guest_port_and_lifespan_go_to_host(monkeypatch):
    seen = []
    async def fake_guest(s, r, se): seen.append("guest")
    async def fake_host(s, r, se): seen.append("host")
    monkeypatch.setattr(appmod, "guest_app", fake_guest); monkeypatch.setattr(appmod, "app", fake_host)
    monkeypatch.setattr(appmod, "GUEST_PORT", None)
    asyncio.run(appmod.root({"type": "http", "server": ("127.0.0.1", 8806)}, None, None))
    monkeypatch.setattr(appmod, "GUEST_PORT", 8806)
    asyncio.run(appmod.root({"type": "lifespan", "server": ("127.0.0.1", 8806)}, None, None))
    asyncio.run(appmod.root({"type": "http", "server": None}, None, None))
    assert seen == ["host", "host", "host"]


def test_page_redirect_and_static(game):
    c, gc, key = game
    r = gc.get(f"/{key}", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == f"{key}/"
    page = gc.get(f"/{key}/")
    assert page.status_code == 200 and "<title>Guess Who?</title>" in page.text
    assert page.headers["referrer-policy"] == "no-referrer"
    assert gc.get(f"/{key}/style.css").status_code == 200
    assert gc.get(f"/{key}/app.js").status_code == 404          # the host page's script is not served
    assert gc.get(f"/{key}/index.html").status_code == 404


def test_unknown_guest_path_and_wrong_method_are_empty_404(game):
    c, gc, key = game
    for m, p in [("GET", f"/{key}/api/nope"), ("POST", f"/{key}/api/state"),
                 ("GET", f"/{key}/api/join"), ("GET", f"/{key}/static/app.js"),
                 ("GET", f"/{key}/api/state/"), ("POST", f"/{key[:-1]}/api/join")]:
        r = gc.request(m, p, json={} if m == "POST" else None)
        assert r.status_code == 404 and r.text == "", (m, p)


def test_wrong_key_with_bad_body_is_still_404(game):
    c, gc, key = game
    r = gc.post("/nope/api/join", content=b"not json", headers={"content-type": "application/json"})
    assert r.status_code == 404 and r.text == ""


def test_join_by_name_case_insensitive_taken(game):
    c, gc, key = game
    gc.post(f"/{key}/api/join", json={"new_name": "Kari"})
    other = _guest_client()
    r = other.post(f"/{key}/api/join", json={"new_name": "  KARI "})
    assert r.status_code == 409 and r.json()["detail"] == "that name is taken — pick it from the list"
    # A name a Spotify player already has is taken too.
    assert other.post(f"/{key}/api/join", json={"new_name": "anna"}).status_code == 409


def test_join_needs_a_name(game):
    c, gc, key = game
    assert gc.post(f"/{key}/api/join", json={"new_name": "   "}).status_code in (409, 422)
    assert gc.post(f"/{key}/api/join", json={}).status_code in (409, 422)
    assert gc.post(f"/{key}/api/join", json={"player_id": "ghost"}).status_code == 409


def test_cannot_claim_host_player(game):
    c, gc, key = game
    c.post("/api/game/me", json={"player_id": "host"})
    assert gc.post(f"/{key}/api/join", json={"player_id": "host"}).status_code == 409
    gc.post(f"/{key}/api/join", json={"player_id": "u1"})
    ids = [n["id"] for n in _guest_client().get(f"/{key}/api/state").json()["choices"]]
    assert ids == ["u2"]


def test_join_view_lists_free_names_and_phone_cap(game, monkeypatch):
    c, gc, key = game
    v = gc.get(f"/{key}/api/state").json()
    assert v == {"phase": "join", "choices": [{"id": "u1", "name": "Anna"}, {"id": "u2", "name": "Ben"},
                                              {"id": "host", "name": "Bjørn"}], "can_add": True}
    monkeypatch.setattr(gs, "MAX_PHONES", 1)
    gc.post(f"/{key}/api/join", json={"player_id": "u1"})
    other = _guest_client()
    assert other.get(f"/{key}/api/state").json()["can_add"] is False
    assert other.post(f"/{key}/api/join", json={"player_id": "u2"}).status_code == 409
    # The phone already in may switch names without counting twice.
    assert gc.post(f"/{key}/api/join", json={"player_id": "u2"}).status_code == 200
    assert list(appmod.store.game()["guest"]["devices"].values()) == ["u2"]


def test_guess_needs_join_and_refuses_old_round_and_reveal(game):
    c, gc, key = game
    assert gc.post(f"/{key}/api/guess", json={"round": 1, "pick": "u2"}).status_code == 409
    gc.post(f"/{key}/api/join", json={"player_id": "u1"})
    assert gc.post(f"/{key}/api/guess", json={"round": 2, "pick": "u2"}).status_code == 409
    assert gc.post(f"/{key}/api/guess", json={"round": 1, "pick": "u1"}).status_code == 200   # own name is fine
    c.post("/api/game/reveal")
    r = gc.post(f"/{key}/api/guess", json={"round": 1, "pick": "u2"})
    assert r.status_code == 409 and r.json()["detail"] == "round already revealed"


def test_join_and_guess_touch_state_does_not(game, monkeypatch):
    c, gc, key = game
    t = [appmod.store.game()["guest"]["last_activity"] + 100]
    monkeypatch.setattr(appmod, "_now", lambda: t[0])
    gc.get(f"/{key}/api/state")
    assert appmod.store.game()["guest"]["last_activity"] == t[0] - 100
    gc.post(f"/{key}/api/join", json={"player_id": "u1"})
    assert appmod.store.game()["guest"]["last_activity"] == t[0]
    t[0] += 50
    gc.post(f"/{key}/api/guess", json={"round": 1, "pick": "u2"})
    assert appmod.store.game()["guest"]["last_activity"] == t[0]


def test_key_ends_after_idle(game, monkeypatch):
    c, gc, key = game
    gc.post(f"/{key}/api/join", json={"player_id": "u1"})
    last = appmod.store.game()["guest"]["last_activity"]
    monkeypatch.setattr(appmod, "_now", lambda: last + gs.KEY_IDLE_SECONDS)
    r = gc.get(f"/{key}/api/state")
    assert r.status_code == 404 and r.text == ""


def test_new_key_old_cookie_sees_join(game):
    c, gc, key = game
    gc.post(f"/{key}/api/join", json={"player_id": "u1"})
    c.post("/api/game/start", json={"mode": "one_screen"})
    c.post("/api/game/lobby")
    new = appmod.store.game()["guest"]["key"]
    assert new != key
    assert gc.get(f"/{key}/api/state").status_code == 404
    assert gc.get(f"/{new}/api/state").json()["phase"] == "join"


def test_done_and_lobby_phases(game):
    c, gc, key = game
    gc.post(f"/{key}/api/join", json={"player_id": "u1"})
    c.post("/api/game/next"); c.post("/api/game/next")
    v = gc.get(f"/{key}/api/state").json()
    assert v["phase"] == "done" and len(v["scores"]) == 3
    c.post("/api/game/lobby")
    v = gc.get(f"/{key}/api/state").json()
    assert v["phase"] == "lobby" and "scores" not in v and "song" not in v


def test_rate_cap_uses_last_forwarded_address(game, monkeypatch):
    c, gc, key = game
    monkeypatch.setattr(guestmod, "RATE_LIMIT", 120)
    for i in range(120):
        assert gc.get(f"/{key}/api/state", headers={"x-forwarded-for": f"1.1.1.{i}, 8.8.8.8"}).status_code == 200
    assert gc.get(f"/{key}/api/state", headers={"x-forwarded-for": "2.2.2.2, 8.8.8.8"}).status_code == 429
    assert gc.get(f"/{key}/api/state", headers={"x-forwarded-for": "8.8.8.8, 7.7.7.7"}).status_code == 200


def test_body_cap_without_content_length(game):
    c, gc, key = game

    def chunks():
        yield b'{"new_name": "'
        yield b"x" * 2000
        yield b'"}'
    r = gc.post(f"/{key}/api/join", content=chunks(), headers={"content-type": "application/json"})
    assert r.status_code == 413


# ---- fix round 1 ------------------------------------------------------------


def _player_ids():
    return sorted(appmod.store.game()["players"])


def test_rejoin_with_new_name_leaves_no_ghost(game):
    c, gc, key = game
    for i in range(30):
        assert gc.post(f"/{key}/api/join", json={"new_name": f"Kari{i}"}).status_code == 200
    assert _player_ids() == ["host", "paste:kari29", "u1", "u2"]
    assert list(appmod.store.game()["guest"]["devices"].values()) == ["paste:kari29"]
    # Switching from a typed name to a listed one removes the typed one too.
    gc.post(f"/{key}/api/join", json={"player_id": "u1"})
    assert _player_ids() == ["host", "u1", "u2"]
    # Typing the name this phone already holds keeps the same player.
    gc.post(f"/{key}/api/join", json={"new_name": "Per"})
    gc.post(f"/{key}/api/guess", json={"round": 1, "pick": "u2"})
    gc.post(f"/{key}/api/join", json={"new_name": " per "})
    assert _player_ids() == ["host", "paste:per", "u1", "u2"]
    assert gc.get(f"/{key}/api/state").json()["my_guess"] == "u2"


def test_ghost_removed_with_its_guesses_and_picks(game):
    c, gc, key = game
    gc.post(f"/{key}/api/join", json={"new_name": "Kari"})
    gc.post(f"/{key}/api/guess", json={"round": 1, "pick": "u2"})
    other = _guest_client()
    other.post(f"/{key}/api/join", json={"player_id": "u1"})
    other.post(f"/{key}/api/guess", json={"round": 1, "pick": "paste:kari"})
    gc.post(f"/{key}/api/join", json={"new_name": "Kaari"})
    guesses = appmod.store.game()["rounds"][0]["guesses"]
    assert "paste:kari" not in guesses and "paste:kari" not in guesses.values()
    assert other.get(f"/{key}/api/state").json()["my_guess"] is None


def test_typed_name_held_elsewhere_is_kept(game):
    c, gc, key = game
    gc.post(f"/{key}/api/join", json={"new_name": "Kari"})
    # The host freed the phone's name; the player stays (the host decides about it).
    c.delete("/api/game/devices/paste:kari")
    c.post("/api/game/me", json={"player_id": "paste:kari"})
    gc.post(f"/{key}/api/join", json={"new_name": "Ola"})
    assert "paste:kari" in appmod.store.game()["players"]


def test_guest_made_players_are_capped(game, monkeypatch):
    c, gc, key = game
    monkeypatch.setattr(gs, "MAX_PHONES", 2)
    a, b = _guest_client(), _guest_client()
    assert a.post(f"/{key}/api/join", json={"new_name": "X"}).status_code == 200
    assert b.post(f"/{key}/api/join", json={"new_name": "Y"}).status_code == 200
    c.delete("/api/game/devices/paste:x")          # A's name freed; player X stays
    r = a.post(f"/{key}/api/join", json={"new_name": "Z"})
    assert r.status_code == 409 and "paste:z" not in appmod.store.game()["players"]
    # Picking a listed name still works.
    assert a.post(f"/{key}/api/join", json={"player_id": "paste:x"}).status_code == 200


def test_switching_names_drops_the_guess_left_behind(game):
    c, gc, key = game
    gc.post(f"/{key}/api/join", json={"player_id": "u1"})
    gc.post(f"/{key}/api/guess", json={"round": 1, "pick": "u2"})
    gc.post(f"/{key}/api/join", json={"player_id": "host"})
    assert "u1" not in appmod.store.game()["rounds"][0]["guesses"]
    other = _guest_client()
    other.post(f"/{key}/api/join", json={"player_id": "u1"})
    assert other.get(f"/{key}/api/state").json()["my_guess"] is None


def test_switching_after_reveal_keeps_the_scored_guess(game):
    c, gc, key = game
    gc.post(f"/{key}/api/join", json={"player_id": "u1"})
    gc.post(f"/{key}/api/guess", json={"round": 1, "pick": "u2"})
    c.post("/api/game/reveal")
    gc.post(f"/{key}/api/join", json={"player_id": "host"})
    assert appmod.store.game()["rounds"][0]["guesses"]["u1"] == "u2"


def test_refused_switch_changes_nothing(game):
    c, gc, key = game
    gc.post(f"/{key}/api/join", json={"new_name": "Kari"})
    gc.post(f"/{key}/api/guess", json={"round": 1, "pick": "u2"})
    _guest_client().post(f"/{key}/api/join", json={"player_id": "u1"})
    before = appmod.store.game()
    assert gc.post(f"/{key}/api/join", json={"player_id": "u1"}).status_code == 409
    assert appmod.store.game() == before
    assert gc.get(f"/{key}/api/state").json()["you"]["id"] == "paste:kari"


def test_wrong_key_oversize_body_is_empty_404(game):
    c, gc, key = game
    r = gc.post("/nope/api/join", content=b"x" * 5000, headers={"content-type": "application/json"})
    assert r.status_code == 404 and r.text == ""

    def chunks():
        yield b"x" * 3000
    r = gc.post("/nope/api/join", content=chunks(), headers={"content-type": "application/json"})
    assert r.status_code == 404 and r.text == ""


def test_names_normalised_before_checks(game):
    c, gc, key = game
    r = gc.post(f"/{key}/api/join", json={"new_name": "Anna\u200b"})
    assert r.status_code == 409 and r.json()["detail"] == "that name is taken — pick it from the list"
    assert gc.post(f"/{key}/api/join", json={"new_name": "\u200b\u200d\u2066\ufeff"}).status_code in (409, 422)
    assert gc.post(f"/{key}/api/join", json={"new_name": "\u202eKari\u202c"}).status_code == 200
    assert appmod.store.game()["players"]["paste:kari"]["name"] == "Kari"
    # NFKC: full-width letters are the same name.
    assert _guest_client().post(f"/{key}/api/join", json={"new_name": "\uff2b\uff41\uff52\uff49"}).status_code == 409


# ---- final review fixes ---------------------------------------------------------


def test_join_cannot_keep_the_key_alive_past_12h(game, monkeypatch):
    c, gc, key = game
    start = appmod.store.game()["guest"]["created"]
    t = [start]
    monkeypatch.setattr(appmod, "_now", lambda: t[0])
    for _ in range(11):
        t[0] += 3600
        assert gc.post(f"/{key}/api/join", json={"player_id": "u1"}).status_code == 200
    t[0] = start + gs.KEY_MAX_AGE_SECONDS
    r = gc.post(f"/{key}/api/join", json={"player_id": "u1"})
    assert r.status_code == 404 and r.text == ""
    assert gc.get(f"/{key}/api/state").status_code == 404


def test_can_add_closes_when_guest_made_players_hit_the_cap(game, monkeypatch):
    c, gc, key = game
    monkeypatch.setattr(gs, "MAX_PHONES", 2)
    a, b = _guest_client(), _guest_client()
    a.post(f"/{key}/api/join", json={"new_name": "X"})
    b.post(f"/{key}/api/join", json={"new_name": "Y"})
    c.delete("/api/game/devices/paste:x")          # one phone left, two guest-made players
    v = a.get(f"/{key}/api/state").json()
    assert v["phase"] == "join" and v["can_add"] is False
    assert a.post(f"/{key}/api/join", json={"new_name": "Z"}).status_code == 409


def test_rate_map_is_bounded(game, monkeypatch):
    c, gc, key = game
    monkeypatch.setattr(guestmod, "RATE_MAX_ADDRESSES", 50)
    for i in range(200):
        gc.get(f"/{key}/api/state", headers={"x-forwarded-for": f"9.9.{i // 250}.{i % 250}"})
        assert len(guestmod._rate) <= 50
    # The newest addresses are the ones kept.
    assert "9.9.0.199" in guestmod._rate and "9.9.0.0" not in guestmod._rate


def test_rate_map_keeps_an_active_address_over_quiet_ones(game, monkeypatch):
    c, gc, key = game
    monkeypatch.setattr(guestmod, "RATE_LIMIT", 30)
    monkeypatch.setattr(guestmod, "RATE_MAX_ADDRESSES", 10)
    busy = {"x-forwarded-for": "5.5.5.5"}
    for i in range(40):
        gc.get(f"/{key}/api/state", headers={"x-forwarded-for": f"6.6.6.{i}"})
        r = gc.get(f"/{key}/api/state", headers=busy)
    # The busy address was used on every step, so it never fell out: still capped.
    assert "5.5.5.5" in guestmod._rate and r.status_code == 429

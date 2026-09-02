import pytest
from fastapi.testclient import TestClient

import wrapped_who.app as appmod
from tests.fakes import FakeSpotify
from wrapped_who.spotify import Cooldown


@pytest.fixture
def client(monkeypatch, tmp_path):
    from wrapped_who.store import Store
    monkeypatch.setattr(appmod, "store", Store(str(tmp_path / "data")))
    fake = FakeSpotify(authed=False)
    monkeypatch.setattr(appmod, "sp", fake)
    return TestClient(appmod.app), fake


def test_index_serves_page(client):
    c, _ = client
    r = c.get("/")
    assert r.status_code == 200 and "<title>" in r.text


def test_state_when_signed_out(client):
    c, _ = client
    s = c.get("/api/state").json()
    assert s["auth"] is False
    assert s["budget"] == {"spent": 0, "cap": appmod.DAILY_CAP}
    assert s["banner"] is None
    assert s["game"]["players"] == {} and s["game"]["playlist"] is None
    assert s["redirect_uri"] == appmod.REDIRECT_URI


def test_auth_start_validates_client_id(client):
    c, fake = client
    assert c.post("/api/auth/start", json={"client_id": "short"}).status_code == 400
    r = c.post("/api/auth/start", json={"client_id": "c" * 32})
    assert r.status_code == 200 and r.json()["auth_url"].startswith("https://accounts.spotify.com")
    assert fake.calls == [("start_auth", "c" * 32)]


def test_auth_start_falls_back_to_stored_client_id(client):
    c, fake = client
    appmod.store.save_config({"client_id": "d" * 32})
    assert c.post("/api/auth/start", json={"client_id": ""}).status_code == 200
    assert fake.calls[-1] == ("start_auth", "d" * 32)


def test_auth_callback_happy_path_redirects_home(client):
    c, fake = client
    r = c.get("/auth/callback?code=abc&state=s1", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert fake.authed()


def test_auth_callback_errors_render_a_page(client):
    c, _ = client
    assert c.get("/auth/callback?error=access_denied").status_code == 400
    assert c.get("/auth/callback?code=abc&state=wrong").status_code == 400
    assert c.get("/auth/callback").status_code == 400


def test_auth_callback_cooldown_renders_a_page_not_raw_json(client):
    # finish_auth's own /me lookup goes through request(), which raises
    # Cooldown during a quota trip or rate cooldown — signing in mid-cooldown
    # must get the same friendly HTML page as every other auth failure, not
    # an unhandled 500 / raw JSON body.
    c, fake = client
    fake.finish_auth_error = Cooldown("daily quota spent (300 calls) — resting until midnight")
    r = c.get("/auth/callback?code=abc&state=s1")
    assert r.status_code == 400
    assert "text/html" in r.headers["content-type"]
    assert "wrapped-who" in r.text


def test_cooldown_maps_to_429_with_banner(client, monkeypatch):
    c, fake = client
    fake._authed = True
    fake.block = "in Spotify cooldown (~2h left)"
    s = c.get("/api/state").json()
    assert s["banner"] == "in Spotify cooldown (~2h left)"
    r = c.post("/api/playlist", json={"name": "x"})
    assert r.status_code == 429 and "cooldown" in r.json()["detail"]


def test_auth_needed_maps_to_401(client):
    c, fake = client
    r = c.post("/api/playlist", json={"name": "x"})
    assert r.status_code == 401

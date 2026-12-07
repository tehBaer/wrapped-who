import pytest
from fastapi.testclient import TestClient

import wrapped_who.app as appmod
from tests.fakes import FakeSpotify
from tests.test_game import item


@pytest.fixture
def client(monkeypatch, tmp_path):
    from wrapped_who.store import Store
    monkeypatch.setattr(appmod, "store", Store(str(tmp_path / "data")))
    fake = FakeSpotify(items=[item("t1", "host"), item("t2", "u1"), item("t3", "u1"),
                              item("t4", "u2", is_local=True)],
                       names={"u1": "Anna"})
    monkeypatch.setattr(appmod, "sp", fake)
    appmod.store.save_tokens({"refresh_token": "r", "user_id": "host", "display_name": "Bjørn"})
    return TestClient(appmod.app), fake


def test_create_playlist_saves_into_game(client):
    c, fake = client
    r = c.post("/api/playlist", json={"name": "Party"})
    assert r.status_code == 200
    pl = r.json()["game"]["playlist"]
    assert pl == {"id": "p1", "name": "Party", "url": "https://open.spotify.com/playlist/p1",
                  "collaborative": True}
    assert fake.calls == [("create_playlist", "Party")]


def test_create_playlist_default_name_and_refuses_second(client):
    c, fake = client
    assert c.post("/api/playlist", json={}).json()["game"]["playlist"]["name"] == "Guess Who?"
    r = c.post("/api/playlist", json={"name": "Again"})
    assert r.status_code == 409
    assert len(fake.calls) == 1


def test_read_groups_players_and_looks_up_only_new_ids(client):
    c, fake = client
    c.post("/api/playlist", json={})
    r = c.post("/api/playlist/read")
    assert r.status_code == 200
    body = r.json()
    players = body["game"]["players"]
    assert players["host"]["name"] == "Bjørn"      # the host's own display name, no lookup
    assert players["u1"]["name"] == "Anna"
    assert "u2" not in players                      # only a local file → skipped entirely
    assert body["read"] == {"skipped": 1, "players": 2}
    assert body["game"]["read_at"] is not None
    lookups = [c_ for c_ in fake.calls if c_[0] == "user_display_name"]
    assert lookups == [("user_display_name", "u1")]
    # Second read: no lookups for ids already named.
    fake.calls.clear()
    c.post("/api/playlist/read")
    assert fake.calls == [("playlist_items", "p1")]


def test_read_without_playlist_is_409(client):
    c, _ = client
    assert c.post("/api/playlist/read").status_code == 409


def test_read_keeps_renames_and_drops_absent(client):
    c, fake = client
    c.post("/api/playlist", json={})
    c.post("/api/playlist/read")
    assert c.patch("/api/players/u1", json={"name": "Anna B"}).json()["game"]["players"]["u1"]["name"] == "Anna B"
    fake.items = [item("t2", "u1")]
    players = c.post("/api/playlist/read").json()["game"]["players"]
    assert list(players) == ["u1"] and players["u1"]["name"] == "Anna B"


def test_rename_validation_and_unknown_player(client):
    c, _ = client
    c.post("/api/playlist", json={})
    c.post("/api/playlist/read")
    assert c.patch("/api/players/u1", json={"name": "   "}).status_code == 400
    assert c.patch("/api/players/nobody", json={"name": "X"}).status_code == 404


def test_delete_player(client):
    c, _ = client
    c.post("/api/playlist", json={})
    c.post("/api/playlist/read")
    assert "u1" not in c.delete("/api/players/u1").json()["game"]["players"]
    assert c.delete("/api/players/u1").status_code == 404


def test_read_resets_a_started_game(client):
    c, _ = client
    c.post("/api/playlist", json={})
    c.post("/api/playlist/read")
    g = appmod.store.game()
    g["rounds"] = [{"track_id": "t1", "owners": ["host"], "skipped": False}]
    g["cursor"] = 1
    appmod.store.save_game(g)
    game = c.post("/api/playlist/read").json()["game"]
    assert game["rounds"] == [] and game["cursor"] == 0


def test_read_keeps_pasted_and_joined_players(client):
    c, fake = client
    c.post("/api/playlist", json={})
    g = appmod.store.game()
    g["players"]["paste:kari"] = {"name": "Kari", "tracks": []}
    g["mode"], g["lobby"] = "own_phones", True
    g["guest"] = {"key": "k", "last_activity": 1.0, "devices": {}}
    appmod.store.save_game(g)
    players = c.post("/api/playlist/read").json()["game"]["players"]
    assert "paste:kari" in players and players["paste:kari"]["name"] == "Kari"
    after = appmod.store.game()
    assert after["guest"]["key"] == "k" and after["mode"] == "own_phones" and after["lobby"] is True

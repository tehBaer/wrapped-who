"""Guests set their own songs by pasting a public playlist link (2026-12-08).

The guest page is public, so this is tight: only before the game starts,
only the name the phone holds, rate-limited, and no Spotify API call from
the guest port. The box fetches Spotify's public player page (a web page,
not the API; swapped out here, no test reaches the network). Covers for
those songs are looked up on the host's Start tap.
"""

import pytest
from fastapi.testclient import TestClient

import wrapped_who.app as appmod
from tests.fakes import FakeSpotify
from tests.test_game import item
from tests.test_guest_app import _guest_client
from wrapped_who import guest_app as guestmod
from wrapped_who.public_playlist import PageUnreadable

PL = "p000000000000000000001"
LINK = f"https://open.spotify.com/playlist/{PL}?si=abc"


def tid(n):
    return f"g{n:021d}"


def page_raws(n_from, n_to):
    return [{"id": tid(n), "uri": f"spotify:track:{tid(n)}", "name": f"Page song {n}",
             "artists": [{"name": "Page artist"}], "duration_ms": 1000, "album": {"images": []}}
            for n in range(n_from, n_to + 1)]


@pytest.fixture
def lobby(monkeypatch, tmp_path):
    from wrapped_who.store import Store
    monkeypatch.setattr(appmod, "store", Store(str(tmp_path / "data")))
    fake = FakeSpotify(items=[item("t1", "host"), item("t2", "u1"), item("t3", "u2")],
                       names={"u1": "Anna", "u2": "Ben"})
    monkeypatch.setattr(appmod, "sp", fake)
    appmod.store.save_tokens({"refresh_token": "r", "user_id": "host", "display_name": "Bjørn"})
    guestmod.reset_rate_limit()
    t = [1000.0]
    monkeypatch.setattr(appmod, "_now", lambda: t[0])
    reads = []

    def reader(playlist_id):
        reads.append(playlist_id)
        return page_raws(1, 3)
    monkeypatch.setattr(appmod, "page_reader", reader)
    c = TestClient(appmod.app)
    c.post("/api/playlist", json={})
    c.post("/api/playlist/read")
    assert c.post("/api/game/lobby").status_code == 200
    fake.calls.clear()
    key = appmod.store.game()["guest"]["key"]
    return c, key, fake, reads, t


def test_a_phone_sets_its_own_songs_from_a_playlist_link(lobby):
    c, key, fake, reads, t = lobby
    gc = _guest_client()
    gc.post(f"/{key}/api/join", json={"new_name": "Kari"})
    r = gc.post(f"/{key}/api/songs", json={"link": LINK})
    assert r.status_code == 200
    assert r.json()["phase"] == "lobby" and r.json()["songs"] == 3
    assert reads == [PL]
    kari = appmod.store.game()["players"]["paste:kari"]
    assert [x["id"] for x in kari["tracks"]] == [tid(1), tid(2), tid(3)]
    assert kari["tracks"][0]["cover"] is None and kari["covers_pending"] and kari["from_phone"]
    assert fake.calls == []                    # nothing from the guest port reaches Spotify's API


def test_a_new_name_with_songs_becomes_a_player_to_guess(lobby):
    c, key, fake, reads, t = lobby
    gc = _guest_client()
    gc.post(f"/{key}/api/join", json={"new_name": "Kari"})
    assert gc.get(f"/{key}/api/state").json()["songs"] == 0
    gc.post(f"/{key}/api/songs", json={"link": LINK})
    players = c.get("/api/state").json()["game"]["players"]
    kari = next(p for p in players.values() if p["name"] == "Kari")
    assert len(kari["tracks"]) == 3


def test_only_the_phones_own_name_changes(lobby):
    c, key, fake, reads, t = lobby
    a, b = _guest_client(), _guest_client()
    a.post(f"/{key}/api/join", json={"new_name": "Kari"})
    b.post(f"/{key}/api/join", json={"new_name": "Ola"})
    assert a.post(f"/{key}/api/songs", json={"link": LINK}).status_code == 200
    players = appmod.store.game()["players"]
    assert len(players["paste:kari"]["tracks"]) == 3 and players["paste:ola"]["tracks"] == []


def test_a_phone_without_a_name_is_refused(lobby):
    c, key, fake, reads, t = lobby
    r = _guest_client().post(f"/{key}/api/songs", json={"link": LINK})
    assert r.status_code == 409 and reads == []


def test_refused_once_the_game_has_started(lobby):
    c, key, fake, reads, t = lobby
    gc = _guest_client()
    gc.post(f"/{key}/api/join", json={"new_name": "Kari"})
    c.post("/api/game/start", json={"mode": "own_phones"})
    r = gc.post(f"/{key}/api/songs", json={"link": LINK})
    assert r.status_code == 409 and "start" in r.json()["detail"]
    assert reads == []


@pytest.mark.parametrize("text", [
    "https://open.spotify.com/track/t000000000000000000001",
    "Roundabout Yes",
    f"{LINK}\nhttps://open.spotify.com/playlist/p000000000000000000002",
    "",
])
def test_anything_but_one_playlist_link_is_refused_before_fetching(lobby, text):
    c, key, fake, reads, t = lobby
    gc = _guest_client()
    gc.post(f"/{key}/api/join", json={"new_name": "Kari"})
    r = gc.post(f"/{key}/api/songs", json={"link": text})
    assert r.status_code == 422 and "playlist" in r.json()["detail"]
    assert reads == []


@pytest.mark.parametrize("failure", ["unreadable", "empty", "broken"])
def test_a_page_that_cant_be_read_says_to_make_it_public(lobby, monkeypatch, failure):
    c, key, fake, reads, t = lobby

    def reader(playlist_id):
        if failure == "unreadable":
            raise PageUnreadable("page answered 404")
        if failure == "broken":
            raise RuntimeError("surprise")
        return []
    monkeypatch.setattr(appmod, "page_reader", reader)
    gc = _guest_client()
    gc.post(f"/{key}/api/join", json={"new_name": "Kari"})
    before = appmod.store.game()["players"]["paste:kari"]["tracks"]
    r = gc.post(f"/{key}/api/songs", json={"link": LINK})
    assert r.status_code == 422 and "public" in r.json()["detail"]
    assert appmod.store.game()["players"]["paste:kari"]["tracks"] == before


def test_the_list_is_capped_at_100_without_duplicates(lobby, monkeypatch):
    c, key, fake, reads, t = lobby
    raws = page_raws(1, 130)
    raws.insert(1, dict(raws[0]))
    monkeypatch.setattr(appmod, "page_reader", lambda pid: raws)
    gc = _guest_client()
    gc.post(f"/{key}/api/join", json={"new_name": "Kari"})
    gc.post(f"/{key}/api/songs", json={"link": LINK})
    assert [x["id"] for x in appmod.store.game()["players"]["paste:kari"]["tracks"]] == [tid(n) for n in range(1, 101)]


def test_a_phone_may_paste_a_few_times_a_minute(lobby):
    c, key, fake, reads, t = lobby
    gc = _guest_client()
    gc.post(f"/{key}/api/join", json={"new_name": "Kari"})
    for _ in range(guestmod.SONGS_PER_PHONE):
        assert gc.post(f"/{key}/api/songs", json={"link": LINK}).status_code == 200
    assert gc.post(f"/{key}/api/songs", json={"link": LINK}).status_code == 429
    assert len(reads) == guestmod.SONGS_PER_PHONE
    t[0] += guestmod.SONGS_PHONE_WINDOW
    assert gc.post(f"/{key}/api/songs", json={"link": LINK}).status_code == 200


def test_the_whole_game_has_a_cap_on_page_reads(lobby, monkeypatch):
    c, key, fake, reads, t = lobby
    monkeypatch.setattr(guestmod, "SONGS_PER_GAME", 2)
    a, b = _guest_client(), _guest_client()
    a.post(f"/{key}/api/join", json={"new_name": "Kari"})
    b.post(f"/{key}/api/join", json={"new_name": "Ola"})
    assert a.post(f"/{key}/api/songs", json={"link": LINK}).status_code == 200
    assert b.post(f"/{key}/api/songs", json={"link": LINK}).status_code == 200
    assert b.post(f"/{key}/api/songs", json={"link": LINK}).status_code == 429
    assert len(reads) == 2


def test_refused_attempts_dont_use_up_the_phones_allowance(lobby):
    c, key, fake, reads, t = lobby
    gc = _guest_client()
    gc.post(f"/{key}/api/join", json={"new_name": "Kari"})
    for _ in range(guestmod.SONGS_PER_PHONE + 2):
        assert gc.post(f"/{key}/api/songs", json={"link": "not a link"}).status_code == 422
    assert gc.post(f"/{key}/api/songs", json={"link": LINK}).status_code == 200


# ---- covers: looked up on the host's Start, for the songs that will play ----

def test_start_looks_up_covers_for_page_songs_that_will_play(lobby):
    c, key, fake, reads, t = lobby
    gc = _guest_client()
    gc.post(f"/{key}/api/join", json={"new_name": "Kari"})
    gc.post(f"/{key}/api/songs", json={"link": LINK})
    fake.catalog = {tid(1): {"id": tid(1), "uri": f"spotify:track:{tid(1)}", "name": "Exact",
                             "duration_ms": 1000, "artists": [{"name": "A"}],
                             "album": {"images": [{"url": "https://i/1"}]}}}
    assert c.post("/api/game/start", json={"mode": "own_phones"}).status_code == 200
    lookups = [call for call in fake.calls if call[0] == "tracks_by_ids"]
    # One call, only the page songs (in round order); the API songs had covers.
    assert len(lookups) == 1 and sorted(lookups[0][1]) == [tid(1), tid(2), tid(3)]
    covers = {x["id"]: x["cover"] for x in appmod.store.game()["players"]["paste:kari"]["tracks"]}
    # Found: its cover. Not found: "" (looked up, none), so it's never asked again.
    assert covers == {tid(1): "https://i/1", tid(2): "", tid(3): ""}
    fake.calls.clear()
    c.post("/api/game/again")
    assert not [call for call in fake.calls if call[0] == "tracks_by_ids"]


def test_start_without_page_songs_looks_nothing_up(lobby):
    c, key, fake, reads, t = lobby
    c.post("/api/game/start", json={"mode": "own_phones"})
    assert not [call for call in fake.calls if call[0] == "tracks_by_ids"]


def test_a_failed_cover_lookup_doesnt_stop_the_game(lobby):
    from wrapped_who.spotify import SpotifyError
    c, key, fake, reads, t = lobby
    gc = _guest_client()
    gc.post(f"/{key}/api/join", json={"new_name": "Kari"})
    gc.post(f"/{key}/api/songs", json={"link": LINK})

    def refused(ids):
        raise SpotifyError(403, "Forbidden")
    fake.tracks_by_ids = refused
    r = c.post("/api/game/start", json={"mode": "own_phones"})
    assert r.status_code == 200 and appmod.store.game()["started_at"]
    assert all(x["cover"] is None for x in appmod.store.game()["players"]["paste:kari"]["tracks"])


# ---- review fixes (2026-12-08) ---------------------------------------------

def test_a_list_the_host_added_cant_be_replaced_from_a_phone(lobby):
    c, key, fake, reads, t = lobby
    gc = _guest_client()
    gc.post(f"/{key}/api/join", json={"player_id": "u1"})          # Anna, songs from the playlist
    v = gc.get(f"/{key}/api/state").json()
    assert v["songs"] == 1 and v["songs_locked"] is True
    before = appmod.store.game()["players"]["u1"]["tracks"]
    r = gc.post(f"/{key}/api/songs", json={"link": LINK})
    assert r.status_code == 409 and "host" in r.json()["detail"]
    assert reads == [] and appmod.store.game()["players"]["u1"]["tracks"] == before


def test_a_phone_can_change_the_list_it_set(lobby, monkeypatch):
    c, key, fake, reads, t = lobby
    gc = _guest_client()
    gc.post(f"/{key}/api/join", json={"new_name": "Kari"})
    gc.post(f"/{key}/api/songs", json={"link": LINK})
    assert gc.get(f"/{key}/api/state").json()["songs_locked"] is False
    monkeypatch.setattr(appmod, "page_reader", lambda pid: page_raws(7, 8))
    assert gc.post(f"/{key}/api/songs", json={"link": LINK}).json()["songs"] == 2


def test_switching_names_doesnt_escape_the_per_address_limit(lobby, monkeypatch):
    c, key, fake, reads, t = lobby
    monkeypatch.setattr(guestmod, "SONGS_PER_ADDRESS", 2)
    gc = _guest_client()
    for name in ("A1", "A2"):
        gc.post(f"/{key}/api/join", json={"new_name": name})
        assert gc.post(f"/{key}/api/songs", json={"link": LINK}).status_code == 200
    gc.post(f"/{key}/api/join", json={"new_name": "A3"})
    assert gc.post(f"/{key}/api/songs", json={"link": LINK}).status_code == 429
    assert len(reads) == 2


def test_refused_reads_leave_nothing_in_the_rate_map(lobby, monkeypatch):
    c, key, fake, reads, t = lobby
    monkeypatch.setattr(guestmod, "SONGS_PER_GAME", 1)
    a = _guest_client()
    a.post(f"/{key}/api/join", json={"new_name": "Kari"})
    a.post(f"/{key}/api/songs", json={"link": LINK})
    size = len(guestmod._songs_reads)
    for n in range(5):
        a.post(f"/{key}/api/join", json={"new_name": f"X{n}"})
        assert a.post(f"/{key}/api/songs", json={"link": LINK}).status_code == 429
    assert len(guestmod._songs_reads) == size


def test_the_rate_map_is_bounded(lobby, monkeypatch):
    monkeypatch.setattr(guestmod, "RATE_MAX_ADDRESSES", 5)
    for n in range(10):
        assert guestmod._take_songs_read("k", f"p{n}", f"a{n}", 0.0)
    assert len(guestmod._songs_reads) <= 5


@pytest.mark.parametrize("meanwhile", ["start", "free"])
def test_a_change_during_the_page_read_wins(lobby, monkeypatch, meanwhile):
    c, key, fake, reads, t = lobby
    gc = _guest_client()
    gc.post(f"/{key}/api/join", json={"new_name": "Kari"})
    gc.post(f"/{key}/api/songs", json={"link": LINK})              # Kari has songs: start can run

    def reader(playlist_id):
        if meanwhile == "start":
            assert c.post("/api/game/start", json={"mode": "own_phones"}).status_code == 200
        else:
            assert c.delete("/api/game/devices/paste:kari").status_code == 200
        return page_raws(50, 60)
    monkeypatch.setattr(appmod, "page_reader", reader)
    ids = lambda: [x["id"] for x in appmod.store.game()["players"]["paste:kari"]["tracks"]]
    before = ids()
    assert gc.post(f"/{key}/api/songs", json={"link": LINK}).status_code == 409
    assert ids() == before                    # (Start may have filled covers meanwhile)


def test_reading_the_shared_playlist_again_keeps_songs_a_phone_set(lobby):
    c, key, fake, reads, t = lobby
    gc = _guest_client()
    gc.post(f"/{key}/api/join", json={"new_name": "Kari"})
    gc.post(f"/{key}/api/songs", json={"link": LINK})
    c.post("/api/game/back")
    assert c.post("/api/playlist/read").status_code == 200
    assert len(appmod.store.game()["players"]["paste:kari"]["tracks"]) == 3

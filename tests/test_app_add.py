"""POST /api/players/add — the host pastes what a friend sent.

Friends only ever send something; the host pastes it. Links are exact and
cost one batch call; titles are searched, one call each, and the response
says what matched so a wrong version is caught before it becomes a round.
"""

import pytest
from fastapi.testclient import TestClient

import wrapped_who.app as appmod
from tests.fakes import FakeSpotify

# 22 base-62 chars, the shape of a real id.
A = "t000000000000000000001"
B = "t000000000000000000002"
C = "t000000000000000000003"
PL = "p000000000000000000001"


def raw(track_id, name, artist="Yes"):
    return {"id": track_id, "uri": f"spotify:track:{track_id}", "name": name,
            "duration_ms": 1000, "artists": [{"name": artist}],
            "album": {"images": [{"url": f"https://i/{track_id}"}]}}


@pytest.fixture
def client(monkeypatch, tmp_path):
    from wrapped_who.store import Store
    monkeypatch.setattr(appmod, "store", Store(str(tmp_path / "data")))
    fake = FakeSpotify(
        catalog={A: raw(A, "Roundabout"), B: raw(B, "Heart of the Sunrise"), C: raw(C, "Siberian Khatru")},
        search={"Roundabout Yes": raw(A, "Roundabout"), "Close to the Edge": raw(C, "Close to the Edge")},
    )
    monkeypatch.setattr(appmod, "sp", fake)
    appmod.store.save_tokens({"refresh_token": "r", "user_id": "host", "display_name": "Bjørn"})
    return TestClient(appmod.app), fake


def test_links_are_exact_one_batch_call_paste_order_kept(client):
    c, fake = client
    text = f"https://open.spotify.com/track/{B}?si=xyz\nspotify:track:{A}\nhttps://open.spotify.com/intl-no/track/{C}"
    r = c.post("/api/players/add", json={"name": "Kari", "text": text})
    assert r.status_code == 200
    body = r.json()
    assert body["added"] == {"name": "Kari", "key": "paste:kari", "found": 3, "unmatched": [], "playlists": []}
    player = body["game"]["players"]["paste:kari"]
    assert player["name"] == "Kari"
    assert [t["id"] for t in player["tracks"]] == [B, A, C]
    assert player["tracks"][0] == {"id": B, "uri": f"spotify:track:{B}", "title": "Heart of the Sunrise",
                                   "artists": ["Yes"], "cover": f"https://i/{B}", "duration_ms": 1000}
    assert fake.calls == [("tracks_by_ids", (B, A, C))]


def test_titles_are_searched_one_call_each_and_misses_reported(client):
    c, fake = client
    text = "1. Roundabout Yes\n2) Close to the Edge\n- Nothing By Nobody"
    r = c.post("/api/players/add", json={"name": "Ola", "text": text})
    assert r.status_code == 200
    body = r.json()
    assert body["added"]["found"] == 2
    assert body["added"]["unmatched"] == ["Nothing By Nobody"]
    assert [t["id"] for t in body["game"]["players"]["paste:ola"]["tracks"]] == [A, C]
    assert fake.calls == [("search_track", "Roundabout Yes"), ("search_track", "Close to the Edge"),
                          ("search_track", "Nothing By Nobody")]


def test_limit_caps_the_list_and_stops_searching(client):
    c, fake = client
    text = f"spotify:track:{B}\nRoundabout Yes\nClose to the Edge\nNothing By Nobody"
    r = c.post("/api/players/add", json={"name": "Per", "text": text, "limit": 2})
    assert r.status_code == 200
    assert [t["id"] for t in r.json()["game"]["players"]["paste:per"]["tracks"]] == [B, A]
    # One batch for the link, one search to reach the cap — the rest never spent.
    assert fake.calls == [("tracks_by_ids", (B,)), ("search_track", "Roundabout Yes")]


def test_duplicates_collapse_across_links_and_titles(client):
    c, fake = client
    text = f"spotify:track:{A}\nhttps://open.spotify.com/track/{A}\nRoundabout Yes"
    r = c.post("/api/players/add", json={"name": "Kari", "text": text})
    assert [t["id"] for t in r.json()["game"]["players"]["paste:kari"]["tracks"]] == [A]
    assert r.json()["added"]["found"] == 1


def test_same_name_again_replaces_not_appends_and_resets_rounds(client):
    c, fake = client
    c.post("/api/players/add", json={"name": "Kari", "text": f"spotify:track:{A}"})
    game = appmod.store.game()
    game.update({"rounds": [{"track_id": A, "owners": ["paste:kari"], "skipped": False}], "cursor": 1})
    appmod.store.save_game(game)
    r = c.post("/api/players/add", json={"name": "kari", "text": f"spotify:track:{B}"})
    g = r.json()["game"]
    assert list(g["players"]) == ["paste:kari"]
    assert [t["id"] for t in g["players"]["paste:kari"]["tracks"]] == [B]
    assert g["rounds"] == [] and g["cursor"] == 0


def test_own_playlist_link_gives_its_first_songs_in_order(client):
    # The host duplicates a friend's Top Songs playlist into his own account
    # and pastes the link of the copy: his own playlists can be read.
    c, fake = client
    fake.items = ([{"item": raw(f"t{n:021d}", f"Song {n}")} for n in range(1, 13)]
                  + [{"is_local": True, "item": {"name": "local file"}}])
    r = c.post("/api/players/add", json={"name": "Kari", "text": f"https://open.spotify.com/playlist/{PL}?si=x"})
    assert r.status_code == 200
    tracks = appmod.store.game()["players"]["paste:kari"]["tracks"]
    # The whole list is kept (one call either way), in ranked order; how many
    # of them a game uses is the game's "songs each", set before Play.
    assert [t["title"] for t in tracks] == [f"Song {n}" for n in range(1, 13)]
    assert r.json()["added"]["found"] == 12
    assert fake.calls == [("playlist_items", PL)]


def test_someone_elses_playlist_says_to_duplicate_it_first(client):
    from wrapped_who.spotify import SpotifyError
    c, fake = client

    def refused(playlist_id, max_pages=5):
        fake.calls.append(("playlist_items", playlist_id))
        raise SpotifyError(403, "Forbidden")
    fake.playlist_items = refused
    r = c.post("/api/players/add", json={"name": "Kari", "text": f"spotify:playlist:{PL}"})
    assert r.status_code == 400
    assert "duplicate" in r.json()["detail"].lower()
    assert "paste:kari" not in appmod.store.game()["players"]


def test_empty_playlist_is_refused(client):
    c, fake = client
    fake.items = [{"is_local": True, "item": {"name": "local file"}}]
    r = c.post("/api/players/add", json={"name": "Kari", "text": f"spotify:playlist:{PL}"})
    assert r.status_code == 400
    assert "paste:kari" not in appmod.store.game()["players"]


def test_blank_name_or_nothing_to_add_is_refused(client):
    c, fake = client
    assert c.post("/api/players/add", json={"name": "  ", "text": f"spotify:track:{A}"}).status_code == 400
    assert c.post("/api/players/add", json={"name": "Kari", "text": "\n  \n"}).status_code == 400
    assert fake.calls == []


def test_cooldown_makes_add_429(client):
    c, fake = client
    fake.block = "in Spotify cooldown (~1h left)"
    r = c.post("/api/players/add", json={"name": "Kari", "text": f"spotify:track:{A}"})
    assert r.status_code == 429
    assert "paste:kari" not in appmod.store.game()["players"]


def test_nothing_found_adds_no_player(client):
    c, fake = client
    r = c.post("/api/players/add", json={"name": "Kari", "text": "Nothing By Nobody"})
    assert r.status_code == 400
    assert "found" in r.json()["detail"]
    assert "paste:kari" not in appmod.store.game()["players"]


def test_titles_are_searched_only_up_to_the_end_of_the_games_stretch(client):
    c, fake = client
    c.post("/api/game/songs", json={"first": 1, "last": 1})
    r = c.post("/api/players/add", json={"name": "Ola", "text": "Roundabout Yes\nClose to the Edge"})
    assert [t["id"] for t in r.json()["game"]["players"]["paste:ola"]["tracks"]] == [A]
    assert fake.calls == [("search_track", "Roundabout Yes")]


# ---- any public playlist, through Spotify's public player page -------------

def page_raws(n_from, n_to):
    """What public_playlist.playlist_tracks returns: raw tracks, no covers."""
    return [{"id": f"t{n:021d}", "uri": f"spotify:track:t{n:021d}", "name": f"Page song {n}",
             "artists": [{"name": "Page artist"}], "duration_ms": 1000, "album": {"images": []}}
            for n in range(n_from, n_to + 1)]


def reader_of(raws, seen=None):
    def read(playlist_id):
        if seen is not None:
            seen.append(playlist_id)
        return [dict(r) for r in raws]
    return read


def test_friends_playlist_is_read_from_the_public_page_and_covers_looked_up(client, monkeypatch):
    c, fake = client
    seen = []
    monkeypatch.setattr(appmod, "page_reader", reader_of(page_raws(1, 12), seen))
    fake.catalog = {f"t{n:021d}": raw(f"t{n:021d}", f"Api song {n}") for n in (1, 2)}
    r = c.post("/api/players/add", json={"name": "Kari", "text": f"https://open.spotify.com/playlist/{PL}?si=x"})
    assert r.status_code == 200
    assert seen == [PL]
    tracks = appmod.store.game()["players"]["paste:kari"]["tracks"]
    assert [t["id"] for t in tracks] == [f"t{n:021d}" for n in range(1, 13)]
    # Songs the lookup answered for are exact (cover included); the rest keep the page's data.
    assert tracks[0]["title"] == "Api song 1" and tracks[0]["cover"] == f"https://i/t{1:021d}"
    assert tracks[2] == {"id": f"t{3:021d}", "uri": f"spotify:track:t{3:021d}", "title": "Page song 3",
                         "artists": ["Page artist"], "cover": None, "duration_ms": 1000}
    assert r.json()["added"]["found"] == 12
    # No API read of the playlist: that would be refused for a friend's list.
    assert fake.calls == [("tracks_by_ids", tuple(f"t{n:021d}" for n in range(1, 13)))]


@pytest.mark.parametrize("failure", ["refused", "cooldown"])
def test_page_songs_are_kept_when_the_cover_lookup_fails(client, monkeypatch, failure):
    from wrapped_who.spotify import Cooldown, SpotifyError
    c, fake = client
    monkeypatch.setattr(appmod, "page_reader", reader_of(page_raws(1, 3)))

    def lookup(ids):
        fake.calls.append(("tracks_by_ids", tuple(ids)))
        if failure == "cooldown":
            raise Cooldown("in Spotify cooldown (~1h left)")
        raise SpotifyError(403, "Forbidden")
    fake.tracks_by_ids = lookup
    r = c.post("/api/players/add", json={"name": "Kari", "text": f"spotify:playlist:{PL}"})
    assert r.status_code == 200
    tracks = appmod.store.game()["players"]["paste:kari"]["tracks"]
    assert [t["title"] for t in tracks] == ["Page song 1", "Page song 2", "Page song 3"]
    assert all(t["cover"] is None for t in tracks)


def test_page_list_is_capped_at_100_and_duplicates_collapse(client, monkeypatch):
    c, fake = client
    raws = page_raws(1, 120)
    raws.insert(1, dict(raws[0]))
    monkeypatch.setattr(appmod, "page_reader", reader_of(raws))
    r = c.post("/api/players/add", json={"name": "Kari", "text": f"spotify:playlist:{PL}"})
    tracks = appmod.store.game()["players"]["paste:kari"]["tracks"]
    assert [t["id"] for t in tracks] == [f"t{n:021d}" for n in range(1, 101)]
    assert fake.calls == [("tracks_by_ids", tuple(f"t{n:021d}" for n in range(1, 101)))]
    assert r.json()["added"]["found"] == 100


def test_empty_public_page_falls_back_to_the_api_read(client, monkeypatch):
    c, fake = client
    monkeypatch.setattr(appmod, "page_reader", reader_of([]))
    fake.items = [{"item": raw(A, "Roundabout")}]
    r = c.post("/api/players/add", json={"name": "Kari", "text": f"spotify:playlist:{PL}"})
    assert r.status_code == 200
    assert fake.calls == [("playlist_items", PL)]


def test_neither_page_nor_api_says_make_it_public_or_duplicate_it(client):
    # The default reader (conftest) finds the page unreadable; the API refuses.
    from wrapped_who.spotify import SpotifyError
    c, fake = client

    def refused(playlist_id, max_pages=5):
        raise SpotifyError(403, "Forbidden")
    fake.playlist_items = refused
    r = c.post("/api/players/add", json={"name": "Kari", "text": f"spotify:playlist:{PL}"})
    assert r.status_code == 400
    detail = r.json()["detail"].lower()
    assert "public" in detail and "duplicate" in detail


def test_a_reader_that_breaks_unexpectedly_still_falls_back(client, monkeypatch):
    c, fake = client

    def broken(playlist_id):
        raise RuntimeError("page changed in a way nobody foresaw")
    monkeypatch.setattr(appmod, "page_reader", broken)
    fake.items = [{"item": raw(A, "Roundabout")}]
    r = c.post("/api/players/add", json={"name": "Kari", "text": f"spotify:playlist:{PL}"})
    assert r.status_code == 200
    assert fake.calls == [("playlist_items", PL)]


def test_page_songs_are_kept_when_the_sign_in_needs_renewing(client, monkeypatch):
    from wrapped_who.spotify import AuthNeeded
    c, fake = client
    monkeypatch.setattr(appmod, "page_reader", reader_of(page_raws(1, 2)))

    def lookup(ids):
        raise AuthNeeded("sign in to Spotify first")
    fake.tracks_by_ids = lookup
    r = c.post("/api/players/add", json={"name": "Kari", "text": f"spotify:playlist:{PL}"})
    assert r.status_code == 200
    assert len(appmod.store.game()["players"]["paste:kari"]["tracks"]) == 2

import json
import sys
import threading
import time
import urllib.parse

import httpx
import pytest

from wrapped_who import spotify as sp_mod
from wrapped_who.spotify import (DAILY_CAP, WINDOW_CAP, AuthNeeded, Cooldown, Spotify,
                                 SpotifyError)


class Script:
    """A MockTransport handler: records every request, answers from a queue."""

    def __init__(self, *responses):
        self.queue = list(responses)
        self.requests = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self.queue:
            return httpx.Response(200, json={})
        status, body, headers = self.queue.pop(0)
        return httpx.Response(status, json=body, headers=headers or {})


def authed_store(store):
    store.save_tokens({"client_id": "c" * 32, "refresh_token": "r", "access_token": "a",
                       "expires_at": time.time() + 3600, "user_id": "host"})
    return store


def client(store, script):
    return Spotify(store, transport=httpx.MockTransport(script))


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(sp_mod.time, "sleep", lambda s: None)


def test_start_auth_builds_pkce_url_and_stores_pending(store):
    c = client(store, Script())
    url = c.start_auth("c" * 32)
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert qs["client_id"] == ["c" * 32]
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["redirect_uri"] == [sp_mod.REDIRECT_URI]
    assert set(qs["scope"][0].split()) == set(sp_mod.SCOPES.split())
    pending = store.tokens()["pending"]
    assert pending["state"] == qs["state"][0] and pending["verifier"]
    assert store.config()["client_id"] == "c" * 32


def test_finish_auth_exchanges_code_and_learns_user_id(store):
    script = Script(
        (200, {"access_token": "a1", "refresh_token": "r1", "expires_in": 3600,
               "scope": "user-read-playback-state"}, None),
        (200, {"id": "host", "display_name": "Host"}, None),
    )
    c = client(store, script)
    url = c.start_auth("c" * 32)
    state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]
    c.finish_auth("code123", state)
    tokens = store.tokens()
    assert tokens["refresh_token"] == "r1" and tokens["user_id"] == "host"
    assert "pending" not in tokens
    assert c.authed() and c.user_id() == "host"
    form = urllib.parse.parse_qs(script.requests[0].content.decode())
    assert form["code"] == ["code123"] and form["grant_type"] == ["authorization_code"]
    assert script.requests[1].url.path == "/v1/me"


def test_finish_auth_rejects_wrong_state(store):
    c = client(store, Script())
    c.start_auth("c" * 32)
    with pytest.raises(SpotifyError):
        c.finish_auth("code", "not-the-state")


def test_request_requires_auth(store):
    c = client(store, Script())
    with pytest.raises(AuthNeeded):
        c.request("GET", "/me")


def test_request_refreshes_expired_token_and_keeps_old_refresh_token(store):
    authed_store(store)
    store.save_tokens({**store.tokens(), "expires_at": 0})
    script = Script((200, {"access_token": "new", "expires_in": 3600}, None),
                    (200, {"ok": True}, None))
    c = client(store, script)
    assert c.request("GET", "/me") == {"ok": True}
    assert store.tokens()["refresh_token"] == "r"
    assert script.requests[1].headers["Authorization"] == "Bearer new"


def test_request_spends_local_and_account_ledger(store):
    authed_store(store)
    c = client(store, Script())
    c.request("GET", "/me")
    c.request("GET", "/me")
    assert c.spent_today() == 2
    assert c.ledger.app_spent_today() == 2


def test_daily_cap_refuses_before_calling(store):
    authed_store(store)
    store.save_usage({"day": time.strftime("%Y-%m-%d"), "count": DAILY_CAP})
    script = Script()
    c = client(store, script)
    with pytest.raises(Cooldown):
        c.request("GET", "/me")
    assert script.requests == []


def test_window_cap_sleeps(store, monkeypatch):
    authed_store(store)
    slept = []
    monkeypatch.setattr(sp_mod.time, "sleep", lambda s: slept.append(s))
    c = client(store, Script())
    for _ in range(WINDOW_CAP + 1):
        c.request("GET", "/me")
    assert any(s > 30 for s in slept)


def test_window_cap_serializes_across_threads(store, monkeypatch):
    """Task 4 wires FastAPI sync routes, which Starlette runs in a threadpool
    — so two calls really can enter _spend() at once. Without a lock around
    the check-then-append on self._window, both could see room under
    WINDOW_CAP and both proceed, letting the rolling-60s cap be exceeded.

    CPython's GIL rarely preempts a thread mid check-then-append on its own
    (verified empirically: an uninstrumented thread race against the
    unlocked code passed clean 5/5 and 3/3 runs at up to 112 threads — the
    whole critical section is just too few bytecodes to get interrupted by
    luck). So this test manufactures the race instead of hoping for it:
    it shortens the GIL's switch interval and gates every thread at its
    *second* call to time.time() — the first happens once in
    block_reason(), the second is the first line of _spend()'s pacing
    section — so all threads arrive at the len(self._window) check
    together, which is exactly the window a missing lock leaves open. This
    combination reproduced the bug reliably against the pre-fix code
    (0/5 and 4/5 calls past WINDOW_CAP correctly paced, instead of 5/5) and
    ran clean 15/15 against the fix.
    """
    authed_store(store)
    real_time = time.time
    original_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-7)
    try:
        n = WINDOW_CAP + 5
        gate = threading.Barrier(n)
        released = threading.Event()
        call_counts: dict[int, int] = {}
        counts_lock = threading.Lock()

        def synced_time():
            tid = threading.get_ident()
            with counts_lock:
                call_counts[tid] = call_counts.get(tid, 0) + 1
                idx = call_counts[tid]
            if idx == 2 and not released.is_set():
                try:
                    gate.wait(timeout=2)
                except threading.BrokenBarrierError:
                    pass
                released.set()
            return real_time()

        monkeypatch.setattr(sp_mod.time, "time", synced_time)
        slept = []
        # list.append is atomic under the GIL, so this needs no lock of its
        # own — it's recording, not part of what's under test.
        monkeypatch.setattr(sp_mod.time, "sleep", lambda s: slept.append(s))
        c = client(store, Script())
        threads = [threading.Thread(target=c.request, args=("GET", "/me")) for _ in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        sys.setswitchinterval(original_interval)
    # No test sleep is real (time.sleep is stubbed), so the window never gets
    # pruned by elapsed time — every call past WINDOW_CAP must hit the
    # sleep-to-comply branch exactly once. A race that let threads slip past
    # the cap-check together would under-count these.
    long_sleeps = [s for s in slept if s > 30]
    assert len(long_sleeps) == n - WINDOW_CAP


def test_account_cooldown_blocks(store):
    authed_store(store)
    script = Script()
    c = client(store, script)
    c.ledger.note_cooldown(time.time() + 3600, reason="quota")
    with pytest.raises(Cooldown) as exc:
        c.request("GET", "/me")
    assert "cooldown" in str(exc.value)
    assert script.requests == []


def test_quiet_period_after_cooldown_blocks(store):
    authed_store(store)
    store.save_tokens({**store.tokens(), "cooldown_until": time.time() - 60})
    c = client(store, Script())
    with pytest.raises(Cooldown) as exc:
        c.request("GET", "/me")
    assert "quiet" in str(exc.value)


def test_rate_429_retries_once_then_succeeds(store):
    authed_store(store)
    script = Script((429, {"error": {"status": 429, "message": "rate"}}, {"Retry-After": "3"}),
                    (200, {"ok": 1}, None))
    c = client(store, script)
    assert c.request("GET", "/me") == {"ok": 1}
    assert len(script.requests) == 2


def test_rate_429_exhausts_after_exactly_one_retry(store):
    # Spec: "one wait-and-retry inside the client if Retry-After <= 60s" —
    # a handler that keeps saying 429 must be given up on after exactly one
    # retry (two requests total), not two retries (three requests), and the
    # give-up must record the cooldown rather than raise unhandled.
    authed_store(store)
    body = {"error": {"status": 429, "message": "rate"}}
    script = Script((429, body, {"Retry-After": "2"}),
                    (429, body, {"Retry-After": "2"}),
                    (429, body, {"Retry-After": "2"}))
    c = client(store, script)
    with pytest.raises(Cooldown):
        c.request("GET", "/me")
    # Exactly one retry: two requests total, not three.
    assert len(script.requests) == 2
    # The give-up path records its own cooldown locally either way — rate
    # limits deliberately don't propagate to the shared account ledger (see
    # note_cooldown), only quota trips do.
    assert store.tokens()["cooldown_until"] > time.time()


def test_retry_after_http_date_form_falls_back_to_default(store):
    # Retry-After may be an HTTP-date per RFC 7231; int() raises ValueError
    # on that form, which must not crash the 429 handler.
    authed_store(store)
    script = Script((429, {"error": {"status": 429, "message": "rate"}},
                     {"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}),
                    (200, {"ok": 1}, None))
    c = client(store, script)
    assert c.request("GET", "/me") == {"ok": 1}
    assert len(script.requests) == 2


def test_quota_429_records_cooldown_and_publishes(store):
    authed_store(store)
    body = {"error": {"status": 429, "message": "quota", "reason": "QUOTA_EXCEEDED"}}
    script = Script((429, body, {"Retry-After": "60000"}))
    c = client(store, script)
    with pytest.raises(Cooldown):
        c.request("GET", "/me")
    assert len(script.requests) == 1
    assert store.tokens()["cooldown_until"] > time.time() + 1000
    until, source, reason = c.ledger.cooldown()
    assert source == "wrapped-who" and reason == "quota"


def test_transport_error_becomes_friendly_spotify_error(store):
    # A timeout, DNS failure or tailnet blip raises httpx.HTTPError from the
    # transport itself — not a Spotify response — and must not escape as a
    # bare 500 on the host's phone.
    authed_store(store)
    def handler(request):
        raise httpx.ConnectError("boom")
    c = client(store, handler)
    with pytest.raises(SpotifyError) as exc:
        c.request("GET", "/me")
    assert exc.value.status == 502 and "couldn't reach Spotify" in exc.value.message


def test_http_error_carries_status_and_message(store):
    authed_store(store)
    body = {"error": {"status": 404, "message": "Player command failed: No active device found",
                      "reason": "NO_ACTIVE_DEVICE"}}
    c = client(store, Script((404, body, None)))
    with pytest.raises(SpotifyError) as exc:
        c.request("PUT", "/me/player/play", json={"uris": ["spotify:track:x"]})
    assert exc.value.status == 404 and "No active device" in exc.value.message


def test_401_permissions_missing_is_terminal(store):
    authed_store(store)
    script = Script((401, {"error": {"status": 401, "message": "Permissions missing"}}, None))
    c = client(store, script)
    with pytest.raises(SpotifyError) as exc:
        c.request("GET", "/me")
    assert exc.value.status == 401 and len(script.requests) == 1


# ---- endpoints ------------------------------------------------------------


def test_create_playlist_reads_back_and_puts_only_when_needed(store):
    authed_store(store)
    script = Script((201, {"id": "p1", "name": "Party", "collaborative": False}, None),
                    (200, {"id": "p1", "name": "Party", "collaborative": False, "public": False}, None),
                    (200, {}, None),
                    (200, {"id": "p1", "name": "Party", "collaborative": True, "public": False}, None))
    c = client(store, script)
    out = c.create_playlist("Party")
    assert out == {"id": "p1", "name": "Party", "collaborative": True}
    paths = [(r.method, r.url.path) for r in script.requests]
    assert paths == [("POST", "/v1/me/playlists"), ("GET", "/v1/playlists/p1"),
                     ("PUT", "/v1/playlists/p1"), ("GET", "/v1/playlists/p1")]
    created = json.loads(script.requests[0].content)
    assert created == {"name": "Party", "public": False, "collaborative": True,
                       "description": "Add your Spotify Wrapped top songs"}
    assert json.loads(script.requests[2].content) == {"collaborative": True, "public": False}


def test_create_playlist_skips_put_when_honoured(store):
    authed_store(store)
    script = Script((201, {"id": "p1", "name": "Party"}, None),
                    (200, {"id": "p1", "name": "Party", "collaborative": True}, None))
    c = client(store, script)
    assert c.create_playlist("Party")["collaborative"] is True
    assert len(script.requests) == 2


def test_playlist_items_pages_with_fields(store):
    authed_store(store)
    page2 = "https://api.spotify.com/v1/playlists/p1/items?offset=100&limit=100"
    script = Script((200, {"items": [{"added_by": {"id": "u1"}}], "next": page2}, None),
                    (200, {"items": [{"added_by": {"id": "u2"}}], "next": None}, None))
    c = client(store, script)
    items = c.playlist_items("p1")
    assert [i["added_by"]["id"] for i in items] == ["u1", "u2"]
    first = script.requests[0]
    assert first.url.path == "/v1/playlists/p1/items"
    assert first.url.params["limit"] == "100"
    assert first.url.params["fields"] == sp_mod.ITEM_FIELDS
    assert str(script.requests[1].url) == page2


def test_playlist_items_stops_at_max_pages(store):
    authed_store(store)
    nxt = "https://api.spotify.com/v1/playlists/p1/items?offset=100&limit=100"
    script = Script(*[(200, {"items": [{}], "next": nxt}, None)] * 10)
    c = client(store, script)
    assert len(c.playlist_items("p1", max_pages=2)) == 2
    assert len(script.requests) == 2


def test_user_display_name_falls_back_to_none(store):
    authed_store(store)
    c = client(store, Script((200, {"id": "u1", "display_name": "Anna"}, None),
                             (403, {"error": {"status": 403, "message": "Forbidden"}}, None)))
    assert c.user_display_name("u1") == "Anna"
    assert c.user_display_name("u2") is None


def test_devices_play_pause_now(store):
    authed_store(store)
    script = Script((200, {"devices": [{"id": "d1", "is_active": True, "name": "Kitchen"}]}, None),
                    (204, None, None),
                    (204, None, None),
                    (204, None, None),
                    (200, {"item": {"name": "X"}, "is_playing": True}, None))
    c = client(store, script)
    assert c.devices() == [{"id": "d1", "is_active": True, "name": "Kitchen"}]
    c.play("spotify:track:t1", "d1")
    c.play("spotify:track:t2")
    c.pause()
    assert c.now_playing()["is_playing"] is True
    play1, play2 = script.requests[1], script.requests[2]
    assert play1.url.path == "/v1/me/player/play" and play1.url.params["device_id"] == "d1"
    assert json.loads(play1.content) == {"uris": ["spotify:track:t1"]}
    assert "device_id" not in play2.url.params
    assert script.requests[3].method == "PUT" and script.requests[3].url.path == "/v1/me/player/pause"
    assert script.requests[4].url.path == "/v1/me/player"


def test_now_playing_none_when_nothing(store):
    authed_store(store)
    c = client(store, Script((204, None, None)))
    assert c.now_playing() is None


def test_player_command_with_a_non_json_200_body_is_fine(store):
    # Seen live 2026-12-07: PUT /me/player/pause answered 200 with a body that
    # isn't JSON, and the Restart route crashed reading it.
    authed_store(store)
    c = Spotify(store, transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"ok")))
    assert c.pause() is None
    c = Spotify(store, transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b" \n")))
    assert c.play("spotify:track:x") is None


def test_player_queue_reads_ids_and_prefers_the_original_of_a_relinked_track(store):
    authed_store(store)
    script = Script((200, {"currently_playing": {"id": "x2", "linked_from": {"id": "x1"}},
                           "queue": [{"id": "q1"}, {"id": "q2", "linked_from": {"id": "o2"}}]}, None))
    c = client(store, script)
    assert c.player_queue() == {"current": "x1", "queue": ["q1", "o2"]}
    assert script.requests[0].method == "GET" and script.requests[0].url.path == "/v1/me/player/queue"


def test_player_queue_with_nothing_playing(store):
    authed_store(store)
    c = Spotify(store, transport=httpx.MockTransport(lambda r: httpx.Response(204)))
    assert c.player_queue() == {"current": None, "queue": []}


def test_add_to_queue_and_skip_next_requests(store):
    authed_store(store)
    script = Script((204, None, None), (204, None, None))
    c = client(store, script)
    c.add_to_queue("spotify:track:abc")
    c.skip_next()
    a, b = script.requests
    assert (a.method, a.url.path, a.url.params["uri"]) == ("POST", "/v1/me/player/queue", "spotify:track:abc")
    assert (b.method, b.url.path) == ("POST", "/v1/me/player/next")

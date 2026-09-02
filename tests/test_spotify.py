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

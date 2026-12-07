# Guess Who? guests and scoring — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Guests join from their own phones through a small public page, guess whose song is playing, and score points; the old one-screen way stays as a mode with a group score.

**Architecture:** The one FastAPI process gets a second socket (`127.0.0.1:8806`) served by a separate, tiny guest app; an ASGI dispatcher picks the app by the port the connection arrived on, so the public socket physically has no host routes. Scoring and guest views are pure functions over `game.json`; one lock serialises every read-modify-write of the game. Tailscale Funnel mounts `:8443/guess` on 8806 only after Bjørn's yes.

**Tech Stack:** Python 3.11+, FastAPI, uvicorn, httpx (existing); `segno` (new, pure-Python QR); plain JS pages; pytest + node stub-DOM harnesses.

**Spec:** `docs/superpowers/specs/2026-12-07-guess-who-guests-design.md` (read it with this plan).

All work is on the box: `ssh mbp2016@mbp.tail916fc5.ts.net`, repo `~/kode/spotify/wrapped-who`, branch `master`. Node is not on the non-interactive PATH: use `~/.nvm/versions/node/v22.23.1/bin/node`.

## Global Constraints

- No test may reach the network, Spotify or Tailscale. Guest routes make **zero** Spotify calls.
- The repo rules in `CLAUDE.md` and sortify's Spotify budget rules apply; `DAILY_CAP` etc. are untouched.
- Guest socket `127.0.0.1:8806`, env `WRAPPED_WHO_GUEST_PORT`; host socket stays `127.0.0.1:8805`.
- Public URL `https://mbp.tail916fc5.ts.net:8443/guess/<key>/`, env `WRAPPED_WHO_GUEST_ORIGIN` (default `https://mbp.tail916fc5.ts.net:8443/guess`). Tailscale strips `/guess`: the guest app sees `/<key>/…`.
- Game key: `secrets.token_urlsafe(16)`. Ends at New game, at a switch to one-screen, and after **3 hours** with no POST from host or guest (`KEY_IDLE_SECONDS = 3 * 3600`). Polling GETs never count as activity.
- Guest cookie: name `gw_guest`, value `secrets.token_urlsafe(16)`, `HttpOnly; Secure; SameSite=Strict; Path=/guess`.
- Public limits: body ≤ 1024 bytes (413), names trimmed to 40 chars and escaped wherever shown, ≤ 20 joined phones per game, ≤ 120 requests/minute per address (429; address from `X-Forwarded-For`, used for the cap only).
- Polling: every 2 s, only while the page is visible; host page only in lobby and own-phones rounds/reveals.
- Before Reveal nothing may differ for the owner: same name buttons (everyone but yourself, sorted by name), same wording, owners' decoy guesses count in "n of m have guessed". Owners' guesses never score.
- Copy fixed by the spec: "Guess Who?", "I'm not on the list", "5 of 7 have guessed" pattern (`${guessed} of ${of} have guessed`), group score `${right} of ${played} right`, after Reveal an owner's line reads "their song".
- No Claude remote-session button on the guest page.
- 56px minimum touch targets (existing harness check C2 must keep passing; the guest stylesheet is `style.css`, shared).
- Every commit: `.venv/bin/pytest -q` and both harnesses green.

## Review Focus

1. **A guest's phone locks or reloads mid-game** → they come back as the same player with their guess intact (cookie). Test in Task 4 (`test_reload_keeps_identity_and_guess`).
2. **A guess sent just as the host taps Next** → refused because its round number is old; it never lands on the new round. Test in Task 1 (`test_guess_for_old_round_refused`) and Task 4.
3. **The host removes a player whose phone has joined** → that phone gets the join screen again, not an error. Test in Task 4 (`test_removed_player_phone_rejoins`).
4. **A name with markup, emoji or 200 characters** → trimmed to 40, shown escaped on both pages. Tests in Task 4 (`test_join_name_trimmed`) and Task 5 (harness G6).
5. **The link ends while guests still have the page open** → their page shows "This game has ended." and stops polling, instead of an error loop. Harness check G7 in Task 5.

---

### Task 1: Scoring and guess rules (pure)

**Files:**
- Modify: `wrapped_who/game.py` (`build_rounds`, new functions at the end)
- Test: `tests/test_game.py`

**Interfaces:**
- Produces (all in `wrapped_who/game.py`, all pure, `game` is the `game.json` dict):
  - `build_rounds(players, rng) -> list[dict]` — each round now also has `"guesses": {}` and `"group_pick": None`.
  - `record_guess(game: dict, player_id: str, round_no: int, pick: str) -> None` — `round_no` is 1-based as shown on screens. Raises `ValueError` with a short message when: no current round, `round_no != cursor + 1`, round revealed, `player_id` or `pick` not in `game["players"]`, or `pick == player_id`. Overwrites an earlier guess for the same round. Owners may guess (decoy).
  - `set_group_pick(game: dict, pick: str) -> None` — one-screen: same checks (minus the player), sets `group_pick`, then `revealed = True`.
  - `round_results(game: dict, rnd: dict) -> dict[str, str]` — for every player id in `game["players"]`: `"own"` if in `rnd["owners"]`, else `"right"` / `"wrong"` by `rnd["guesses"]`, else `"none"`.
  - `played_rounds(game: dict) -> list[dict]` — rounds before the cursor plus the current one if revealed, minus skipped.
  - `scores(game: dict) -> list[dict]` — `[{"id", "name", "points"}]` for every player, points = count of `"right"` over `played_rounds`; sorted by points desc, then name casefold.
  - `group_score(game: dict) -> dict` — `{"right": n, "played": m}`: `m` = played rounds with a `group_pick`, `n` = those whose pick is an owner.
  - `name_choices(game: dict, player_id: str | None) -> list[dict]` — `[{"id", "name"}]`, every player except `player_id`, sorted by name casefold. Never depends on the round.
  - `joined_ids(game: dict) -> list[str]` — player ids held by a phone (`game["guest"]["devices"]` values) plus `game["host_player"]`, de-duplicated, only ids still in `players`.
  - `guessed_count(game: dict) -> dict` — `{"guessed": n, "of": m}` for the current round over `joined_ids`.

- [ ] **Step 1: Write the failing tests** in `tests/test_game.py` (reuse its `players`-building helpers):

```python
def _game(players, owners_by_track, cursor=0, revealed=False):
    rounds = [{"track_id": t, "owners": o, "skipped": False, "guesses": {}, "group_pick": None}
              for t, o in owners_by_track]
    return {"players": players, "rounds": rounds, "cursor": cursor, "revealed": revealed,
            "guest": {"key": "k", "last_activity": 0, "devices": {"c1": "a", "c2": "b"}},
            "host_player": "h"}

P = {"h": {"name": "Bjørn", "tracks": []}, "a": {"name": "anna", "tracks": []},
     "b": {"name": "Ben", "tracks": []}}

def test_owner_guess_is_ignored_others_score():
    g = _game(P, [("t1", ["a"])])
    record_guess(g, "a", 1, "b")          # decoy
    record_guess(g, "b", 1, "a")          # right
    record_guess(g, "h", 1, "b")          # wrong
    g["revealed"] = True
    assert round_results(g, g["rounds"][0]) == {"h": "wrong", "a": "own", "b": "right"}
    # points desc, then name casefold: "anna" < "bjørn"
    assert [(s["id"], s["points"]) for s in scores(g)] == [("b", 1), ("a", 0), ("h", 0)]

def test_shared_song_either_owner_right_neither_owner_scores():
    g = _game(P, [("t1", ["a", "b"])])
    record_guess(g, "h", 1, "b"); record_guess(g, "a", 1, "b"); g["revealed"] = True
    assert round_results(g, g["rounds"][0]) == {"h": "right", "a": "own", "b": "own"}

def test_guess_for_old_round_refused():
    g = _game(P, [("t1", ["a"]), ("t2", ["b"])], cursor=1)
    with pytest.raises(ValueError):
        record_guess(g, "h", 1, "a")
    assert g["rounds"][1]["guesses"] == {}

def test_guess_refused_after_reveal_and_for_self_and_unknown():
    g = _game(P, [("t1", ["a"])], revealed=True)
    with pytest.raises(ValueError):
        record_guess(g, "h", 1, "a")
    g["revealed"] = False
    for args in [("h", 1, "h"), ("h", 1, "zz"), ("zz", 1, "a")]:
        with pytest.raises(ValueError): record_guess(g, *args)

def test_guess_can_change_until_reveal():
    g = _game(P, [("t1", ["a"])])
    record_guess(g, "h", 1, "b"); record_guess(g, "h", 1, "a")
    assert g["rounds"][0]["guesses"] == {"h": "a"}

def test_name_choices_same_for_owner_and_others():
    g = _game(P, [("t1", ["a"])])
    assert [c["id"] for c in name_choices(g, "a")] == ["b", "h"]       # Ben, Bjørn
    assert [c["id"] for c in name_choices(g, "b")] == ["a", "h"]       # anna, Bjørn

def test_guessed_count_includes_owner_decoy():
    g = _game(P, [("t1", ["a"])])
    record_guess(g, "a", 1, "b")
    assert guessed_count(g) == {"guessed": 1, "of": 3}

def test_skipped_rounds_dont_score_and_group_score():
    g = _game(P, [("t1", ["a"]), ("t2", ["b"]), ("t3", ["h"])], cursor=2)
    g["rounds"][0]["group_pick"] = "a"; g["rounds"][1]["skipped"] = True
    set_group_pick(g, "a")                 # current round t3, wrong
    assert g["revealed"] is True
    assert group_score(g) == {"right": 1, "played": 2}
```

- [ ] **Step 2: Run, expect FAIL** — `.venv/bin/pytest -q tests/test_game.py` → ImportError / NameError on the new names.
- [ ] **Step 3: Implement** the Interfaces above in `wrapped_who/game.py`; add `"guesses": {}, "group_pick": None` in `build_rounds`. `played_rounds` uses `game["rounds"][:cursor]` plus `rounds[cursor]` when `revealed` and not done.
- [ ] **Step 4: Run, expect PASS** — `.venv/bin/pytest -q` (whole suite; `test_start_builds_rounds…` still passes).
- [ ] **Step 5: Commit** — `git commit -am "feat: scoring and guess rules — owners' guesses ignored, old rounds refused"`

---

### Task 2: Game shape, the lock, guest key, and Read keeping pasted players

**Files:**
- Modify: `wrapped_who/store.py` (`EMPTY_GAME`, new `GAME_LOCK`)
- Create: `wrapped_who/guests.py`
- Modify: `wrapped_who/app.py:164-188` (`playlist_read`)
- Test: `tests/test_guests.py` (new), `tests/test_app_playlist.py`

**Interfaces:**
- Produces:
  - `store.EMPTY_GAME` gains `"mode": None` (`"one_screen"`/`"own_phones"`), `"lobby": False`, `"guest": None` (`{"key", "last_activity", "devices": {cookie: player_id}}`), `"host_player": None`.
  - `store.GAME_LOCK: threading.RLock` — every route that loads and then saves the game holds it for the whole route.
  - `wrapped_who/guests.py`: `KEY_IDLE_SECONDS = 3 * 3600`, `MAX_PHONES = 20`, `new_guest(now: float) -> dict`, `guest_live(game: dict, now: float) -> bool` (guest set and `now - last_activity < KEY_IDLE_SECONDS`), `touch(game: dict, now: float) -> None` (no-op without a guest), `end_guest(game: dict) -> None` (guest → None, host_player → None), `guest_link(origin: str, game: dict, now: float) -> str | None` (`f"{origin}/{key}/"` while live).
  - `playlist_read` keeps every player whose id starts with `g.PASTE_PREFIX` (pasted or joined) and does not reset `guest`, `mode` or `lobby`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_guests.py
from wrapped_who import guests as gs

def test_key_lives_3h_from_last_activity():
    g = {"guest": gs.new_guest(1000.0)}
    assert len(g["guest"]["key"]) >= 21 and g["guest"]["devices"] == {}
    assert gs.guest_live(g, 1000.0 + 3 * 3600 - 1)
    assert not gs.guest_live(g, 1000.0 + 3 * 3600)
    gs.touch(g, 5000.0); assert gs.guest_live(g, 5000.0 + 3 * 3600 - 1)

def test_link_only_while_live_and_ends():
    g = {"guest": gs.new_guest(0.0), "host_player": "h"}
    assert gs.guest_link("https://x:8443/guess", g, 1.0) == f"https://x:8443/guess/{g['guest']['key']}/"
    assert gs.guest_link("https://x:8443/guess", g, 3 * 3600.0) is None
    gs.end_guest(g); assert g["guest"] is None and g["host_player"] is None
    assert gs.guest_link("https://x", {"guest": None}, 0.0) is None

def test_keys_differ():
    assert gs.new_guest(0)["key"] != gs.new_guest(0)["key"]
```

```python
# tests/test_app_playlist.py — add
def test_read_keeps_pasted_and_joined_players(client):
    c, fake = client
    g = appmod.store.game()
    g["players"]["paste:kari"] = {"name": "Kari", "tracks": []}
    appmod.store.save_game(g)
    players = c.post("/api/playlist/read").json()["game"]["players"]
    assert "paste:kari" in players and players["paste:kari"]["name"] == "Kari"
```
(Use the module's existing `client` fixture; if it lacks one returning `(c, fake)`, copy the one from `tests/test_app_game.py`.)

- [ ] **Step 2: Run, expect FAIL** — `.venv/bin/pytest -q tests/test_guests.py tests/test_app_playlist.py`.
- [ ] **Step 3: Implement** `guests.py`, the `EMPTY_GAME` keys, `GAME_LOCK`, and in `playlist_read` merge back `{k: v for k, v in game["players"].items() if k.startswith(g.PASTE_PREFIX)}` after `group_items`; replace the `game.update(...)` there so it resets only `rounds/cursor/revealed/started_at`.
- [ ] **Step 4: Run, expect PASS** — `.venv/bin/pytest -q`.
- [ ] **Step 5: Commit** — `git commit -am "feat: guest key with 3h idle end, game lock, Read keeps pasted players"`

---

### Task 3: Host routes — modes, lobby, identity, guesses, picks

**Files:**
- Modify: `wrapped_who/app.py` (`_state`, `game_start`, `game_again`, `game_new`, `player_delete`, new routes; wrap every game-mutating route body in `with store_mod.GAME_LOCK:`)
- Test: `tests/test_app_modes.py` (new; copy the `client` fixture from `tests/test_app_game.py`)

**Interfaces:**
- Consumes: Task 1 functions, Task 2 `guests`, `GAME_LOCK`.
- Produces (host socket only, all answer the full state):
  - `_state()` adds: `"guest_link": str | None`, `"guest_link_ended": bool` (a guest exists but is no longer live), `"guessed": guessed_count(game)` while a round runs, `"scores": scores(game)`, `"group_score": group_score(game)`. In the returned `game`, `guest.devices` is replaced by a sorted list of held player ids (cookie values never leave the server).
  - `POST /api/game/lobby` → needs ≥ 2 players with songs (409 otherwise); sets `mode="own_phones"`, `lobby=True`, `rounds=[]`, keeps a live guest or makes a new one; touches.
  - `POST /api/game/start` body `{"mode": "one_screen" | "own_phones"}` (default `"one_screen"`, so existing tests and the old page still work). One-screen: `end_guest`. Own-phones: keeps/creates the guest, `lobby=False`. Then as today (rounds, device, play).
  - `POST /api/game/link` → replaces an ended guest with a new one (new key, no devices). 409 if one-screen.
  - `POST /api/game/me` `{"player_id"}` → `host_player`; 409 if a phone holds that id.
  - `POST /api/game/guess` `{"round", "pick"}` → `record_guess(game, host_player, …)`; 409 with the ValueError text; 409 if `host_player` unset.
  - `POST /api/game/pick` `{"pick"}` → one-screen only; `set_group_pick`.
  - `DELETE /api/game/devices/{player_id}` → frees that name (drops the device entries holding it).
  - `DELETE /api/players/{id}` also drops device entries and `host_player` pointing at it.
  - `POST /api/game/again` keeps `mode`, `guest`, `host_player`; new rounds have empty guesses.
  - `POST /api/game/new` clears the game (guest ends with it).
  - Every POST under `/api/game/` calls `guests.touch(game, _now())` when a guest exists; `GET /api/state` does not.

- [ ] **Step 1: Write the failing tests** (`tests/test_app_modes.py`):

```python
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
```

- [ ] **Step 2: Run, expect FAIL** — `.venv/bin/pytest -q tests/test_app_modes.py`.
- [ ] **Step 3: Implement** the routes and `_state` additions in `app.py`; `GUEST_ORIGIN = os.environ.get("WRAPPED_WHO_GUEST_ORIGIN", "https://mbp.tail916fc5.ts.net:8443/guess").rstrip("/")`. Request bodies as pydantic models like the existing ones. Add `def _now() -> float: return time.time()` in `app.py` and use it for every guest-key clock read, here and in `guest_app.py` (which calls `app._now()` at request time), so one monkeypatch moves both sockets' clocks.
- [ ] **Step 4: Run, expect PASS** — `.venv/bin/pytest -q` (all old tests too).
- [ ] **Step 5: Commit** — `git commit -am "feat: host routes for modes, lobby, guest link, guesses and group pick"`

---

### Task 4: Guest app on its own socket

**Files:**
- Create: `wrapped_who/guest_app.py`
- Modify: `wrapped_who/guests.py` (add `guest_view`), `wrapped_who/app.py` (`root` dispatcher, `main`)
- Test: `tests/test_guest_app.py` (new)

**Interfaces:**
- Consumes: Tasks 1–3.
- Produces:
  - `guests.guest_view(game: dict, player_id: str | None, now: float) -> dict`:
    - no player (or player no longer in `players`): `{"phase": "join", "choices": [{"id","name"} not held by a phone and not host_player], "can_add": len(devices) < MAX_PHONES}`
    - else `phase` = `"lobby"` (lobby), `"round"`, `"reveal"` (revealed) or `"done"`; always `"you": {"id","name"}`, `"names": name_choices(game, player_id)`, `"round": cursor+1`, `"total": len(rounds)`, `"my_guess": id | None`.
    - only in `"reveal"`: `"song": {"title","artists","cover"}`, `"owners": [names]`, `"results": [{"name","result"}]` (`result` from `round_results`, `"own"` shown as "their song" by the page), `"scores": scores(game)[:5]`. In `"done"`: `"scores": scores(game)`.
    - **before reveal it contains no owner ids, no owner names as owners, no track fields.**
  - `guest_app: FastAPI` in `guest_app.py` (no docs routes: `FastAPI(docs_url=None, redoc_url=None, openapi_url=None)`), paths as the app sees them:
    - `GET /{key}` → 307 `Location: {key}/` (relative)
    - `GET /{key}/` → `static/guest.html`; `GET /{key}/guest.js`, `GET /{key}/style.css`
    - `GET /{key}/api/state` → `guest_view`
    - `POST /{key}/api/join` `{"player_id": str | None, "new_name": str | None}` → claims a free player, or creates `player_key(new_name)` with `tracks: []` (409 "that name is taken — pick it from the list" if the key exists); sets the `gw_guest` cookie; touches. 409 at `MAX_PHONES`.
    - `POST /{key}/api/guess` `{"round": int, "pick": str}` → `record_guess`; 409 with its message; touches.
    - Wrong or ended key, or any other path → plain 404 with an empty body.
    - Middleware: `Content-Length` or actual body > 1024 → 413; > 120 requests in the last 60 s from one address (`X-Forwarded-For` first entry, else `client.host`) → 429.
  - `app.root(scope, receive, send)`: ASGI dispatcher; `scope.get("server", (None, None))[1] == GUEST_PORT` (and `GUEST_PORT` set) → `guest_app`, else `app`; lifespan → `app`.
  - `main()`: binds `127.0.0.1:8805` and, when `WRAPPED_WHO_GUEST_PORT` is set, `127.0.0.1:<it>`; `uvicorn.Server(uvicorn.Config(root)).run(sockets=socks)` (sortify's `main` is the model).

- [ ] **Step 1: Write the failing tests** (`tests/test_guest_app.py`; a fixture builds a running own-phones game with players `host`, `u1` (song t2), `u2` (song t2) via the host `TestClient(appmod.app)` exactly as `tests/test_app_game.py` does, then `gc = TestClient(guest_app, base_url="https://testserver")` and `key = appmod.store.game()["guest"]["key"]`):

```python
def test_join_guess_and_no_answer_before_reveal(game):
    c, gc, key = game
    assert gc.post(f"/{key}/api/join", json={"player_id": "u1"}).status_code == 200
    v = gc.get(f"/{key}/api/state").json()
    assert v["phase"] == "round" and v["you"]["id"] == "u1"
    assert [n["id"] for n in v["names"]] == [n["id"] for n in sorted(
        [{"id": "u2", "name": "Ben"}, {"id": "host", "name": "Bjørn"}], key=lambda n: n["name"].casefold())]
    raw = gc.get(f"/{key}/api/state").text
    for leak in ("owners", "track", "title", "spotify:track", "t2", "t1"):
        assert leak not in raw
    assert gc.post(f"/{key}/api/guess", json={"round": 1, "pick": "u2"}).status_code == 200

def test_owner_view_identical_before_reveal(game):
    c, gc, key = game
    # u1 and u2 own t2; host owns t1. Whatever round is current, compare an owner's view
    # with a non-owner's view, ignoring "you" and "names".
    a = TestClient(guest_app, base_url="https://testserver"); a.post(f"/{key}/api/join", json={"player_id": "u1"})
    b = TestClient(guest_app, base_url="https://testserver"); b.post(f"/{key}/api/join", json={"player_id": "u2"})
    va, vb = a.get(f"/{key}/api/state").json(), b.get(f"/{key}/api/state").json()
    strip = lambda v: {k: x for k, x in v.items() if k not in ("you", "names")}
    assert strip(va) == strip(vb)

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
    other = TestClient(guest_app, base_url="https://testserver")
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
    for m, p in [("GET", "/api/state"), ("POST", "/api/game/next"), ("GET", "/"),
                 ("POST", "/api/auth/start"), ("GET", "/docs"), ("GET", "/openapi.json")]:
        assert gc.request(m, p).status_code == 404

def test_dispatch_by_port(monkeypatch):
    monkeypatch.setattr(appmod, "GUEST_PORT", 8806)
    seen = []
    async def fake_guest(s, r, se): seen.append("guest")
    async def fake_host(s, r, se): seen.append("host")
    monkeypatch.setattr(appmod, "guest_app", fake_guest); monkeypatch.setattr(appmod, "app", fake_host)
    import asyncio
    asyncio.run(appmod.root({"type": "http", "server": ("127.0.0.1", 8806)}, None, None))
    asyncio.run(appmod.root({"type": "http", "server": ("127.0.0.1", 8805),
                             "headers": [(b"x-forwarded-port", b"8806")]}, None, None))
    assert seen == ["guest", "host"]

def test_limits(game):
    c, gc, key = game
    assert gc.post(f"/{key}/api/join", content=b"{" + b" " * 2000 + b"}",
                   headers={"content-type": "application/json"}).status_code == 413
    codes = [gc.get(f"/{key}/api/state", headers={"x-forwarded-for": "9.9.9.9"}).status_code for _ in range(121)]
    assert codes[-1] == 429 and 429 not in codes[:120]

def test_guest_routes_make_no_spotify_calls(game):
    c, gc, key = game
    fake = appmod.sp; fake.calls.clear()
    gc.post(f"/{key}/api/join", json={"player_id": "u1"})
    gc.get(f"/{key}/api/state"); gc.post(f"/{key}/api/guess", json={"round": 1, "pick": "u2"})
    assert fake.calls == []
```

`guest_app` imports `appmod`'s store indirectly: give `guest_app.py` a module-level `def _store(): from . import app; return app.store` so the tests' `monkeypatch.setattr(appmod, "store", …)` reaches it.

- [ ] **Step 2: Run, expect FAIL** — `.venv/bin/pytest -q tests/test_guest_app.py`.
- [ ] **Step 3: Implement** `guest_view`, `guest_app.py`, `root`, `main`. Rate counter: in-memory `dict[address, deque[float]]` behind a `threading.Lock`. Cookie set with `response.set_cookie("gw_guest", value, httponly=True, secure=True, samesite="strict", path="/guess")`. `join` and `guess` hold `store.GAME_LOCK` from load to save, like the host routes.
- [ ] **Step 4: Run, expect PASS** — `.venv/bin/pytest -q`.
- [ ] **Step 5: Commit** — `git commit -am "feat: guest app on its own socket — join, guess, results; no host routes, no Spotify"`

---

### Task 5: Guest page

**Files:**
- Create: `wrapped_who/static/guest.html`, `wrapped_who/static/guest.js`
- Modify: `wrapped_who/static/style.css` (only if a new class is needed)
- Test: `tests/guest_harness.mjs` (new, same stub-DOM pattern as `tests/ui_harness.mjs`)

**Interfaces:**
- Consumes: the `guest_view` shape (Task 4).
- Produces: `guest.js` exposes pure `guestHtml(view)` and `phaseOf(view)`; all fetches use relative URLs (`api/state`, `api/join`, `api/guess`). Polls `api/state` every 2 s while `document.visibilityState === "visible"`; on 404 shows "This game has ended." and stops polling. `guest.html` links `style.css` and `guest.js` relatively, has `<title>Guess Who?</title>`, and **no** `rc-button.js` script.

Screens: **join** (buttons per choice + "I'm not on the list" → name field + Join), **lobby** ("You're in, <name>. Waiting for the first song."), **round** ("Round n", name buttons with the current guess marked, "Your guess: X (tap another to change)"), **reveal** (cover, title, artists, "It was <owners>", each result line: "right", "wrong", "their song", "no guess"; top scores), **done** (full score list).

- [ ] **Step 1: Write the failing harness checks** in `tests/guest_harness.mjs`:
  - G1 join view lists every choice as a button and an "I'm not on the list" control.
  - G2 round view: one button per `names` entry, each `min-height`-styled via the shared button class; the button for `my_guess` carries `aria-pressed="true"`.
  - G3 **owner and non-owner round views render identically** apart from the names: render `guestHtml` for two views that differ only in `you` and `names` (same length), replace names, compare strings.
  - G4 reveal view shows "It was", the song title, and "their song" for a result `"own"`.
  - G5 done view lists every score in order.
  - G6 a name `<img src=x onerror=1>` appears only escaped (`&lt;img`), never as a tag, in join, round, reveal and done.
  - G7 the ended state (`{phase: "ended"}`, set by the page on 404) renders "This game has ended." and no buttons.
  - G8 `guest.html` source contains no `rc-button.js` and links `guest.js` and `style.css` without a leading slash.
- [ ] **Step 2: Run, expect FAIL** — `~/.nvm/versions/node/v22.23.1/bin/node tests/guest_harness.mjs`.
- [ ] **Step 3: Implement** `guest.html` and `guest.js` (same `esc` helper and render style as `app.js`).
- [ ] **Step 4: Run, expect PASS** — both harnesses and `.venv/bin/pytest -q`.
- [ ] **Step 5: Commit** — `git add wrapped_who/static/guest.* tests/guest_harness.mjs && git commit -am "feat: guest page — join, guess, reveal, scores"`

---

### Task 6: Host page — mode choice, lobby with QR, guesses, scores, live updates

**Files:**
- Modify: `wrapped_who/static/app.js`, `wrapped_who/app.py` (QR route), `pyproject.toml` (`segno>=1.6` in dependencies), `CLAUDE.md`, `README.md`
- Test: `tests/ui_harness.mjs`, `tests/test_app_modes.py`

**Interfaces:**
- Consumes: Task 3 state fields and routes.
- Produces:
  - `GET /api/guest/qr.svg` (host socket) → `image/svg+xml` of `guest_link` via `segno.make(link).svg_inline(scale=6)`; 404 when no live link. Test: `test_qr_only_with_live_link`.
  - `screenFor` gains `"lobby"` (`game.lobby`). Setup's single Start becomes two buttons: **One screen** (`start` with `{mode:"one_screen"}`) and **Own phones** (`lobby`).
  - Lobby screen: the QR (`<img src="/api/guest/qr.svg">`), the link with Copy/Share, "I am:" name buttons (`me`), the joined names with a Free button each (`DELETE /api/game/devices/{id}`), and **Play** (`start` with `{mode:"own_phones"}`). When `guest_link_ended`: "The guest link has ended." and **New link** (`link`).
  - Own-phones round: as today plus `${guessed} of ${of} have guessed` and the host's own name buttons (when `host_player` is set; same rules as guests; `guess` action sends `{round, pick}`).
  - One-screen round: name buttons for every player; a tap sends `pick`; no Reveal button in this mode. Reveal screen shows "Right!" or "It was <owners>" and `${right} of ${played} right`.
  - Own-phones reveal: results per player ("their song" for owners) and the top 5 scores. Done: full scores (own-phones) or the group score (one-screen).
  - Polling: `setInterval(refresh, 2000)` only while `screenFor(state)` is `lobby`, or `round`/`reveal` with `mode === "own_phones"`, and the page is visible; cleared otherwise. `refresh` must not wipe a focused input (reuse the existing `keep` logic).
  - Header comment of `app.js` and the `CLAUDE.md` rule reworded to: never poll Spotify; the page may poll the app's own `/api/state`.
  - README: the two modes and how guests join; `CLAUDE.md`: port 8806 reserved (whatever listens there is on the internet; never run a dev server on it), the `/guess` Funnel mount, the guest app has no host routes by design.

- [ ] **Step 1: Write the failing checks**: in `tests/ui_harness.mjs` add M1 setup shows both mode buttons; M2 lobby shows the QR `img`, the link, Play, and the joined names; M3 ended link shows "The guest link has ended." and New link; M4 own-phones round shows "2 of 3 have guessed"; M5 one-screen round shows one button per player and no `data-action="reveal"`; M6 one-screen reveal shows "1 of 2 right"; M7 own-phones reveal shows "their song" for an owner line; M8 a player named `<img src=x>` is escaped in lobby and reveal. In `tests/test_app_modes.py` add `test_qr_only_with_live_link` (200 + `image/svg+xml` after lobby; 404 after `/api/game/new`).
- [ ] **Step 2: Run, expect FAIL** — node harness and `.venv/bin/pytest -q tests/test_app_modes.py`.
- [ ] **Step 3: Install and implement** — `.venv/bin/pip install 'segno>=1.6'`; then the route, the page, the docs.
- [ ] **Step 4: Run, expect PASS** — `.venv/bin/pytest -q`, `node tests/ui_harness.mjs`, `node tests/guest_harness.mjs`.
- [ ] **Step 5: Commit** — `git commit -am "feat: host page — modes, lobby with QR, live guess count, scores"`

---

### Task 7: Deploy, open the guest path, check it live

**Files:**
- Modify: `wrapped-who.service` (add `Environment=WRAPPED_WHO_GUEST_PORT=8806`), copy to `~/.config/systemd/user/`

- [ ] **Step 1: Restart on both sockets** — `cp wrapped-who.service ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user restart wrapped-who`. Check: `ss -ltnp | grep -E ':880[56]'` shows both on 127.0.0.1 only; `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8806/api/state` → `404`; `curl -s http://127.0.0.1:8805/ | grep -o '<title>[^<]*'` → `<title>Guess Who?`.
- [ ] **Step 2: Stop and ask Bjørn** (security heads-up rule): say in plain words that `https://mbp.tail916fc5.ts.net:8443/guess` will reach the guest socket from the internet; that it answers only with a live game key and only the guest routes; the safer alternative is to leave it off and play one-screen. Wait for his yes. Record the answer with `python3 ~/.claude/commands/security/decisions.py add --system wrapped-who --what "Funnel :8443/guess -> 127.0.0.1:8806 guest page" --decision accepted|rejected --reason "<his words>" --reopen-if "<…>"`.
- [ ] **Step 3: Only after a yes** — `tailscale serve --bg --https=8443 --set-path=/guess http://127.0.0.1:8806`; `tailscale funnel status` shows `/guess` under the 8443 Funnel next to `/tur`.
- [ ] **Step 4: Live check without Spotify calls** — from the M5 (not on the box): `curl -s -o /dev/null -w '%{http_code}' https://mbp.tail916fc5.ts.net:8443/guess/nope/api/state` → `404`; `…:8443/guess/` → `404`. Then ask Bjørn to open the lobby on his phone and scan the QR with a second phone off Wi-Fi: the join screen appears; New game makes the same link 404.
- [ ] **Step 5: Commit and push** — `git commit -am "deploy: guest socket 8806 in the unit" && git push origin master`.

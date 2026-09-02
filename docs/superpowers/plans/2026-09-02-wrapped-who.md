# wrapped-who Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A one-phone party game that creates a shared Spotify playlist, reads back who added which Wrapped song, plays the pool in random order through the host's Spotify, and reveals the owner on tap.

**Architecture:** A small FastAPI service on the box (`wrapped_who/`), a stdlib-free-of-frameworks static page, and JSON files under `data/`. The Spotify client is a copy of playlistener's minimal client on `httpx`, spending through the shared account ledger. Game logic is pure functions in `game.py`; routes in `app.py` glue store, client and logic and always answer with the whole state.

**Tech Stack:** Python 3.11, FastAPI, uvicorn, httpx; pytest + pytest-timeout; plain HTML/CSS/JS with a hand-run `node` stub-DOM harness; systemd user unit; `tailscale serve`.

**Spec:** `docs/superpowers/specs/2026-09-02-wrapped-who-design.md`

## Global Constraints

- Read `~/kode/spotify/sortify/CLAUDE.md` "Spotify API budget" before touching `spotify.py`. **No test may reach api.spotify.com.** No live probe anywhere in this plan; the user's own first use is the first traffic.
- `DAILY_CAP = 300`, `WINDOW_CAP = 12` per 60 s, `MIN_CALL_SPACING = 0.3`, `QUIET_AFTER_COOLDOWN = 6 * 3600`. No background or scheduled calls of any kind. No polling: the only client-side timer is the visible stopwatch.
- The account ledger is `~/kode/spotify/spotify-ledger/account_ledger.py`, **symlinked** into the package. `ACCOUNT_DAILY_CAP` stays 8000; per-app caps sum to 7480 after this app.
- `data/` is bound at import time via `WRAPPED_WHO_DATA`; `tests/conftest.py` sets it and `SPOTIFY_ACCOUNT_LEDGER` **before** any package import.
- Server binds `127.0.0.1:8805`; tailnet HTTPS `https://mbp.tail916fc5.ts.net:10805`; redirect URI `https://mbp.tail916fc5.ts.net:10805/auth/callback` (override `WRAPPED_WHO_REDIRECT_URI`).
- Scopes: `playlist-read-private playlist-read-collaborative playlist-modify-private user-read-playback-state user-modify-playback-state`.
- Feb-2026 dev-mode API shapes: playlist entries are `items` holding `item`; `POST /me/playlists` creates. Do not use pre-2026 `tracks`/`track`.
- No emoji in the UI. Phone-first layout. Every user action posts, receives the whole state, re-renders from it.
- Python: `from __future__ import annotations`, type hints, no third-party beyond the dependency list. Commit after every task with the trailer `Co-Authored-By: Claude Fable 5.1 <noreply@anthropic.com>`.
- Tests: `.venv/bin/pytest -q` and `node tests/ui_harness.mjs` both green before every commit that touches their surface.

## File structure

| Path | Responsibility |
| --- | --- |
| `pyproject.toml` | package, deps, console script `wrapped-who`, pytest timeout |
| `wrapped_who/__init__.py` | empty |
| `wrapped_who/store.py` | `Store`: atomic JSON files `config`, `tokens`, `usage`, `game`; `EMPTY_GAME` |
| `wrapped_who/account_ledger.py` | symlink → `../../spotify-ledger/account_ledger.py` |
| `wrapped_who/game.py` | pure functions: item grouping, rounds, cursor moves |
| `wrapped_who/spotify.py` | `Spotify` client: guards, PKCE, `request`, the endpoint methods |
| `wrapped_who/app.py` | FastAPI routes, error mapping, `main()` |
| `wrapped_who/static/index.html`, `style.css`, `app.js` | the page; `app.js` exposes a pure `screenHtml(state, busy)` |
| `tests/conftest.py` | env binding before import; `store` fixture |
| `tests/fakes.py` | `FakeSpotify` for route tests |
| `tests/test_store.py`, `test_game.py`, `test_spotify.py`, `test_app_auth.py`, `test_app_playlist.py`, `test_app_game.py` | pytest |
| `tests/ui_harness.mjs` | stub-DOM checks of `screenHtml` |
| `wrapped-who.service` | systemd user unit (copied to `~/.config/systemd/user/`) |
| `README.md`, `CLAUDE.md` | how to run; the budget rules by reference |

---

### Task 1: Scaffold, venv, store

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `wrapped_who/__init__.py`, `wrapped_who/store.py`, `wrapped_who/account_ledger.py` (symlink), `tests/conftest.py`, `tests/test_store.py`

**Interfaces:**
- Produces: `Store(data_dir: str = DATA_DIR)` with `config() -> dict`, `save_config(dict)`, `tokens() -> dict`, `save_tokens(dict)` (mode 0600), `usage() -> dict`, `save_usage(dict)`, `game() -> dict`, `save_game(dict)`, `clear_game()`. Module constant `EMPTY_GAME`. Module constant `DATA_DIR` read from `WRAPPED_WHO_DATA`.

- [ ] **Step 1: Create the package skeleton and venv**

```bash
cd ~/kode/spotify/wrapped-who
mkdir -p wrapped_who tests data
touch wrapped_who/__init__.py
ln -s ../../spotify-ledger/account_ledger.py wrapped_who/account_ledger.py
ls -la wrapped_who/account_ledger.py   # must resolve; the target exists
printf '.venv/\n__pycache__/\n*.pyc\ndata/\n*.egg-info/\n' > .gitignore
```

`pyproject.toml`:

```toml
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "wrapped-who"
version = "0.1.0"
description = "Guess whose Wrapped song is playing"
requires-python = ">=3.11"
dependencies = [
    "fastapi>=0.110",
    "uvicorn>=0.29",
    "httpx>=0.27",
]

[project.optional-dependencies]
# pytest-timeout: a hung request loop must fail red, not stall the suite.
dev = ["pytest>=8", "pytest-timeout>=2.3"]

[project.scripts]
wrapped-who = "wrapped_who.app:main"

[tool.setuptools.packages.find]
include = ["wrapped_who*"]

[tool.setuptools.package-data]
wrapped_who = ["static/*"]

[tool.pytest.ini_options]
timeout = 20
testpaths = ["tests"]
```

```bash
python3 -m venv .venv && .venv/bin/pip install -q -e '.[dev]'
.venv/bin/python -c "import fastapi, httpx, uvicorn; print('ok')"
```

- [ ] **Step 2: Write conftest and the failing store test**

`tests/conftest.py`:

```python
"""Bind the data directory and the account ledger BEFORE any package import.

app.py builds its Store and Spotify client at module scope; a bare import
would bind to the real data/ and, worse, spend against the real shared
ledger (~/state/spotify/account-ledger.json) that sortify, playlistener,
spotify-backup and spotify-autoqueuer all draw from.
"""

import os
import tempfile

os.environ["WRAPPED_WHO_DATA"] = tempfile.mkdtemp(prefix="wrapped-who-tests-")
os.environ["SPOTIFY_ACCOUNT_LEDGER"] = os.path.join(
    tempfile.mkdtemp(prefix="wrapped-who-ledger-"), "account-ledger.json"
)

import pytest  # noqa: E402  (must follow the env binding above)


@pytest.fixture(autouse=True)
def isolated_account_ledger(tmp_path, monkeypatch):
    # AccountLedger resolves its path per instance, so one ledger per test.
    monkeypatch.setenv("SPOTIFY_ACCOUNT_LEDGER", str(tmp_path / "account-ledger.json"))


@pytest.fixture
def store(tmp_path):
    from wrapped_who.store import Store

    return Store(str(tmp_path / "data"))
```

`tests/test_store.py`:

```python
import json
import os
import stat

from wrapped_who.store import EMPTY_GAME, Store


def test_defaults_when_files_missing(store):
    assert store.config() == {}
    assert store.tokens() == {}
    assert store.usage() == {}
    assert store.game() == EMPTY_GAME


def test_round_trip_and_atomic_write(store):
    store.save_game({**EMPTY_GAME, "cursor": 3})
    assert store.game()["cursor"] == 3
    leftovers = [f for f in os.listdir(store.dir) if f.endswith(".tmp")]
    assert leftovers == []


def test_tokens_are_private(store):
    store.save_tokens({"refresh_token": "r"})
    mode = stat.S_IMODE(os.stat(os.path.join(store.dir, "tokens.json")).st_mode)
    assert mode == 0o600


def test_clear_game_restores_empty(store):
    store.save_game({**EMPTY_GAME, "cursor": 9})
    store.clear_game()
    assert store.game() == EMPTY_GAME


def test_corrupt_file_reads_as_default(store):
    with open(os.path.join(store.dir, "game.json"), "w") as fh:
        fh.write("{not json")
    assert store.game() == EMPTY_GAME


def test_empty_game_is_never_shared(store):
    g = store.game()
    g["players"]["x"] = {}
    assert store.game() == EMPTY_GAME
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_store.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'wrapped_who.store'`

- [ ] **Step 4: Write `wrapped_who/store.py`**

```python
"""On-disk state: config, tokens, the local call ledger, and the one game.

Four files because they have different lifetimes and blast radii.
`tokens.json` is a credential and is written 0600. `usage.json` must survive
everything — losing it resets the day's recorded spend and would let a
restart spend the daily budget a second time, which is how sibling projects
earned multi-hour bans. `game.json` is the party; losing it costs a re-read.

Every write goes through `_atomic` so a crash mid-write cannot leave a
half-serialised ledger that reads back as zero calls spent.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile

DATA_DIR = os.environ.get(
    "WRAPPED_WHO_DATA",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data"),
)

EMPTY_GAME: dict = {
    "playlist": None,      # {"id", "name", "url", "collaborative"}
    "players": {},         # user_id -> {"name", "tracks": [...]}
    "read_at": None,
    "rounds": [],          # [{"track_id", "owners": [user_id], "skipped": bool}]
    "cursor": 0,
    "revealed": False,
    "device_id": None,
    "started_at": None,
}


def _atomic(path: str, payload: dict, mode: int | None = None) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True, ensure_ascii=False)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _read(path: str, default: dict) -> dict:
    try:
        with open(path) as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else copy.deepcopy(default)
    except (FileNotFoundError, json.JSONDecodeError):
        return copy.deepcopy(default)


class Store:
    def __init__(self, data_dir: str = DATA_DIR):
        self.dir = data_dir
        os.makedirs(self.dir, exist_ok=True)

    def _p(self, name: str) -> str:
        return os.path.join(self.dir, name)

    def config(self) -> dict:
        return _read(self._p("config.json"), {})

    def save_config(self, cfg: dict) -> None:
        _atomic(self._p("config.json"), cfg)

    def tokens(self) -> dict:
        return _read(self._p("tokens.json"), {})

    def save_tokens(self, tokens: dict) -> None:
        _atomic(self._p("tokens.json"), tokens, mode=0o600)

    def usage(self) -> dict:
        return _read(self._p("usage.json"), {})

    def save_usage(self, usage: dict) -> None:
        _atomic(self._p("usage.json"), usage)

    def game(self) -> dict:
        # Merge over EMPTY_GAME so a file from an older shape still has every key.
        return {**copy.deepcopy(EMPTY_GAME), **_read(self._p("game.json"), {})}

    def save_game(self, game: dict) -> None:
        _atomic(self._p("game.json"), game)

    def clear_game(self) -> None:
        _atomic(self._p("game.json"), copy.deepcopy(EMPTY_GAME))
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/test_store.py -q`
Expected: `6 passed`

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml .gitignore wrapped_who tests
git commit -m "feat: package skeleton, atomic JSON store, isolated test env

Co-Authored-By: Claude Fable 5.1 <noreply@anthropic.com>"
```

---

### Task 2: Game logic

**Files:**
- Create: `wrapped_who/game.py`, `tests/test_game.py`

**Interfaces:**
- Produces:
  - `playlist_url(playlist_id: str) -> str`
  - `track_from_item(entry: dict) -> dict | None` — `{"id","uri","title","artists":[str],"cover":str|None,"duration_ms":int}` or None for local / id-less items
  - `group_items(entries: list[dict], names: dict[str,str], existing: dict | None = None) -> tuple[dict, int]` — `(players, skipped)`; `players[user_id] = {"name", "tracks"}`; keeps `existing[user_id]["name"]` when present
  - `build_rounds(players: dict, rng) -> list[dict]` — `rng` has `.shuffle(list)`
  - `current_round(game) -> dict | None`, `track_for_round(game, round_) -> dict`
  - `reveal(game)`, `advance(game)`, `skip(game)` — mutate and return `game`
  - `is_done(game) -> bool`
  - `owner_names(game, round_) -> list[str]`

- [ ] **Step 1: Write the failing tests**

`tests/test_game.py`:

```python
import random

import pytest

from wrapped_who import game as g
from wrapped_who.store import EMPTY_GAME


def item(track_id, added_by="u1", is_local=False, name=None, cover=True):
    return {
        "added_by": {"id": added_by} if added_by else None,
        "is_local": is_local,
        "item": {
            "id": track_id,
            "uri": f"spotify:track:{track_id}",
            "name": name or f"Song {track_id}",
            "duration_ms": 200000,
            "artists": [{"name": "Artist"}],
            "album": {"images": [{"url": "https://i/cover.jpg"}] if cover else []},
        } if track_id else None,
    }


def test_playlist_url():
    assert g.playlist_url("abc") == "https://open.spotify.com/playlist/abc"


def test_track_from_item_shape():
    t = g.track_from_item(item("t1"))
    assert t == {"id": "t1", "uri": "spotify:track:t1", "title": "Song t1",
                 "artists": ["Artist"], "cover": "https://i/cover.jpg", "duration_ms": 200000}


def test_track_from_item_skips_local_and_idless():
    assert g.track_from_item(item("t1", is_local=True)) is None
    assert g.track_from_item(item(None)) is None
    assert g.track_from_item(item("t2", cover=False))["cover"] is None


def test_group_items_by_adder_with_names_and_fallback():
    players, skipped = g.group_items(
        [item("t1", "u1"), item("t2", "u1"), item("t3", "u2"), item("t4", "u3")],
        names={"u1": "Anna", "u2": "Ben"},
    )
    assert skipped == 0
    assert players["u1"]["name"] == "Anna" and [t["id"] for t in players["u1"]["tracks"]] == ["t1", "t2"]
    assert players["u2"]["name"] == "Ben"
    assert players["u3"]["name"] == "u3"


def test_group_items_counts_skips_and_dedupes_within_player():
    players, skipped = g.group_items(
        [item("t1", "u1"), item("t1", "u1"), item("t2", "u1", is_local=True), item("t3", None)],
        names={},
    )
    assert skipped == 2
    assert [t["id"] for t in players["u1"]["tracks"]] == ["t1"]


def test_group_items_keeps_existing_rename():
    existing = {"u1": {"name": "Anna B", "tracks": []}}
    players, _ = g.group_items([item("t1", "u1")], names={"u1": "anna"}, existing=existing)
    assert players["u1"]["name"] == "Anna B"


def test_build_rounds_dedupes_with_shared_owners_and_uses_rng():
    players = {
        "u1": {"name": "A", "tracks": [g.track_from_item(item("t1")), g.track_from_item(item("t2"))]},
        "u2": {"name": "B", "tracks": [g.track_from_item(item("t2")), g.track_from_item(item("t3"))]},
    }
    class Reverse:
        def shuffle(self, xs): xs.reverse()
    rounds = g.build_rounds(players, Reverse())
    assert [r["track_id"] for r in rounds] == ["t3", "t2", "t1"]
    assert rounds[1]["owners"] == ["u1", "u2"]
    assert all(r["skipped"] is False for r in rounds)


def test_cursor_moves_and_done():
    players = {"u1": {"name": "A", "tracks": [g.track_from_item(item("t1")), g.track_from_item(item("t2"))]}}
    game = {**EMPTY_GAME, "players": players}
    game["rounds"] = g.build_rounds(players, random.Random(1))
    assert not g.is_done(game)
    first = g.current_round(game)
    assert g.track_for_round(game, first)["id"] == first["track_id"]
    assert g.owner_names(game, first) == ["A"]
    g.reveal(game)
    assert game["revealed"] is True
    g.advance(game)
    assert game["cursor"] == 1 and game["revealed"] is False
    g.skip(game)
    assert game["rounds"][1]["skipped"] is True
    assert g.is_done(game) and g.current_round(game) is None


def test_track_for_round_missing_player_raises():
    game = {**EMPTY_GAME, "rounds": [{"track_id": "zz", "owners": ["u9"], "skipped": False}]}
    with pytest.raises(KeyError):
        g.track_for_round(game, game["rounds"][0])
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_game.py -q`
Expected: FAIL with `ImportError: cannot import name 'game'`

- [ ] **Step 3: Write `wrapped_who/game.py`**

```python
"""Pure game logic. No I/O, no Spotify, no clock — everything is passed in.

The game dict shape is `store.EMPTY_GAME`; these functions mutate the dict
they are given and hand it back so a route can `save_game(advance(game))`.
"""

from __future__ import annotations

PLAYLIST_URL = "https://open.spotify.com/playlist/"


def playlist_url(playlist_id: str) -> str:
    return PLAYLIST_URL + playlist_id


def track_from_item(entry: dict) -> dict | None:
    """One playlist entry reduced to what the game shows and plays.

    Local files have no playable uri and often no id; an item without an id
    is one Spotify could not resolve (removed, region-locked). Both are
    skipped and counted by the caller so the host sees why a friend shows
    nine songs rather than ten.
    """
    item = entry.get("item") or {}
    if entry.get("is_local") or not item.get("id"):
        return None
    images = (item.get("album") or {}).get("images") or []
    return {
        "id": item["id"],
        "uri": item.get("uri") or f"spotify:track:{item['id']}",
        "title": item.get("name") or "(untitled)",
        "artists": [a.get("name") for a in (item.get("artists") or []) if a.get("name")],
        "cover": images[0].get("url") if images else None,
        "duration_ms": int(item.get("duration_ms") or 0),
    }


def group_items(entries: list[dict], names: dict[str, str],
                existing: dict | None = None) -> tuple[dict, int]:
    """(players, skipped). Players keyed by the adder's Spotify user id.

    A name already chosen for a player in `existing` wins over the looked-up
    display name: the host renamed them on purpose. A player absent from the
    playlist now is dropped — `existing` only contributes names.
    """
    players: dict[str, dict] = {}
    skipped = 0
    for entry in entries:
        user_id = (entry.get("added_by") or {}).get("id")
        track = track_from_item(entry)
        if not user_id or track is None:
            skipped += 1
            continue
        if user_id not in players:
            kept = ((existing or {}).get(user_id) or {}).get("name")
            players[user_id] = {"name": kept or names.get(user_id) or user_id, "tracks": []}
        if all(t["id"] != track["id"] for t in players[user_id]["tracks"]):
            players[user_id]["tracks"].append(track)
    return players, skipped


def build_rounds(players: dict, rng) -> list[dict]:
    """Distinct tracks across all players, owners collected, order shuffled.

    A song in two friends' lists is one round with two owners — the reveal
    names both. `rng` is injected (random.SystemRandom in the app) so a test
    can pin the order.
    """
    owners: dict[str, list[str]] = {}
    order: list[str] = []
    for user_id, player in players.items():
        for track in player["tracks"]:
            if track["id"] not in owners:
                owners[track["id"]] = []
                order.append(track["id"])
            owners[track["id"]].append(user_id)
    rounds = [{"track_id": tid, "owners": owners[tid], "skipped": False} for tid in order]
    rng.shuffle(rounds)
    return rounds


def is_done(game: dict) -> bool:
    return game["cursor"] >= len(game["rounds"])


def current_round(game: dict) -> dict | None:
    return None if is_done(game) else game["rounds"][game["cursor"]]


def track_for_round(game: dict, round_: dict) -> dict:
    """The track object for a round, from the first owner's list.

    Raises KeyError if the owner is gone: rounds are built from players, so
    that only happens to a hand-edited or truncated game file, and a loud
    failure beats playing nothing.
    """
    owner = game["players"][round_["owners"][0]]
    for track in owner["tracks"]:
        if track["id"] == round_["track_id"]:
            return track
    raise KeyError(round_["track_id"])


def owner_names(game: dict, round_: dict) -> list[str]:
    return [game["players"][uid]["name"] for uid in round_["owners"] if uid in game["players"]]


def reveal(game: dict) -> dict:
    game["revealed"] = True
    return game


def advance(game: dict) -> dict:
    game["cursor"] = min(game["cursor"] + 1, len(game["rounds"]))
    game["revealed"] = False
    game["started_at"] = None
    return game


def skip(game: dict) -> dict:
    rnd = current_round(game)
    if rnd is not None:
        rnd["skipped"] = True
    return advance(game)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/test_game.py -q`
Expected: `9 passed`

- [ ] **Step 5: Commit**

```bash
git add wrapped_who/game.py tests/test_game.py
git commit -m "feat: pure game logic — grouping by adder, shuffled rounds, cursor moves

Co-Authored-By: Claude Fable 5.1 <noreply@anthropic.com>"
```

---

### Task 3: Spotify client core — guards, PKCE, request loop

**Files:**
- Create: `wrapped_who/spotify.py`, `tests/test_spotify.py`

**Interfaces:**
- Consumes: `Store` (Task 1); `AccountLedger`, `InCooldown`, `LedgerFull`, `classify_429`, `quota_cooldown_until`, `ACCOUNT_DAILY_CAP` from `wrapped_who.account_ledger`.
- Produces: module constants `DAILY_CAP`, `WINDOW_CAP`, `MIN_CALL_SPACING`, `QUIET_AFTER_COOLDOWN`, `REDIRECT_URI`, `SCOPES`, `API`; exceptions `AuthNeeded`, `Cooldown`, `SpotifyError(status, message)` with `.status` and `.message`; `Spotify(store, transport=None)` with `authed() -> bool`, `user_id() -> str | None`, `spent_today() -> int`, `block_reason() -> str | None`, `start_auth(client_id) -> str`, `finish_auth(code, state) -> None`, `request(method, path, params=None, json=None) -> dict | None`.

Testing approach: `httpx.MockTransport(handler)` is passed as `transport`; the handler records requests and returns scripted responses. Time is controlled by monkeypatching `wrapped_who.spotify.time` functions.

- [ ] **Step 1: Write the failing tests**

`tests/test_spotify.py`:

```python
import json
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_spotify.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'wrapped_who.spotify'`

- [ ] **Step 3: Write `wrapped_who/spotify.py` (core)**

```python
"""Minimal Spotify client: PKCE auth, hard budget guards, the few endpoints
the game needs. A copy of playlistener's client on httpx.

Read `~/kode/spotify/sortify/CLAUDE.md` before touching the caps below. Every
number is set from observed damage: sibling projects earned 18h45m, ~24h and
~23h dev-mode bans. Two client IDs have tripped in the 650–800 calls/day
band; this app guards at 300. Quota is counted per developer account since
Jul 2026, so this app spends from the same pool as sortify, playlistener,
spotify-backup and spotify-autoqueuer through the shared account ledger.

Nothing here runs on its own: every call is a tap on the host's phone.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import threading
import time
import urllib.parse
from collections import deque

import httpx

from .account_ledger import (ACCOUNT_DAILY_CAP, AccountLedger, InCooldown,
                             LedgerFull, classify_429, quota_cooldown_until)
from .store import Store

log = logging.getLogger("uvicorn.error")

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
APP_NAME = "wrapped-who"

# Must byte-match a Redirect URI registered in the Spotify dashboard app.
REDIRECT_URI = os.environ.get(
    "WRAPPED_WHO_REDIRECT_URI", "https://mbp.tail916fc5.ts.net:10805/auth/callback"
)
SCOPES = " ".join([
    "playlist-read-private",
    "playlist-read-collaborative",
    "playlist-modify-private",      # create the party playlist
    "user-read-playback-state",     # devices
    "user-modify-playback-state",   # play / pause
])

DAILY_CAP = 300
WINDOW_CAP = 12          # calls per rolling 60 s
MIN_CALL_SPACING = 0.3   # seconds between consecutive calls
# After any cooldown ends, stay silent this much longer. Resuming the instant
# one lifted is what earned the 2026-08-13 ban 70 minutes later.
QUIET_AFTER_COOLDOWN = 6 * 3600


class AuthNeeded(Exception):
    pass


class Cooldown(Exception):
    """Raised instead of calling when the account is resting. Not an error."""


class SpotifyError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message
        super().__init__(f"Spotify API {status}: {message}")


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def build_auth_url(client_id: str, challenge: str, state: str) -> str:
    return AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPES,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
        "state": state,
    })


def _fmt_duration(seconds: float) -> str:
    seconds = int(max(seconds, 0))
    hrs, rem = divmod(seconds, 3600)
    return f"~{hrs}h {rem // 60}m" if hrs else f"~{max(rem // 60, 1)} min"


def _error_message(body: bytes) -> str:
    try:
        err = json.loads(body).get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
    except (ValueError, AttributeError):
        pass
    return body.decode(errors="replace")[:300]


class Spotify:
    def __init__(self, store: Store, transport: httpx.BaseTransport | None = None):
        self.store = store
        self.ledger = AccountLedger(APP_NAME)
        self.http = httpx.Client(timeout=25, transport=transport)
        self._window: deque[float] = deque()
        self._last_call = 0.0
        self._lock = threading.Lock()

    # ---- state ------------------------------------------------------------

    def authed(self) -> bool:
        return bool(self.store.tokens().get("refresh_token"))

    def user_id(self) -> str | None:
        return self.store.tokens().get("user_id")

    def spent_today(self) -> int:
        usage = self.store.usage()
        return int(usage.get("count", 0)) if usage.get("day") == time.strftime("%Y-%m-%d") else 0

    def own_cooldown_until(self) -> float:
        # Re-read from disk every time: a fresh process must not forget one.
        return float(self.store.tokens().get("cooldown_until", 0) or 0)

    def cooldown_until(self) -> float:
        return max(self.own_cooldown_until(), self.ledger.cooldown()[0])

    def quiet_until(self) -> float:
        cd = self.cooldown_until()
        return cd + QUIET_AFTER_COOLDOWN if cd else 0.0

    def block_reason(self) -> str | None:
        """Why this app must not call right now — None means it may."""
        now = time.time()
        if now < self.cooldown_until():
            until, source, reason = self.ledger.cooldown()
            whose = ""
            if until > self.own_cooldown_until() and source:
                kind = "daily quota" if reason == "quota" else "rate limit"
                whose = f" (account-wide {kind}, recorded by {source})"
            return f"in Spotify cooldown{whose} ({_fmt_duration(self.cooldown_until() - now)} left)"
        if now < self.quiet_until():
            return f"post-cooldown quiet period ({_fmt_duration(self.quiet_until() - now)} left)"
        if self.spent_today() >= DAILY_CAP:
            return f"daily budget spent ({DAILY_CAP} calls) — resting until midnight"
        return None

    def _spend(self) -> None:
        today = time.strftime("%Y-%m-%d")
        usage = self.store.usage()
        if usage.get("day") != today:
            usage = {"day": today, "count": 0}
        if usage["count"] >= DAILY_CAP:
            raise Cooldown(f"daily budget spent ({DAILY_CAP} calls) — resting until midnight")
        now = time.time()
        while self._window and now - self._window[0] > 60:
            self._window.popleft()
        if len(self._window) >= WINDOW_CAP:
            time.sleep(max(0.0, 60 - (now - self._window[0]) + 0.05))
        self._window.append(time.time())
        try:
            self.ledger.spend(app_cap=DAILY_CAP, account_cap=ACCOUNT_DAILY_CAP)
        except InCooldown as exc:
            raise Cooldown(str(exc)) from None
        except LedgerFull as exc:
            raise Cooldown(str(exc)) from None
        usage["count"] += 1
        self.store.save_usage(usage)

    # ---- auth -------------------------------------------------------------

    def start_auth(self, client_id: str) -> str:
        verifier, challenge = pkce_pair()
        state = secrets.token_urlsafe(16)
        tokens = self.store.tokens()
        tokens.update({"client_id": client_id, "pending": {"verifier": verifier, "state": state}})
        self.store.save_tokens(tokens)
        self.store.save_config({**self.store.config(), "client_id": client_id})
        return build_auth_url(client_id, challenge, state)

    def finish_auth(self, code: str, state: str) -> None:
        tokens = self.store.tokens()
        pending = tokens.get("pending")
        if not pending:
            raise SpotifyError(400, "no sign-in in progress — start again")
        if state != pending["state"]:
            raise SpotifyError(400, "sign-in state mismatch — start again")
        resp = self.http.post(TOKEN_URL, data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "client_id": tokens["client_id"],
            "code_verifier": pending["verifier"],
        })
        if resp.status_code != 200:
            raise SpotifyError(resp.status_code, _error_message(resp.content))
        tokens.pop("pending", None)
        self._store_tokens(resp.json(), tokens)
        # One call, once per login: the host's user id names the playlist owner
        # and lets the roster label the host's own songs.
        me = self.request("GET", "/me") or {}
        if me.get("id"):
            self.store.save_tokens({**self.store.tokens(), "user_id": me["id"],
                                    "display_name": me.get("display_name") or me["id"]})

    def _store_tokens(self, payload: dict, base: dict | None = None) -> None:
        tokens = base if base is not None else self.store.tokens()
        tokens["access_token"] = payload["access_token"]
        tokens["expires_at"] = time.time() + int(payload.get("expires_in", 3600)) - 60
        if payload.get("scope"):
            tokens["scope"] = payload["scope"]
        # Spotify rotates refresh tokens; a response without one means keep the
        # old one — overwriting it with None would lock us out permanently.
        if payload.get("refresh_token"):
            tokens["refresh_token"] = payload["refresh_token"]
        self.store.save_tokens(tokens)

    def _access_token(self) -> str:
        with self._lock:
            tokens = self.store.tokens()
            if not tokens.get("refresh_token"):
                raise AuthNeeded("not signed in to Spotify")
            if tokens.get("access_token") and time.time() < float(tokens.get("expires_at", 0)):
                return tokens["access_token"]
            resp = self.http.post(TOKEN_URL, data={
                "grant_type": "refresh_token",
                "refresh_token": tokens["refresh_token"],
                "client_id": tokens["client_id"],
            })
            if resp.status_code != 200:
                raise AuthNeeded(f"token refresh failed ({resp.status_code}) — sign in again")
            self._store_tokens(resp.json(), tokens)
            return tokens["access_token"]

    # ---- requests ---------------------------------------------------------

    def request(self, method: str, path: str, params: dict | None = None,
                json: dict | None = None) -> dict | None:
        blocked = self.block_reason()
        if blocked:
            raise Cooldown(blocked)
        url = path if path.startswith("http") else API + path
        for attempt in range(3):
            self._spend()
            wait = self._last_call + MIN_CALL_SPACING - time.time()
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.time()
            resp = self.http.request(
                method, url, params=params, json=json,
                headers={"Authorization": f"Bearer {self._access_token()}"},
            )
            if resp.status_code == 401 and attempt == 0:
                if b"Permissions missing" in resp.content:
                    raise SpotifyError(401, "token lacks a scope — sign in again")
                self.store.save_tokens({**self.store.tokens(), "expires_at": 0})
                continue
            if resp.status_code == 429:
                retry_after = int(resp.headers.get("Retry-After", 2) or 2)
                kind = classify_429(resp.content, retry_after)
                if kind == "rate" and retry_after <= 60 and attempt < 2:
                    time.sleep(retry_after)
                    continue
                now = time.time()
                until = (quota_cooldown_until(now, retry_after)
                         if kind == "quota" else now + retry_after)
                self.store.save_tokens({**self.store.tokens(), "cooldown_until": until})
                self.ledger.note_cooldown(until, reason=kind)
                label = "daily quota spent" if kind == "quota" else "rate limit hit"
                raise Cooldown(f"{label} — cooldown {_fmt_duration(until - now)}. "
                               "Let it rest; retrying extends it.")
            if resp.status_code >= 400:
                raise SpotifyError(resp.status_code, _error_message(resp.content))
            if resp.status_code == 204 or not resp.content:
                return None
            return resp.json()
        raise Cooldown("rate limited, gave up")
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/test_spotify.py -q`
Expected: `14 passed`

If `test_window_cap_sleeps` fails because the ledger refuses first: the ledger's `app_cap` is 300, so 13 calls are fine; check `_spend` orders the window check before `ledger.spend`.

- [ ] **Step 5: Commit**

```bash
git add wrapped_who/spotify.py tests/test_spotify.py
git commit -m "feat: Spotify client core — PKCE, budget guards, shared-ledger cooldowns

Co-Authored-By: Claude Fable 5.1 <noreply@anthropic.com>"
```

---

### Task 4: Spotify client endpoints

**Files:**
- Modify: `wrapped_who/spotify.py` (append to class `Spotify`)
- Modify: `tests/test_spotify.py` (append)

**Interfaces:**
- Produces on `Spotify`:
  - `create_playlist(name: str) -> dict` — `{"id", "name", "collaborative": bool}` after read-back and conditional PUT (2 or 3 calls)
  - `playlist_items(playlist_id: str, max_pages: int = 5) -> list[dict]` — raw entries, paged 100 at a time
  - `user_display_name(user_id: str) -> str | None` — None on any error
  - `devices() -> list[dict]`
  - `play(uri: str, device_id: str | None = None) -> None`
  - `pause() -> None`
  - `now_playing() -> dict | None`
- Module constant `ITEM_FIELDS`.

- [ ] **Step 1: Append the failing tests**

Append to `tests/test_spotify.py`:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_spotify.py -q -k "create or items or display or devices or now_playing"`
Expected: FAIL with `AttributeError: 'Spotify' object has no attribute 'create_playlist'`

- [ ] **Step 3: Append the endpoints to `wrapped_who/spotify.py`**

Add after `QUIET_AFTER_COOLDOWN`:

```python
# Feb-2026 dev-mode API: playlist entries are "items" containing an "item".
# `added_by(id)` is what the whole game keys on — measured populated for other
# users on a playlist this account owns (spotify-backup's crawl, Aug 2026).
ITEM_FIELDS = ("items(added_by(id),is_local,item(id,uri,name,duration_ms,"
               "artists(name),album(images))),next")
PLAYLIST_DESCRIPTION = "Add your Spotify Wrapped top songs"
```

Add to class `Spotify` after `request`:

```python
    # ---- endpoints --------------------------------------------------------

    def create_playlist(self, name: str) -> dict:
        """Create the party playlist, collaborative and private. 2 or 3 calls.

        Whether the CREATE honours `collaborative` is unverified for this
        API vintage (sortify found `public` similarly unverified), so the
        flag is read back and, only if it did not stick, set with a PUT
        (`PUT /playlists/{id}` is the path sortify verified on 2026-08-31).
        The first real creation logs which branch ran.
        """
        created = self.request("POST", "/me/playlists", json={
            "name": name, "public": False, "collaborative": True,
            "description": PLAYLIST_DESCRIPTION,
        }) or {}
        playlist_id = created.get("id")
        if not playlist_id:
            raise SpotifyError(502, "playlist created without an id")
        flags = self._playlist_flags(playlist_id)
        if not flags.get("collaborative"):
            log.info("create_playlist: collaborative not honoured on create; setting via PUT")
            self.request("PUT", f"/playlists/{playlist_id}",
                         json={"collaborative": True, "public": False})
            flags = self._playlist_flags(playlist_id)
        else:
            log.info("create_playlist: collaborative honoured on create")
        return {"id": playlist_id, "name": flags.get("name") or name,
                "collaborative": bool(flags.get("collaborative"))}

    def _playlist_flags(self, playlist_id: str) -> dict:
        return self.request("GET", f"/playlists/{playlist_id}",
                            params={"fields": "id,name,collaborative,public"}) or {}

    def playlist_items(self, playlist_id: str, max_pages: int = 5) -> list[dict]:
        """Raw entries, 100 per call. 5 pages = 500 songs, far past any party."""
        items: list[dict] = []
        page = self.request("GET", f"/playlists/{playlist_id}/items",
                            params={"limit": 100, "fields": ITEM_FIELDS}) or {}
        pages = 1
        while True:
            items.extend(page.get("items") or [])
            nxt = page.get("next")
            if not nxt or pages >= max_pages:
                return items
            page = self.request("GET", nxt) or {}
            pages += 1

    def user_display_name(self, user_id: str) -> str | None:
        """None on any failure: Development Mode may withhold other users'
        profiles, and a missing name is not worth an error — the roster
        shows the id and the host renames."""
        try:
            profile = self.request("GET", f"/users/{urllib.parse.quote(user_id)}") or {}
        except SpotifyError as exc:
            log.info("user_display_name(%s): %s", user_id, exc)
            return None
        return profile.get("display_name") or None

    def devices(self) -> list[dict]:
        return (self.request("GET", "/me/player/devices") or {}).get("devices") or []

    def play(self, uri: str, device_id: str | None = None) -> None:
        params = {"device_id": device_id} if device_id else None
        self.request("PUT", "/me/player/play", params=params, json={"uris": [uri]})

    def pause(self) -> None:
        self.request("PUT", "/me/player/pause")

    def now_playing(self) -> dict | None:
        return self.request("GET", "/me/player")
```

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/pytest -q`
Expected: `36 passed`

- [ ] **Step 5: Commit**

```bash
git add wrapped_who/spotify.py tests/test_spotify.py
git commit -m "feat: the seven Spotify endpoints the game needs, and no others

Co-Authored-By: Claude Fable 5.1 <noreply@anthropic.com>"
```

---

### Task 5: App skeleton — state, auth, static page, main

**Files:**
- Create: `wrapped_who/app.py`, `wrapped_who/static/index.html` (placeholder, replaced in Task 8), `tests/fakes.py`, `tests/test_app_auth.py`

**Interfaces:**
- Consumes: `Store`, `EMPTY_GAME`; `Spotify`, `REDIRECT_URI`, `DAILY_CAP`, `AuthNeeded`, `Cooldown`, `SpotifyError`.
- Produces: module globals `store`, `sp`, `app`; `_state() -> dict` with keys `auth: bool`, `user_id`, `display_name`, `redirect_uri`, `budget: {spent, cap}`, `banner: str | None`, `game: dict`; routes `GET /`, `GET /api/state`, `POST /api/auth/start`, `GET /auth/callback`; `main()`.
- `tests/fakes.py` produces `FakeSpotify` with the same method names as `Spotify` and a `calls` list.

- [ ] **Step 1: Write `tests/fakes.py`**

```python
"""A Spotify stand-in for route tests: spends no quota, records what was asked."""

from __future__ import annotations

import copy

from wrapped_who.spotify import Cooldown, SpotifyError


class FakeSpotify:
    def __init__(self, *, authed=True, user_id="host", items=None, names=None,
                 devices=None, play_error=None, block=None, collaborative=True):
        self._authed = authed
        self._user_id = user_id
        self.items = items or []            # raw entries served by playlist_items
        self.names = names or {}            # user_id -> display name; missing → None
        self._devices = devices if devices is not None else [{"id": "d1", "is_active": True, "name": "Kitchen"}]
        self.play_error = play_error        # SpotifyError to raise on play(), once set
        self.block = block                  # block_reason() text; any call raises Cooldown
        self._collaborative = collaborative
        self.spent = 0
        self.calls: list[tuple] = []

    def _call(self, *entry):
        if self.block:
            raise Cooldown(self.block)
        self.calls.append(entry)
        self.spent += 1

    def authed(self):
        return self._authed

    def user_id(self):
        return self._user_id if self._authed else None

    def spent_today(self):
        return self.spent

    def block_reason(self):
        return self.block

    def start_auth(self, client_id):
        self.calls.append(("start_auth", client_id))
        return "https://accounts.spotify.com/authorize?state=s1"

    def finish_auth(self, code, state):
        self.calls.append(("finish_auth", code, state))
        if state != "s1":
            raise SpotifyError(400, "sign-in state mismatch — start again")
        self._authed = True

    def create_playlist(self, name):
        self._call("create_playlist", name)
        return {"id": "p1", "name": name, "collaborative": self._collaborative}

    def playlist_items(self, playlist_id, max_pages=5):
        self._call("playlist_items", playlist_id)
        return copy.deepcopy(self.items)

    def user_display_name(self, user_id):
        self._call("user_display_name", user_id)
        return self.names.get(user_id)

    def devices(self):
        self._call("devices")
        return copy.deepcopy(self._devices)

    def play(self, uri, device_id=None):
        self._call("play", uri, device_id)
        if self.play_error:
            raise self.play_error

    def pause(self):
        self._call("pause")

    def now_playing(self):
        self._call("now_playing")
        return {"is_playing": True, "item": {"name": "Something"}}
```

- [ ] **Step 2: Write the failing auth tests**

`tests/test_app_auth.py`:

```python
import pytest
from fastapi.testclient import TestClient

import wrapped_who.app as appmod
from tests.fakes import FakeSpotify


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
```

(The `/api/playlist` route is written in Task 6; for this task it exists as a stub that raises `AuthNeeded` when signed out and `Cooldown` when blocked — see Step 4.)

- [ ] **Step 3: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_app_auth.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'wrapped_who.app'`

- [ ] **Step 4: Write `wrapped_who/app.py` and the placeholder page**

`wrapped_who/static/index.html` (placeholder; Task 8 replaces it):

```html
<!doctype html>
<meta charset="utf-8">
<title>wrapped-who</title>
<p>Coming up.</p>
```

`wrapped_who/app.py`:

```python
"""Routes. Every action answers with the whole state so the page re-renders
from one object; every Spotify-touching route reports the budget it left.

Runs as one process under a systemd user unit, loopback only; tailscale
serve puts TLS in front of it on :10805.
"""

from __future__ import annotations

import html
import logging
import os
import re
import time

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .spotify import DAILY_CAP, REDIRECT_URI, AuthNeeded, Cooldown, Spotify, SpotifyError
from .store import Store

log = logging.getLogger("uvicorn.error")

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9]{32}$")

store = Store()
sp = Spotify(store)
app = FastAPI(title="wrapped-who")


# ---- state & errors -------------------------------------------------------


def _state(**extra) -> dict:
    tokens = store.tokens()
    return {
        "auth": sp.authed(),
        "user_id": sp.user_id(),
        "display_name": tokens.get("display_name"),
        "redirect_uri": REDIRECT_URI,
        "budget": {"spent": sp.spent_today(), "cap": DAILY_CAP},
        "banner": sp.block_reason(),
        "game": store.game(),
        **extra,
    }


@app.exception_handler(Cooldown)
async def _cooldown(_: Request, exc: Cooldown):
    return JSONResponse({"detail": str(exc)}, status_code=429)


@app.exception_handler(AuthNeeded)
async def _auth_needed(_: Request, exc: AuthNeeded):
    return JSONResponse({"detail": str(exc)}, status_code=401)


@app.exception_handler(SpotifyError)
async def _spotify_error(_: Request, exc: SpotifyError):
    status = exc.status if 400 <= exc.status < 600 else 502
    return JSONResponse({"detail": exc.message, "status": exc.status}, status_code=status)


def _require_auth() -> None:
    if not sp.authed():
        raise AuthNeeded("sign in to Spotify first")


@app.get("/api/state")
def state():
    return _state()


# ---- auth -----------------------------------------------------------------


class AuthStart(BaseModel):
    client_id: str = ""


def _auth_page(status: int, msg: str) -> HTMLResponse:
    body = (
        "<!doctype html><meta charset=utf-8>"
        '<meta name=viewport content="width=device-width,initial-scale=1">'
        "<title>wrapped-who</title>"
        '<body style="font-family:system-ui,sans-serif;background:#121212;color:#ededed;'
        'max-width:26rem;margin:0 auto;padding:2rem;text-align:center">'
        f'<h2 style="font-size:1.15rem;font-weight:500;line-height:1.4">{msg}</h2>'
        '<p style="margin-top:1.75rem"><a style="color:#08210f;background:#1db954;'
        "text-decoration:none;padding:.65rem 1.3rem;border-radius:999px;font-weight:500;"
        'display:inline-block" href="/">Back to the game</a></p></body>'
    )
    return HTMLResponse(body, status_code=status)


@app.post("/api/auth/start")
def auth_start(body: AuthStart):
    typed = body.client_id.strip()
    if typed and not CLIENT_ID_RE.match(typed):
        raise HTTPException(400, "that doesn't look like a Client ID — it's 32 letters and numbers")
    client_id = typed or (store.config().get("client_id") or "")
    if not client_id:
        raise HTTPException(400, "paste the Client ID from your Spotify dashboard app")
    return {"auth_url": sp.start_auth(client_id)}


@app.get("/auth/callback")
def auth_callback(code: str | None = None, state: str | None = None, error: str | None = None):
    if error == "access_denied":
        return _auth_page(400, "You cancelled the Spotify connection.")
    if error:
        return _auth_page(400, f"Spotify returned an error: {html.escape(error)}. If it mentions the "
                               f"redirect URI, paste this exact value into your dashboard app: "
                               f"{html.escape(REDIRECT_URI)}")
    if not code or not state:
        return _auth_page(400, "That sign-in link was incomplete. Please start again.")
    try:
        sp.finish_auth(code, state)
    except SpotifyError as exc:
        log.warning("auth callback failed: %s", exc)
        return _auth_page(400, "Couldn't complete the Spotify sign-in. Please start again.")
    return RedirectResponse("/", status_code=303)


# ---- playlist & players (Task 6) ------------------------------------------


class PlaylistCreate(BaseModel):
    name: str = "Wrapped party 2025"


@app.post("/api/playlist")
def playlist_create(body: PlaylistCreate):
    _require_auth()
    raise HTTPException(501, "not yet")


# ---- static ---------------------------------------------------------------

app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"))


def main() -> None:
    uvicorn.run(
        "wrapped_who.app:app",
        host=os.environ.get("WRAPPED_WHO_HOST", "127.0.0.1"),
        port=int(os.environ.get("WRAPPED_WHO_PORT", "8805")),
    )
```

The `test_cooldown_maps_to_429_with_banner` test needs the stub to consult the fake: `_require_auth()` passes (fake authed), then `raise HTTPException(501)` would answer 501, not 429. Make the stub touch Spotify first so a block raises `Cooldown`:

```python
@app.post("/api/playlist")
def playlist_create(body: PlaylistCreate):
    _require_auth()
    blocked = sp.block_reason()
    if blocked:
        raise Cooldown(blocked)
    raise HTTPException(501, "not yet")
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/test_app_auth.py -q`
Expected: `8 passed`

- [ ] **Step 6: Commit**

```bash
git add wrapped_who/app.py wrapped_who/static/index.html tests/fakes.py tests/test_app_auth.py
git commit -m "feat: app skeleton — state, PKCE sign-in routes, error mapping, static page

Co-Authored-By: Claude Fable 5.1 <noreply@anthropic.com>"
```

---

### Task 6: Playlist and players routes

**Files:**
- Modify: `wrapped_who/app.py` (replace the Task 5 stub section)
- Create: `tests/test_app_playlist.py`

**Interfaces:**
- Consumes: `game.group_items`, `game.playlist_url`; `sp.create_playlist`, `sp.playlist_items`, `sp.user_display_name`.
- Produces routes: `POST /api/playlist {name}`, `POST /api/playlist/read`, `PATCH /api/players/{user_id} {name}`, `DELETE /api/players/{user_id}`. Read answers `_state(read={"skipped": int, "players": int})`.

- [ ] **Step 1: Write the failing tests**

`tests/test_app_playlist.py`:

```python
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
    assert c.post("/api/playlist", json={}).json()["game"]["playlist"]["name"] == "Wrapped party 2025"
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_app_playlist.py -q`
Expected: FAIL — `501` from the stub and 404s for missing routes.

- [ ] **Step 3: Replace the stub section in `wrapped_who/app.py`**

Replace everything between `# ---- playlist & players (Task 6)` and `# ---- static` with:

```python
# ---- playlist & players ---------------------------------------------------


class PlaylistCreate(BaseModel):
    name: str = "Wrapped party 2025"


class PlayerRename(BaseModel):
    name: str


@app.post("/api/playlist")
def playlist_create(body: PlaylistCreate):
    _require_auth()
    game = store.game()
    if game["playlist"]:
        raise HTTPException(409, "this game already has a playlist — start a New game first")
    name = body.name.strip() or "Wrapped party 2025"
    created = sp.create_playlist(name)
    game["playlist"] = {"id": created["id"], "name": created["name"],
                        "url": g.playlist_url(created["id"]),
                        "collaborative": created["collaborative"]}
    store.save_game(game)
    return _state()


@app.post("/api/playlist/read")
def playlist_read():
    _require_auth()
    game = store.game()
    if not game["playlist"]:
        raise HTTPException(409, "create the playlist first")
    entries = sp.playlist_items(game["playlist"]["id"])
    tokens = store.tokens()
    names: dict[str, str] = {}
    if tokens.get("user_id"):
        names[tokens["user_id"]] = tokens.get("display_name") or tokens["user_id"]
    # Look up only ids the roster has never named — a repeat read is one call.
    for entry in entries:
        uid = (entry.get("added_by") or {}).get("id")
        if uid and uid not in names and uid not in game["players"]:
            names[uid] = sp.user_display_name(uid) or uid
    players, skipped = g.group_items(entries, names, existing=game["players"])
    game.update({"players": players, "read_at": time.time(),
                 "rounds": [], "cursor": 0, "revealed": False, "started_at": None})
    store.save_game(game)
    return _state(read={"skipped": skipped, "players": len(players)})


@app.patch("/api/players/{user_id}")
def player_rename(user_id: str, body: PlayerRename):
    game = store.game()
    if user_id not in game["players"]:
        raise HTTPException(404, "no such player")
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "a name is needed")
    game["players"][user_id]["name"] = name[:40]
    store.save_game(game)
    return _state()


@app.delete("/api/players/{user_id}")
def player_delete(user_id: str):
    game = store.game()
    if user_id not in game["players"]:
        raise HTTPException(404, "no such player")
    del game["players"][user_id]
    store.save_game(game)
    return _state()


```

And add the import near the top of `app.py`:

```python
from . import game as g
```

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/pytest -q`
Expected: all pass (`52 passed`)

- [ ] **Step 5: Commit**

```bash
git add wrapped_who/app.py tests/test_app_playlist.py
git commit -m "feat: create the party playlist, read it back grouped by who added what

Co-Authored-By: Claude Fable 5.1 <noreply@anthropic.com>"
```

---

### Task 7: Game routes

**Files:**
- Modify: `wrapped_who/app.py` (add a game section before `# ---- static`)
- Create: `tests/test_app_game.py`

**Interfaces:**
- Consumes: `g.build_rounds`, `g.current_round`, `g.track_for_round`, `g.reveal`, `g.advance`, `g.skip`, `g.is_done`; `sp.devices`, `sp.play`, `sp.pause`, `sp.now_playing`.
- Produces routes: `POST /api/game/start`, `/reveal`, `/next`, `/skip`, `/retry`, `/pause`, `/again`, `/new`; `GET /api/player/now`. Play failures with status 404 answer 200 with `error: "no_device"` in the state; 403 answers 200 with `error: "premium"`.

- [ ] **Step 1: Write the failing tests**

`tests/test_app_game.py`:

```python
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
    assert fake.calls[-2:] == [("devices",), ("play", plays(fake)[-1][1], "d1")]


def test_premium_403_is_reported(client):
    c, fake = client
    fake.play_error = SpotifyError(403, "Player command failed: Premium required")
    assert c.post("/api/game/start").json()["error"] == "premium"


def test_reveal_next_skip_and_done(client):
    c, fake = client
    c.post("/api/game/start")
    assert c.post("/api/game/reveal").json()["game"]["revealed"] is True
    body = c.post("/api/game/next").json()
    assert body["game"]["cursor"] == 1 and body["game"]["revealed"] is False
    assert len(plays(fake)) == 2
    body = c.post("/api/game/skip").json()
    assert body["game"]["rounds"][1]["skipped"] is True
    assert body["game"]["cursor"] == 2 and body["done"] is True
    assert len(plays(fake)) == 2                      # nothing to play past the end
    assert fake.calls[-1] == ("pause",)               # done pauses once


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
    assert [c_[0] for c_ in fake.calls] == ["play"]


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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_app_game.py -q`
Expected: FAIL with 404 Not Found on `/api/game/start`

- [ ] **Step 3: Add the game section to `wrapped_who/app.py`**

Insert before `# ---- static`:

```python
# ---- game -----------------------------------------------------------------

_rng = random.SystemRandom()


def _play_current(game: dict) -> dict:
    """Start the current round's song. Returns the state, with `error` set
    to "no_device" or "premium" when Spotify refused — never retried here,
    the host taps Retry."""
    rnd = g.current_round(game)
    if rnd is None:
        raise HTTPException(409, "the game is over")
    track = g.track_for_round(game, rnd)
    try:
        sp.play(track["uri"], game.get("device_id"))
    except SpotifyError as exc:
        if exc.status in (403, 404):
            game["started_at"] = None
            store.save_game(game)
            return _state(error="no_device" if exc.status == 404 else "premium",
                          error_detail=exc.message)
        raise
    game["started_at"] = time.time()
    store.save_game(game)
    return _state()


def _pick_device(game: dict) -> None:
    devices = sp.devices()
    active = [d for d in devices if d.get("is_active")] or devices
    game["device_id"] = active[0].get("id") if active else None


def _started_game() -> dict:
    game = store.game()
    if not game["rounds"]:
        raise HTTPException(409, "no game running — press Start game")
    return game


@app.post("/api/game/start")
def game_start():
    _require_auth()
    game = store.game()
    players = {uid: p for uid, p in game["players"].items() if p["tracks"]}
    if len(players) < 2:
        raise HTTPException(409, "at least two players with songs are needed")
    game["rounds"] = g.build_rounds(players, _rng)
    game.update({"cursor": 0, "revealed": False, "started_at": None})
    _pick_device(game)
    store.save_game(game)
    return _play_current(game)


@app.post("/api/game/reveal")
def game_reveal():
    game = _started_game()
    store.save_game(g.reveal(game))
    return _state()


def _after_move(game: dict) -> dict:
    if g.is_done(game):
        store.save_game(game)
        sp.pause()
        return _state(done=True)
    return _play_current(game)


@app.post("/api/game/next")
def game_next():
    _require_auth()
    game = _started_game()
    if g.is_done(game):
        raise HTTPException(409, "the game is over")
    return _after_move(g.advance(game))


@app.post("/api/game/skip")
def game_skip():
    _require_auth()
    game = _started_game()
    if g.is_done(game):
        raise HTTPException(409, "the game is over")
    return _after_move(g.skip(game))


@app.post("/api/game/retry")
def game_retry():
    _require_auth()
    game = _started_game()
    _pick_device(game)
    store.save_game(game)
    return _play_current(game)


@app.post("/api/game/pause")
def game_pause():
    _require_auth()
    sp.pause()
    return _state()


@app.post("/api/game/again")
def game_again():
    _require_auth()
    game = store.game()
    players = {uid: p for uid, p in game["players"].items() if p["tracks"]}
    if len(players) < 2:
        raise HTTPException(409, "at least two players with songs are needed")
    game["rounds"] = g.build_rounds(players, _rng)
    game.update({"cursor": 0, "revealed": False, "started_at": None})
    if not game.get("device_id"):
        _pick_device(game)
    store.save_game(game)
    return _play_current(game)


@app.post("/api/game/new")
def game_new():
    store.clear_game()
    return _state()


@app.get("/api/player/now")
def player_now():
    _require_auth()
    return _state(now=sp.now_playing())


```

Add `import random` to the imports.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/pytest -q`
Expected: all pass (`64 passed`)

- [ ] **Step 5: Commit**

```bash
git add wrapped_who/app.py tests/test_app_game.py
git commit -m "feat: game routes — start, reveal, next, skip, retry, pause, again, new

Co-Authored-By: Claude Fable 5.1 <noreply@anthropic.com>"
```

---

### Task 8: The page and its harness

**Files:**
- Replace: `wrapped_who/static/index.html`
- Create: `wrapped_who/static/style.css`, `wrapped_who/static/app.js`, `tests/ui_harness.mjs`

**Interfaces:**
- Consumes: every route from Tasks 5–7; the state object shape from `_state()`.
- Produces: `app.js` defines globals `screenHtml(state, busy)` (pure, returns an HTML string), `screenFor(state)` → `"login" | "setup" | "round" | "reveal" | "done"`, `fmtClock(seconds)`, and wires `document` on load via a `data-action` click delegate.

Design rules: one root `<main id="app">`, re-rendered wholesale from state; buttons carry `data-action`; the stopwatch updates only `#timer`'s text. Colours via CSS variables, dark background, one accent. Buttons at least 56px tall. No emoji; the only icon is an inline stroke SVG question mark on the round card.

- [ ] **Step 1: Write the harness first (it fails until app.js exists)**

`tests/ui_harness.mjs`:

```js
// Stub-DOM checks for app.js. Zero network, no server, no framework:
//     node tests/ui_harness.mjs
// app.js is evaluated in a vm context whose `document` and `fetch` are stubs;
// the checks call the pure `screenHtml(state, busy)` and inspect the string.
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const src = fs.readFileSync(path.resolve("wrapped_who/static/app.js"), "utf8");
const el = () => ({ innerHTML: "", textContent: "", hidden: false, addEventListener() {}, focus() {} });
const ctx = {
  document: { getElementById: () => el(), addEventListener() {}, querySelector: () => el() },
  window: { addEventListener() {}, location: { href: "" } },
  navigator: {},
  fetch: async () => ({ ok: true, status: 200, json: async () => ({}) }),
  setInterval: () => 0, clearInterval() {}, setTimeout: (f) => 0, console,
};
ctx.window.document = ctx.document;
vm.createContext(ctx);
vm.runInContext(src, ctx);
const { screenHtml, screenFor, fmtClock } = ctx;

let failures = 0;
function check(name, cond) {
  if (!cond) { failures++; console.error("FAIL", name); } else console.log("ok  ", name);
}

const base = { auth: true, user_id: "host", display_name: "Bjørn", budget: { spent: 3, cap: 300 },
  banner: null, redirect_uri: "https://x/auth/callback" };
const players = {
  host: { name: "Bjørn", tracks: [{ id: "t1", uri: "spotify:track:t1", title: "One", artists: ["A"], cover: null, duration_ms: 1 }] },
  u1: { name: "Anna", tracks: [{ id: "t2", uri: "spotify:track:t2", title: "Two", artists: ["B", "C"], cover: "https://i/c.jpg", duration_ms: 1 }] },
};
const emptyGame = { playlist: null, players: {}, read_at: null, rounds: [], cursor: 0, revealed: false, device_id: null, started_at: null };
const withPlaylist = { ...emptyGame, playlist: { id: "p1", name: "Party", url: "https://open.spotify.com/playlist/p1", collaborative: true } };
const roster = { ...withPlaylist, players };
const running = { ...roster, rounds: [{ track_id: "t2", owners: ["u1"], skipped: false }, { track_id: "t1", owners: ["host"], skipped: false }], started_at: 1 };

// L: signed out shows the login card and nothing else
const login = screenHtml({ ...base, auth: false, game: emptyGame }, false);
check("L1 login screen", screenFor({ ...base, auth: false, game: emptyGame }) === "login");
check("L2 login shows redirect uri", login.includes("https://x/auth/callback"));
check("L3 login has no Start", !login.includes('data-action="start"'));

// S: setup
const s0 = screenHtml({ ...base, game: emptyGame }, false);
check("S1 no playlist → Create", s0.includes('data-action="create"') && !s0.includes('data-action="read"'));
const s1 = screenHtml({ ...base, game: withPlaylist }, false);
check("S2 playlist → link, Copy, Read", s1.includes("open.spotify.com/playlist/p1") && s1.includes('data-action="copy"') && s1.includes('data-action="read"'));
check("S3 one player → Start disabled", screenHtml({ ...base, game: { ...withPlaylist, players: { host: players.host } } }, false).match(/data-action="start"[^>]*disabled/));
check("S4 two players → Start enabled", !screenHtml({ ...base, game: roster }, false).match(/data-action="start"[^>]*disabled/));
check("S5 roster shows names and counts", screenHtml({ ...base, game: roster }, false).includes("Anna") && screenHtml({ ...base, game: roster }, false).includes("1 song"));
check("S6 busy disables Read", screenHtml({ ...base, game: withPlaylist }, true).match(/data-action="read"[^>]*disabled/));
check("S7 not collaborative → warning", screenHtml({ ...base, game: { ...withPlaylist, playlist: { ...withPlaylist.playlist, collaborative: false } } }, false).includes("collaborative"));

// R: round
const r = screenHtml({ ...base, game: running }, false);
check("R1 round screen", screenFor({ ...base, game: running }) === "round");
check("R2 round counter", r.includes("Round 1 of 2"));
check("R3 has Reveal, Skip, Pause", r.includes('data-action="reveal"') && r.includes('data-action="skip"') && r.includes('data-action="pause"'));
check("R4 no title leaks before reveal", !r.includes("Two") && !r.includes("Anna"));
check("R5 timer element present", r.includes('id="timer"'));
const noDev = screenHtml({ ...base, game: { ...running, started_at: null }, error: "no_device" }, false);
check("R6 no_device shows Retry card", noDev.includes('data-action="retry"') && noDev.includes("Open Spotify"));

// V: reveal
const rv = screenHtml({ ...base, game: { ...running, revealed: true } }, false);
check("V1 reveal screen", screenFor({ ...base, game: { ...running, revealed: true } }) === "reveal");
check("V2 shows title, artists, owner, cover", rv.includes("Two") && rv.includes("B, C") && rv.includes("Anna") && rv.includes("https://i/c.jpg"));
check("V3 Next present, disabled while busy", rv.includes('data-action="next"') && screenHtml({ ...base, game: { ...running, revealed: true } }, true).match(/data-action="next"[^>]*disabled/));
const shared = { ...running, rounds: [{ track_id: "t2", owners: ["u1", "host"], skipped: false }], revealed: true };
check("V4 two owners both named", (screenHtml({ ...base, game: shared }, false).match(/owner-name/g) || []).length === 2);

// D: done
const done = { ...running, cursor: 2, rounds: [running.rounds[0], { ...running.rounds[1], skipped: true }] };
const d = screenHtml({ ...base, game: done }, false);
check("D1 done screen", screenFor({ ...base, game: done }) === "done");
check("D2 grouped by owner, skipped listed", d.includes("Anna") && d.includes("not played") && d.includes("One"));
check("D3 Play again and New game", d.includes('data-action="again"') && d.includes('data-action="new"'));

// F: footer and banner
check("F1 footer budget", r.includes("3 / 300"));
check("F2 banner when set", screenHtml({ ...base, banner: "in Spotify cooldown (~1h left)", game: roster }, false).includes("in Spotify cooldown"));
check("F3 clock", fmtClock(0) === "0:00" && fmtClock(65) === "1:05" && fmtClock(600) === "10:00");
check("F4 escapes html", !screenHtml({ ...base, game: { ...roster, players: { ...players, u1: { ...players.u1, name: "<b>x</b>" } } } }, false).includes("<b>x</b>"));

console.log(failures ? `${failures} failing` : "all checks passed");
process.exit(failures ? 1 : 0);
```

- [ ] **Step 2: Run the harness to verify it fails**

Run: `node tests/ui_harness.mjs`
Expected: throws `ENOENT ... app.js` (or `screenHtml is not a function`).

- [ ] **Step 3: Write `index.html`**

```html
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#121212">
<title>wrapped-who</title>
<link rel="stylesheet" href="/static/style.css">
</head>
<body>
<main id="app"></main>
<script src="/static/app.js"></script>
</body>
</html>
```

- [ ] **Step 4: Write `style.css`**

```css
:root {
  --bg: #121212; --card: #1e1e1e; --fg: #ededed; --muted: #9a9a9a;
  --accent: #1db954; --accent-fg: #08210f; --danger: #e5484d; --line: #2c2c2c;
}
* { box-sizing: border-box; }
html, body { margin: 0; background: var(--bg); color: var(--fg);
  font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; font-size: 17px; }
main { max-width: 30rem; margin: 0 auto; padding: 1rem 1rem 5rem; min-height: 100dvh;
  display: flex; flex-direction: column; gap: 1rem; }
h1 { font-size: 1.1rem; font-weight: 600; margin: 0; color: var(--muted); letter-spacing: .02em; }
.card { background: var(--card); border-radius: 14px; padding: 1rem; display: flex; flex-direction: column; gap: .75rem; }
.card h2 { margin: 0; font-size: 1rem; font-weight: 600; }
.muted { color: var(--muted); font-size: .9rem; }
.error { color: var(--danger); font-size: .9rem; }
.banner { background: #3a1a1c; color: #ffb4b7; border-radius: 10px; padding: .75rem 1rem; font-size: .95rem; }
input[type=text] { width: 100%; font: inherit; padding: .8rem .9rem; border-radius: 10px;
  border: 1px solid var(--line); background: #141414; color: var(--fg); }
button { font: inherit; font-weight: 600; min-height: 56px; padding: 0 1.25rem; border: 0;
  border-radius: 999px; background: #2a2a2a; color: var(--fg); width: 100%; }
button.primary { background: var(--accent); color: var(--accent-fg); }
button.huge { min-height: 84px; font-size: 1.35rem; }
button.small { min-height: 44px; font-size: .95rem; width: auto; }
button:disabled { opacity: .45; }
.row { display: flex; gap: .75rem; align-items: center; }
.row > * { flex: 1; }
.roster { display: flex; flex-direction: column; gap: .5rem; }
.player { display: grid; grid-template-columns: 1fr auto auto; gap: .5rem; align-items: center; }
.player input { padding: .55rem .7rem; }
.link { word-break: break-all; font-size: .9rem; color: var(--accent); }
.round { align-items: center; text-align: center; padding: 2rem 1rem; gap: 1.25rem; }
.qmark { width: 120px; height: 120px; color: var(--accent); }
.counter { color: var(--muted); }
#timer { font-variant-numeric: tabular-nums; font-size: 2rem; }
.cover { width: 60%; max-width: 240px; aspect-ratio: 1; border-radius: 12px; object-fit: cover; background: #2a2a2a; }
.title { font-size: 1.25rem; font-weight: 600; }
.owner-name { font-size: 2.4rem; font-weight: 700; line-height: 1.1; color: var(--accent); }
.owner-label { color: var(--muted); font-size: .85rem; text-transform: uppercase; letter-spacing: .08em; }
.group h3 { margin: .5rem 0 .25rem; font-size: 1rem; }
.group li { padding: .2rem 0; }
.group ul { margin: 0; padding-left: 1.1rem; }
footer { position: fixed; left: 0; right: 0; bottom: 0; padding: .6rem 1rem; text-align: center;
  color: var(--muted); font-size: .8rem; background: linear-gradient(transparent, var(--bg) 40%); }
```

- [ ] **Step 5: Write `app.js`**

```js
// wrapped-who page. One state object from the server, one pure render.
// The only timer is the visible stopwatch; nothing polls.
"use strict";

let state = null;
let busy = false;
let toast = "";
let tick = 0;

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function fmtClock(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function screenFor(st) {
  if (!st.auth) return "login";
  const g = st.game;
  if (!g.rounds || g.rounds.length === 0) return "setup";
  if (g.cursor >= g.rounds.length) return "done";
  return g.revealed ? "reveal" : "round";
}

function trackFor(g, rnd) {
  for (const uid of rnd.owners) {
    const p = g.players[uid];
    if (!p) continue;
    const t = p.tracks.find((x) => x.id === rnd.track_id);
    if (t) return t;
  }
  return { title: "(unknown)", artists: [], cover: null };
}

function songs(n) { return `${n} song${n === 1 ? "" : "s"}`; }

function loginHtml(st) {
  return `<div class="card">
    <h2>Sign in to Spotify</h2>
    <p class="muted">Create an app at developer.spotify.com, add this redirect URI, then paste its Client ID.</p>
    <p class="link">${esc(st.redirect_uri)}</p>
    <input type="text" id="client-id" placeholder="Client ID" autocomplete="off">
    <button class="primary" data-action="login">Sign in</button>
  </div>`;
}

function setupHtml(st, isBusy) {
  const g = st.game;
  const pl = g.playlist;
  let playlist;
  if (!pl) {
    playlist = `<div class="card"><h2>Party playlist</h2>
      <input type="text" id="playlist-name" value="Wrapped party 2025">
      <button class="primary" data-action="create" ${isBusy ? "disabled" : ""}>Create shared playlist</button>
      <p class="muted">You own it; friends add their Wrapped songs to it.</p></div>`;
  } else {
    const warn = pl.collaborative ? "" : `<p class="error">Spotify did not make it collaborative — turn that on in the Spotify app.</p>`;
    const when = g.read_at ? `last read ${fmtAgo(g.read_at)}` : "not read yet";
    playlist = `<div class="card"><h2>${esc(pl.name)}</h2>
      <p class="link">${esc(pl.url)}</p>${warn}
      <div class="row"><button data-action="copy" ${isBusy ? "disabled" : ""}>Copy link</button>
      <button class="primary" data-action="read" ${isBusy ? "disabled" : ""}>Read playlist</button></div>
      <p class="muted">${esc(when)}${st.read ? ` · ${st.read.skipped} skipped` : ""}</p></div>`;
  }
  const ids = Object.keys(g.players);
  const rows = ids.map((uid) => {
    const p = g.players[uid];
    return `<div class="player">
      <input type="text" value="${esc(p.name)}" data-rename="${esc(uid)}" aria-label="Player name">
      <span class="muted">${songs(p.tracks.length)}</span>
      <button class="small" data-action="remove" data-uid="${esc(uid)}" aria-label="Remove">Remove</button>
    </div>`;
  }).join("");
  const roster = `<div class="card"><h2>Players</h2>
    ${ids.length ? `<div class="roster">${rows}</div>` : `<p class="muted">Nobody has added songs yet.</p>`}</div>`;
  const ready = ids.filter((u) => g.players[u].tracks.length).length >= 2 && !isBusy;
  const start = `<button class="primary huge" data-action="start" ${ready ? "" : "disabled"}>Start game</button>`;
  return playlist + roster + start;
}

function fmtAgo(ts) {
  const m = Math.round((Date.now() / 1000 - ts) / 60);
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`;
}

function roundHtml(st, isBusy) {
  const g = st.game;
  const n = g.cursor + 1;
  let trouble = "";
  if (st.error === "no_device") {
    trouble = `<div class="card"><p class="error">Spotify found no speaker to play on.</p>
      <p class="muted">Open Spotify on the speaker phone, play anything, then tap Retry.</p>
      <button class="primary" data-action="retry" ${isBusy ? "disabled" : ""}>Retry</button></div>`;
  } else if (st.error === "premium") {
    trouble = `<div class="card"><p class="error">Spotify says Premium is required to start playback from here.</p>
      <p class="muted">${esc(st.error_detail || "")}</p>
      <button data-action="retry" ${isBusy ? "disabled" : ""}>Retry</button></div>`;
  }
  const elapsed = g.started_at ? Date.now() / 1000 - g.started_at : 0;
  return `${trouble}<div class="card round">
    <div class="counter">Round ${n} of ${g.rounds.length}</div>
    <svg class="qmark" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="M9 9a3 3 0 1 1 4.5 2.6c-.9.5-1.5 1.2-1.5 2.4"/><circle cx="12" cy="17.5" r=".6" fill="currentColor"/><circle cx="12" cy="12" r="10.5"/>
    </svg>
    <div id="timer">${fmtClock(elapsed)}</div>
    <button class="primary huge" data-action="reveal" ${isBusy ? "disabled" : ""}>Reveal</button>
    <div class="row"><button class="small" data-action="skip" ${isBusy ? "disabled" : ""}>Skip</button>
    <button class="small" data-action="pause" ${isBusy ? "disabled" : ""}>Pause</button></div>
  </div>`;
}

function revealHtml(st, isBusy) {
  const g = st.game;
  const rnd = g.rounds[g.cursor];
  const t = trackFor(g, rnd);
  const owners = rnd.owners.map((u) => g.players[u] ? g.players[u].name : u);
  const cover = t.cover ? `<img class="cover" src="${esc(t.cover)}" alt="">` : `<div class="cover"></div>`;
  return `<div class="card round">
    <div class="counter">Round ${g.cursor + 1} of ${g.rounds.length}</div>
    ${cover}
    <div><div class="title">${esc(t.title)}</div><div class="muted">${esc(t.artists.join(", "))}</div></div>
    <div><div class="owner-label">${owners.length > 1 ? "Their song" : "Whose song"}</div>
    ${owners.map((o) => `<div class="owner-name">${esc(o)}</div>`).join("")}</div>
    <button class="primary huge" data-action="next" ${isBusy ? "disabled" : ""}>${g.cursor + 1 >= g.rounds.length ? "Finish" : "Next"}</button>
  </div>`;
}

function doneHtml(st, isBusy) {
  const g = st.game;
  const byOwner = {};
  const skipped = [];
  for (const rnd of g.rounds) {
    const t = trackFor(g, rnd);
    if (rnd.skipped) { skipped.push(t); continue; }
    for (const u of rnd.owners) (byOwner[u] = byOwner[u] || []).push(t);
  }
  const line = (t) => `<li>${esc(t.title)} <span class="muted">${esc(t.artists.join(", "))}</span></li>`;
  const groups = Object.keys(byOwner).map((u) => `<div class="group"><h3>${esc(g.players[u] ? g.players[u].name : u)}</h3><ul>${byOwner[u].map(line).join("")}</ul></div>`).join("");
  const skippedHtml = skipped.length ? `<div class="group"><h3 class="muted">not played</h3><ul>${skipped.map(line).join("")}</ul></div>` : "";
  return `<div class="card"><h2>That was everyone</h2>${groups}${skippedHtml}</div>
    <button class="primary huge" data-action="again" ${isBusy ? "disabled" : ""}>Play again</button>
    <button data-action="new" ${isBusy ? "disabled" : ""}>New game</button>`;
}

function screenHtml(st, isBusy) {
  const screen = screenFor(st);
  const body = { login: loginHtml, setup: setupHtml, round: roundHtml, reveal: revealHtml, done: doneHtml }[screen](st, isBusy);
  const banner = st.banner ? `<div class="banner">${esc(st.banner)}</div>` : "";
  const note = toast ? `<div class="error">${esc(toast)}</div>` : "";
  const footer = `<footer>calls today ${st.budget.spent} / ${st.budget.cap}</footer>`;
  return `<h1>wrapped-who</h1>${banner}${note}${body}${footer}`;
}

// ---- wiring ---------------------------------------------------------------

function render() {
  if (!state) return;
  document.getElementById("app").innerHTML = screenHtml(state, busy);
  clearInterval(tick);
  if (screenFor(state) === "round" && state.game.started_at) {
    tick = setInterval(() => {
      const el = document.getElementById("timer");
      if (el) el.textContent = fmtClock(Date.now() / 1000 - state.game.started_at);
    }, 1000);
  }
}

async function api(method, path, body) {
  if (busy) return null;
  busy = true; toast = ""; render();
  try {
    const r = await fetch(path, { method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) { toast = data.detail || `error ${r.status}`; return null; }
    state = data;
    return data;
  } catch (e) {
    toast = "network error"; return null;
  } finally {
    busy = false; render();
  }
}

async function refresh() {
  const r = await fetch("/api/state");
  state = await r.json();
  render();
}

async function copyLink() {
  const url = state.game.playlist.url;
  try {
    if (navigator.share) await navigator.share({ title: state.game.playlist.name, url });
    else if (navigator.clipboard) { await navigator.clipboard.writeText(url); toast = "Link copied"; render(); }
  } catch (e) { /* user cancelled the share sheet */ }
}

const actions = {
  login: async () => {
    const id = (document.getElementById("client-id") || {}).value || "";
    const r = await api("POST", "/api/auth/start", { client_id: id.trim() });
    if (r && r.auth_url) window.location.href = r.auth_url;
  },
  create: () => api("POST", "/api/playlist", { name: (document.getElementById("playlist-name") || {}).value || "" }),
  read: () => api("POST", "/api/playlist/read"),
  copy: copyLink,
  remove: (btn) => api("DELETE", `/api/players/${encodeURIComponent(btn.dataset.uid)}`),
  start: () => api("POST", "/api/game/start"),
  reveal: () => api("POST", "/api/game/reveal"),
  next: () => api("POST", "/api/game/next"),
  skip: () => api("POST", "/api/game/skip"),
  retry: () => api("POST", "/api/game/retry"),
  pause: () => api("POST", "/api/game/pause"),
  again: () => api("POST", "/api/game/again"),
  new: () => api("POST", "/api/game/new"),
};

document.addEventListener("click", (ev) => {
  const btn = ev.target.closest && ev.target.closest("[data-action]");
  if (!btn || btn.disabled) return;
  const fn = actions[btn.dataset.action];
  if (fn) fn(btn);
});

document.addEventListener("change", (ev) => {
  const input = ev.target;
  if (input && input.dataset && input.dataset.rename) {
    api("PATCH", `/api/players/${encodeURIComponent(input.dataset.rename)}`, { name: input.value });
  }
});

// Special case: /api/auth/start answers {auth_url}, not a state. Keep state intact.
const _api = api;
api = async function (method, path, body) {
  if (path === "/api/auth/start") {
    if (busy) return null;
    busy = true; toast = ""; render();
    try {
      const r = await fetch(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) { toast = data.detail || `error ${r.status}`; return null; }
      return data;
    } finally { busy = false; render(); }
  }
  return _api(method, path, body);
};

if (typeof window !== "undefined" && window.addEventListener) {
  window.addEventListener("load", refresh);
  // Coming back to the tab re-reads local state only — no Spotify call.
  window.addEventListener("focus", refresh);
}
```

Note for the executor: the `api` reassignment requires `let api`, so declare it as `let api = async function (...) {...}` rather than a function declaration. Restructure to `let api = async function api(method, path, body) { ... }` and keep the override below it.

- [ ] **Step 6: Run the harness and the suite**

Run: `node tests/ui_harness.mjs`
Expected: `all checks passed`

Run: `.venv/bin/pytest -q`
Expected: all pass (the index test checks `<title>`).

- [ ] **Step 7: Visual check on the box (no Spotify calls)**

Start the server on a scratch port with an isolated data dir so nothing touches the live ledger, render each screen with Brave headless from a plain `$HOME` path (see the memory note: `/tmp` and `~/.cache` fail), and look at the PNGs. Seed `data/game.json` by hand for the round and reveal screens.

```bash
mkdir -p ~/shots && WRAPPED_WHO_DATA=~/shots/data WRAPPED_WHO_PORT=8806 .venv/bin/wrapped-who &
sleep 2
brave-browser --headless --disable-gpu --window-size=430,900 --screenshot=$HOME/shots/setup.png http://127.0.0.1:8806/
kill %1
```

Fix anything that looks wrong at 430px wide: overflow, unreadable owner name, buttons under the footer.

- [ ] **Step 8: Commit**

```bash
git add wrapped_who/static tests/ui_harness.mjs
git commit -m "feat: the page — login, setup, round, reveal, done; stub-DOM harness

Co-Authored-By: Claude Fable 5.1 <noreply@anthropic.com>"
```

---

### Task 9: Deploy, docs, ledger bookkeeping

**Files:**
- Create: `wrapped-who.service`, `README.md`, `CLAUDE.md`
- Modify: `~/kode/spotify/spotify-ledger/README.md` (the per-app table and the 7,180 sum), `~/kode/spotify/spotify-ledger/account_ledger.py` (the comment listing call sites)
- Copy: `wrapped-who.service` → `~/.config/systemd/user/wrapped-who.service`

- [ ] **Step 1: Write the unit and install it**

`wrapped-who.service`:

```ini
[Unit]
Description=wrapped-who - guess whose Wrapped song is playing
After=network-online.target

[Service]
# loopback only: tailscale serve on :10805 is the only door
Environment=WRAPPED_WHO_HOST=127.0.0.1
Environment=WRAPPED_WHO_PORT=8805
ExecStart=/home/mbp2016/kode/spotify/wrapped-who/.venv/bin/wrapped-who
WorkingDirectory=/home/mbp2016/kode/spotify/wrapped-who
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
```

```bash
cp wrapped-who.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now wrapped-who
sleep 2; systemctl --user is-active wrapped-who
curl -s http://127.0.0.1:8805/api/state | head -c 200   # local, zero Spotify calls
```

- [ ] **Step 2: Tailscale serve (needs sudo — hand the command to the user)**

Run, or ask the user to run on the box:

```bash
sudo tailscale serve --bg --https=10805 http://127.0.0.1:8805
tailscale serve status | grep 10805
```

Then verify from the box: `curl -sk https://mbp.tail916fc5.ts.net:10805/api/state | head -c 100`.

- [ ] **Step 3: Update the ledger's bookkeeping**

In `~/kode/spotify/spotify-ledger/README.md`: add a row `| wrapped-who | 300/day | \`wrapped-who/wrapped_who/spotify.py\` | new 2026-09-02 |` to the per-app table, change "Four apps" to "Five apps" in the opening paragraph, and change `7,180` to `7,480` where the sum is stated. In `account_ledger.py`, extend the comment that lists the call sites with `wrapped-who/wrapped_who/spotify.py DAILY_CAP = 300`. Run `cd ~/kode/spotify/spotify-ledger && python3 -m pytest -q test_account_ledger.py` (or `python3 -m unittest`) to confirm nothing depends on the old sum. Commit there if it is a git repo (`git -C ~/kode/spotify/spotify-ledger status`); otherwise the edit stands on its own.

- [ ] **Step 4: Write `README.md` and `CLAUDE.md`**

`README.md`:

```markdown
# wrapped-who

Guess whose Spotify Wrapped song is playing. One phone, a room of friends.

1. **Sign in** once with your Spotify app's Client ID (the login card shows
   the redirect URI to register).
2. **Create shared playlist** — the app makes a collaborative playlist you
   own. Copy the link to your friends; each adds their Wrapped top songs.
3. **Read playlist** — the roster fills in, grouped by who added what.
   Rename anyone whose Spotify name is cryptic.
4. **Start game** — a song plays on your active Spotify device. Everyone
   shouts. **Reveal**, then **Next**.

## Run

- `systemctl --user restart wrapped-who` — bound to `127.0.0.1:8805`, reached
  over Tailscale at `https://mbp.tail916fc5.ts.net:10805`.
- Tests: `.venv/bin/pytest -q` and `node tests/ui_harness.mjs`. Zero Spotify
  calls in either.

## Budget

Roughly 4 + N calls to set a game up (N friends, first read only) and one
call per round. Guards: 300/day, 12 per minute, shared account cooldowns.
See `CLAUDE.md`.
```

`CLAUDE.md`:

```markdown
# wrapped-who — rules for Claude

The Spotify API budget rules in `~/kode/spotify/sortify/CLAUDE.md` apply here
in full. Short version: never call api.spotify.com by hand, never run a bulk
operation on your own initiative, never clear a cooldown, and no test may
reach the network.

- This app has **no background work**. Every call is a tap on the host's
  phone. Do not add polling, warmups or scheduled reads.
- Guards live in `wrapped_who/spotify.py`: `DAILY_CAP` 300, `WINDOW_CAP`
  12/60s, `QUIET_AFTER_COOLDOWN` 6h. Its share is listed in
  `~/kode/spotify/spotify-ledger/README.md`; change both together.
- `wrapped_who/account_ledger.py` is a symlink to the shared ledger. Do not
  copy it in.
- Development Mode wall (measured by playlistener 2026-08-16): the items of
  a playlist owned by someone else answer 403. That is why the app creates
  the playlist and reads `added_by`. Do not "fix" it with links to friends'
  playlists.
- Server: `systemctl --user restart wrapped-who`, loopback `:8805`, tailnet
  `https://mbp.tail916fc5.ts.net:10805`. Tests: `.venv/bin/pytest -q` and
  `node tests/ui_harness.mjs`, both green before any commit.
```

- [ ] **Step 5: Final verification and commit**

```bash
.venv/bin/pytest -q && node tests/ui_harness.mjs
systemctl --user is-active wrapped-who
git add wrapped-who.service README.md CLAUDE.md
git commit -m "chore: systemd unit, README, project rules; ledger share recorded

Co-Authored-By: Claude Fable 5.1 <noreply@anthropic.com>"
```

- [ ] **Step 6: Hand over to the user**

The user must do two things the box cannot: create the Spotify app in the developer dashboard (redirect URI `https://mbp.tail916fc5.ts.net:10805/auth/callback`) and, if step 2 was not run with sudo, run the `tailscale serve` command. Then they open `https://mbp.tail916fc5.ts.net:10805` on the phone, paste the Client ID, and sign in. Report `.venv/bin/spx budget`-equivalent numbers: `curl -s http://127.0.0.1:8805/api/state | python3 -c 'import json,sys; print(json.load(sys.stdin)["budget"])'`.

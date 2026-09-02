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

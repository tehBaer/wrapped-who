"""A Spotify stand-in for route tests: spends no quota, records what was asked."""

from __future__ import annotations

import copy

from wrapped_who.spotify import Cooldown, SpotifyError


class FakeSpotify:
    def __init__(self, *, authed=True, user_id="host", items=None, names=None,
                 devices=None, play_error=None, block=None, collaborative=True,
                 finish_auth_error=None, pause_error=None, catalog=None, search=None):
        self._authed = authed
        self._user_id = user_id
        self.items = items or []            # raw entries served by playlist_items
        self.names = names or {}            # user_id -> display name; missing → None
        self.catalog = catalog or {}        # track id -> raw track, for tracks_by_ids
        self.search = search or {}          # query -> raw track, for search_track; missing → None
        self._devices = devices if devices is not None else [{"id": "d1", "is_active": True, "name": "Kitchen"}]
        self.play_error = play_error        # SpotifyError to raise on play(), once set
        self.block = block                  # block_reason() text; any call raises Cooldown
        self._collaborative = collaborative
        self.finish_auth_error = finish_auth_error  # exception to raise from finish_auth(), once
        self.pause_error = pause_error      # exception to raise from pause(), once
        self.spent = 0
        self.calls: list[tuple] = []
        # The player as Spotify sees it: what plays, and the user queue (ids).
        self.current: str | None = None
        self.queued: list[str] = []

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
        if self.finish_auth_error:
            raise self.finish_auth_error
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

    def tracks_by_ids(self, ids):
        self._call("tracks_by_ids", tuple(ids))
        return [copy.deepcopy(self.catalog[i]) for i in ids if i in self.catalog]

    def search_track(self, query):
        self._call("search_track", query)
        hit = self.search.get(query)
        return copy.deepcopy(hit) if hit else None

    def devices(self):
        self._call("devices")
        return copy.deepcopy(self._devices)

    def play(self, uri, device_id=None):
        self._call("play", uri, device_id)
        if self.play_error:
            raise self.play_error
        self.current = uri.rsplit(":", 1)[-1]        # the user queue survives a play, as on Spotify

    def player_queue(self):
        self._call("player_queue")
        return {"current": self.current, "queue": list(self.queued)}

    def add_to_queue(self, uri):
        self._call("add_to_queue", uri.rsplit(":", 1)[-1])
        self.queued.append(uri.rsplit(":", 1)[-1])

    def skip_next(self):
        self._call("skip_next")
        self.current = self.queued.pop(0) if self.queued else None

    def pause(self):
        self._call("pause")
        if self.pause_error:
            raise self.pause_error

    def now_playing(self):
        self._call("now_playing")
        return {"is_playing": True, "item": {"name": "Something"}}

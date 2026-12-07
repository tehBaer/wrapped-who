from wrapped_who import guests as gs


def test_key_lives_3h_from_last_activity():
    g = {"guest": gs.new_guest(1000.0)}
    assert len(g["guest"]["key"]) >= 21 and g["guest"]["devices"] == {}
    assert gs.guest_live(g, 1000.0 + 3 * 3600 - 1)
    assert not gs.guest_live(g, 1000.0 + 3 * 3600)
    gs.touch(g, 5000.0)
    assert gs.guest_live(g, 5000.0 + 3 * 3600 - 1)


def test_link_only_while_live_and_ends():
    g = {"guest": gs.new_guest(0.0), "host_player": "h"}
    assert gs.guest_link("https://x:8443/guess", g, 1.0) == f"https://x:8443/guess/{g['guest']['key']}/"
    assert gs.guest_link("https://x:8443/guess", g, 3 * 3600.0) is None
    gs.end_guest(g)
    assert g["guest"] is None and g["host_player"] is None
    assert gs.guest_link("https://x", {"guest": None}, 0.0) is None


def test_keys_differ():
    assert gs.new_guest(0)["key"] != gs.new_guest(0)["key"]


def test_touch_without_guest_is_a_noop():
    g = {"guest": None}
    gs.touch(g, 1.0)
    assert g == {"guest": None}


# ---- final review: a hard ceiling on key age, can_add on both caps ------------


def test_key_dies_12h_after_creation_whatever_the_activity():
    g = {"guest": gs.new_guest(1000.0)}
    assert g["guest"]["created"] == 1000.0
    assert gs.KEY_MAX_AGE_SECONDS == 12 * 3600
    t = 1000.0
    while t < 1000.0 + gs.KEY_MAX_AGE_SECONDS - 3600:
        t += 3600
        gs.touch(g, t)
        assert gs.guest_live(g, t)
    assert gs.guest_live(g, 1000.0 + gs.KEY_MAX_AGE_SECONDS - 1)
    gs.touch(g, 1000.0 + gs.KEY_MAX_AGE_SECONDS - 1)
    assert not gs.guest_live(g, 1000.0 + gs.KEY_MAX_AGE_SECONDS)
    assert gs.guest_link("https://x", g, 1000.0 + gs.KEY_MAX_AGE_SECONDS) is None


def test_old_guest_without_created_counts_from_last_activity():
    g = {"guest": {"key": "k" * 22, "last_activity": 1000.0, "devices": {}}}
    assert gs.guest_live(g, 1000.0 + 3600)
    # A touch pins the old start, so activity can't push the ceiling on.
    t = 1000.0
    for _ in range(11):
        t += 3600
        gs.touch(g, t)
    assert g["guest"]["created"] == 1000.0
    assert gs.guest_live(g, 1000.0 + gs.KEY_MAX_AGE_SECONDS - 1)
    assert not gs.guest_live(g, 1000.0 + gs.KEY_MAX_AGE_SECONDS)


def _view_game(devices, players):
    return {"guest": {"key": "k", "last_activity": 0.0, "created": 0.0, "devices": devices},
            "host_player": None, "players": players, "rounds": [], "cursor": 0,
            "revealed": False, "lobby": True}


def test_can_add_false_when_guest_made_players_are_at_the_cap(monkeypatch):
    monkeypatch.setattr(gs, "MAX_PHONES", 2)
    players = {"paste:x": {"name": "X", "tracks": [], gs.JOINED: True},
               "paste:y": {"name": "Y", "tracks": [], gs.JOINED: True},
               "u1": {"name": "Anna", "tracks": [{"id": "t"}]}}
    # One phone only (X's was freed), but two guest-made players: no more new names.
    v = gs.guest_view(_view_game({"c1": "paste:y"}, players), None, 0.0)
    assert v["can_add"] is False
    del players["paste:y"]
    assert gs.guest_view(_view_game({}, players), None, 0.0)["can_add"] is True
    # The phone cap alone still closes it.
    v = gs.guest_view(_view_game({"c1": "u1", "c2": "paste:x"}, players), None, 0.0)
    assert v["can_add"] is False

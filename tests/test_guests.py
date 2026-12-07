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

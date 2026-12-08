"""Reading any public playlist from Spotify's public player page.

The page is not the API: it costs no quota and works for playlists the
host doesn't own. No test here reaches the network; pages are built in the
shape the live page had on 2026-12-08.
"""

import json

import httpx
import pytest

from wrapped_who import public_playlist as pp

PL = "p000000000000000000001"


def page(track_list, entity_extra=None):
    entity = {"type": "playlist", "name": "Your Top Songs 2026", "trackList": track_list}
    entity.update(entity_extra or {})
    data = {"props": {"pageProps": {"state": {"data": {"entity": entity}}}}}
    return ('<html><head></head><body><div id="__next"></div>'
            f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'
            "</body></html>")


def entry(n, title="Song", subtitle="Artist", duration=200000, kind="track"):
    return {"uri": f"spotify:{kind}:t{n:021d}", "uid": "x", "title": f"{title} {n}",
            "subtitle": subtitle, "duration": duration, "isPlayable": True, "entityType": kind}


def test_parse_gives_raw_tracks_in_order():
    html = page([entry(1, subtitle="Justice, Tame Impala"), entry(2, subtitle="Tyler, The Creator")])
    raws = pp.parse_embed(html)
    assert [r["id"] for r in raws] == ["t000000000000000000001", "t000000000000000000002"]
    assert raws[0] == {"id": "t000000000000000000001", "uri": "spotify:track:t000000000000000000001",
                       "name": "Song 1", "artists": [{"name": "Justice"}, {"name": "Tame Impala"}],
                       "duration_ms": 200000, "album": {"images": []}}
    # A plain comma is part of a name; the page separates artists with ", " + no-break space.
    assert raws[1]["artists"] == [{"name": "Tyler, The Creator"}]


def test_parse_skips_episodes_and_malformed_entries():
    bad = [entry(1, kind="episode"), {"title": "no uri"}, {"uri": "spotify:track:short", "entityType": "track"},
           "not a dict", entry(2)]
    assert [r["id"] for r in pp.parse_embed(page(bad))] == ["t000000000000000000002"]


def test_empty_playlist_parses_to_nothing():
    assert pp.parse_embed(page([])) == []


@pytest.mark.parametrize("html", [
    "<html>no data here</html>",
    '<script id="__NEXT_DATA__" type="application/json">{not json</script>',
    '<script id="__NEXT_DATA__" type="application/json">{"props": {}}</script>',
    page("not a list"),
])
def test_a_page_it_does_not_understand_is_unreadable(html):
    with pytest.raises(pp.PageUnreadable):
        pp.parse_embed(html)


def test_fetch_asks_the_fixed_address_and_returns_the_text():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, text=page([entry(1)]))
    html = pp.fetch_embed(PL, transport=httpx.MockTransport(handler))
    assert str(seen[0].url) == f"https://open.spotify.com/embed/playlist/{PL}"
    assert "__NEXT_DATA__" in html


def test_fetch_refuses_an_id_that_is_not_a_playlist_id():
    def handler(request):  # pragma: no cover - must not be reached
        raise AssertionError("fetched")
    for bad in ["../../x", "p00000000000000000000", "p0000000000000000000012", "p00000000000000000000/"]:
        with pytest.raises(pp.PageUnreadable):
            pp.fetch_embed(bad, transport=httpx.MockTransport(handler))


@pytest.mark.parametrize("status", [301, 404, 500])
def test_fetch_any_answer_but_200_is_unreadable(status):
    transport = httpx.MockTransport(lambda r: httpx.Response(status, headers={"location": "https://x/"}))
    with pytest.raises(pp.PageUnreadable):
        pp.fetch_embed(PL, transport=transport)


def test_fetch_network_failure_is_unreadable():
    def handler(request):
        raise httpx.ConnectError("down")
    with pytest.raises(pp.PageUnreadable):
        pp.fetch_embed(PL, transport=httpx.MockTransport(handler))


def test_fetch_stops_at_the_size_cap(monkeypatch):
    monkeypatch.setattr(pp, "MAX_BYTES", 1000)
    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * 5000))
    with pytest.raises(pp.PageUnreadable):
        pp.fetch_embed(PL, transport=transport)


def test_playlist_tracks_fetches_then_parses():
    transport = httpx.MockTransport(lambda r: httpx.Response(200, text=page([entry(n) for n in range(1, 4)])))
    assert len(pp.playlist_tracks(PL, transport=transport)) == 3


def test_fetch_gives_up_on_a_reply_that_dribbles_past_the_deadline(monkeypatch):
    monkeypatch.setattr(pp, "DEADLINE", -1.0)  # already past after the first chunk
    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=iter([b"<html>", b"x" * 10])))
    with pytest.raises(pp.PageUnreadable, match="slow"):
        pp.fetch_embed(PL, transport=transport)

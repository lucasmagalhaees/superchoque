import asyncio
import types

import redcircle

RSS = """<rss><channel><title>DJ E-Skool - Urban and EDM mixes</title>
<item><title>New Year's Eve 2027 Hype Mix</title><guid>07ddc80d-7504-4243-9f2b-5c203b39ed39</guid>
<enclosure url="https://audio4.redcircle.com/episodes/86a20128-9ff0-417c-bc93-34593468bd6f/stream.mp3" type="audio/mpeg"/></item>
</channel></rss>"""
SHOW, EP = "bde78f5c-4401-4016-aaee-a58fa66e0fec", "86a20128-9ff0-417c-bc93-34593468bd6f"


def test_reconhece_link():
    assert redcircle.find(f"olha https://redcircle.com/shows/{SHOW}/episodes/{EP}") == (SHOW, EP)
    assert redcircle.find(f"https://redcircle.com/shows/{SHOW}") == (SHOW, None)
    assert redcircle.find("https://x.com/a/status/1") is None


def test_titulo_pelo_rss(monkeypatch):
    class R:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def read(self):
            return RSS.encode()
    monkeypatch.setattr(redcircle.urllib.request, "urlopen", lambda *a, **k: R())
    info = redcircle.episode_info(SHOW, EP)
    assert info["title"] == "New Year's Eve 2027 Hype Mix" and info["show_title"].startswith("DJ E-Skool")
    assert info["audio"].endswith(f"{EP}/stream.mp3")


def test_escolher_playlist_baixa_no_feed_certo(monkeypatch):
    import follows
    import podcast
    uid = 9300
    pl = podcast.create_feed(uid, "Mixes", "podcast")
    podcast.create_feed(uid, "Série X", "series")
    redcircle._items["abc"] = {"show": SHOW, "ep": EP, "title": "Mix", "audio": "https://a/x.mp3"}
    kb = redcircle.playlists_kb(uid, "abc")
    labels = [b.text for row in kb.inline_keyboard for b in row]
    assert any("Mixes" in t for t in labels) and not any("Série X" in t for t in labels) and "➕ Nova playlist" in labels
    got = []

    async def fake_import(bot, u, url, title, mime, unique, key=None):
        got.append((u, url, key))
    monkeypatch.setattr(follows, "import_audio", fake_import)
    idx = podcast.user_feeds(uid).index(pl)

    async def answer(*a, **k):
        pass
    q = types.SimpleNamespace(data=f"rc:p:abc:{idx}", answer=answer)
    upd = types.SimpleNamespace(callback_query=q, effective_user=types.SimpleNamespace(id=uid))
    asyncio.run(redcircle.on_button(upd, types.SimpleNamespace(bot=None, user_data={}), q.data))
    assert got == [(uid, "https://a/x.mp3", pl)]

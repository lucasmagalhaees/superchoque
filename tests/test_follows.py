import asyncio
import types

import follows
import users

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">
 <entry><yt:videoId>NEW2aaaaaaa</yt:videoId><title>Novo 2</title></entry>
 <entry><yt:videoId>NEW1aaaaaaa</yt:videoId><title>Novo 1</title></entry>
 <entry><yt:videoId>OLDaaaaaaaa</yt:videoId><title>Velho</title></entry>
</feed>"""


def test_parse_rss():
    assert follows.parse_rss(RSS)[0] == ("NEW2aaaaaaa", "Novo 2")


def test_rodada_manda_so_shorts_novos(monkeypatch):
    users._move(800, "approved", "Seguidor")
    follows._loaded = True
    follows._follows = {"UCxxxxxxxxxxxxxxxxxxxxxx": {"title": "Canal", "followers": [800], "seen": ["OLDaaaaaaaa"]}}
    monkeypatch.setattr(follows, "_save", lambda: None)

    async def fake_rss(session, cid):
        return follows.parse_rss(RSS)

    async def fake_short(session, vid):
        return vid == "NEW1aaaaaaa"  # NEW2 é vídeo normal
    monkeypatch.setattr(follows, "fetch_rss", fake_rss)
    monkeypatch.setattr(follows, "is_short", fake_short)
    jobs = []

    async def fake_run(kind, bot, payload):
        jobs.append(payload["url"])
    monkeypatch.setattr(follows.jobq, "run", fake_run)

    class Bot:
        async def send_message(self, *a, **k):
            pass
    n = asyncio.run(follows.check_once(Bot(), None))
    assert n == 1 and jobs == ["https://www.youtube.com/shorts/NEW1aaaaaaa"]
    assert asyncio.run(follows.check_once(Bot(), None)) == 0  # já visto


def test_parar_de_seguir(monkeypatch):
    follows._loaded = True
    follows._follows = {"UCyy": {"title": "C", "followers": [801], "seen": []}}
    monkeypatch.setattr(follows, "_save", lambda: None)

    class Q:
        async def answer(self, *a, **k):
            pass

        async def edit_message_text(self, *a, **k):
            pass
    asyncio.run(follows.unfollow_button(Q(), 801, "UCyy"))
    assert "UCyy" not in follows._follows
    text, kb = follows.following_page(801)
    assert "não segue" in text


def test_url_do_canal():
    assert follows._channel_url("@fulano") == "https://www.youtube.com/@fulano"
    assert follows._channel_url("UC" + "a" * 22).endswith("/channel/UC" + "a" * 22)
    assert follows._channel_url("fulano") == "https://www.youtube.com/@fulano"

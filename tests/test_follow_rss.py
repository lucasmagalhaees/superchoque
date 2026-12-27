import asyncio

import follows

RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>Bunker Cast</title>
<item><title>Ep 2 - Novo</title><guid>g2</guid><link>https://bnkr.in/2</link>
<enclosure url="https://cdn/ep2.mp3" type="audio/mpeg" length="1"/></item>
<item><title>Ep 1</title><guid>g1</guid><enclosure url="https://cdn/ep1.mp3" type="audio/mpeg"/></item>
</channel></rss>"""


def test_parse_rss_e_atom():
    title, items = follows.parse_feed(RSS)
    assert title == "Bunker Cast" and [i["id"] for i in items] == ["g2", "g1"]
    assert items[0]["enclosure"] == "https://cdn/ep2.mp3"
    atom = ('<feed xmlns="http://www.w3.org/2005/Atom"><title>A</title><entry><id>x1</id><title>T</title>'
            '<link href="https://a/1"/></entry></feed>')
    t, it = follows.parse_feed(atom)
    assert t == "A" and it[0]["id"] == "x1" and it[0]["link"] == "https://a/1"
    assert follows.is_rss_ref("https://bnkr.in/rss/abc.xml") and not follows.is_rss_ref("https://youtube.com/@x")


def test_avisa_so_episodio_novo(monkeypatch):
    url = "https://bnkr.in/rss/segredo.xml"
    fid = follows._rss_id(url)
    follows._all()[fid] = {"kind": "rss", "url": url, "title": "Bunker Cast", "followers": [9001], "seen": ["g1"]}
    monkeypatch.setattr(follows, "is_allowed", lambda u: True)
    monkeypatch.setattr(follows, "can", lambda u, k: True)

    async def fake_fetch(session, u):
        return follows.parse_feed(RSS)
    monkeypatch.setattr(follows, "fetch_feed", fake_fetch)
    sent = []

    class Bot:
        async def send_message(self, chat, text, **k):
            sent.append((chat, text, k.get("reply_markup")))
    n = asyncio.run(follows._check_rss(Bot(), None, fid, follows._all()[fid]))
    assert n == 1 and sent[0][0] == 9001 and "Ep 2 - Novo" in sent[0][1]
    datas = [b.callback_data for row in sent[0][2].inline_keyboard for b in row if b.callback_data]
    assert datas[0].startswith(f"rf:{fid[4:]}:")
    assert asyncio.run(follows._check_rss(Bot(), None, fid, follows._all()[fid])) == 0  # não repete
    text, kb = follows.following_page(9001)
    assert "🎧 Bunker Cast" in str(kb.inline_keyboard) and "segredo" not in text
    follows._all().pop(fid)


def test_seguir_colado_como_codigo_ou_link_solto(monkeypatch):
    import types

    import handlers
    called = []

    async def fake_follow(update, context):
        called.append(list(context.args))
    monkeypatch.setattr(follows, "cmd_follow", fake_follow)

    async def run(text):
        msg = types.SimpleNamespace(text=text, caption=None, reply_to_message=None,
                                    reply_text=lambda *a, **k: asyncio.sleep(0))
        from telegram import User
        upd = types.SimpleNamespace(message=msg, effective_user=User(id=1, first_name="L", is_bot=False),
                                    effective_chat=types.SimpleNamespace(type="private", id=1))
        await handlers.handle(upd, types.SimpleNamespace(args=None, user_data={}, bot=None))
    asyncio.run(run("/seguir https://bnkr.in/rss/abc.xml"))
    asyncio.run(run("https://bnkr.in/rss/abc.xml"))
    assert called == [["https://bnkr.in/rss/abc.xml"], ["https://bnkr.in/rss/abc.xml"]]

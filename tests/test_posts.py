import asyncio
import types

import handlers
import posts
import users


class Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, **k):
        self.sent.append(("text", chat, text, k.get("reply_markup")))
        return types.SimpleNamespace(photo=None, chat_id=chat, message_id=len(self.sent))

    async def send_photo(self, chat, photo, caption=None, **k):
        self.sent.append(("photo", chat, caption, k.get("reply_markup")))
        return types.SimpleNamespace(photo=[types.SimpleNamespace(file_id="FID1")], chat_id=chat, message_id=9)

    async def send_media_group(self, chat, media, **k):
        self.sent.append(("album", chat, len(media), None))
        return [types.SimpleNamespace(photo=[types.SimpleNamespace(file_id=f"F{i}")]) for i in range(len(media))]

    async def delete_message(self, *a):
        pass


def test_tweet_sem_video_vira_post_com_botoes(monkeypatch):
    uid = 8100
    users._move(uid, "approved", "Lu (@lu)")
    url = "https://x.com/fulano/status/123"
    monkeypatch.setattr(posts, "fetch", lambda u: {"text": "Bom dia, grupo", "author": "fulano", "name": "Fulano",
                                                   "url": u, "photos": ["https://pbs/x.jpg"], "has_video": False})
    bot = Bot()

    async def edit(*a, **k):
        pass
    ok = asyncio.run(handlers._try_post(bot, {"url": url, "user_id": uid, "chat_id": uid}, edit))
    assert ok and bot.sent[0][0] == "photo" and "Bom dia, grupo" in bot.sent[0][2] and "@fulano" in bot.sent[0][2]
    datas = [b.callback_data for row in bot.sent[0][3].inline_keyboard for b in row if b.callback_data]
    lid = handlers.link_id(url, "x")
    assert f"sv:{lid}" in datas
    assert posts.get(lid)["ids"] == ["FID1"]  # reenvio/disparo sem baixar de novo
    # disparo depois (ex.: dos salvos) pro grupo, com "enviado por"
    bot2 = Bot()
    asyncio.run(posts.send(bot2, -100, posts.get(lid), sender="@lu"))
    assert bot2.sent[0][1] == -100 and "enviado por @lu" in bot2.sent[0][2]


def test_post_so_texto_e_album():
    bot = Bot()
    asyncio.run(posts.send(bot, 1, {"text": "só texto", "author": "a", "url": "u", "photos": []}))
    assert bot.sent[0][0] == "text"
    bot = Bot()
    asyncio.run(posts.send(bot, 1, {"text": "t", "author": "a", "url": "u", "photos": ["1", "2"]}, kb="KB"))
    assert [s[0] for s in bot.sent] == ["album", "text"] and bot.sent[1][3] == "KB"


def test_video_nao_vira_post(monkeypatch):
    monkeypatch.setattr(posts, "fetch", lambda u: {"text": "x", "author": "a", "url": u, "photos": [],
                                                   "has_video": True})

    async def edit(*a, **k):
        pass
    assert not asyncio.run(handlers._try_post(Bot(), {"url": "https://x.com/a/status/1", "user_id": 1,
                                                       "chat_id": 1}, edit))

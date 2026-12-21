import asyncio
import types

import feedmodels
import podcast
import users
from config import ADMIN_ID


def _ep(uid, i, sha):
    d = podcast.MEDIA_DIR / str(uid)
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"ep{i}.mp3"
    f.write_bytes(b"audio" * 10)
    return {"id": f"e{i}", "title": f"Episódio {i}", "file": f.name, "mime": "audio/mpeg", "size": 50,
            "duration": 3600, "ts": 1000 + i, "sha": sha}


def test_congela_clona_sem_duplicar_e_sobrevive_ao_original():
    podcast._state["templates"] = {}
    podcast._state["episodes"][str(ADMIN_ID)] = [_ep(ADMIN_ID, 1, "a"), _ep(ADMIN_ID, 2, "b")]
    tid = feedmodels.freeze("Clássicos")
    m = feedmodels.get(tid)
    assert m["default"] and len(m["eps"]) == 2 and "2 ep · 2.0 h" in feedmodels.describe(m)
    # apagar o original não estraga o modelo (hardlink)
    podcast.delete_episode(ADMIN_ID, "e1")
    uid = 5150
    podcast._state["episodes"][str(uid)] = [{"id": "x", "title": "já tenho", "file": "x.mp3", "ts": 1, "sha": "b"}]
    added, skipped = feedmodels.clone(tid, uid)
    assert (added, skipped) == (1, 1)
    novo = podcast._state["episodes"][str(uid)][-1]
    assert novo["pinned"] and novo["from_model"] == tid
    assert (podcast.MEDIA_DIR / str(uid) / novo["file"]).exists()
    # 2º modelo e troca de padrão
    t2 = feedmodels.freeze("Outro")
    assert not feedmodels.get(t2)["default"]
    feedmodels.set_default(t2)
    assert feedmodels.models()[0][0] == t2
    assert feedmodels.delete(tid) and not (feedmodels.TPL_DIR / tid).exists()
    assert (podcast.MEDIA_DIR / str(uid) / novo["file"]).exists()  # quem clonou continua com o arquivo


def test_pedido_vai_pro_admin_e_aprovacao_clona():
    podcast._state["templates"] = {}
    podcast._state["episodes"][str(ADMIN_ID)] = [_ep(ADMIN_ID, 7, "z")]
    tid = feedmodels.freeze("Pack")
    uid = 5151
    users._move(uid, "approved", "Ana (@ana)")
    sent = []

    class Bot:
        async def send_message(self, chat, text, **k):
            sent.append((chat, text, k.get("reply_markup")))

    class Q:
        data = f"mq:{tid}"
        message = types.SimpleNamespace(text="")

        async def answer(self, *a, **k):
            pass

        async def edit_message_text(self, t, **k):
            self.message.text = t

    ctx = types.SimpleNamespace(bot=Bot())
    upd = types.SimpleNamespace(callback_query=Q(), effective_user=types.SimpleNamespace(id=uid))
    asyncio.run(feedmodels.on_user_button(upd, ctx))
    assert sent[0][0] == ADMIN_ID and "@ana" in sent[0][1]
    approve = sent[0][2].inline_keyboard[0][0].callback_data
    q = Q()
    asyncio.run(feedmodels.on_admin_button(q, ctx, approve))
    assert "Aprovado: 1" in q.message.text
    assert sent[-1][0] == uid and "chegou no seu feed" in sent[-1][1]
    assert len(podcast._state["episodes"][str(uid)]) == 1


def test_botao_congelar_no_feed_do_admin():
    import feedui
    podcast._state["episodes"][str(ADMIN_ID)] = [_ep(ADMIN_ID, 9, "q")]
    _, kb = feedui.feed_page(ADMIN_ID)
    datas = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert "mfz" in datas and "mql" not in datas
    replies = []

    class Msg:
        text = "Meu pack"

        async def reply_text(self, t, **k):
            replies.append(t)
    ctx = types.SimpleNamespace(user_data={"freeze_name": True})
    upd = types.SimpleNamespace(message=Msg(), effective_user=types.SimpleNamespace(id=ADMIN_ID))
    assert asyncio.run(feedui.on_freeze_text(upd, ctx))
    assert "Congelado: Meu pack" in replies[0]

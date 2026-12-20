import asyncio
import types

import groups
import users


class Bot:
    def __init__(self):
        self.sent, self.left, self.copied = [], [], []

    async def send_message(self, chat, text, **k):
        self.sent.append((chat, text))

    async def leave_chat(self, chat):
        self.left.append(chat)

    async def copy_message(self, to, frm, mid, caption=None):
        self.copied.append((to, frm, mid, caption))


def _upd(chat_id, title, status, who_id):
    cm = types.SimpleNamespace(
        chat=types.SimpleNamespace(id=chat_id, title=title, type="supergroup"),
        from_user=types.SimpleNamespace(id=who_id, full_name="Quem", username="quem"),
        new_chat_member=types.SimpleNamespace(status=status))
    return types.SimpleNamespace(my_chat_member=cm)


def test_grupo_adicionado_por_desconhecido_sai():
    bot = Bot()
    asyncio.run(groups.on_group_membership(_upd(-100, "Aleatório", "member", 99999), types.SimpleNamespace(bot=bot)))
    assert bot.left == [-100] and not groups.group_approved(-100)


def test_liberado_sem_permissao_de_grupo_faz_o_bot_sair():
    users._move(699, "approved", "Sem grupo")
    bot = Bot()
    asyncio.run(groups.on_group_membership(_upd(-150, "Qualquer", "member", 699), types.SimpleNamespace(bot=bot)))
    assert bot.left == [-150] and not groups.group_approved(-150)
    assert any(c == users.ADMIN_ID and "não tem a permissão" in t for c, t in bot.sent)


def test_grupo_adicionado_por_liberado_pede_aprovacao_e_admin_libera():
    users._move(700, "approved", "Membro")
    users.toggle_perm(700, "groups")
    bot = Bot()
    asyncio.run(groups.on_group_membership(_upd(-200, "Patuléia", "member", 700), types.SimpleNamespace(bot=bot)))
    assert not groups.group_approved(-200)
    assert any(c == users.ADMIN_ID and "Liberar" in t for c, t in bot.sent)

    class Q:
        async def answer(self, *a, **k):
            pass

        async def edit_message_text(self, *a, **k):
            pass
    asyncio.run(groups.admin_group_button(Q(), types.SimpleNamespace(bot=bot), "ga:-200"))
    assert groups.group_approved(-200)


def test_admin_adiciona_ja_libera():
    bot = Bot()
    asyncio.run(groups.on_group_membership(_upd(-300, "Do admin", "member", users.ADMIN_ID),
                                           types.SimpleNamespace(bot=bot)))
    assert groups.group_approved(-300)


def test_favorito_e_envio():
    users._move(701, "approved", "Fã (@fa)")
    users.toggle_perm(701, "fav")
    groups.set_group(-400, "Patuléia", approved=True)
    replies = []

    class Msg:
        async def reply_text(self, t, **k):
            replies.append(t)
    upd = types.SimpleNamespace(message=Msg(), effective_chat=types.SimpleNamespace(id=-400, type="supergroup",
                                                                                    title="Patuléia"),
                                effective_user=types.SimpleNamespace(id=701, full_name="Fã", username="fa"))
    asyncio.run(groups.cmd_favorite(upd, types.SimpleNamespace()))
    assert groups.favorite(701)["title"] == "Patuléia"
    bot = Bot()
    title = asyncio.run(groups.send_to_favorite(bot, 701, "Fã (@fa)", 701, 55, "texto do post"))
    assert title == "Patuléia" and bot.copied[0][0] == -400
    assert bot.copied[0][3].endswith("enviado por Fã (@fa)")
    groups.remove_group(-400)
    assert groups.favorite(701) is None


def test_botao_favorito_no_video():
    import handlers
    users._move(702, "approved", "X")
    users.toggle_perm(702, "fav")
    groups.set_group(-500, "Bunker", approved=True)
    users.PREFS.setdefault("702", {})["fav_chat"] = {"id": -500, "title": "Bunker"}
    kb = handlers._video_kb(702, "https://x.com/a/status/1", "x")
    assert kb.inline_keyboard[0][0].text.startswith("⭐ Mandar pra Bunker")


def _gmsg(text, reply=None, is_bot=False, video=None):
    m = types.SimpleNamespace(text=text, caption=None, message_id=5, via_bot=None, video=video, animation=None,
                              document=None, photo=None, reply_to_message=reply)

    async def reply_text(t, **k):
        m.replied = t
    m.reply_text = reply_text
    return m


def _run_group(monkeypatch, msg, chat_id=-600, is_bot=False):
    import handlers
    calls = []

    async def fake_run(kind, bot, payload):
        calls.append(payload)
    monkeypatch.setattr(handlers.jobq, "run", fake_run)
    monkeypatch.setattr(groups, "_last_in_group", {})
    upd = types.SimpleNamespace(message=msg, effective_chat=types.SimpleNamespace(id=chat_id, type="supergroup"),
                                effective_user=types.SimpleNamespace(id=123, is_bot=is_bot))
    asyncio.run(handlers.handle(upd, types.SimpleNamespace(bot=types.SimpleNamespace(username="superherostaticbot"))))
    return calls


def test_grupo_modo_chamado_padrao(monkeypatch):
    groups.set_group(-600, "G", approved=True)
    assert groups.group_mode(-600) == "mention"
    assert not _run_group(monkeypatch, _gmsg("olha https://x.com/a/status/9"))  # sem chamar: ignora
    calls = _run_group(monkeypatch, _gmsg("@superherostaticbot https://x.com/a/status/9"))
    assert calls and calls[0]["chat_id"] == -600 and calls[0]["group"]
    # marcar o bot respondendo a mensagem que tem o link
    src = types.SimpleNamespace(text="https://youtube.com/shorts/abcdefghijk", caption=None, message_id=2)
    calls = _run_group(monkeypatch, _gmsg("@superherostaticbot", reply=src))
    assert calls[0]["url"].endswith("abcdefghijk") and calls[0]["reply_to"] == 2


def test_grupo_ignora_outro_bot_e_midia(monkeypatch):
    groups.set_group(-601, "G2", approved=True)
    groups.toggle_mode(-601)  # "all"
    assert groups.group_mode(-601) == "all"
    assert _run_group(monkeypatch, _gmsg("https://x.com/a/status/9"), chat_id=-601)
    assert not _run_group(monkeypatch, _gmsg("https://x.com/a/status/9"), chat_id=-601, is_bot=True)
    assert not _run_group(monkeypatch, _gmsg("https://x.com/a/status/9", video=object()), chat_id=-601)
    assert not _run_group(monkeypatch, _gmsg("https://x.com/a/status/9"), chat_id=-602)  # não liberado


def test_modo_global_e_por_grupo():
    groups.set_group(-700, "A", approved=True)
    groups.set_group(-701, "B", approved=True)
    users.SETTINGS.pop("group_mode_default", None)
    assert groups.group_mode(-700) == "mention"
    assert groups.toggle_default_mode() == "all"
    assert groups.group_mode(-700) == "all" and groups.group_mode(-701) == "all"
    groups.toggle_mode(-701)  # B ganha modo próprio
    assert groups.group_mode(-701) == "mention" and groups.has_own_mode(-701)
    groups.toggle_default_mode()
    groups.toggle_default_mode()
    assert groups.group_mode(-701) == "mention"  # próprio não muda com o padrão
    groups.reset_mode(-701)
    assert groups.group_mode(-701) == groups.default_mode()
    text, kb = groups.groups_page()
    assert kb.inline_keyboard[0][0].callback_data == "gd"
    users.SETTINGS.pop("group_mode_default", None)

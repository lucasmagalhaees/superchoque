import groups
import users
from config import ADMIN_ID


def test_favorito_precisa_permissao(monkeypatch):
    uid = 4242
    users.USERS["approved"][uid] = "Fulano (@fulano)"
    monkeypatch.setattr(groups, "group_approved", lambda cid: True)
    users.PREFS[str(uid)] = {"fav_chat": {"id": -100, "title": "G"}}
    users.PERMS.pop(uid, None)
    assert groups.favorite(uid) is None  # desligado por padrão
    users.toggle_perm(uid, "fav")
    assert groups.favorite(uid)["title"] == "G"


def test_enviado_por_mostra_arroba():
    users.USERS["approved"][4243] = "Ciclano Silva (@ciclano)"
    assert users.public_name(4243) == "@ciclano"
    users.SETTINGS["admin_name"] = "Lucas (@lucasm)"
    assert users.public_name(ADMIN_ID) == "@lucasm"
    users.USERS["approved"][4244] = "Sem Arroba"
    assert users.public_name(4244) == "Sem Arroba"


def test_favoritar_contato(monkeypatch):
    import asyncio
    import types
    uid = 4300
    users._move(uid, "approved", "Lucas (@lucas)")
    users.PERMS.pop(uid, None)
    users.toggle_perm(uid, "fav")
    sent, replies = [], []

    class Bot:
        ok = True

        async def send_message(self, chat, text, **k):
            if not self.ok:
                raise RuntimeError("Forbidden: bot can't initiate conversation")
            sent.append((chat, text))

        async def get_me(self):
            return types.SimpleNamespace(username="superherostaticbot")

    class Msg:
        users_shared = types.SimpleNamespace(request_id=groups.PICK_CONTACT, users=[
            types.SimpleNamespace(user_id=777, username="amigo", first_name="Amigo", last_name=None)])

        async def reply_text(self, t, **k):
            replies.append(t)
    bot = Bot()
    upd = types.SimpleNamespace(message=Msg(), effective_user=types.SimpleNamespace(id=uid))
    ctx = types.SimpleNamespace(bot=bot)
    bot.ok = False
    asyncio.run(groups.on_user_shared(upd, ctx))
    assert "precisa abrir o bot" in replies[-1] and not groups.favorite(uid)
    bot.ok = True
    asyncio.run(groups.on_user_shared(upd, ctx))
    assert sent[-1][0] == 777 and groups.favorite(uid) == {"id": 777, "title": "@amigo", "type": "user"}

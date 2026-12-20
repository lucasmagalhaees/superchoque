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

from users import DEFAULT_OFF as users_DEFAULT_OFF
import users
from users import ADMIN_ID, PERM_KINDS, _move, can, is_allowed, toggle_perm


def test_admin_pode_tudo():
    assert all(can(ADMIN_ID, k) for k in PERM_KINDS)
    assert is_allowed(ADMIN_ID)


def test_aprovado_comeca_com_tudo_e_permissao_alterna():
    _move(50, "approved", "Fulano")
    assert is_allowed(50) and all(can(50, k) for k in PERM_KINDS if k not in users_DEFAULT_OFF)
    assert not can(50, "groups")  # pôr em grupo começa desligado
    toggle_perm(50, "yt")
    assert not can(50, "yt") and can(50, "x")
    toggle_perm(50, "yt")
    assert can(50, "yt")


def test_remover_limpa_permissoes():
    _move(51, "approved", "Beltrano")
    toggle_perm(51, "audio")
    _move(51, None)
    assert not is_allowed(51)
    assert 51 not in users.PERMS
    _move(51, "approved")
    assert can(51, "audio") and not can(51, "groups")


def test_bloqueado_nao_eh_liberado():
    _move(52, "blocked", "Spammer")
    assert not is_allowed(52)
    assert 52 in users.USERS["blocked"]


def test_persistencia(data_dir):
    import json
    _move(53, "approved", "Persistido")
    raw = json.loads((data_dir / "users.json").read_text())
    assert raw["approved"]["53"] == "Persistido"

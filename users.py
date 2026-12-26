import re
"""Usuários, permissões e configurações gerais (users.json no volume)."""
import json
import os

from telegram import Update

from config import ADMIN_ID, DATA_DIR

DATA_FILE = DATA_DIR / "users.json"



# ---------------------------------------------------------------- usuários
# users.json: {"approved": {id: nome}, "pending": {id: nome}, "blocked": {id: nome}}
# Fica no volume /data, pra sobreviver a deploy/restart.

def _load() -> dict:
    try:
        raw = json.loads(DATA_FILE.read_text())
    except FileNotFoundError:
        raw = {}
    return {k: {int(i): n for i, n in raw.get(k, {}).items()} for k in ("approved", "pending", "blocked")}


# Permissões por usuário: o que cada um pode usar. Quem não tem entrada pode tudo.
PERM_KINDS = {"x": "🐦 Tweets", "yt": "▶️ Shorts", "tt": "🕺 TikTok", "ig": "📸 Instagram", "audio": "🎧 Podcasts",
              "groups": "👥 Pôr em grupos", "fav": "⭐ Favorito (grupo ou contato)"}
# Permissões que começam DESLIGADAS pra quem é liberado (o admin liga no painel)
DEFAULT_OFF = {"groups", "fav"}


def default_perms() -> list[str]:
    return [k for k in PERM_KINDS if k not in DEFAULT_OFF]


def _load_key(key: str) -> dict:
    try:
        return json.loads(DATA_FILE.read_text()).get(key, {})
    except FileNotFoundError:
        return {}


def _load_settings() -> dict:
    """Configurações gerais (canal de disparo etc.)."""
    try:
        return json.loads(DATA_FILE.read_text()).get("settings", {})
    except FileNotFoundError:
        return {}


def _load_perms() -> dict[int, list[str]]:
    try:
        raw = json.loads(DATA_FILE.read_text()).get("perms", {})
    except FileNotFoundError:
        raw = {}
    return {int(i): list(v) for i, v in raw.items()}


def _save() -> None:
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = DATA_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(USERS | {"perms": PERMS, "settings": SETTINGS, "quotas": QUOTAS, "prefs": PREFS},
                              ensure_ascii=False, indent=1))
    tmp.replace(DATA_FILE)


def can(uid: int, kind: str) -> bool:
    return uid == ADMIN_ID or kind in PERMS.get(uid, default_perms())


def toggle_perm(uid: int, kind: str) -> None:
    cur = list(PERMS.get(uid, default_perms()))
    if kind in cur:
        cur.remove(kind)
    else:
        cur.append(kind)
    PERMS[uid] = cur
    _save()


def perm_icons(uid: int) -> str:
    return "".join(label.split()[0] for k, label in PERM_KINDS.items() if can(uid, k)) or "—"


_first_run = not DATA_FILE.exists()
USERS = _load()


PERMS = _load_perms()


SETTINGS = _load_settings()
QUOTAS: dict[str, dict] = _load_key("quotas")   # uid -> {"daily": n, "monthly_mb": n}  (0 = sem limite)
PREFS: dict[str, dict] = _load_key("prefs")     # uid -> {"quality": "720" | "ask" | ...}


# 1ª execução: IDs do secret antigo ALLOWED_CHAT_IDS entram como liberados (valor inválido é ignorado).
# Depois disso quem manda é o painel /admin.
if _first_run:
    for _x in os.environ.get("ALLOWED_CHAT_IDS", "").replace(" ", "").split(","):
        if _x.isdigit() and int(_x) != ADMIN_ID:
            USERS["approved"][int(_x)] = _x
    _save()




def _move(uid: int, to: str | None, name: str | None = None) -> None:
    if to != "approved":
        PERMS.pop(uid, None)  # se voltar a ser liberado, começa com tudo de novo
    for k in USERS:
        name = USERS[k].pop(uid, None) or name
    if to:
        USERS[to][uid] = name or str(uid)
    _save()


def is_admin(update: Update) -> bool:
    return update.effective_user.id == ADMIN_ID


def is_allowed(uid: int) -> bool:
    return uid == ADMIN_ID or uid in USERS["approved"]


def display_name(user) -> str:
    name = user.full_name or str(user.id)
    return f"{name} (@{user.username})" if user.username else name


def remember_name(user) -> None:
    """Mantém nome/@ atualizado (ex.: quem entrou pelo secret antigo só tinha o id)."""
    name = display_name(user)
    if user.id == ADMIN_ID and SETTINGS.get("admin_name") != name:
        SETTINGS["admin_name"] = name
        _save()
    for k in USERS:
        if user.id in USERS[k] and USERS[k][user.id] != name:
            USERS[k][user.id] = name
            _save()


async def fill_missing_names(bot) -> None:
    """Pra quem só tem o id salvo, pergunta pro Telegram o nome e o @."""
    for k in USERS:
        for uid, name in list(USERS[k].items()):
            if name != str(uid):
                continue
            try:
                chat = await bot.get_chat(uid)
            except Exception:
                continue
            full = " ".join(x for x in (chat.first_name, chat.last_name) if x) or str(uid)
            USERS[k][uid] = f"{full} (@{chat.username})" if chat.username else full
            _save()


def public_name(uid: int) -> str:
    """Como a pessoa aparece pros outros ("enviado por ..."): a @ se tiver, senão o nome."""
    name = SETTINGS.get("admin_name") if uid == ADMIN_ID else _names().get(uid)
    if not name:
        return "alguém"
    m = re.search(r"\((@\w+)\)$", name)
    return m.group(1) if m else name


RATE_OPTIONS = [(0, "Sem"), (5, "5s"), (10, "10s"), (30, "30s"), (60, "1 min")]


def rate_seconds(uid: int) -> int:
    """Intervalo mínimo entre links. Admin: sem limite (a fila amortece)."""
    if uid == ADMIN_ID:
        return 0
    from config import COOLDOWN
    v = SETTINGS.get("rate", {}).get(str(uid))
    return COOLDOWN if v is None else int(v)


def set_rate(uid: int, secs: int | None) -> None:
    """secs=None volta pro padrão."""
    r = SETTINGS.setdefault("rate", {})
    if secs is None:
        r.pop(str(uid), None)
    else:
        r[str(uid)] = int(secs)
    _save()


def _names() -> dict[int, str]:
    out = {ADMIN_ID: "você (admin)"}
    for k in USERS:
        out.update(USERS[k])
    return out



# ---------------------------------------------------------------- preferências e cota

def get_pref(uid: int, key: str, default=None):
    return PREFS.get(str(uid), {}).get(key, default)


def set_pref(uid: int, key: str, value) -> None:
    PREFS.setdefault(str(uid), {})[key] = value
    _save()


def default_quota() -> dict:
    """Cota padrão (vale pra quem não tem cota própria). Muda no painel; 0 = sem limite."""
    d = SETTINGS.get("quota_default") or {}
    return {"daily": int(d.get("daily", os.environ.get("QUOTA_DAILY", 0))),
            "monthly_mb": int(d.get("monthly_mb", os.environ.get("QUOTA_MONTHLY_MB", 0)))}


def get_quota(uid: int) -> dict:
    q = default_quota()
    q.update({k: int(v) for k, v in QUOTAS.get(str(uid), {}).items()})
    return q


def set_quota(uid: int | None, daily: int | None = None, monthly_mb: int | None = None) -> None:
    """uid=None muda a cota padrão."""
    target = SETTINGS.setdefault("quota_default", {}) if uid is None else QUOTAS.setdefault(str(uid), {})
    if daily is not None:
        target["daily"] = int(daily)
    if monthly_mb is not None:
        target["monthly_mb"] = int(monthly_mb)
    _save()


def quota_block(uid: int) -> str | None:
    """Mensagem se a pessoa estourou a cota; None se pode usar. Admin não tem cota."""
    if uid == ADMIN_ID:
        return None
    import stats
    q, u = get_quota(uid), stats.usage(uid)
    if q["daily"] and u["today"] >= q["daily"]:
        return f"📏 Você chegou no limite de hoje ({q['daily']} pedidos). Amanhã libera de novo."
    if q["monthly_mb"] and u["month_mb"] >= q["monthly_mb"]:
        return (f"📏 Você chegou no limite do mês ({q['monthly_mb'] / 1024:.1f} GB de tráfego). "
                "No mês que vem libera de novo.")
    return None


def quota_text(uid: int) -> str:
    import stats
    q, u = get_quota(uid), stats.usage(uid)
    d = f"{u['today']}/{q['daily']}" if q["daily"] else f"{u['today']} (sem limite)"
    m = (f"{u['month_mb'] / 1024:.2f}/{q['monthly_mb'] / 1024:.1f} GB" if q["monthly_mb"]
         else f"{u['month_mb'] / 1024:.2f} GB (sem limite)")
    return f"📏 Hoje: {d} · Mês: {m}"

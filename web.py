"""Painel web do admin em /admin (mesmo servidor do feed).

Login: /web no Telegram → link de uso único válido por 10 min → cookie de sessão por 7 dias.
Só o admin recebe o link, então não precisa de senha."""
import hashlib
import hmac
import html
import json
import logging
import secrets
import time

from aiohttp import web

import monitor
import podcast
import stats
from config import ADMIN_ID, TOKEN
from users import (
    PERM_KINDS, QUOTAS, USERS, _move, _names, _save, can, default_quota, get_quota, set_quota, toggle_perm,
)

log = logging.getLogger("x-video-bot.web")

COOKIE = "sc_session"
LOGIN_TTL = 600
SESSION_TTL = 7 * 86400
_KEY = hashlib.sha256(b"superchoque-web:" + TOKEN.encode()).digest()
_used_nonces: set[str] = set()


# ---------------------------------------------------------------- autenticação

def _sign(msg: str) -> str:
    return hmac.new(_KEY, msg.encode(), hashlib.sha256).hexdigest()[:32]


def login_link() -> str:
    exp = int(time.time()) + LOGIN_TTL
    nonce = secrets.token_urlsafe(8)
    msg = f"login.{exp}.{nonce}"
    return f"{podcast.PUBLIC_URL}/admin/login?t={msg}.{_sign(msg)}"


def _check(token: str, kind: str) -> bool:
    try:
        k, exp, nonce, sig = token.split(".")
    except ValueError:
        return False
    msg = f"{k}.{exp}.{nonce}"
    return k == kind and int(exp) > time.time() and hmac.compare_digest(sig, _sign(msg))


def _new_session() -> str:
    msg = f"sess.{int(time.time()) + SESSION_TTL}.{secrets.token_urlsafe(8)}"
    return f"{msg}.{_sign(msg)}"


def _authed(request: web.Request) -> bool:
    return _check(request.cookies.get(COOKIE, ""), "sess")


@web.middleware
async def _auth_mw(request: web.Request, handler):
    if request.path.startswith("/admin") and request.path != "/admin/login" and not _authed(request):
        return web.Response(status=401, content_type="text/html", text=_page(
            "Sem acesso", "<p>Manda <b>/web</b> pro bot no Telegram pra receber um link de acesso.</p>"))
    return await handler(request)


async def login(request: web.Request) -> web.Response:
    t = request.query.get("t", "")
    nonce = t.split(".")[2] if t.count(".") == 3 else ""
    if not _check(t, "login") or nonce in _used_nonces:
        return web.Response(status=401, content_type="text/html", text=_page(
            "Link expirado", "<p>Esse link já foi usado ou expirou. Manda <b>/web</b> de novo pro bot.</p>"))
    _used_nonces.add(nonce)
    resp = web.HTTPFound("/admin")
    resp.set_cookie(COOKIE, _new_session(), max_age=SESSION_TTL, httponly=True, secure=True, samesite="Strict")
    raise resp


async def logout(request: web.Request) -> web.Response:
    resp = web.HTTPFound("/admin/login")
    resp.del_cookie(COOKIE)
    raise resp


# ---------------------------------------------------------------- HTML

CSS = """
:root{--bg:#0f1720;--card:#18222e;--txt:#e6edf3;--mut:#8b98a5;--acc:#3ea6ff;--ok:#3fb950;--bad:#f85149}
*{box-sizing:border-box}body{margin:0;font:15px/1.45 system-ui,sans-serif;background:var(--bg);color:var(--txt)}
header{display:flex;gap:16px;align-items:center;padding:12px 16px;background:var(--card);position:sticky;top:0}
header b{margin-right:auto}a{color:var(--acc);text-decoration:none}main{padding:16px;max-width:1100px;margin:auto}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px}
.card{background:var(--card);border-radius:12px;padding:14px;margin-bottom:12px}
.big{font-size:28px;font-weight:700}.mut{color:var(--mut);font-size:13px}
table{width:100%;border-collapse:collapse}td,th{padding:8px 6px;border-bottom:1px solid #26323f;text-align:left;
vertical-align:middle}th{color:var(--mut);font-weight:500;font-size:13px}
button,select{background:#26323f;color:var(--txt);border:0;border-radius:8px;padding:6px 10px;font:inherit;
cursor:pointer}button.ok{background:#1f6f3a}button.bad{background:#7d2522}button.on{background:#1f4f7d}
form{display:inline}pre{white-space:pre-wrap;margin:0;font:13px/1.5 ui-monospace,monospace}
.wrap{overflow-x:auto}
"""


def _page(title: str, body: str) -> str:
    nav = ('<a href="/admin">Visão geral</a><a href="/admin/users">Usuários</a>'
           '<a href="/admin/feeds">Feeds</a><a href="/admin/logout">Sair</a>')
    return (f"<!doctype html><html lang=pt-br><head><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'><title>{html.escape(title)}</title>"
            f"<style>{CSS}</style></head><body><header><b>⚡ Superchoque</b>{nav}</header>"
            f"<main><h2>{html.escape(title)}</h2>{body}</main></body></html>")


def _btn(action: str, label: str, cls: str = "", **fields) -> str:
    hidden = "".join(f"<input type=hidden name={k} value='{html.escape(str(v))}'>" for k, v in fields.items())
    return (f"<form method=post action=/admin/act><input type=hidden name=a value={action}>{hidden}"
            f"<button class='{cls}'>{label}</button></form>")


def _sel(name: str, current: int, opts: list[tuple[int, str]]) -> str:
    o = "".join(f"<option value={v}{' selected' if v == current else ''}>{lbl}</option>" for v, lbl in opts)
    return f"<select name={name}>{o}</select>"


DAILY = [(0, "∞"), (10, "10"), (30, "30"), (100, "100")]
MONTHLY = [(0, "∞"), (1024, "1 GB"), (5120, "5 GB"), (20480, "20 GB")]
TTLS = [(1, "1 dia"), (7, "7 dias"), (30, "30 dias"), (0, "sem prazo")]


# ---------------------------------------------------------------- páginas

async def overview(request: web.Request) -> web.Response:
    names = _names()
    today = {}
    for u in stats._stats.values():
        for k, v in u.get("days", {}).get(stats._today(), {}).items():
            today[k] = today.get(k, 0) + v
    cards = "".join(
        f"<div class=card><div class=mut>{lbl}</div><div class=big>{val}</div></div>" for lbl, val in [
            ("Liberados", len(USERS["approved"])), ("Pendentes", len(USERS["pending"])),
            ("Hoje: 🐦 X", today.get("x", 0)), ("Hoje: ▶️ Shorts", today.get("yt", 0)),
            ("Hoje: 🎧 Áudios", today.get("audio", 0) + today.get("mp3", 0)),
            ("Hoje: tráfego", stats._mb(today.get("bytes", 0) + today.get("served", 0)))])
    pend = "".join(
        f"<tr><td>{html.escape(n)}</td><td>{_btn('approve', '✅ Aprovar', 'ok', uid=u)} "
        f"{_btn('reject', '❌ Recusar', '', uid=u)} {_btn('block', '🚫 Bloquear', 'bad', uid=u)}</td></tr>"
        for u, n in USERS["pending"].items())
    series = stats.daily_series(30)
    chart_data = json.dumps({
        "labels": [r["day"][5:] for r in series],
        "x": [r.get("x", 0) for r in series], "yt": [r.get("yt", 0) for r in series],
        "audio": [r.get("audio", 0) + r.get("mp3", 0) for r in series],
        "mb": [round((r.get("bytes", 0) + r.get("served", 0)) / 1024 / 1024, 1) for r in series]})
    body = f"""
<div class=grid>{cards}</div>
{'<div class=card><h3>⏳ Pedidos de acesso</h3><table>' + pend + '</table></div>' if pend else ''}
<div class=card><h3>Últimos 30 dias</h3><canvas id=c height=110></canvas></div>
<div class=grid style="grid-template-columns:repeat(auto-fit,minmax(300px,1fr))">
<div class=card><pre>{html.escape(stats.costs_report(names))}</pre></div>
<div class=card><pre>{html.escape(monitor.status_text())}</pre></div></div>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4"></script>
<script>const d={chart_data};new Chart(document.getElementById('c'),{{type:'bar',data:{{labels:d.labels,
datasets:[{{label:'🐦 X',data:d.x,stack:'s'}},{{label:'▶️ Shorts',data:d.yt,stack:'s'}},
{{label:'🎧 Áudios',data:d.audio,stack:'s'}},{{label:'MB',data:d.mb,type:'line',yAxisID:'mb'}}]}},
options:{{plugins:{{legend:{{labels:{{color:'#e6edf3'}}}}}},scales:{{x:{{ticks:{{color:'#8b98a5'}}}},
y:{{ticks:{{color:'#8b98a5'}},stacked:true}},mb:{{position:'right',ticks:{{color:'#8b98a5'}},
grid:{{display:false}}}}}}}}}});</script>"""
    return web.Response(content_type="text/html", text=_page("Visão geral", body))


async def users_page(request: web.Request) -> web.Response:
    rows = []
    for uid, name in USERS["approved"].items():
        perms = " ".join(
            _btn("perm", ("✅ " if can(uid, k) else "❌ ") + lbl, "on" if can(uid, k) else "", uid=uid, kind=k)
            for k, lbl in PERM_KINDS.items())
        q, use = get_quota(uid), stats.usage(uid)
        own = str(uid) in QUOTAS
        quota = (f"<form method=post action=/admin/act><input type=hidden name=a value=quota>"
                 f"<input type=hidden name=uid value={uid}>{_sel('daily', q['daily'], DAILY)}/dia "
                 f"{_sel('monthly', q['monthly_mb'], MONTHLY)}/mês <button>Salvar</button></form>"
                 + ("" if not own else " " + _btn("quota_reset", "↩️ padrão", uid=uid)))
        rows.append(
            f"<tr><td><b>{html.escape(name)}</b><div class=mut>id {uid}</div></td><td>{perms}</td>"
            f"<td>{quota}<div class=mut>hoje {use['today']} · mês {use['month_mb'] / 1024:.2f} GB</div></td>"
            f"<td>{_btn('remove', '🗑️', '', uid=uid)} {_btn('block', '🚫', 'bad', uid=uid)}</td></tr>")
    blocked = "".join(f"<tr><td>{html.escape(n)}</td><td>{_btn('unblock', '↩️ Desbloquear', '', uid=u)}</td></tr>"
                      for u, n in USERS["blocked"].items())
    dq = default_quota()
    default_form = (f"<form method=post action=/admin/act><input type=hidden name=a value=quota_def>"
                    f"{_sel('daily', dq['daily'], DAILY)}/dia {_sel('monthly', dq['monthly_mb'], MONTHLY)}/mês "
                    f"<button>Salvar</button></form>")
    body = (f"<div class=card>📏 Cota padrão (quem não tem cota própria): {default_form}</div>"
            f"<div class='card wrap'><table><tr><th>Usuário</th><th>Permissões</th><th>Cota</th><th></th></tr>"
            f"{''.join(rows) or '<tr><td>ninguém liberado ainda</td></tr>'}</table></div>"
            + (f"<div class=card><h3>🚫 Bloqueados</h3><table>{blocked}</table></div>" if blocked else ""))
    return web.Response(content_type="text/html", text=_page("Usuários", body))


async def feeds_page(request: web.Request) -> web.Response:
    names = _names()
    rows = []
    for uid in [ADMIN_ID] + [u for u in USERS["approved"] if u != ADMIN_ID]:
        info = podcast.feed_info(uid)
        ttl = int(podcast.ttl_days(uid))
        lock = podcast.single_device(uid)
        ttl_form = (f"<form method=post action=/admin/act><input type=hidden name=a value=ttl>"
                    f"<input type=hidden name=uid value={uid}>{_sel('days', ttl, TTLS)} <button>Salvar</button></form>")
        rows.append(
            f"<tr><td><b>{html.escape(str(names.get(uid, uid)))}</b>"
            f"<div class=mut><a href='{html.escape(podcast.feed_url(uid))}'>link do feed</a></div></td>"
            f"<td>{info['count']} ep · {info['bytes'] / 1024 / 1024:.0f} MB</td><td>{ttl_form}</td>"
            f"<td>{_btn('lock', '🔒 ligado' if lock else '🔓 desligado', 'on' if lock else '', uid=uid)}</td>"
            f"<td>{_btn('newlink', '🔑 link novo', '', uid=uid)}</td></tr>")
    body = (f"<div class='card wrap'><table><tr><th>Pessoa</th><th>Episódios</th><th>Prazo</th><th>1 aparelho</th>"
            f"<th></th></tr>{''.join(rows)}</table></div>")
    return web.Response(content_type="text/html", text=_page("Feeds", body))


# ---------------------------------------------------------------- ações

async def _notify(uid: int, text: str) -> None:
    app = podcast._tg_app
    if app and uid != ADMIN_ID:
        try:
            await app.bot.send_message(uid, text, disable_web_page_preview=True)
        except Exception:
            log.warning("não consegui avisar %s", uid)


async def act(request: web.Request) -> web.Response:
    f = await request.post()
    a = f.get("a", "")
    uid = int(f["uid"]) if f.get("uid", "").lstrip("-").isdigit() else None
    name = next((USERS[k][uid] for k in USERS if uid in USERS[k]), str(uid)) if uid else ""
    if a == "approve" and uid:
        _move(uid, "approved", name)
        await _notify(uid, "✅ Acesso liberado! Manda /ajuda pra ver o que dá pra fazer.")
    elif a == "reject" and uid:
        _move(uid, None)
        await _notify(uid, "❌ Seu pedido foi recusado.")
    elif a == "remove" and uid:
        _move(uid, None)
        await _notify(uid, "Seu acesso foi removido.")
    elif a == "block" and uid:
        _move(uid, "blocked", name)
    elif a == "unblock" and uid:
        _move(uid, None)
    elif a == "perm" and uid and f.get("kind") in PERM_KINDS:
        toggle_perm(uid, f["kind"])
    elif a == "quota" and uid:
        set_quota(uid, daily=int(f.get("daily", 0)), monthly_mb=int(f.get("monthly", 0)))
    elif a == "quota_reset" and uid:
        QUOTAS.pop(str(uid), None)
        _save()
    elif a == "quota_def":
        set_quota(None, daily=int(f.get("daily", 0)), monthly_mb=int(f.get("monthly", 0)))
    elif a == "ttl" and uid is not None:
        podcast.set_ttl_days(uid, float(f.get("days", 7)))
    elif a == "lock" and uid is not None:
        podcast.toggle_single_device(uid)
    elif a == "newlink" and uid is not None:
        url = podcast.reset_token(uid)
        await _notify(uid, f"🔑 O link do seu feed mudou:\n{url}\n\nTroca no app de podcast.")
    back = request.headers.get("Referer") or "/admin"
    if not back.startswith(podcast.PUBLIC_URL) and not back.startswith("/"):
        back = "/admin"
    raise web.HTTPFound(back)


def setup(app: web.Application) -> None:
    app.middlewares.append(_auth_mw)
    app.add_routes([
        web.get("/admin", overview),
        web.get("/admin/users", users_page),
        web.get("/admin/feeds", feeds_page),
        web.get("/admin/login", login),
        web.get("/admin/logout", logout),
        web.post("/admin/act", act),
    ])


podcast.EXTRA_SETUP.append(setup)

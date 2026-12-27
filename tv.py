"""🍿 "Minha TV": a Netflix simplificada da pessoa.

URLs:
  /tv/<chave>               → início: continuar assistindo + todas as séries/feeds da pessoa
  /tv/<chave>/<nome-da-serie> → a série (temporadas, episódios, player)
  /s/<nome-da-serie>        → série pública (só as marcadas 🌍)
A <chave> é secreta e curta (uma por pessoa): quem tem o link vê o catálogo dela.
O progresso (onde parou) fica salvo no servidor, então continua do mesmo ponto em outro aparelho.
"""
import json
import re
import secrets
import time
import unicodedata
from html import escape

from aiohttp import web

import podcast
import watchpage


_TAG = re.compile(r"^T\d+E\d+\s*·\s*")


def _st() -> dict:
    return podcast._state


def home_token(uid) -> str:
    homes = _st().setdefault("home", {})
    uid = str(uid)
    if uid not in homes:
        homes[uid] = secrets.token_urlsafe(6)
        podcast._save()
    return homes[uid]


def _uid_by_home(tok: str) -> str | None:
    for uid, t in _st().get("home", {}).items():
        if secrets.compare_digest(t, tok):
            return uid
    return None


def slugify(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:50] or "feed"


def _display(key: str) -> str:
    return podcast.feed_name(key) if "." in key else "Meu feed"


def slugs(uid) -> dict[str, str]:
    """slug -> chave do feed, pros feeds da pessoa (nomes repetidos ganham -2, -3…)."""
    out: dict[str, str] = {}
    for key in podcast.user_feeds(uid):
        base = slugify(_display(key))
        s, n = base, 2
        while s in out:
            s, n = f"{base}-{n}", n + 1
        out[s] = key
    return out


def public_slugs() -> dict[str, str]:
    out: dict[str, str] = {}
    for key, meta in sorted(_st().get("feeds", {}).items(), key=lambda kv: kv[1].get("created", 0)):
        if meta.get("public"):
            base = slugify(meta.get("name") or "serie")
            s, n = base, 2
            while s in out:
                s, n = f"{base}-{n}", n + 1
            out[s] = key
    return out


def home_url(uid=None) -> str:
    """A TV é o endereço principal do site: entra pelo Telegram, sem chave na URL."""
    return f"{podcast.PUBLIC_URL}/"


def key_url(uid) -> str:
    """Link com chave (pra quem não quer logar, ex.: smart TV sem Telegram por perto)."""
    return f"{podcast.PUBLIC_URL}/tv/{home_token(uid)}"


def series_url(key) -> str:
    """URL bonita da série: /s/<nome> se pública, senão /tv/<chave>/<nome>."""
    key = str(key)
    if podcast.is_public(key):
        for s, k in public_slugs().items():
            if k == key:
                return f"{podcast.PUBLIC_URL}/s/{s}"
    uid = podcast.owner_of(key)
    for s, k in slugs(uid).items():
        if k == key:
            return f"{podcast.PUBLIC_URL}/serie/{s}"
    return podcast.watch_url(key)


# ---------------------------------------------------------------- progresso (onde parou) no servidor

def _prog(uid) -> dict:
    return _st().setdefault("progress", {}).setdefault(str(uid), {})


def save_progress(uid, feed: str, ep: str, t: float, dur: float) -> None:
    p = _prog(uid)
    p[ep] = {"t": max(0.0, float(t)), "dur": float(dur or 0), "feed": feed, "ts": time.time()}
    if len(p) > 500:  # guarda os mais recentes
        for k in sorted(p, key=lambda k: p[k]["ts"])[:-500]:
            p.pop(k)
    _st().setdefault("last_watch", {})[str(uid)] = {"feed": feed, "ep": ep, "ts": time.time()}
    podcast._save()


def continue_list(uid, limit: int = 12) -> list[dict]:
    """Episódios começados e não terminados, do mais recente pro mais antigo."""
    out = []
    for ep_id, p in sorted(_prog(uid).items(), key=lambda kv: -kv[1]["ts"]):
        if not p.get("dur") or p["t"] < 10 or p["t"] / p["dur"] > 0.92:
            continue
        ep = podcast.get_episode(p["feed"], ep_id)
        if ep:
            out.append({"ep": ep, "feed": p["feed"], "t": p["t"], "dur": p["dur"]})
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- páginas

def _cover(key: str) -> str:
    tok = podcast._token(key)
    if podcast.cover_path(key):
        return f"/cover/{tok}.jpg"
    eps = podcast._state["episodes"].get(key, [])
    vid = next((e for e in eps if e.get("mime", "").startswith("video")), None)
    return f"/thumb/{tok}/{vid['id']}.jpg" if vid else "/cover.jpg"


def _fmt(sec) -> str:
    sec = int(sec or 0)
    return f"{sec // 3600}h{sec % 3600 // 60:02d}" if sec >= 3600 else f"{sec // 60} min"


_HOME = r"""<!DOCTYPE html><html lang=pt-br><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name=robots content=noindex><meta name=theme-color content="#0b0b0f"><title>Minha TV</title><style>
:root{color-scheme:dark;--bg:#0b0b0f;--card:#16161d;--mut:#9a9aa8;--acc:#e50914}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:#f2f2f5;font:15px/1.45 system-ui,-apple-system,sans-serif}
a{color:inherit;text-decoration:none}
header{display:flex;align-items:center;gap:10px;padding:14px 18px;padding-top:max(14px,env(safe-area-inset-top))}
header b{font-size:22px;letter-spacing:.5px;color:var(--acc)}
.hero{position:relative;margin:0 14px 18px;border-radius:16px;overflow:hidden;min-height:220px;display:flex;align-items:flex-end}
.hero .bg{position:absolute;inset:0;background:#222 center/cover}
.hero::after{content:"";position:absolute;inset:0;background:linear-gradient(90deg,#000d 30%,#0003),linear-gradient(transparent 40%,#000c)}
.hero .in{position:relative;z-index:1;padding:20px;max-width:620px}
.hero small{color:#ddd;text-transform:uppercase;letter-spacing:1px;font-size:12px}
.hero h2{margin:4px 0 2px;font-size:clamp(20px,4.5vw,32px)}
.hero p{margin:0 0 12px;color:#ddd}
.btn{display:inline-block;background:#fff;color:#000;border-radius:8px;padding:10px 20px;font-weight:700}
.pb{height:4px;background:#ffffff33;border-radius:2px;overflow:hidden;margin:10px 0 0;max-width:320px}
.pb i{display:block;height:100%;background:var(--acc)}
h3{margin:22px 18px 10px;font-size:18px}
.row{display:flex;gap:12px;overflow-x:auto;padding:0 18px 6px;scroll-snap-type:x mandatory;scrollbar-width:none}
.row::-webkit-scrollbar{display:none}
.cw{flex:none;width:min(62vw,260px);scroll-snap-align:start}
.cw .th{aspect-ratio:16/9;border-radius:8px;background:#222 center/cover;position:relative;overflow:hidden}
.cw .th .pb{position:absolute;left:0;right:0;bottom:0;margin:0;max-width:none;border-radius:0}
.cw b{display:block;margin-top:6px;font-size:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.cw small{color:var(--mut)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:14px;padding:0 18px 50px}
.po .img{aspect-ratio:2/3;border-radius:10px;background:#222 center/cover;position:relative;overflow:hidden;
box-shadow:0 6px 20px #0008;transition:transform .15s}.po:hover .img{transform:scale(1.04)}
.po .img span{position:absolute;left:8px;bottom:8px;right:8px;font-weight:700;text-shadow:0 2px 8px #000;font-size:15px}
.po .img::after{content:"";position:absolute;inset:0;background:linear-gradient(transparent 50%,#000c)}
.po .img span{z-index:1}.po small{display:block;color:var(--mut);margin-top:6px}
.tag{position:absolute;top:8px;left:8px;z-index:1;background:#000a;border-radius:4px;padding:1px 6px;font-size:11px}
.empty{color:var(--mut);padding:0 18px}
@media(min-width:900px){.grid{grid-template-columns:repeat(auto-fill,minmax(190px,1fr))}.hero{min-height:320px}}
</style></head><body><header><b>SUPERCHOQUE</b><span style="color:var(--mut)">· Minha TV</span></header>
__BODY__</body></html>"""


def home_html(uid, base: str | None = None) -> str:
    """base=None: logado por cookie (URLs sem chave: /serie/<nome>). Senão o prefixo /tv/<chave>."""
    sp = (lambda slug: f"/serie/{slug}") if base is None else (lambda slug: f"{base}/{slug}")
    sl = {k: s for s, k in slugs(uid).items()}
    parts = []
    cont = continue_list(uid)
    if cont:
        c = cont[0]
        e, key = c["ep"], c["feed"]
        title = _TAG.sub("", e["title"])
        se = f"T{e['season']}:E{e['episode']} · " if e.get("episode") and podcast.is_series(key) else ""
        url = f"{sp(sl.get(key, ''))}?ep={e['id']}"
        bg = f"/thumb/{podcast._token(key)}/{e['id']}.jpg" if e.get("mime", "").startswith("video") else _cover(key)
        parts.append(
            f"<a class=hero href='{escape(url, True)}'><div class=bg style=\"background-image:url('{escape(bg, True)}')\">"
            f"</div><div class=in><small>Continuar assistindo</small><h2>{escape(_display(key))}</h2>"
            f"<p>{escape(se + title)}</p><span class=btn>▶ Continuar · falta {_fmt(c['dur'] - c['t'])}</span>"
            f"<div class=pb><i style='width:{100 * c['t'] / c['dur']:.0f}%'></i></div></div></a>")
        if len(cont) > 1:
            cards = []
            for c in cont[1:]:
                e, key = c["ep"], c["feed"]
                th = f"/thumb/{podcast._token(key)}/{e['id']}.jpg" if e.get("mime", "").startswith("video") \
                    else _cover(key)
                cards.append(
                    f"<a class=cw href='{sp(sl.get(key, ''))}?ep={e['id']}'><div class=th "
                    f"style=\"background-image:url('{escape(th, True)}')\"><div class=pb><i style='width:"
                    f"{100 * c['t'] / c['dur']:.0f}%'></i></div></div><b>{escape(_TAG.sub('', e['title']))}</b>"
                    f"<small>{escape(_display(key))} · falta {_fmt(c['dur'] - c['t'])}</small></a>")
            parts.append(f"<h3>Continuar assistindo</h3><div class=row>{''.join(cards)}</div>")
    posters = []
    prog = _prog(uid)
    for key in podcast.user_feeds(uid):
        eps = podcast._state["episodes"].get(key, [])
        if not eps and "." not in key:
            continue
        series = podcast.is_series(key)
        seasons = len({e.get("season", 1) for e in eps}) if series else 0
        seen = sum(1 for e in eps if (p := prog.get(e["id"])) and p.get("dur") and p["t"] / p["dur"] > 0.92)
        info = f"{len(eps)} ep" + (f" · {seasons} temp." if seasons > 1 else "") + (f" · {seen} vistos" if seen else "")
        tag = "<span class=tag>🌍 pública</span>" if podcast.is_public(key) else (
            "<span class=tag>🎧 áudio</span>" if not series else "")
        posters.append(f"<a class=po href='{sp(sl[key])}'><div class=img style=\"background-image:"
                       f"url('{escape(_cover(key), True)}')\">{tag}<span>{escape(_display(key))}</span></div>"
                       f"<small>{info}</small></a>")
    parts.append("<h3>Minhas séries e feeds</h3>"
                 + (f"<div class=grid>{''.join(posters)}</div>" if posters
                    else "<p class=empty>Nada ainda. Cria uma série no bot com /meusfeeds.</p>"))
    return _HOME.replace("__BODY__", "".join(parts))


def series_html(uid, key: str, start: str | None = None, base: str | None = None) -> str:
    home = base or "/"
    sp = (lambda slug: f"/serie/{slug}") if base is None else (lambda slug: f"{base}/{slug}")
    sl = slugs(uid)
    me = next(s for s, k in sl.items() if k == key)
    prog = _prog(uid)
    eps_ids = {e["id"] for e in podcast._state["episodes"].get(key, [])}
    mine = [(p["ts"], i) for i, p in prog.items() if p.get("feed") == key and i in eps_ids]
    last = {"ep": max(mine)[1], "feed": key} if mine else {}
    extra = {
        "home": home, "feed": key, "save": (base or "") + "/p", "start": start,
        "prog": {i: p["t"] for i, p in prog.items() if i in eps_ids},
        "last": last.get("ep") if last.get("feed") == key else None,
        "others": [{"name": _display(k), "url": sp(s), "me": s == me} for s, k in sl.items()],
    }
    return _watch(key, extra)


def _watch(key: str, extra: dict | None = None) -> str:
    token = podcast._token(key)
    eps = list(podcast._state["episodes"].get(key, []))
    return watchpage.render(_display(key), token, podcast.is_series(key), eps, _cover(key), time.time(), extra)


# ---------------------------------------------------------------- 🔐 login pelo Telegram (sem chave na URL)
# A página mostra um QR / botão "Entrar com o Telegram" → abre o bot com /start tv_<código> → a pessoa
# toca ✅ no bot → a página (que fica perguntando) recebe um cookie de sessão e vira a TV dela.
SESSION_DAYS = 180
LOGIN_TTL = 600
_pending: dict[str, dict] = {}   # código -> {"ts", "uid" (None até aprovar)}


def _sessions() -> dict:
    return _st().setdefault("sessions", {})


def session_uid(request) -> str | None:
    sid = request.cookies.get("tvs")
    sess = _sessions().get(sid) if sid else None
    if not sess or time.time() - sess["ts"] > SESSION_DAYS * 86400:
        return None
    if time.time() - sess.get("seen", 0) > 3600:  # renova "visto" de hora em hora (sem salvar toda hora)
        sess["seen"] = time.time()
        podcast._save()
    return sess["uid"]


def new_login(device: str = "", ip: str = "") -> str:
    now = time.time()
    for c in [c for c, p in _pending.items() if now - p["ts"] > LOGIN_TTL]:
        _pending.pop(c)
    code = secrets.token_urlsafe(9)
    _pending[code] = {"ts": now, "uid": None, "device": device, "ip": ip}
    return code


def pending_info(code: str) -> dict | None:
    p = _pending.get(code)
    return p if p and time.time() - p["ts"] <= LOGIN_TTL and not p["uid"] else None


async def on_start_login(update, context, code: str) -> None:
    """/start tv_<código>: confirma no bot antes de entrar (mostra qual aparelho tá pedindo)."""
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    p = pending_info(code)
    if not p:
        await update.message.reply_text("⌛ Esse código de entrada expirou. Recarrega a página da TV e tenta de novo.")
        return
    ip = p["ip"].rsplit(".", 1)[0] + ".x" if p["ip"].count(".") == 3 else p["ip"][:14]
    await update.message.reply_text(
        f"📺 Entrar na Superchoque TV?\n\nAparelho: {podcast._ua_name(p['device'])} · IP {ip}\n\n"
        "Só confirma se foi você que abriu a página agora.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ Entrar", callback_data=f"tvok:{code}"),
                                            InlineKeyboardButton("❌ Não fui eu", callback_data="tvno")]]))


async def on_login_button(update, context) -> None:
    q = update.callback_query
    if q.data == "tvno":
        await q.answer()
        await q.edit_message_text("❌ Entrada recusada.")
        return
    ok = approve_login(q.data.split(":", 1)[1], update.effective_user.id)
    await q.answer("✅ Pronto!" if ok else "Expirou, recarrega a página.")
    await q.edit_message_text("✅ Entrou! A página da TV já abre sozinha." if ok else
                              "⌛ Código expirado. Recarrega a página da TV e tenta de novo.")


async def cmd_tv(update, context) -> None:
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    uid = update.effective_user.id
    n = len(user_sessions(uid))
    rows = [[InlineKeyboardButton("🍿 Abrir a TV (já entra logado)", url=magic_link(uid))]]
    if n:
        rows.append([InlineKeyboardButton(f"🔌 Desconectar os {n} aparelho(s)", callback_data="tvout")])
    await update.message.reply_text(
        "🍿 Superchoque TV\n\n"
        "• Daqui do Telegram (iPad, celular): toca no botão embaixo, já abre logado. O botão vale 1 vez por "
        "15 min; depois disso o navegador fica lembrando de você.\n"
        f"• De qualquer navegador (PC, TV): {home_url().rstrip('/').replace('https://', '')} → Entrar com o "
        "Telegram (QR) → ✅ aqui.\n\n"
        f"📱 Aparelhos conectados: {n}",
        reply_markup=InlineKeyboardMarkup(rows), disable_web_page_preview=True)


async def on_logout_button(update, context) -> None:
    q = update.callback_query
    n = revoke_all(update.effective_user.id)
    await q.answer(f"🔌 {n} desconectado(s)")
    await q.edit_message_text(f"🔌 {n} aparelho(s) desconectado(s). Pra voltar, é só entrar de novo.")


def approve_login(code: str, uid) -> bool:
    p = _pending.get(code)
    if not p or time.time() - p["ts"] > LOGIN_TTL:
        return False
    p["uid"] = str(uid)
    return True


# 🔗 link mágico: o bot manda um link que já entra logado (vale 1 vez, por 15 min)
MAGIC_TTL = 900
_magic: dict[str, dict] = {}


def magic_link(uid, next_path: str = "/") -> str:
    now = time.time()
    for t in [t for t, m in _magic.items() if now - m["ts"] > MAGIC_TTL]:
        _magic.pop(t)
    tok = secrets.token_urlsafe(18)
    _magic[tok] = {"uid": str(uid), "ts": now, "next": next_path if next_path.startswith("/") else "/"}
    return f"{podcast.PUBLIC_URL}/entrar/{tok}"


def _new_session(uid: str, request) -> str:
    sid = secrets.token_urlsafe(24)
    _sessions()[sid] = {"uid": str(uid), "ts": time.time(), "seen": time.time(),
                        "ua": request.headers.get("User-Agent", "")[:120]}
    podcast._save()
    return sid


def _set_session(resp, sid: str) -> None:
    resp.set_cookie("tvs", sid, max_age=SESSION_DAYS * 86400, httponly=True, secure=True, samesite="Lax")


async def http_magic(request: web.Request) -> web.Response:
    m = _magic.pop(request.match_info["tok"], None)
    if not m or time.time() - m["ts"] > MAGIC_TTL:
        raise web.HTTPFound("/")  # expirou: cai na tela de entrar
    resp = web.HTTPFound(m["next"])
    _set_session(resp, _new_session(m["uid"], request))
    raise resp


def user_sessions(uid) -> list[tuple[str, dict]]:
    return sorted(((s, v) for s, v in _sessions().items() if v["uid"] == str(uid)), key=lambda kv: -kv[1]["ts"])


def revoke_all(uid) -> int:
    gone = [s for s, v in _sessions().items() if v["uid"] == str(uid)]
    for s in gone:
        _sessions().pop(s)
    podcast._save()
    return len(gone)


def _bot_username() -> str:
    app = getattr(podcast, "_tg_app", None)
    return getattr(getattr(app, "bot", None), "username", None) or "superherostaticbot"


def _qr_svg(text: str) -> str:
    try:
        import io

        import segno
        buf = io.BytesIO()
        segno.make(text, error="m").save(buf, kind="svg", scale=6, border=2, dark="#000", light="#fff",
                                         xmldecl=False, svgns=True)
        return buf.getvalue().decode()
    except Exception:
        return ""


_LOGIN = r"""<!DOCTYPE html><html lang=pt-br><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><meta name=robots content=noindex>
<meta name=theme-color content="#0b0b0f"><title>Superchoque TV</title><style>
:root{color-scheme:dark}body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:radial-gradient(circle at 50% 0,#3a0a0e,#0b0b0f 60%);color:#f2f2f5;font:16px/1.5 system-ui,-apple-system,sans-serif}
.box{text-align:center;padding:28px;max-width:420px}h1{color:#e50914;letter-spacing:1px;margin:0 0 6px}
p{color:#b9b9c6}.qr{background:#fff;border-radius:14px;padding:10px;display:inline-block;margin:14px 0}
.qr svg{display:block;width:220px;height:220px}
.btn{display:inline-block;background:#29a9eb;color:#fff;text-decoration:none;border-radius:10px;padding:13px 22px;font-weight:700}
small{color:#77778a}#ok{display:none;color:#6fdc8c;font-weight:700}</style></head><body><div class=box>
<h1>SUPERCHOQUE</h1><p>Entra com o Telegram pra ver as suas séries.</p>
<a class=btn href="__TG__">✈️ Entrar com o Telegram</a>
<div class=qr>__QR__</div>
<p><small>No PC ou na TV: aponta a câmera do celular pro código.<br>No bot, toca em ✅ Entrar.</small></p>
<p id=ok>✅ Pronto! Abrindo…</p></div>
<script>
const code="__CODE__";
setInterval(()=>fetch('/login/'+code).then(r=>{if(r.status===200){document.getElementById('ok').style.display='block';
location.replace('/'+location.search)}else if(r.status===410)location.reload()}).catch(()=>{}),2000);
</script></body></html>"""


def login_html(request=None) -> str:
    code = new_login(request.headers.get("User-Agent", "") if request else "",
                     podcast._client_ip(request) if request else "")
    tg = f"https://t.me/{_bot_username()}?start=tv_{code}"
    return (_LOGIN.replace("__TG__", escape(tg, True)).replace("__QR__", _qr_svg(tg))
            .replace("__CODE__", code))


async def http_root(request: web.Request) -> web.Response:
    uid = session_uid(request)
    if not uid:
        return _html(login_html(request))
    return _html(home_html(uid))


async def http_login_poll(request: web.Request) -> web.Response:
    code = request.match_info["code"]
    p = _pending.get(code)
    if not p or time.time() - p["ts"] > LOGIN_TTL:
        return web.Response(status=410)
    if not p["uid"]:
        return web.Response(status=202)
    _pending.pop(code)
    resp = web.json_response({"ok": True})
    _set_session(resp, _new_session(p["uid"], request))
    return resp


async def http_serie(request: web.Request) -> web.Response:
    uid = session_uid(request)
    if not uid:
        raise web.HTTPFound("/")
    key = slugs(uid).get(request.match_info["slug"])
    if not key:
        raise web.HTTPFound("/")
    return _html(series_html(uid, key, request.query.get("ep")))


async def http_logout(request: web.Request) -> web.Response:
    sid = request.cookies.get("tvs")
    if sid and _sessions().pop(sid, None):
        podcast._save()
    resp = web.HTTPFound("/")
    resp.del_cookie("tvs")
    raise resp


# ---------------------------------------------------------------- rotas

def _html(text: str, status: int = 200) -> web.Response:
    return web.Response(text=text, status=status, content_type="text/html",
                        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})


async def http_home(request: web.Request) -> web.Response:
    uid = _uid_by_home(request.match_info["home"])
    if not uid:
        raise web.HTTPNotFound()
    return _html(home_html(uid, f"/tv/{request.match_info['home']}"))


async def http_series(request: web.Request) -> web.Response:
    uid = _uid_by_home(request.match_info["home"])
    key = slugs(uid).get(request.match_info["slug"]) if uid else None
    if not key:
        raise web.HTTPNotFound()
    return _html(series_html(uid, key, request.query.get("ep"), f"/tv/{request.match_info['home']}"))


async def http_progress(request: web.Request) -> web.Response:
    uid = _uid_by_home(request.match_info["home"]) if "home" in request.match_info else session_uid(request)
    if not uid:
        raise web.HTTPNotFound()
    try:
        d = json.loads(await request.text())
        feed, ep = str(d["feed"]), str(d["ep"])
    except Exception:
        raise web.HTTPBadRequest()
    if feed not in podcast.user_feeds(uid) or not podcast.get_episode(feed, ep):
        raise web.HTTPForbidden()
    save_progress(uid, feed, ep, float(d.get("t") or 0), float(d.get("dur") or 0))
    return web.json_response({"ok": True})


async def http_public(request: web.Request) -> web.Response:
    key = public_slugs().get(request.match_info["slug"])
    if not key:
        raise web.HTTPNotFound()
    # mesma lotação/cookie da página de assistir normal
    return await podcast.http_watch(request, podcast._token(key))


def setup(app: web.Application) -> None:
    app.add_routes([
        web.get("/", http_root),
        web.get("/login/{code}", http_login_poll),
        web.get("/entrar/{tok}", http_magic),
        web.get("/serie/{slug}", http_serie),
        web.post("/p", http_progress),
        web.get("/sair", http_logout),
        web.get("/tv/{home}", http_home),
        web.get("/tv/{home}/{slug}", http_series),
        web.post("/tv/{home}/p", http_progress),
        web.get("/s/{slug}", http_public),
    ])


podcast.EXTRA_SETUP.append(setup)

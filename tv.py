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


def home_url(uid) -> str:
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
            return f"{home_url(uid)}/{s}"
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


def home_html(uid) -> str:
    tok = home_token(uid)
    sl = {k: s for s, k in slugs(uid).items()}
    parts = []
    cont = continue_list(uid)
    if cont:
        c = cont[0]
        e, key = c["ep"], c["feed"]
        title = _TAG.sub("", e["title"])
        se = f"T{e['season']}:E{e['episode']} · " if e.get("episode") and podcast.is_series(key) else ""
        url = f"/tv/{tok}/{sl.get(key, '')}?ep={e['id']}"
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
                    f"<a class=cw href='/tv/{tok}/{sl.get(key, '')}?ep={e['id']}'><div class=th "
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
        posters.append(f"<a class=po href='/tv/{tok}/{sl[key]}'><div class=img style=\"background-image:"
                       f"url('{escape(_cover(key), True)}')\">{tag}<span>{escape(_display(key))}</span></div>"
                       f"<small>{info}</small></a>")
    parts.append("<h3>Minhas séries e feeds</h3>"
                 + (f"<div class=grid>{''.join(posters)}</div>" if posters
                    else "<p class=empty>Nada ainda. Cria uma série no bot com /meusfeeds.</p>"))
    return _HOME.replace("__BODY__", "".join(parts))


def series_html(uid, key: str, start: str | None = None) -> str:
    tok = home_token(uid)
    sl = slugs(uid)
    me = next(s for s, k in sl.items() if k == key)
    prog = _prog(uid)
    eps_ids = {e["id"] for e in podcast._state["episodes"].get(key, [])}
    mine = [(p["ts"], i) for i, p in prog.items() if p.get("feed") == key and i in eps_ids]
    last = {"ep": max(mine)[1], "feed": key} if mine else {}
    extra = {
        "home": f"/tv/{tok}", "feed": key, "save": f"/tv/{tok}/p", "start": start,
        "prog": {i: p["t"] for i, p in prog.items() if i in eps_ids},
        "last": last.get("ep") if last.get("feed") == key else None,
        "others": [{"name": _display(k), "url": f"/tv/{tok}/{s}", "me": s == me} for s, k in sl.items()],
    }
    return _watch(key, extra)


def _watch(key: str, extra: dict | None = None) -> str:
    token = podcast._token(key)
    eps = list(podcast._state["episodes"].get(key, []))
    return watchpage.render(_display(key), token, podcast.is_series(key), eps, _cover(key), time.time(), extra)


# ---------------------------------------------------------------- rotas

def _html(text: str, status: int = 200) -> web.Response:
    return web.Response(text=text, status=status, content_type="text/html",
                        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})


async def http_home(request: web.Request) -> web.Response:
    uid = _uid_by_home(request.match_info["home"])
    if not uid:
        raise web.HTTPNotFound()
    return _html(home_html(uid))


async def http_series(request: web.Request) -> web.Response:
    uid = _uid_by_home(request.match_info["home"])
    key = slugs(uid).get(request.match_info["slug"]) if uid else None
    if not key:
        raise web.HTTPNotFound()
    return _html(series_html(uid, key, request.query.get("ep")))


async def http_progress(request: web.Request) -> web.Response:
    uid = _uid_by_home(request.match_info["home"])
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
        web.get("/tv/{home}", http_home),
        web.get("/tv/{home}/{slug}", http_series),
        web.post("/tv/{home}/p", http_progress),
        web.get("/s/{slug}", http_public),
    ])


podcast.EXTRA_SETUP.append(setup)

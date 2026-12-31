"""📡 Seguir canais do YouTube e feeds de podcast (RSS).

- Canal do YouTube: todo Shorts novo chega sozinho pra quem segue.
- Feed RSS (podcast, qualquer link .xml): avisa quando sai episódio novo, com botão pra pôr no seu feed.


Usa o RSS público do canal (não gasta cota de API) a cada 15 min e confere se cada vídeo novo é
Shorts (youtube.com/shorts/<id> responde 200; vídeo normal redireciona pro /watch)."""
import asyncio
import json
import logging
import re
import xml.etree.ElementTree as ET

import aiohttp
import yt_dlp
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

import jobq
from config import DATA_DIR
from users import can, is_allowed, quota_block

log = logging.getLogger("x-video-bot.follows")

FILE = DATA_DIR / "follows.json"
POLL_SECONDS = 15 * 60
MAX_PER_USER = 30
SEEN_KEEP = 300
UA = {"User-Agent": "Mozilla/5.0 (compatible; superchoquebot/1.0)"}
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}

# channel_id -> {"title": str, "followers": [uid], "seen": [video_id]}
_follows: dict[str, dict] = {}
_loaded = False


def _load() -> None:
    global _follows, _loaded
    try:
        _follows = json.loads(FILE.read_text())
    except (FileNotFoundError, ValueError):
        _follows = {}
    _loaded = True


def _save() -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(_follows, ensure_ascii=False))
    tmp.replace(FILE)


def _all() -> dict[str, dict]:
    if not _loaded:
        _load()
    return _follows


def is_rss_ref(ref: str) -> bool:
    """Link que não é do YouTube = feed RSS/Atom (podcast, blog…)."""
    return ref.startswith("http") and not re.search(r"(youtube\.com|youtu\.be)/", ref)


def _rss_id(url: str) -> str:
    import hashlib
    return "rss:" + hashlib.sha1(url.encode()).hexdigest()[:10]


def parse_feed(xml: str) -> tuple[str, list[dict]]:
    """(título do feed, [{id, title, link, enclosure, mime}] do mais novo pro mais velho). RSS 2.0 ou Atom."""
    root = ET.fromstring(xml)
    items = []
    if root.tag.endswith("rss") or root.find("channel") is not None:
        ch = root.find("channel")
        title = (ch.findtext("title") or "").strip()
        for it in ch.findall("item"):
            enc = it.find("enclosure")
            enc_url = enc.get("url") if enc is not None else ""
            link = (it.findtext("link") or "").strip()
            gid = (it.findtext("guid") or "").strip() or enc_url or link or (it.findtext("title") or "")
            items.append({"id": gid, "title": (it.findtext("title") or "Episódio novo").strip(), "link": link,
                          "enclosure": enc_url, "mime": enc.get("type", "") if enc is not None else ""})
    else:
        title = (root.findtext("a:title", default="", namespaces=NS) or "").strip()
        for e in root.findall("a:entry", NS):
            link_el = e.find("a:link", NS)
            enc = next((lk for lk in e.findall("a:link", NS) if lk.get("rel") == "enclosure"), None)
            items.append({"id": e.findtext("a:id", default="", namespaces=NS),
                          "title": e.findtext("a:title", default="Novo", namespaces=NS).strip(),
                          "link": link_el.get("href", "") if link_el is not None else "",
                          "enclosure": enc.get("href", "") if enc is not None else "",
                          "mime": enc.get("type", "") if enc is not None else ""})
    return title or "Feed", items


async def fetch_feed(session: aiohttp.ClientSession, url: str) -> tuple[str, list[dict]]:
    async with session.get(url, headers=UA) as r:
        r.raise_for_status()
        return parse_feed(await r.text())


def following(uid: int) -> list[tuple[str, str]]:
    return [(cid, c["title"]) for cid, c in _all().items() if uid in c.get("followers", [])]


# ---------------------------------------------------------------- resolver canal

def _channel_url(ref: str) -> str:
    ref = ref.strip()
    if ref.startswith("@"):
        return f"https://www.youtube.com/{ref}"
    if re.fullmatch(r"UC[\w-]{22}", ref):
        return f"https://www.youtube.com/channel/{ref}"
    if not ref.startswith("http"):
        return f"https://www.youtube.com/@{ref}"
    return ref


def resolve_channel(ref: str) -> tuple[str, str]:
    """(channel_id, nome) a partir de @handle, link do canal, link de um vídeo/Shorts ou UC…"""
    opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "playlist_items": "0",
            "js_runtimes": {"node": {}}}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(_channel_url(ref), download=False) or {}
    cid = info.get("channel_id") or (info.get("id") if str(info.get("id", "")).startswith("UC") else None)
    if not cid:
        raise ValueError("não achei esse canal")
    return cid, info.get("channel") or info.get("uploader") or info.get("title") or cid


# ---------------------------------------------------------------- RSS + checagem de Shorts

def parse_rss(xml: str) -> list[tuple[str, str]]:
    """[(video_id, título)] do mais novo pro mais velho."""
    root = ET.fromstring(xml)
    out = []
    for e in root.findall("a:entry", NS):
        vid = e.findtext("yt:videoId", default="", namespaces=NS)
        title = e.findtext("a:title", default="", namespaces=NS)
        if vid:
            out.append((vid, title))
    return out


async def fetch_rss(session: aiohttp.ClientSession, cid: str) -> list[tuple[str, str]]:
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}"
    async with session.get(url, headers=UA) as r:
        r.raise_for_status()
        return parse_rss(await r.text())


async def is_short(session: aiohttp.ClientSession, vid: str) -> bool:
    async with session.head(f"https://www.youtube.com/shorts/{vid}", headers=UA, allow_redirects=False) as r:
        return r.status == 200


# ---------------------------------------------------------------- comandos

def _btn(t, d):
    return InlineKeyboardButton(t, callback_data=d)


async def cmd_follow(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    if not context.args:
        await update.message.reply_text(
            "📡 Usa assim:\n• /seguir @canal (YouTube): todo Shorts novo chega aqui\n"
            "• /seguir <link do RSS>: te aviso quando sair episódio novo do podcast\n"
            "(ou só cola o link do RSS aqui). Lista: /seguindo")
        return
    if len(following(uid)) >= MAX_PER_USER:
        await update.message.reply_text(f"📡 Limite de {MAX_PER_USER} canais. Para de seguir algum em /seguindo.")
        return
    if is_rss_ref(context.args[0]):
        await _follow_rss(update, context.args[0])
        return
    if not can(uid, "yt"):
        await update.message.reply_text("🔒 Sem permissão pra YouTube Shorts.")
        return
    msg = await update.message.reply_text("📡 Procurando o canal…")
    try:
        cid, title = await asyncio.to_thread(resolve_channel, context.args[0])
    except Exception as e:
        log.warning("não resolvi canal %s: %s", context.args[0], e)
        await msg.edit_text("❌ Não achei esse canal. Tenta com o @ dele ou o link de um Shorts do canal.")
        return
    ch = _all().setdefault(cid, {"title": title, "followers": [], "seen": []})
    ch["title"] = title
    if uid in ch["followers"]:
        await msg.edit_text(f"📡 Você já segue {title}.")
        return
    ch["followers"].append(uid)
    if not ch["seen"]:  # 1ª vez: marca o que já existe como visto, pra não chegar uma enxurrada
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
                ch["seen"] = [v for v, _ in await fetch_rss(s, cid)]
        except Exception:
            log.warning("RSS inicial falhou pra %s", cid)
    _save()
    await msg.edit_text(f"📡 Seguindo {title}! Os próximos Shorts chegam aqui sozinhos.")


async def _follow_rss(update: Update, url: str) -> None:
    await follow_rss(update.get_bot(), update.effective_user.id, update.effective_chat.id, url)


async def follow_rss(bot, uid: int, chat_id: int, url: str) -> None:
    if not can(uid, "audio"):
        await bot.send_message(chat_id, "🔒 Sem permissão de feed/podcast.")
        return
    msg = await bot.send_message(chat_id, "📡 Lendo o feed…")
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
            title, items = await fetch_feed(s, url)
    except Exception as e:
        log.warning("feed RSS inválido %s: %s", url[:60], e)
        await msg.edit_text("❌ Não consegui ler esse feed. Confere se o link é de um RSS (.xml) e abre no navegador.")
        return
    fid = _rss_id(url)
    ch = _all().setdefault(fid, {"kind": "rss", "url": url, "title": title, "followers": [], "seen": []})
    ch["title"] = title
    if uid in ch["followers"]:
        await msg.edit_text(f"📡 Você já segue “{title}”.")
        return
    ch["followers"].append(uid)
    if not ch["seen"]:  # o que já existe conta como visto (sem enxurrada)
        ch["seen"] = [i["id"] for i in items]
    _save()
    last = items[0]["title"] if items else "—"
    await msg.edit_text(f"📡 Seguindo “{title}” ({len(items)} episódio(s); último: {last[:80]}).\n"
                        "Quando sair episódio novo eu te aviso aqui (checo a cada 15 min). Lista: /seguindo")


def following_page(uid: int):
    items = following(uid)
    rows = [[_btn(("🎧 " if cid.startswith("rss:") else "📺 ") + t[:40], "noop_user"), _btn("❌ Parar", f"un:{cid}")]
            for cid, t in items]
    text = (f"📡 Você segue {len(items)} canal(is)/feed(s). Novidades chegam sozinhas (checo a cada 15 min)."
            if items else "📡 Você não segue nada. Usa /seguir @canal ou /seguir <link do RSS>")
    return text, InlineKeyboardMarkup(rows)


async def cmd_following(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text, kb = following_page(update.effective_user.id)
    await update.message.reply_text(text, reply_markup=kb)


async def unfollow_button(q, uid: int, cid: str) -> None:
    ch = _all().get(cid)
    if ch and uid in ch["followers"]:
        ch["followers"].remove(uid)
        if not ch["followers"]:
            _all().pop(cid, None)
        _save()
    await q.answer("Parou de seguir")
    text, kb = following_page(uid)
    try:
        await q.edit_message_text(text, reply_markup=kb)
    except Exception:
        pass


# ---------------------------------------------------------------- loop

async def check_once(bot, session: aiohttp.ClientSession) -> int:
    """Uma rodada: acha Shorts novos e manda pra quem segue. Devolve quantos envios fez."""
    import breaker
    sent = 0
    if breaker.is_paused():
        return 0
    for cid, ch in list(_all().items()):
        if ch.get("kind") == "rss":
            sent += await _check_rss(bot, session, cid, ch)
            continue
        try:
            entries = await fetch_rss(session, cid)
        except Exception as e:
            log.warning("RSS falhou pra %s: %s", ch.get("title"), e)
            continue
        seen = set(ch.get("seen", []))
        new = [(v, t) for v, t in entries if v not in seen]
        for vid, title in reversed(new):  # do mais velho pro mais novo
            ch.setdefault("seen", []).append(vid)
            try:
                short = await is_short(session, vid)
            except Exception:
                short = False
            if not short:
                continue
            url = f"https://www.youtube.com/shorts/{vid}"
            for uid in list(ch.get("followers", [])):
                if not (is_allowed(uid) and can(uid, "yt")) or quota_block(uid):
                    continue
                try:
                    await bot.send_message(uid, f"📡 Shorts novo de {ch['title']}: {title}",
                                           disable_notification=True)
                    await jobq.run("video", bot, {"chat_id": uid, "user_id": uid, "url": url, "source": "yt",
                                                  "quality": "1080", "reply_to": None, "status_id": None})
                    sent += 1
                except Exception:
                    log.exception("falha ao mandar Shorts seguido pra %s", uid)
        ch["seen"] = ch.get("seen", [])[-SEEN_KEEP:]
    _save()
    return sent


async def _check_rss(bot, session, fid: str, ch: dict) -> int:
    try:
        title, items = await fetch_feed(session, ch["url"])
    except Exception as e:
        log.warning("RSS falhou pra %s: %s", ch.get("title"), e)
        return 0
    ch["title"] = title or ch.get("title", "Feed")
    seen = set(ch.get("seen", []))
    new = [i for i in items if i["id"] and i["id"] not in seen]
    sent = 0
    for it in reversed(new):  # do mais velho pro mais novo
        ch.setdefault("seen", []).append(it["id"])
        ch.setdefault("recent", {})[_short(it["id"])] = it
        rows = []
        if it.get("enclosure"):
            rows.append([_btn("🎧 Pôr no meu feed", f"rf:{fid[4:]}:{_short(it['id'])}")])
        if it.get("link"):
            rows.append([InlineKeyboardButton("🔗 Abrir", url=it["link"])])
        for uid in list(ch.get("followers", [])):
            if not (is_allowed(uid) and can(uid, "audio")):
                continue
            try:
                await bot.send_message(uid, f"🆕 Episódio novo em “{ch['title']}”:\n\n{it['title']}",
                                       reply_markup=InlineKeyboardMarkup(rows) if rows else None)
                sent += 1
            except Exception:
                log.exception("falha ao avisar episódio novo pra %s", uid)
    ch["seen"] = ch.get("seen", [])[-SEEN_KEEP:]
    rec = ch.get("recent", {})
    for k in list(rec)[:-50]:
        rec.pop(k)
    return sent


def _short(gid: str) -> str:
    import hashlib
    return hashlib.sha1(gid.encode()).hexdigest()[:10]


async def to_feed_button(q, context, uid: int, fid: str, iid: str) -> None:
    """🎧 Pôr no meu feed: baixa o áudio do episódio e põe no feed ativo (ou no principal)."""
    ch = _all().get("rss:" + fid)
    it = (ch or {}).get("recent", {}).get(iid)
    if not it or not it.get("enclosure"):
        await q.answer("Esse episódio não tá mais disponível aqui.", show_alert=True)
        return
    blocked = quota_block(uid)
    if blocked:
        await q.answer(blocked, show_alert=True)
        return
    await q.answer("🎧 Baixando…")
    await import_audio(context.bot, uid, it["enclosure"], it["title"], it.get("mime"), "rss:" + iid)


async def import_audio(bot, uid: int, url: str, title: str, mime: str | None, unique: str, key: str | None = None) -> None:
    """Baixa um áudio (link direto) com barra de progresso e põe no feed `key` (padrão: o ativo, ou o
    principal se o ativo for série)."""
    import shutil
    import tempfile
    from pathlib import Path

    import downloader
    import podcast
    from progress import Progress
    msg = await bot.send_message(uid, f"🎧 Baixando “{title[:60]}”…")

    async def edit(t, **kw):
        try:
            await msg.edit_text(t, **kw)
        except Exception:
            pass
    workdir = Path(tempfile.mkdtemp(prefix="pod_"))
    try:
        path = url.split("?")[0]
        ext = "mp3" if "mpeg" in (mime or "") or path.endswith(".mp3") else (path.rsplit(".", 1)[-1][:4] or "mp3")
        src = workdir / f"ep.{ext}"
        async with Progress(edit, title=f"🎧 {title[:60]}") as pr:
            pr.set("⏬ Baixando o episódio…", 0.0)
            await asyncio.to_thread(downloader._http_download, url, src, pr.cb("⏬ Baixando o episódio…"))
        if key is None:
            key = podcast.active_feed(uid)
            if podcast.is_series(key):
                key = str(uid)
        text = await podcast.ingest(key, src, workdir, ext, mime or "audio/mpeg", title, edit, unique=unique)
        await edit(text, disable_web_page_preview=True)
    except Exception:
        log.exception("falha ao baixar áudio pro feed")
        await edit("❌ Não consegui baixar esse episódio.")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def follow_loop(app) -> None:
    await asyncio.sleep(60)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
        while True:
            try:
                n = await check_once(app.bot, session)
                if n:
                    log.info("📡 %d Shorts enviados de canais seguidos", n)
            except Exception:
                log.exception("erro no loop de canais seguidos")
            await asyncio.sleep(POLL_SECONDS)

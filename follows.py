"""📡 Seguir canais do YouTube: todo Shorts novo do canal chega sozinho pra quem segue.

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
            "📡 Usa assim: /seguir @canal (ou o link do canal, ou de qualquer Shorts dele).\n"
            "Todo Shorts novo do canal chega aqui sozinho. Lista: /seguindo")
        return
    if len(following(uid)) >= MAX_PER_USER:
        await update.message.reply_text(f"📡 Limite de {MAX_PER_USER} canais. Para de seguir algum em /seguindo.")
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


def following_page(uid: int):
    items = following(uid)
    rows = [[_btn(f"📺 {t[:40]}", "noop_user"), _btn("❌ Parar", f"un:{cid}")] for cid, t in items]
    text = (f"📡 Você segue {len(items)} canal(is). Shorts novos chegam sozinhos (checo a cada 15 min)."
            if items else "📡 Você não segue nenhum canal. Usa /seguir @canal")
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

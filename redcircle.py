"""🎧 Links do RedCircle (podcasts/mixes): baixar o episódio pra um feed/playlist ou seguir o show.

- redcircle.com/shows/<show>/episodes/<ep> → card do episódio com:
  🎧 Pôr numa playlist (escolhe um dos seus feeds ou cria uma playlist nova) · 📡 Seguir o show
- redcircle.com/shows/<show> → seguir o show (aviso de episódio novo, com botão pra pôr no feed).
O áudio vem direto de audio*.redcircle.com/episodes/<ep>/stream.mp3; o título sai do RSS do show
(feeds.redcircle.com/<show>). Cada "playlist" é um feed de podcast seu (/meusfeeds), com link próprio.
"""
import re
import urllib.request

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

import podcast

LINK = re.compile(r"https?://(?:www\.)?redcircle\.com/shows/([0-9a-f-]{36})(?:/episodes/([0-9a-f-]{36}))?", re.I)
_items: dict[str, dict] = {}   # id curto -> {show, ep, title, audio}


def find(text: str):
    m = LINK.search(text or "")
    return (m.group(1), m.group(2)) if m else None


def rss_url(show: str) -> str:
    return f"https://feeds.redcircle.com/{show}"


def audio_url(ep: str) -> str:
    return f"https://audio4.redcircle.com/episodes/{ep}/stream.mp3"


def episode_info(show: str, ep: str) -> dict:
    """Título do show e do episódio pelo RSS (o id do episódio aparece no link do áudio)."""
    import follows
    try:
        req = urllib.request.Request(rss_url(show), headers=follows.UA)
        with urllib.request.urlopen(req, timeout=30) as r:
            show_title, items = follows.parse_feed(r.read().decode("utf-8", "replace"))
    except Exception:
        return {"show_title": "Podcast", "title": "Episódio", "audio": audio_url(ep)}
    it = next((i for i in items if ep in (i.get("enclosure") or "") or ep in (i.get("link") or "")
               or ep == i.get("id")), None)
    return {"show_title": show_title, "title": (it or {}).get("title") or "Episódio",
            "audio": (it or {}).get("enclosure") or audio_url(ep)}


def _btn(t, d):
    return InlineKeyboardButton(t, callback_data=d)


async def handle(update, context, show: str, ep: str | None) -> None:
    import asyncio
    import follows
    msg = update.message
    if not ep:
        await follows.follow_rss(context.bot, update.effective_user.id, msg.chat_id, rss_url(show))
        return
    info = await asyncio.to_thread(episode_info, show, ep)
    sid = ep[:8]
    _items[sid] = {"show": show, "ep": ep, **info}
    await msg.reply_text(
        f"🎧 {info['title']}\n📻 {info['show_title']}",
        reply_markup=InlineKeyboardMarkup([[_btn("🎧 Pôr numa playlist", f"rc:f:{sid}")],
                                           [_btn("📡 Seguir o show (aviso de episódio novo)", f"rc:s:{sid}")]]))


def playlists_kb(uid: int, sid: str) -> InlineKeyboardMarkup:
    rows = []
    for i, k in enumerate(podcast.user_feeds(uid)):
        if podcast.is_series(k):
            continue  # série é de vídeo
        name = podcast.feed_name(k) if "." in k else "Feed principal"
        rows.append([_btn(f"🎧 {name} · {len(podcast.list_episodes(k))} ep"[:60], f"rc:p:{sid}:{i}")])
    rows.append([_btn("➕ Nova playlist", f"rc:n:{sid}")])
    return InlineKeyboardMarkup(rows)


async def on_button(update, context, data: str) -> None:
    import follows
    q = update.callback_query
    uid = update.effective_user.id
    parts = data.split(":")
    act, sid = parts[1], parts[2]
    it = _items.get(sid)
    if not it:
        await q.answer("Expirou: manda o link de novo.", show_alert=True)
        return
    if act == "f":
        await q.answer()
        await q.edit_message_reply_markup(playlists_kb(uid, sid))
    elif act == "s":
        await q.answer()
        await follows.follow_rss(context.bot, uid, q.message.chat_id, rss_url(it["show"]))
    elif act == "n":
        context.user_data["feed_name"] = "podcast"
        context.user_data["after_feed"] = sid
        await q.answer()
        await q.message.reply_text("🎧 Nome da playlist nova? (ou “cancelar”)")
    elif act == "p":
        feeds = podcast.user_feeds(uid)
        idx = int(parts[3])
        if idx >= len(feeds) or podcast.is_series(feeds[idx]):
            await q.answer("Playlist não encontrada.", show_alert=True)
            return
        await q.answer("🎧 Baixando…")
        await follows.import_audio(context.bot, uid, it["audio"], it["title"], "audio/mpeg", f"rc:{it['ep']}",
                                   key=feeds[idx])


async def after_feed_created(context, uid: int, key: str) -> None:
    """Criou a playlist pelo botão ➕: já põe o episódio nela."""
    import follows
    sid = context.user_data.pop("after_feed", None) if context.user_data is not None else None
    it = _items.get(sid) if sid else None
    if it:
        await follows.import_audio(context.bot, uid, it["audio"], it["title"], "audio/mpeg", f"rc:{it['ep']}", key=key)

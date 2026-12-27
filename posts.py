"""📝 Posts do X sem vídeo (só texto e/ou fotos): o bot mostra o post e guarda pra disparar depois.

Fluxo: link de tweet sem vídeo → o bot manda o post (fotos + texto + @autor + link) com os botões
⭐ Mandar pro favorito · 📤 Mandar em outro chat · 🔖 Guardar. Os guardados ficam em /salvos junto
com os vídeos e dá pra disparar de lá depois. As fotos ficam no Telegram (file_id): não ocupam disco.
"""
import json
import logging
import os
import re
from pathlib import Path

from telegram import InputMediaPhoto

log = logging.getLogger("x-video-bot.posts")

FILE = Path(os.environ.get("DATA_DIR", "/data")) / "posts.json"
MAX = 2000
_posts: dict[str, dict] = {}


def _load() -> None:
    global _posts
    try:
        _posts = json.loads(FILE.read_text())
    except (FileNotFoundError, ValueError):
        _posts = {}


def _save() -> None:
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_posts, ensure_ascii=False))
        tmp.replace(FILE)
    except OSError:
        log.exception("falha ao salvar posts")


def get(lid: str) -> dict | None:
    return _posts.get(lid)


def by_url(url: str) -> dict | None:
    return next((p for p in _posts.values() if p.get("url") == url), None)


def put(lid: str, post: dict) -> None:
    _posts.pop(lid, None)
    _posts[lid] = post
    while len(_posts) > MAX:
        _posts.pop(next(iter(_posts)))
    _save()


def fetch(url: str) -> dict | None:
    """Texto, autor e fotos do post (fxtwitter, depois vxtwitter). None se não achar."""
    import downloader
    m = re.search(r"/status/(\d+)", url)
    if not m:
        return None
    sid = m.group(1)
    try:
        t = downloader._http_json(f"https://api.fxtwitter.com/status/{sid}").get("tweet") or {}
        if t:
            media = t.get("media") or {}
            return {"text": t.get("text", ""), "author": (t.get("author") or {}).get("screen_name", ""),
                    "name": (t.get("author") or {}).get("name", ""), "url": url,
                    "photos": [p["url"] for p in media.get("photos", []) if p.get("url")][:10],
                    "has_video": bool(media.get("videos"))}
    except Exception:
        log.info("fxtwitter falhou pra %s", url)
    try:
        t = downloader._http_json(f"https://api.vxtwitter.com/Twitter/status/{sid}")
        ms = t.get("media_extended", [])
        return {"text": t.get("text", ""), "author": t.get("user_screen_name", ""), "name": t.get("user_name", ""),
                "url": url, "photos": [x["url"] for x in ms if x.get("type") == "image" and x.get("url")][:10],
                "has_video": any(x.get("type") in ("video", "gif") for x in ms)}
    except Exception:
        log.info("vxtwitter falhou pra %s", url)
    return None


def caption(post: dict, sender: str | None = None) -> str:
    who = f"— {post['name']} (@{post['author']})" if post.get("name") else (f"— @{post['author']}" if post.get("author") else "")
    parts = [post.get("text", "").strip(), who, post.get("url", "")]
    if sender:
        parts.append(f"enviado por {sender}")
    return "\n\n".join(p for p in parts if p)[:1024 if post.get("photos") else 4096]


def title(post: dict) -> str:
    t = (post.get("text") or "").strip().split("\n")[0]
    return ("📝 " + (t[:60] or f"Post de @{post.get('author', '?')}"))


async def send(bot, chat_id: int, post: dict, kb=None, sender: str | None = None, reply_to: int | None = None):
    """Manda o post. Com várias fotos: álbum + mensagem com os botões. Devolve as mensagens."""
    cap = caption(post, sender)
    photos = post.get("ids") or post.get("photos") or []
    if not photos:
        return [await bot.send_message(chat_id, cap, reply_markup=kb, reply_to_message_id=reply_to,
                                       disable_web_page_preview=True)]
    if len(photos) == 1:
        return [await bot.send_photo(chat_id, photos[0], caption=cap, reply_markup=kb, reply_to_message_id=reply_to)]
    msgs = list(await bot.send_media_group(chat_id, [InputMediaPhoto(p, caption=cap if i == 0 else None)
                                                     for i, p in enumerate(photos)], reply_to_message_id=reply_to))
    if kb:
        msgs.append(await bot.send_message(chat_id, f"👆 {title(post)}", reply_markup=kb))
    return msgs


def remember_ids(lid: str, post: dict, msgs) -> None:
    """Guarda os file_id das fotos já mandadas (reenvio e disparo sem baixar de novo)."""
    ids = [m.photo[-1].file_id for m in msgs if getattr(m, "photo", None)]
    if ids:
        post["ids"] = ids
    put(lid, post)


_load()

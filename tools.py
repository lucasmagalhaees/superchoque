"""Ferramentas em cima dos vídeos: ✂️ cortar trecho, 🎞️ GIF, 🖼️ sticker, 🔍 buscar e 🔖 salvos."""
import asyncio
import logging
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

import downloader
import jobq
import stats
from config import MAX_BYTES
from users import PREFS, _save, get_pref

log = logging.getLogger("x-video-bot.tools")

MAX_CUT_SECONDS = 600     # corte máximo: 10 min
GIF_SECONDS = 15
STICKER_SECONDS = 3
STICKER_MAX_BYTES = 256 * 1024
SAVED_MAX = 200


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text, callback_data=data)


def _kb(rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(rows)


# ---------------------------------------------------------------- tempo "0:10-0:25"

_T = r"(\d{1,2}:\d{1,2}:\d{1,2}(?:[.,]\d+)?|\d{1,3}:\d{1,2}(?:[.,]\d+)?|\d{1,5}(?:[.,]\d+)?)"
RANGE_RE = re.compile(rf"^\s*{_T}\s*(?:-|–|—|a|até)\s*{_T}\s*$", re.IGNORECASE)


def parse_time(t: str) -> float:
    t = t.replace(",", ".")
    parts = [float(p) for p in t.split(":")]
    secs = 0.0
    for p in parts:
        secs = secs * 60 + p
    return secs


def parse_range(text: str) -> tuple[float, float] | None:
    m = RANGE_RE.match(text or "")
    if not m:
        return None
    a, b = parse_time(m.group(1)), parse_time(m.group(2))
    if b <= a:
        return None
    return a, b


def fmt_time(s: float) -> str:
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


# ---------------------------------------------------------------- ffmpeg

def cut_video(src: Path, out: Path, start: float, end: float, cb=None) -> Path:
    from progress import ffmpeg_run
    ffmpeg_run(
        ["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{end - start:.3f}",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "128k",
         "-movflags", "+faststart", str(out)], end - start, cb)
    return out


def make_gif(src: Path, out: Path) -> Path:
    """'GIF' do Telegram = MP4 sem som (fica leve e toca em loop)."""
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-t", str(GIF_SECONDS), "-an",
         "-vf", "fps=20,scale='min(480,iw)':-2", "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
         "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)],
        check=True, capture_output=True)
    return out


def make_sticker(src: Path, out: Path) -> Path:
    """Sticker de vídeo: WEBM VP9, até 3 s, 512 px, sem som, até 256 KB."""
    for bitrate in ("600k", "400k", "250k", "150k"):
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-t", str(STICKER_SECONDS), "-an",
             "-vf", "scale=512:512:force_original_aspect_ratio=decrease,fps=30",
             "-c:v", "libvpx-vp9", "-b:v", bitrate, "-pix_fmt", "yuva420p", str(out)],
            check=True, capture_output=True)
        if out.stat().st_size <= STICKER_MAX_BYTES:
            return out
    raise ValueError("não coube no limite de 256 KB do sticker")


async def _fetch_video(bot, file_id: str, dest: Path) -> Path:
    f = await bot.get_file(file_id, read_timeout=300)
    await f.download_to_drive(dest, read_timeout=600)
    return dest


def _video_file_id(msg) -> str | None:
    if not msg:
        return None
    if msg.video:
        return msg.video.file_id
    if msg.animation:
        return msg.animation.file_id
    if msg.document and (msg.document.mime_type or "").startswith("video/"):
        return msg.document.file_id
    if msg.video_note:
        return msg.video_note.file_id
    return None


# ---------------------------------------------------------------- ✂️ cortar

async def maybe_cut(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Resposta a um vídeo com "0:10-0:25" = corta. True se tratou a mensagem."""
    msg = update.message
    rng = parse_range(msg.text or "")
    fid = _video_file_id(msg.reply_to_message)
    if not rng or not fid:
        return False
    start, end = rng
    if end - start > MAX_CUT_SECONDS:
        await msg.reply_text(f"✂️ O corte pode ter no máximo {MAX_CUT_SECONDS // 60} min.")
        return True
    status = await msg.reply_text(f"✂️ Cortando {fmt_time(start)}–{fmt_time(end)}…")
    await jobq.run("cut", context.bot, {
        "chat_id": msg.chat_id, "user_id": update.effective_user.id, "file_id": fid,
        "start": start, "end": end, "reply_to": msg.message_id, "status_id": status.message_id})
    return True


async def _job_cut(bot, p: dict, resumed: bool) -> None:
    async def edit(t):
        try:
            await bot.edit_message_text(t, chat_id=p["chat_id"], message_id=p["status_id"])
        except Exception:
            pass
    workdir = Path(tempfile.mkdtemp(prefix="cut_"))
    try:
        src = await _fetch_video(bot, p["file_id"], workdir / "in.mp4")
        dur = downloader.video_meta(src).get("duration") or 0
        if dur and p["start"] >= dur:
            await edit(f"✂️ O vídeo só tem {fmt_time(dur)}.")
            return
        from progress import Progress
        async with Progress(edit) as pr:
            st = f"✂️ Cortando {fmt_time(p['start'])}–{fmt_time(min(p['end'], dur or p['end']))}…"
            pr.set(st, 0.0)
            out = await asyncio.to_thread(cut_video, src, workdir / "corte.mp4", p["start"],
                                          min(p["end"], dur or p["end"]), pr.cb(st))
        if out.stat().st_size > MAX_BYTES:
            await edit("✂️ O corte ficou grande demais pro Telegram. Tenta um trecho menor.")
            return
        meta = await asyncio.to_thread(downloader.video_meta, out)
        thumb = await asyncio.to_thread(downloader.make_thumb, out)
        cap = f"✂️ {fmt_time(p['start'])}–{fmt_time(min(p['end'], dur or p['end']))}"
        with out.open("rb") as fh:
            kw = dict(caption=cap, supports_streaming=True, reply_to_message_id=p.get("reply_to"),
                      read_timeout=300, write_timeout=600, **meta)
            if thumb:
                with thumb.open("rb") as th:
                    await bot.send_video(p["chat_id"], video=fh, thumbnail=th, **kw)
            else:
                await bot.send_video(p["chat_id"], video=fh, **kw)
        stats.record(p["user_id"], "cut", out.stat().st_size)
        try:
            await bot.delete_message(p["chat_id"], p["status_id"])
        except Exception:
            pass
    except Exception:
        log.exception("falha no corte")
        await edit("❌ Não consegui cortar esse vídeo.")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------------- 🎞️ GIF / 🖼️ sticker

async def _job_convert(bot, p: dict, resumed: bool) -> None:
    kind = p["kind"]  # "gif" | "sticker"
    workdir = Path(tempfile.mkdtemp(prefix="conv_"))
    try:
        src = await _fetch_video(bot, p["file_id"], workdir / "in.mp4")
        if kind == "gif":
            out = await asyncio.to_thread(make_gif, src, workdir / "gif.mp4")
            dur = downloader.video_meta(src).get("duration") or 0
            cap = (f"🎞️ primeiros {GIF_SECONDS}s. Pra outro trecho: responde o vídeo com 0:10-0:20 e faz o GIF do corte."
                   if dur > GIF_SECONDS else None)
            with out.open("rb") as fh:
                await bot.send_animation(p["chat_id"], animation=fh, caption=cap,
                                         reply_to_message_id=p.get("reply_to"))
        else:
            out = await asyncio.to_thread(make_sticker, src, workdir / "sticker.webm")
            with out.open("rb") as fh:
                await bot.send_sticker(p["chat_id"], sticker=fh, reply_to_message_id=p.get("reply_to"))
        stats.record(p["user_id"], kind, out.stat().st_size)
    except Exception:
        log.exception("falha ao converter (%s)", kind)
        await bot.send_message(p["chat_id"], f"❌ Não consegui fazer o {'GIF' if kind == 'gif' else 'sticker'}.")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def convert_button(q, context, uid: int, kind: str) -> None:
    fid = _video_file_id(q.message)
    if not fid:
        await q.answer("Não achei o vídeo dessa mensagem.", show_alert=True)
        return
    await q.answer("🎞️ Fazendo o GIF…" if kind == "gif" else "🖼️ Fazendo o sticker…")
    await jobq.run("convert", context.bot, {"kind": kind, "chat_id": q.message.chat_id, "user_id": uid,
                                            "file_id": fid, "reply_to": q.message.message_id})


# ---------------------------------------------------------------- 🔖 salvos

def saved_list(uid: int) -> list[dict]:
    return get_pref(uid, "saved", []) or []


def toggle_saved(uid: int, lid: str, title: str) -> bool:
    items = saved_list(uid)
    if any(i["lid"] == lid for i in items):
        items = [i for i in items if i["lid"] != lid]
        on = False
    else:
        items.append({"lid": lid, "title": (title or "vídeo")[:60], "ts": time.time()})
        items = items[-SAVED_MAX:]
        on = True
    PREFS.setdefault(str(uid), {})["saved"] = items
    _save()
    return on


def saved_page(uid: int, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    items = list(reversed(saved_list(uid)))
    per = 8
    pages = max(1, (len(items) + per - 1) // per)
    page = max(0, min(page, pages - 1))
    rows = [[_btn(f"▶️ {i['title']}", f"rs:{i['lid']}"), _btn("🗑️", f"sr:{i['lid']}:{page}")]
            for i in items[page * per:(page + 1) * per]]
    nav = []
    if page > 0:
        nav.append(_btn("◀️", f"sp:{page - 1}"))
    if pages > 1:
        nav.append(_btn(f"{page + 1}/{pages}", "noop_user"))
    if page < pages - 1:
        nav.append(_btn("▶️", f"sp:{page + 1}"))
    if nav:
        rows.append(nav)
    text = (f"🔖 Seus salvos ({len(items)})\n\nToca pra receber de novo (com o botão ⭐ pra disparar no grupo)."
            if items else "🔖 Nada salvo ainda. Toca em 🔖 Salvar embaixo de um vídeo ou post.")
    return text, _kb(rows)


async def cmd_saved(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text, kb = saved_page(update.effective_user.id)
    await update.message.reply_text(text, reply_markup=kb)


def _title_for(lid: str) -> str:
    link = downloader.link_get(lid) or {}
    for key, entry in downloader._cache.items():
        if key.startswith(link.get("url", "\0") + "|"):
            return (entry.get("post") or {}).get("title") or ""
    return link.get("url", "")


# ---------------------------------------------------------------- 🔍 buscar

def search(query: str, limit: int = 10) -> list[dict]:
    """Procura no que já foi baixado (texto do post, título e autor). Mais recente primeiro."""
    if not downloader._cache:
        downloader._cache_load()
    words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 1]
    if not words:
        return []
    seen, out = set(), []
    for key, entry in reversed(list(downloader._cache.items())):
        url, _, quality = key.rpartition("|")
        if url in seen or quality == "audio":
            continue
        post = entry.get("post") or {}
        hay = " ".join(str(post.get(k, "")) for k in ("text", "title", "author")).lower()
        if all(w in hay for w in words):
            seen.add(url)
            links = downloader.find_links(url)
            source = links[0][0] if links else "x"
            out.append({"lid": downloader.link_id(url, source), "title": post.get("title") or url,
                        "author": post.get("author", "")})
            if len(out) >= limit:
                break
    return out


async def cmd_search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = " ".join(context.args or [])
    if not query:
        await update.message.reply_text("🔍 Usa assim: /buscar macaco irritado")
        return
    found = search(query)
    if not found:
        await update.message.reply_text(f"🔍 Nada com “{query}” no que já foi baixado.")
        return
    rows = [[_btn(f"▶️ {r['title'][:45]}" + (f" — {r['author']}" if r["author"] else ""), f"rs:{r['lid']}")]
            for r in found]
    await update.message.reply_text(f"🔍 {len(found)} resultado(s) pra “{query}”:", reply_markup=_kb(rows))


jobq.register("cut", _job_cut)
jobq.register("convert", _job_convert)

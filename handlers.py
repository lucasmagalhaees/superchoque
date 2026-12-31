"""Handlers dos usuários: /start, /ajuda e links do X/Shorts."""
import asyncio
import logging
import re
import shutil
import tempfile
import time
from pathlib import Path

import yt_dlp
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import ContextTypes

import feedui
import groups
import jobq
import stats
import tools
from admin import _btn, _kb, alert_spam, post_to_channel, request_access
from config import ADMIN_ID, LOCAL_API, MAX_BYTES
from progress import Progress
from downloader import (
    COOKIE_ENV, COOKIES, DEFAULT_QUALITY, QUALITIES, SHRINK_SEM, cache_drop, cache_get, cache_key, cache_put, download,
    SPLIT_MIN_SECONDS, duration, find_links, link_get, link_id, make_caption, make_thumb, shrink,
    DiskFull, split_video, video_meta,
)
from users import (
    PERM_KINDS, PREFS, SETTINGS, _save, public_name, can, get_pref, is_allowed, quota_block, quota_text,
    rate_seconds, remember_name, set_pref,
)

log = logging.getLogger("x-video-bot.handlers")

_last_request: dict[int, float] = {}




# ---------------------------------------------------------------- bot

def need_perm(kind: str, fn):
    """Handler que exige uma permissão específica (ex.: comandos do feed exigem 'audio')."""
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not can(update.effective_user.id, kind):
            await update.message.reply_text(f"🔒 Você não tem permissão pra: {PERM_KINDS[kind]}.")
            return
        await fn(update, context)
    return wrapper


def only_allowed(fn):
    """Libera o handler só pra quem tá aprovado; os outros caem no pedido de acesso."""
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_chat.type != "private":
            return
        if not is_allowed(update.effective_user.id):
            await request_access(update, context)
            return
        remember_name(update.effective_user)
        await fn(update, context)
    return wrapper


def help_text(uid: int, bot_username: str = "") -> str:
    lines = ["🤖 O que eu faço", ""]
    if can(uid, "x"):
        lines.append("🐦 Manda o link de um post do X/Twitter → te devolvo o vídeo")
    if can(uid, "yt"):
        lines.append("▶️ Manda o link de um YouTube Shorts → te devolvo o vídeo")
    if can(uid, "tt"):
        lines.append("🕺 Manda o link de um TikTok → te devolvo o vídeo (sem marca d'água quando dá)")
    if can(uid, "ig"):
        lines.append("📸 Manda o link de um Reels/post do Instagram → te devolvo o vídeo")
    if any(can(uid, k) for k in ("x", "yt", "tt", "ig")):
        lines += [
            f"💬 Em qualquer conversa: digita @{bot_username or 'bot'} + o link → manda o vídeo ali mesmo",
            "📤 Embaixo de cada vídeo: “Mandar em outro chat”, “Só o áudio” (MP3), “Pro feed”, GIF, sticker e 🔖 salvar",
            "✂️ Responde um vídeo com 0:10-0:25 → corto esse trecho",
            "/buscar macaco — acha nos vídeos já baixados",
            "/salvos — seus vídeos 🔖 salvos",
            "📡 /seguir @canal — Shorts novos do canal chegam sozinhos (/seguindo lista)",
            "⭐ /favorito dentro de um grupo → botão “Mandar pra <grupo>” (ou automático no /ajustes)",
            "/ajustes — qualidade (480p, 720p, melhor) e legenda (texto do post, só link ou só o vídeo)",
        ]
    lines.append("/cota — quanto você já usou")
    if can(uid, "audio"):
        lines += [
            "🎧 Manda um arquivo de áudio → entra no seu feed de podcast privado",
            "",
            "Feed:",
            "/feed — link, episódios (renomear, 📌 fixar, apagar, 📝 resumo, ❓ perguntar)",
            "/feednovo — gera link novo (o antigo para)",
            "/feedlimpar — apaga todos os episódios",
        ]
    if uid == ADMIN_ID:
        lines += [
            "",
            "👑 Admin:",
            "/admin — painel com tudo",
            "/usuarios — aprovar, permissões, cota, remover",
            "/web — painel web (link de acesso)",
            "/backup — backup dos dados agora",
            "/feeds — feed de cada pessoa (prazo, 🔒, link)",
            "/stats — uso por pessoa",
            "/custos — custo do Fly no mês",
            "/sistema — CPU, RAM e disco",
            "/canal — canal pros disparos",
        ]
    return "\n".join(lines)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    arg = (context.args or [""])[0]
    if arg.startswith("tv_") and is_allowed(update.effective_user.id) and can(update.effective_user.id, "audio"):
        import tv
        await tv.on_start_login(update, context, arg[3:])
        return
    if not is_allowed(update.effective_user.id):
        await request_access(update, context)
        return
    remember_name(update.effective_user)
    await update.message.reply_text(help_text(update.effective_user.id, context.bot.username))


def _quality_for(uid: int) -> str:
    return get_pref(uid, "quality", DEFAULT_QUALITY)


CAPTION_MODES = {"full": "📝 Vídeo + texto do post", "link": "🔗 Vídeo + só o link", "none": "🎬 Só o vídeo"}


def caption_for(uid: int, post: dict | None, fallback: str | None = None) -> str | None:
    """Legenda conforme o ajuste da pessoa: texto do post + autor + link, só o link, ou nada."""
    mode = get_pref(uid, "caption", "full")
    if mode == "none":
        return None
    post = post or {}
    if mode == "link":
        return post.get("url") or None
    return make_caption(post) if post else fallback


def _mentions_me(msg, bot_username: str) -> bool:
    if not bot_username:
        return False
    text = (msg.text or msg.caption or "").lower()
    return f"@{bot_username.lower()}" in text


async def handle_group(update: Update, context: ContextTypes.DEFAULT_TYPE, forced: bool = False) -> None:
    """Grupo liberado. Modo "mention" (padrão): só age quando chamado. Modo "all": todo link.
    Nunca responde mensagem de outro bot nem mídia (evita briga/loop com outro bot de download)."""
    chat, msg = update.effective_chat, update.message
    if not msg or not groups.group_approved(chat.id):
        return
    user = update.effective_user
    if (user and user.is_bot) or msg.via_bot or msg.video or msg.animation or msg.document or msg.photo:
        return
    called = forced or _mentions_me(msg, context.bot.username)
    if groups.group_mode(chat.id) == "mention" and not called:
        return
    links = find_links(msg.text or msg.caption or "")
    reply_to = msg.message_id
    if not links and called and msg.reply_to_message:  # "@bot" respondendo a mensagem que tem o link
        src = msg.reply_to_message
        links = find_links(src.text or src.caption or "")
        reply_to = src.message_id
    links = links[:2]
    if not links:
        if called:
            await msg.reply_text("Manda o link junto (ou me marca respondendo a mensagem que tem o link).")
        return
    if not groups.group_cooldown_ok(chat.id):
        return
    for source, url in links:
        await jobq.run("video", context.bot, {
            "chat_id": chat.id, "user_id": user.id if user else chat.id, "url": url, "source": source,
            "quality": DEFAULT_QUALITY, "reply_to": reply_to, "status_id": None, "group": True})


async def cmd_download_group(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/baixar <link> no grupo (ou respondendo a mensagem com o link)."""
    if update.effective_chat.type in ("group", "supergroup"):
        await handle_group(update, context, forced=True)
    else:
        await update.message.reply_text("No privado é só mandar o link 😉")


async def handle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    import breaker
    if breaker.is_paused() and update.effective_user and update.effective_user.id != ADMIN_ID:
        return  # ⛔ pausado: ignora em silêncio
    if update.effective_chat.type in ("group", "supergroup"):
        await handle_group(update, context)
        return
    if update.effective_chat.type != "private":
        return
    if not is_allowed(update.effective_user.id):
        await request_access(update, context)
        return
    remember_name(update.effective_user)
    if await feedui.on_freeze_text(update, context):
        return
    if await feedui.on_feed_name_text(update, context):
        return
    if await feedui.on_cut_text(update, context):
        return
    if await feedui.on_rename_text(update, context):
        return
    if await feedui.on_ask_text(update, context):
        return
    if await tools.maybe_cut(update, context):  # resposta a um vídeo com "0:10-0:25"
        return
    text = update.message.text or update.message.caption or ""
    import follows
    # "/seguir …" colado com formatação (código) chega sem marcação de comando: trata igual
    if re.match(r"^\s*/seguir\b", text):
        context.args = text.split()[1:]
        await follows.cmd_follow(update, context)
        return
    import redcircle
    rc = redcircle.find(text)
    if rc and not find_links(text):
        if not can(update.effective_user.id, "audio"):
            await update.message.reply_text("🔒 Sem permissão de feed/podcast.")
            return
        await redcircle.handle(update, context, *rc)
        return
    links = find_links(text)
    if not links:
        rss = re.search(r"https?://\S+", text)
        if rss and follows.is_rss_ref(rss.group(0)) and re.search(r"(\.xml|/rss|/feed)", rss.group(0), re.I):
            context.args = [rss.group(0)]  # link de RSS solto: já segue
            await follows.cmd_follow(update, context)
            return
        await update.message.reply_text("Não achei link do X, YouTube Shorts, TikTok nem Instagram aí.")
        return

    user_id = update.effective_user.id
    reason = stats.hit(user_id, len(links))
    if user_id != ADMIN_ID:
        await alert_spam(context, update.effective_user, reason)
    now = time.monotonic()
    gap = rate_seconds(user_id)
    wait = gap - (now - _last_request.get(user_id, -gap))
    if wait > 0:
        await alert_spam(context, update.effective_user, stats.throttled(user_id))
        await update.message.reply_text(f"⏳ Calma aí, tenta de novo em {int(wait) + 1}s.")
        return
    _last_request[user_id] = now

    denied = {s for s, _ in links if not can(user_id, s)}
    if denied:
        nomes = ", ".join(PERM_KINDS[s] for s in denied)
        await update.message.reply_text(f"🔒 Você não tem permissão pra: {nomes}.")
    links = [(s, u) for s, u in links if s not in denied]

    for source, url in links:
        blocked = quota_block(user_id)
        if blocked:
            await update.message.reply_text(blocked)
            return
        quality = _quality_for(user_id)
        if quality == "ask":  # pergunta a qualidade com botões
            lid = link_id(url, source)
            rows = [[_btn(label, f"q:{lid}:{q}") for q, label in QUALITIES.items()],
                    [_btn("🎵 Só o áudio", f"va:{lid}")]]
            await update.message.reply_text("Qual qualidade?", reply_markup=_kb(rows),
                                            reply_to_message_id=update.message.message_id)
            continue
        status = await update.message.reply_text("⏬ Baixando…")
        await jobq.run("video", context.bot, {
            "chat_id": update.effective_chat.id, "user_id": user_id, "url": url, "source": source,
            "quality": quality, "reply_to": update.message.message_id, "status_id": status.message_id})


def _video_kb(user_id: int, url: str, source: str, quality: str = DEFAULT_QUALITY):
    """Botões embaixo do vídeo: mandar em outro chat, só o áudio, pro feed e (admin) postar no canal."""
    from telegram import InlineKeyboardButton, SwitchInlineQueryChosenChat
    lid = link_id(url, source)
    # 📤 abre a lista de chats; no escolhido, o modo inline manda o mesmo vídeo (já tá no cache)
    share = InlineKeyboardButton("📤 Mandar em outro chat", switch_inline_query_chosen_chat=SwitchInlineQueryChosenChat(
        query=f"{url} #{quality}", allow_user_chats=True, allow_group_chats=True, allow_channel_chats=True))
    row = [_btn("🎵 Só o áudio", f"va:{lid}")]
    if can(user_id, "audio"):
        import podcast
        row.append(_btn("📺 Pra série" if podcast.is_series(podcast.active_feed(user_id)) else "🎧 Pro feed",
                        f"vf:{lid}"))
    tools_row = [_btn("🎞️ GIF", f"gf:{lid}"), _btn("🖼️ Sticker", f"st:{lid}"), _btn("🔖 Salvar", f"sv:{lid}")]
    rows = [[share], row, tools_row]
    fav = groups.favorite(user_id)
    if fav:
        rows.insert(0, [_btn(f"⭐ Mandar pra {fav['title'][:30]}", f"fg:{lid}")])
    if user_id == ADMIN_ID and SETTINGS.get("channel_id") and not SETTINGS.get("channel_auto"):
        rows.append([_btn("📢 Postar no canal", "cp")])
    return _kb(rows)


def _status_editor(bot, chat_id, status_id):
    async def edit(text, **kw):
        if not status_id:
            return
        try:
            await bot.edit_message_text(text, chat_id=chat_id, message_id=status_id, **kw)
        except Exception:
            pass
    return edit


def _post_kb(user_id: int, url: str, lid: str):
    """Botões do post sem vídeo: ⭐ favorito, 📤 outro chat, 🔖 guardar."""
    from telegram import InlineKeyboardButton, SwitchInlineQueryChosenChat
    rows = [[InlineKeyboardButton("📤 Mandar em outro chat", switch_inline_query_chosen_chat=SwitchInlineQueryChosenChat(
        query=url, allow_user_chats=True, allow_group_chats=True, allow_channel_chats=True))],
        [_btn("🔖 Guardar pra depois", f"sv:{lid}")]]
    fav = groups.favorite(user_id)
    if fav:
        rows.insert(0, [_btn(f"⭐ Mandar pra {fav['title'][:30]}", f"pg:{lid}")])
    return _kb(rows)


async def _try_post(bot, p: dict, edit) -> bool:
    """Tweet sem vídeo: manda o post (texto/fotos) com os botões. True = mandou."""
    import posts
    url, user_id = p["url"], p["user_id"]
    post = await asyncio.to_thread(posts.fetch, url)
    if not post or post.get("has_video") or not (post.get("text") or post.get("photos")):
        return False
    lid = link_id(url, "x")
    kb = None if p.get("group") else _post_kb(user_id, url, lid)
    msgs = await posts.send(bot, p["chat_id"], post, kb, sender=public_name(user_id) if p.get("group") else None,
                            reply_to=p.get("reply_to"))
    posts.remember_ids(lid, post, msgs)
    if p.get("status_id"):
        try:
            await bot.delete_message(p["chat_id"], p["status_id"])
        except Exception:
            pass
    stats.record(user_id, "x", 0)
    if not p.get("group") and get_pref(user_id, "fav_auto") and groups.favorite(user_id):
        try:
            await posts.send(bot, groups.favorite(user_id)["id"], posts.get(lid), sender=public_name(user_id))
        except Exception:
            log.exception("falha no envio automático do post pro favorito")
    return True


async def _job_video(bot, p: dict, resumed: bool) -> None:
    edit = _status_editor(bot, p["chat_id"], p.get("status_id"))
    user_id, url, source = p["user_id"], p["url"], p["source"]
    if resumed:
        await edit("♻️ O bot reiniciou no meio; retomando esse vídeo…")
    try:
        quality = p.get("quality", DEFAULT_QUALITY)
        if p.get("group"):  # no grupo: só o 📤 (o resto é ferramenta pessoal)
            from telegram import InlineKeyboardButton, SwitchInlineQueryChosenChat
            kb = _kb([[InlineKeyboardButton("📤 Mandar em outro chat", switch_inline_query_chosen_chat=
                       SwitchInlineQueryChosenChat(query=f"{url} #{quality}", allow_user_chats=True,
                                                   allow_group_chats=True, allow_channel_chats=True))]])
        else:
            kb = _video_kb(user_id, url, source, quality)
        try:
            sent = await deliver(bot, p["chat_id"], url, source, user_id, quality,
                                 edit=edit, reply_to=p.get("reply_to"), kb=kb)
        except (yt_dlp.utils.DownloadError, RuntimeError):
            if source == "x" and await _try_post(bot, p, edit):
                return
            raise
        if not sent:
            if source == "x" and await _try_post(bot, p, edit):
                return
            await edit("Esse post não tem vídeo (ou não consegui achar).")
            return
        if p.get("status_id"):
            try:
                await bot.delete_message(p["chat_id"], p["status_id"])
            except Exception:
                pass
        if not p.get("group") and get_pref(user_id, "fav_auto") and groups.favorite(user_id):
            for m in sent:  # ⭐ automático: já manda pro grupo favorito
                try:
                    await groups.send_to_favorite(bot, user_id, public_name(user_id),
                                                  m.chat_id, m.message_id, m.caption)
                except Exception:
                    log.exception("falha no envio automático pro favorito")
        if user_id == ADMIN_ID and SETTINGS.get("channel_id") and SETTINGS.get("channel_auto"):
            for m in sent:
                try:
                    await post_to_channel(bot, m.chat_id, m.message_id)
                except Exception:
                    log.exception("falha no disparo automático")
    except DiskFull as e:
        log.warning("sem disco pra %s: %s", url, e)
        await edit(f"💾 Vídeo grande demais pro espaço livre agora ({e}). Tenta de novo mais tarde.")
    except yt_dlp.utils.DownloadError as e:
        log.warning("falha no download %s: %s", url, e)
        stats.record_error(user_id)
        env = COOKIE_ENV.get(source, "X_COOKIES")
        hint = "" if COOKIES[source] else f"\nSe precisa de login, configura o {env}."
        await edit(f"❌ Não rolou baixar.{hint}")
    except Exception:
        log.exception("erro inesperado em %s", url)
        stats.record_error(user_id)
        await edit("❌ Deu ruim aqui, olha os logs.")


SOURCE_NAMES = {"x": "X/Twitter", "yt": "YouTube Shorts", "tt": "TikTok", "ig": "Instagram"}


async def _download_health(bot, source: str, ok: bool) -> None:
    """Vários erros seguidos numa fonte = provavelmente o site mudou: avisa o admin."""
    if stats.record_outcome(source, ok):
        try:
            import ytdlp_update
            await bot.send_message(
                ADMIN_ID,
                f"🚨 Os últimos {stats.FAIL_STREAK} downloads do {SOURCE_NAMES.get(source, source)} falharam.\n"
                "Geralmente é o site mudando algo e o yt-dlp precisando de atualização.\n\n"
                f"yt-dlp atual: {ytdlp_update.current()} (atualiza sozinho todo dia às {ytdlp_update.UPDATE_HOUR}h).",
                reply_markup=_kb([[_btn("🔄 Atualizar o yt-dlp agora", "ytu")]]))
        except Exception:
            log.warning("não consegui mandar o alerta de downloads")


async def _after_deliver(bot, user_id: int, msgs: list, post: dict) -> None:
    """Guarda os vídeos na lista de recentes (pra 📺 série) e, se a série ativa tá no automático,
    põe lá os que passam do mínimo de duração."""
    import podcast
    try:
        title = post.get("title") or ""
        for i, m in enumerate(msgs):
            if m.video:
                t = f"{title} ({i + 1}/{len(msgs)})" if len(msgs) > 1 and title else title
                podcast.remember_video(user_id, m.video, t, post.get("author", ""))
        key = podcast.active_feed(user_id)
        if podcast.is_series(key) and podcast.series_auto(key) and can(user_id, "audio"):
            items = podcast.recent_for(user_id, key, limit=len(msgs))
            mine = {m.video.file_unique_id for m in msgs if m.video}
            items = [r for r in items if r["unique"] in mine]
            if items:
                asyncio.get_running_loop().create_task(podcast.add_recent(bot, key, user_id, items))
    except Exception:
        log.exception("falha ao guardar vídeo recente")


async def deliver(bot, chat_id: int, url: str, source: str, user_id: int, quality: str = DEFAULT_QUALITY,
                  edit=None, reply_to: int | None = None, kb=None, silent: bool = False) -> list:
    """Manda o(s) vídeo(s) do link pro chat, com o texto do post na legenda. Usa o cache (file_id)
    se já baixou antes; senão baixa, comprime se precisar, manda e guarda no cache."""
    common = dict(supports_streaming=True, reply_to_message_id=reply_to, reply_markup=kb,
                  disable_notification=silent, read_timeout=1800, write_timeout=1800)
    key = cache_key(url, quality)
    cached = cache_get(key)
    if cached:
        try:
            msgs = []
            for i, fid in enumerate(cached["ids"]):
                cap = caption_for(user_id, cached.get("post"), cached.get("caption")) if i == 0 else None
                msgs.append(await bot.send_video(chat_id, video=fid, caption=cap, **common))
                stats.record(user_id, source, 0)  # reenvio pelo Telegram: sem tráfego nosso
            await _after_deliver(bot, user_id, msgs, cached.get("post") or {})
            return msgs
        except Exception:
            log.warning("cache inválido pra %s, baixando de novo", key)
            cache_drop(key)

    await bot.send_chat_action(chat_id, ChatAction.UPLOAD_VIDEO)
    workdir = Path(tempfile.mkdtemp(prefix="xvid_"))
    pr = Progress(edit)
    await pr.__aenter__()
    try:
        try:
            pr.set("⏬ Baixando…", None)
            files, post = await asyncio.to_thread(download, url, workdir, source, quality, False, pr.set)
        except Exception:
            await _download_health(bot, source, False)
            raise
        await _download_health(bot, source, True)
        caption = make_caption(post)            # guardada no cache (completa)
        user_caption = caption_for(user_id, post)  # a que vai agora, conforme o ajuste
        msgs = []
        expanded = []
        if post.get("parts"):  # já veio fatiado (vídeo enorme do X, direto do link)
            expanded = [(f, f"{i}/{len(files)}") for i, f in enumerate(files, 1)]
            files = []
        for f in files:
            # vídeo longo e grande: divide em partes sem recomprimir (segundos, qualidade original)
            # em vez de recomprimir por horas e perder qualidade
            if f.stat().st_size > MAX_BYTES and await asyncio.to_thread(duration, f) >= SPLIT_MIN_SECONDS:
                free = shutil.disk_usage(f.parent).free
                if free < f.stat().st_size * 1.1:
                    raise DiskFull(f"precisa de {f.stat().st_size / 2**30:.1f} GB livres, tem {free / 2**30:.1f}")
                stage = "✂️ Vídeo longo: fatiando em episódios de ~30 min (sem perder qualidade)…"
                pr.set(stage, 0.0)
                parts = await asyncio.to_thread(split_video, f, MAX_BYTES, pr.cb(stage))
                f.unlink(missing_ok=True)  # libera disco
                expanded += [(p, f"{i}/{len(parts)}") for i, p in enumerate(parts, 1)]
            else:
                expanded.append((f, None))
        for f, part in expanded:
            if f.stat().st_size > MAX_BYTES:
                if SHRINK_SEM.locked():
                    pr.set("🗜️ Vídeo grande, na fila pra comprimir…", None)
                    await pr.flush()
                async with SHRINK_SEM:
                    pr.set("🗜️ Vídeo grande: comprimindo pra caber no Telegram…", 0.0)
                    f = await asyncio.to_thread(shrink, f, pr.cb("🗜️ Vídeo grande: comprimindo pra caber no Telegram…"))
            if f.stat().st_size > MAX_BYTES:
                if edit:
                    await bot.send_message(chat_id, "Mesmo comprimido passou do limite 😕")
                continue
            size = f.stat().st_size
            meta = await asyncio.to_thread(video_meta, f)  # sem isso o Telegram distorce vídeo vertical
            thumb = await asyncio.to_thread(make_thumb, f)
            cap = user_caption if not msgs else None  # legenda só no primeiro (álbum de vários vídeos)
            if part:
                cap = f"🎞️ Episódio {part}" + (f"\n\n{cap}" if cap else "")
            if part:
                n_done, n_all = (int(x) for x in part.split("/"))
                pr.set(f"📤 Enviando episódio {part}…", (n_done - 1) / n_all)
                await pr.flush()
            else:
                pr.set("📤 Enviando pro Telegram…", None)
            if LOCAL_API:
                # servidor local na mesma máquina: passa o caminho, ele lê o arquivo direto
                # (mandar os bytes faz ele gravar mais uma cópia inteira no disco do sistema)
                m = await bot.send_video(chat_id, video=f, thumbnail=thumb, caption=cap, **meta, **common)
            else:
                with f.open("rb") as fh:
                    if thumb:
                        with thumb.open("rb") as th:
                            m = await bot.send_video(chat_id, video=fh, thumbnail=th, caption=cap, **meta, **common)
                    else:
                        m = await bot.send_video(chat_id, video=fh, caption=cap, **meta, **common)
            msgs.append(m)
            stats.record(user_id, source, size)
            if part:
                f.unlink(missing_ok=True)  # já foi: libera o disco antes da próxima parte
        cache_put(key, {"ids": [m.video.file_id for m in msgs if m.video], "caption": caption, "post": post,
                        "meta": {"durs": [getattr(m.video, "duration", 0) or 0 for m in msgs if m.video],
                                 "author": post.get("author", ""), "ts": time.time(), "parts": True}})
        await _after_deliver(bot, user_id, msgs, post)
        return msgs
    finally:
        await pr.__aexit__(None, None, None)
        shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------------- só o áudio / pro feed

async def _job_audio(bot, p: dict, resumed: bool) -> None:
    """Extrai o áudio do vídeo e manda como MP3 (com título e autor)."""
    chat_id, user_id, url, source = p["chat_id"], p["user_id"], p["url"], p["source"]
    edit = _status_editor(bot, chat_id, p.get("status_id"))
    if resumed:
        await edit("♻️ O bot reiniciou no meio; retomando o áudio…")
    key = cache_key(url, "audio")
    cached = cache_get(key)
    try:
        if cached:
            await bot.send_audio(chat_id, audio=cached["ids"][0],
                                 caption=caption_for(user_id, cached.get("post"), cached.get("caption")),
                                 reply_to_message_id=p.get("reply_to"))
            stats.record(user_id, "mp3", 0)
        else:
            await bot.send_chat_action(chat_id, ChatAction.UPLOAD_VOICE)
            workdir = Path(tempfile.mkdtemp(prefix="xaud_"))
            try:
                async with Progress(edit) as pr:
                    pr.set("🎵 Tirando o áudio…", None)
                    files, post = await asyncio.to_thread(download, url, workdir, source, "audio", True, pr.set)
                if not files:
                    await edit("Não achei áudio nesse post.")
                    return
                f = files[0]
                caption = make_caption(post)
                with f.open("rb") as fh:
                    m = await bot.send_audio(
                        chat_id, audio=fh, caption=caption_for(user_id, post), title=post.get("title")[:64],
                        performer=(post.get("author") or "")[:64], filename=f"{post.get('title')[:50]}.mp3",
                        reply_to_message_id=p.get("reply_to"), read_timeout=300, write_timeout=600)
                stats.record(user_id, "mp3", f.stat().st_size)
                if m.audio:
                    cache_put(key, {"ids": [m.audio.file_id], "caption": caption, "post": post})
            finally:
                shutil.rmtree(workdir, ignore_errors=True)
        if p.get("status_id"):
            try:
                await bot.delete_message(chat_id, p["status_id"])
            except Exception:
                pass
    except Exception:
        log.exception("falha ao extrair áudio de %s", url)
        stats.record_error(user_id)
        await edit("❌ Não consegui tirar o áudio desse vídeo.")


async def _job_to_feed(bot, p: dict, resumed: bool) -> None:
    """Extrai o áudio do vídeo e põe no feed de podcast da pessoa."""
    import podcast
    chat_id, user_id, url, source = p["chat_id"], p["user_id"], p["url"], p["source"]
    edit = _status_editor(bot, chat_id, p.get("status_id"))
    if resumed:
        await edit("♻️ O bot reiniciou no meio; retomando…")
    workdir = Path(tempfile.mkdtemp(prefix="xfeed_"))
    try:
        await edit("🎧 Tirando o áudio pro seu feed…")
        async with Progress(edit) as pr:
            pr.set("🎧 Tirando o áudio pro seu feed…", None)
            files, post = await asyncio.to_thread(download, url, workdir, source, "audio", True, pr.set)
        if not files:
            await edit("Não achei áudio nesse post.")
            return
        title = post.get("title") or "Áudio"
        if post.get("author"):
            title = f"{title} — {post['author']}"
        key = podcast.active_feed(user_id)
        if podcast.is_series(key):
            key = str(user_id)
        text = await podcast.ingest(key, files[0], workdir, "mp3", "audio/mpeg", title, edit,
                                    unique=f"url:{url}")
        await edit(text, disable_web_page_preview=True)
    except Exception:
        log.exception("falha ao mandar %s pro feed", url)
        stats.record_error(user_id)
        await edit("❌ Não consegui mandar esse áudio pro feed.")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def on_media_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Botões dos usuários: qualidade (q:), só o áudio (va:), pro feed (vf:), preferência (uq:)."""
    import podcast
    import breaker
    q = update.callback_query
    uid = update.effective_user.id
    if breaker.is_paused() and uid != ADMIN_ID:
        return
    if not is_allowed(uid):
        await q.answer("Sem acesso.", show_alert=True)
        return
    kind, *rest = q.data.split(":")

    if kind in ("uq", "uc", "uf"):  # /ajustes
        if kind == "uq":
            set_pref(uid, "quality", rest[0])
        elif kind == "uc" and rest[0] in CAPTION_MODES:
            set_pref(uid, "caption", rest[0])
        elif kind == "uf" and rest[0] == "auto":
            set_pref(uid, "fav_auto", not get_pref(uid, "fav_auto"))
        elif kind == "uf" and rest[0] == "sum":
            set_pref(uid, "auto_summary", not get_pref(uid, "auto_summary", True))
        elif kind == "uf" and rest[0] == "off":
            PREFS.get(str(uid), {}).pop("fav_chat", None)
            PREFS.get(str(uid), {}).pop("fav_auto", None)
            _save()
        await q.answer("Salvo!")
        text, kb = settings_page(uid)
        try:
            await q.edit_message_text(text, reply_markup=kb)
        except Exception:
            pass
        return

    if kind == "sp":  # página dos salvos
        await q.answer()
        text, kb = tools.saved_page(uid, int(rest[0]))
        try:
            await q.edit_message_text(text, reply_markup=kb)
        except Exception:
            pass
        return
    if kind == "sr":  # tirar dos salvos
        items = [i for i in tools.saved_list(uid) if i["lid"] != rest[0]]
        tools.PREFS.setdefault(str(uid), {})["saved"] = items
        tools._save()
        await q.answer("Tirado dos salvos")
        text, kb = tools.saved_page(uid, int(rest[1]) if len(rest) > 1 else 0)
        try:
            await q.edit_message_text(text, reply_markup=kb)
        except Exception:
            pass
        return
    if kind == "rf":  # 🎧 episódio novo de RSS seguido → meu feed
        import follows
        if not can(uid, "audio"):
            await q.answer("🔒 Sem permissão de feed.", show_alert=True)
            return
        await follows.to_feed_button(q, context, uid, rest[0], rest[1])
        return
    if kind == "un":  # parar de seguir canal
        import follows
        await follows.unfollow_button(q, uid, ":".join(rest))
        return
    if kind == "pg":  # ⭐ post sem vídeo pro favorito
        import posts
        post = posts.get(rest[0])
        fav = groups.favorite(uid)
        if not post or not fav:
            await q.answer("Você não tem favorito. Manda /favorito." if post else "Esse post expirou, manda o link de novo.",
                           show_alert=True)
            return
        try:
            await posts.send(context.bot, fav["id"], post, sender=public_name(uid))
            await q.answer(f"⭐ Mandado pra {fav['title']}!")
        except Exception:
            log.exception("falha ao mandar post pro favorito")
            await q.answer("❌ Não consegui mandar. O bot ainda tá no grupo?", show_alert=True)
        return
    if kind == "fg":  # ⭐ mandar pro grupo favorito
        try:
            title = await groups.send_to_favorite(context.bot, uid, public_name(uid),
                                                  q.message.chat_id, q.message.message_id, q.message.caption)
            await q.answer(f"⭐ Mandado pra {title}!")
        except LookupError:
            await q.answer("Você não tem favorito. Manda /favorito (contato ou grupo).", show_alert=True)
        except Exception:
            log.exception("falha ao mandar pro favorito")
            await q.answer("❌ Não consegui mandar. O bot ainda tá no grupo (ou o contato bloqueou o bot)?", show_alert=True)
        return
    if kind in ("gf", "st"):  # GIF / sticker do vídeo da própria mensagem
        await tools.convert_button(q, context, uid, "gif" if kind == "gf" else "sticker")
        return

    link = link_get(rest[0])
    if not link:
        await q.answer("Esse botão expirou. Manda o link de novo.", show_alert=True)
        return
    if kind == "sv":  # 🔖 salvar / tirar
        import posts
        post = posts.get(rest[0])
        title = posts.title(post) if post else (q.message.caption or "").split("\n")[0] or tools._title_for(rest[0])
        on = tools.toggle_saved(uid, rest[0], title)
        await q.answer("🔖 Salvo! Vê em /salvos" if on else "Tirado dos salvos")
        return
    url, source = link["url"], link["source"]
    perm = "audio" if kind == "vf" else source
    if not can(uid, perm):
        await q.answer(f"🔒 Sem permissão pra {PERM_KINDS[perm]}.", show_alert=True)
        return
    blocked = quota_block(uid)
    if blocked:
        await q.answer(blocked, show_alert=True)
        return
    await q.answer()
    chat_id = q.message.chat_id
    reply_to = q.message.message_id

    if kind == "rs":  # reenviar (busca / salvos)
        import posts
        post = posts.get(rest[0])
        if post:  # post sem vídeo guardado: manda de novo na hora, com os botões
            await posts.send(context.bot, chat_id, post, _post_kb(uid, url, rest[0]))
            return
        status = await context.bot.send_message(chat_id, "⏬ Mandando…")
        await jobq.run("video", context.bot, {
            "chat_id": chat_id, "user_id": uid, "url": url, "source": source,
            "quality": _quality_for(uid) if _quality_for(uid) != "ask" else DEFAULT_QUALITY,
            "reply_to": None, "status_id": status.message_id})
        return
    if kind == "q":  # escolheu a qualidade
        try:
            await q.edit_message_text(f"⏬ Baixando em {QUALITIES.get(rest[1], rest[1])}…")
        except Exception:
            pass
        await jobq.run("video", context.bot, {
            "chat_id": chat_id, "user_id": uid, "url": url, "source": source, "quality": rest[1],
            "reply_to": None, "status_id": q.message.message_id})
    elif kind == "va":
        status = await context.bot.send_message(chat_id, "🎵 Tirando o áudio…", reply_to_message_id=reply_to)
        await jobq.run("audio", context.bot, {
            "chat_id": chat_id, "user_id": uid, "url": url, "source": source,
            "reply_to": reply_to, "status_id": status.message_id})
    elif kind == "vf" and podcast.is_series(podcast.active_feed(uid)) and q.message.video:
        # série: guarda o próprio vídeo que tá na conversa (sem baixar de novo)
        await podcast.queue_series_video(context.bot, uid, podcast.active_feed(uid), chat_id, q.message.video,
                                         q.message.caption, reply_to)
    elif kind == "vf":
        podcast.set_owner(str(uid), update.effective_user)
        status = await context.bot.send_message(chat_id, "🎧 Preparando pro feed…", reply_to_message_id=reply_to)
        await jobq.run("to_feed", context.bot, {
            "chat_id": chat_id, "user_id": uid, "url": url, "source": source, "status_id": status.message_id})


# ---------------------------------------------------------------- /qualidade e /cota

def settings_page(uid: int):
    """/ajustes: qualidade dos vídeos e legenda."""
    cur_q = _quality_for(uid)
    q_opts = list(QUALITIES.items()) + [("ask", "❓ Perguntar sempre")]
    cur_c = get_pref(uid, "caption", "full")
    rows = [[_btn("🎬 Qualidade", "noop_user")]]
    rows += [[_btn(("● " if cur_q == k else "") + label, f"uq:{k}")] for k, label in q_opts]
    rows += [[_btn("📝 Legenda (vale também pro 📤 e pro @ do bot)", "noop_user")]]
    rows += [[_btn(("● " if cur_c == k else "") + label, f"uc:{k}")] for k, label in CAPTION_MODES.items()]
    import ai
    if ai.enabled():
        on = get_pref(uid, "auto_summary", True)
        rows += [[_btn(f"📝 Resumir podcasts automático: {'✅' if on else '❌'}", "uf:sum")]]
    fav = groups.favorite(uid)
    if fav:
        auto = bool(get_pref(uid, "fav_auto"))
        rows += [[_btn(f"⭐ Favorito: {fav['title'][:30]}", "noop_user")],
                 [_btn(f"🤖 Mandar tudo automático: {'✅' if auto else '❌'}", "uf:auto"),
                  _btn("❌ Tirar", "uf:off")]]
    fav_line = (f"⭐ Favorito: {fav['title']}\n" if fav else
                "⭐ Favorito: nenhum (manda /favorito: contato ou grupo)\n" if can(uid, "fav") else "")
    text = (f"⚙️ Ajustes\n\n🎬 Qualidade: {dict(q_opts).get(cur_q, cur_q)}\n"
            f"📝 Legenda: {CAPTION_MODES.get(cur_c, cur_c)}\n{fav_line}\n"
            "Mais qualidade = arquivo maior (demora mais e gasta mais dados).")
    return text, _kb(rows)


quality_page = settings_page  # compat


async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text, kb = settings_page(update.effective_user.id)
    await update.message.reply_text(text, reply_markup=kb)


cmd_quality = cmd_settings


async def cmd_quota(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    if uid == ADMIN_ID:
        await update.message.reply_text("👑 Admin não tem cota.\n" + quota_text(uid))
        return
    await update.message.reply_text(quota_text(uid))


jobq.register("video", _job_video)
jobq.register("audio", _job_audio)
jobq.register("to_feed", _job_to_feed)


# ---------------------------------------------------------------- modo inline
# @superchoquebot <link> em qualquer conversa. Vídeo já em cache aparece na hora;
# senão o bot baixa em segundo plano e pede pra tentar de novo em alguns segundos.

_inline_jobs: set[str] = set()


async def on_inline(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    from telegram import InlineQueryResultArticle, InlineQueryResultCachedVideo, InputTextMessageContent
    import breaker
    iq = update.inline_query
    uid = iq.from_user.id
    if breaker.is_paused():
        return
    if not is_allowed(uid):
        await iq.answer([], cache_time=0, is_personal=True,
                        button=_switch_pm("🔒 Pedir acesso ao bot", "start"))
        return
    links = find_links(iq.query or "")
    if not links:
        await iq.answer([], cache_time=0, is_personal=True,
                        button=_switch_pm("Cola um link do X, Shorts, TikTok ou Instagram", "start"))
        return
    source, url = links[0]
    if not can(uid, source):
        await iq.answer([], cache_time=0, is_personal=True,
                        button=_switch_pm(f"🔒 Sem permissão pra {PERM_KINDS[source]}", "start"))
        return
    # o botão 📤 manda "<link> #<qualidade>" pra achar exatamente o vídeo que já foi enviado
    m = re.search(r"#(\d{3,4})\b", iq.query or "")
    quality = m.group(1) if m and m.group(1) in QUALITIES else _quality_for(uid)
    if quality == "ask":
        quality = DEFAULT_QUALITY
    import posts
    post = posts.by_url(url) if source == "x" else None
    if post and not cache_get(cache_key(url, quality)):
        from telegram import InlineQueryResultCachedPhoto
        cap = posts.caption(post, public_name(uid))
        if post.get("ids"):
            results = [InlineQueryResultCachedPhoto(id=str(i), photo_file_id=fid, title=posts.title(post),
                                                    caption=cap if i == 0 else None)
                       for i, fid in enumerate(post["ids"])]
        else:
            results = [InlineQueryResultArticle(id="0", title=posts.title(post), description=post.get("text", "")[:100],
                                                input_message_content=InputTextMessageContent(
                                                    cap, disable_web_page_preview=True))]
        await iq.answer(results, cache_time=60, is_personal=True)
        return
    key = cache_key(url, quality)
    cached = cache_get(key)
    if cached:
        results = [InlineQueryResultCachedVideo(
            id=f"{i}", video_file_id=fid, title=(cached.get("post") or {}).get("title") or f"🎬 Vídeo {i + 1}",
            caption=caption_for(uid, cached.get("post"), cached.get("caption")) if i == 0 else None)
            for i, fid in enumerate(cached["ids"])]
        await iq.answer(results, cache_time=300, is_personal=True)
        stats.record(uid, source, 0)
        return
    blocked = quota_block(uid)
    if blocked:
        await iq.answer([], cache_time=0, is_personal=True, button=_switch_pm("📏 Cota esgotada", "start"))
        return

    # não tá no cache: baixa em segundo plano (manda pro chat privado da pessoa pra ganhar o file_id)
    if key not in _inline_jobs:
        _inline_jobs.add(key)

        async def _job():
            try:
                msgs = await deliver(context.bot, uid, url, source, uid, quality, silent=True)
                for m in msgs:  # só queria o file_id; tira do chat
                    try:
                        await m.delete()
                    except Exception:
                        pass
            except Exception:
                log.exception("inline: falha ao baixar %s", url)
            finally:
                _inline_jobs.discard(key)
        asyncio.get_running_loop().create_task(_job())

    await iq.answer(
        [InlineQueryResultArticle(
            id="wait", title="⏳ Preparando o vídeo…",
            description="Leva uns segundos. Apaga um caractere e digita de novo pra aparecer.",
            input_message_content=InputTextMessageContent(url))],
        cache_time=0, is_personal=True)


def _switch_pm(text: str, param: str):
    from telegram import InlineQueryResultsButton
    return InlineQueryResultsButton(text=text, start_parameter=param)

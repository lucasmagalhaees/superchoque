"""/feed do usuário: link, lista de episódios e ações em cada um (renomear, fixar, apagar, otimizar)."""
import asyncio
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

import jobq
import podcast
from config import ADMIN_ID
from users import can, is_allowed

log = logging.getLogger("x-video-bot.feedui")

PAGE_SIZE = 8
USER_PREFIXES = ("myopt", "noop_user", "ep:", "epl:", "mq:", "mql", "mfz")


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text, callback_data=data)


def _fmt_ep(uid: int, ep: dict) -> str:
    left = podcast.expires_in_days(uid, ep)
    tag = "📌" if ep.get("pinned") else ("∞" if left is None else f"{left:.0f}d")
    return f"{tag} {ep['title'][:40]}"


def feed_page(uid: int, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    eps = podcast.list_episodes(uid)
    total = len(eps)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    ttl = podcast.ttl_days(uid)
    lines = [
        "🎧 Seu feed",
        "",
        f"🔗 {podcast.feed_url(uid)}",
        "",
        f"📼 {total} episódio(s) · ⏱️ {'sem prazo' if ttl <= 0 else f'somem em {ttl:g} dias'}"
        f" · 📌 fixado não some",
    ]
    if not total:
        lines += ["", "Vazio. Manda um arquivo de áudio aqui que ele entra no feed."]
    else:
        lines += ["", "Toca num episódio pra renomear, fixar ou apagar:"]
    rows = [[_btn(_fmt_ep(uid, ep), f"ep:o:{ep['id']}:{page}")]
            for ep in eps[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]]
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(_btn("◀️", f"epl:{page - 1}"))
        nav.append(_btn(f"{page + 1}/{pages}", "noop_user"))
        if page < pages - 1:
            nav.append(_btn("▶️", f"epl:{page + 1}"))
        rows.append(nav)
    pend = podcast.pending_optimize(uid)
    if pend:
        rows.append([_btn(f"⚙️ Otimizar {pend} episódio(s) pesado(s)", "myopt")])
    import feedmodels
    if uid == feedmodels.ADMIN_ID:
        if total:
            rows.append([_btn("🧊 Congelar como modelo (pra outros clonarem)", "mfz")])
        if feedmodels.models():
            rows.append([_btn(f"🧊 Ver modelos ({len(feedmodels.models())})", "mt")])
    elif feedmodels.models():
        rows.append([_btn("📚 Clonar um feed pronto", "mql")])
    lines.append("\n/feednovo troca o link · /feedlimpar apaga tudo")
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def episode_page(uid: int, ep: dict, page: int) -> tuple[str, InlineKeyboardMarkup]:
    left = podcast.expires_in_days(uid, ep)
    prazo = "📌 fixado (não some)" if ep.get("pinned") else ("sem prazo" if left is None else f"some em {left:.1f} dias")
    mins = int(ep.get("duration") or 0) // 60
    text = (f"🎧 {ep['title']}\n\n⏱️ {mins} min · 💾 {ep['size'] / 1024 / 1024:.0f} MB\n🗓️ {prazo}")
    eid = ep["id"]
    rows = [
        [_btn("✏️ Renomear", f"ep:r:{eid}:{page}"),
         _btn("📌 Desafixar" if ep.get("pinned") else "📌 Fixar", f"ep:p:{eid}:{page}")],
        [_btn("🗑️ Apagar", f"ep:d:{eid}:{page}")],
        [_btn("⬅️ Voltar", f"epl:{page}")],
    ]
    import ai
    if ai.enabled():
        rows.insert(1, [_btn("📝 Resumo", f"ep:s:{eid}:{page}"), _btn("❓ Perguntar", f"ep:a:{eid}:{page}")])
    return text, InlineKeyboardMarkup(rows)


async def _edit(q, page_tuple) -> None:
    text, kb = page_tuple
    try:
        await q.edit_message_text(text, reply_markup=kb, disable_web_page_preview=True)
    except Exception:
        pass


async def cmd_feed(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text, kb = feed_page(update.effective_user.id)
    await update.message.reply_text(text, reply_markup=kb, disable_web_page_preview=True)


async def on_ask_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Se a pessoa tá no meio de um "❓ perguntar", responde com base na transcrição. True = tratou."""
    eid = context.user_data.pop("ask_ep", None) if context.user_data is not None else None
    if not eid:
        return False
    import ai
    uid = update.effective_user.id
    question = (update.message.text or "").strip()
    if not question or question.lower() in ("cancelar", "/cancelar"):
        await update.message.reply_text("Pergunta cancelada.")
        return True
    ep = podcast.get_episode(uid, eid)
    text = podcast.get_transcript(uid, eid)
    if not ep or not text:
        await update.message.reply_text("Esse episódio não tá mais disponível.")
        return True
    msg = await update.message.reply_text("🤔 Pensando…")
    try:
        answer = await ai.ask(ep["title"], text, question)
    except Exception:
        log.exception("falha ao responder pergunta")
        answer = "❌ Não consegui responder agora."
    await msg.edit_text(answer[:4000], reply_markup=InlineKeyboardMarkup([[_btn(
        "❓ Outra pergunta", f"ep:a:{eid}:0")]]))
    return True


async def on_rename_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Se o usuário tá no meio de um "renomear", usa o texto como novo título. True = tratou."""
    pending = context.user_data.pop("rename_ep", None) if context.user_data is not None else None
    if not pending:
        return False
    uid = update.effective_user.id
    new = (update.message.text or "").strip()
    if not new or new.lower() in ("cancelar", "/cancelar"):
        await update.message.reply_text("Renomear cancelado.")
        return True
    if podcast.rename_episode(uid, pending, new):
        await update.message.reply_text(f"✏️ Renomeado pra “{new[:80]}”. Atualiza o feed no app.")
    else:
        await update.message.reply_text("Esse episódio não existe mais.")
    text, kb = feed_page(uid)
    await update.message.reply_text(text, reply_markup=kb, disable_web_page_preview=True)
    return True


async def on_freeze_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Admin tocou em 🧊 Congelar: o texto seguinte é o nome do modelo. True = tratou."""
    if context.user_data is None or not context.user_data.pop("freeze_name", None):
        return False
    import feedmodels
    name = (update.message.text or "").strip()
    if not name or name.lower() in ("cancelar", "/cancelar"):
        await update.message.reply_text("Congelar cancelado.")
        return True
    m = feedmodels.get(feedmodels.freeze(name))
    await update.message.reply_text(
        f"🧊 Congelado: {feedmodels.describe(m)}{' · ⭐ padrão' if m['default'] else ''}\n"
        "Os usuários pedem com /clonar (ou 📚 no /feed deles) e você aprova.")
    return True


async def on_user_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    uid = update.effective_user.id
    data = q.data
    if data == "noop_user":
        await q.answer()
        return
    if not (is_allowed(uid) and can(uid, "audio")):
        await q.answer("Sem permissão.", show_alert=True)
        return

    if data == "mfz" and uid == ADMIN_ID:  # 🧊 congelar: o próximo texto vira o nome
        context.user_data["freeze_name"] = True
        await q.answer()
        await q.message.reply_text("🧊 Qual o nome desse modelo? Manda o nome aqui (ou “cancelar”).")
        return
    if data.startswith(("mq:", "mql")):
        import feedmodels
        await feedmodels.on_user_button(update, context)
        return

    if data == "myopt":
        await q.answer("⚙️ Otimizando, te aviso quando acabar")
        try:
            await q.edit_message_reply_markup(InlineKeyboardMarkup([[_btn("⚙️ Otimizando…", "noop_user")]]))
        except Exception:
            pass

        asyncio.get_running_loop().create_task(
            jobq.run("optimize", context.bot, {"uid": uid, "chat_id": uid}))
        return

    if data.startswith("epl:"):
        await q.answer()
        await _edit(q, feed_page(uid, int(data.split(":")[1])))
        return

    # ep:<ação>:<id>:<página>
    _, action, eid, page = data.split(":")
    page = int(page)
    ep = podcast.get_episode(uid, eid)
    if not ep:
        await q.answer("Esse episódio não existe mais.")
        await _edit(q, feed_page(uid, page))
        return
    if action == "o":
        await q.answer()
        await _edit(q, episode_page(uid, ep, page))
    elif action == "p":
        on = podcast.toggle_pin(uid, eid)
        await q.answer("📌 Fixado: não vai sumir" if on else "Desafixado")
        await _edit(q, episode_page(uid, ep, page))
    elif action == "r":
        context.user_data["rename_ep"] = eid
        await q.answer()
        await context.bot.send_message(
            uid, f"✏️ Manda o novo nome pra “{ep['title'][:60]}” (ou “cancelar”).")
    elif action == "d":
        await q.answer()
        await _edit(q, (f"🗑️ Apagar “{ep['title'][:60]}”? Não dá pra desfazer.",
                        InlineKeyboardMarkup([[_btn("Sim, apagar", f"ep:D:{eid}:{page}"),
                                               _btn("Cancelar", f"ep:o:{eid}:{page}")]])))
    elif action == "s":  # 📝 resumo
        import ai
        if ep.get("summary"):
            await q.answer()
            await context.bot.send_message(uid, ai.format_summary(ep["title"], ep["summary"]),
                                           reply_markup=InlineKeyboardMarkup([[_btn(
                                               "❓ Perguntar sobre o episódio", f"ep:a:{eid}:{page}")]]))
        else:
            await q.answer("📝 Transcrevendo e resumindo… te mando quando ficar pronto.", show_alert=True)
            podcast.schedule_summaries(uid, [eid], chat_id=uid)
    elif action == "a":  # ❓ perguntar
        if not podcast.get_transcript(uid, eid):
            await q.answer("Ainda tô transcrevendo esse episódio. Te aviso quando der pra perguntar.", show_alert=True)
            podcast.schedule_summaries(uid, [eid], chat_id=uid)
            return
        context.user_data["ask_ep"] = eid
        await q.answer()
        await context.bot.send_message(uid, f"❓ Manda sua pergunta sobre “{ep['title'][:60]}” (ou “cancelar”).")
    elif action == "D":
        podcast.delete_episode(uid, eid)
        await q.answer("🗑️ Apagado")
        await _edit(q, feed_page(uid, page))

"""/feed do usuário: link, lista de episódios e ações em cada um (renomear, fixar, apagar, otimizar)."""
import asyncio
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

import jobq
import podcast
import tv
from config import ADMIN_ID
from users import can, is_allowed

log = logging.getLogger("x-video-bot.feedui")

PAGE_SIZE = 8
USER_PREFIXES = ("myopt", "noop_user", "ep:", "epl:", "mq:", "mql", "mfz", "fd:", "tvok:", "tvno", "tvout", "rc:")


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text, callback_data=data)


def _fmt_ep(uid: int, ep: dict) -> str:
    left = podcast.expires_in_days(uid, ep)
    tag = "📌" if ep.get("pinned") else ("∞" if left is None else f"{left:.0f}d")
    return f"{tag} {ep['title'][:40]}"


def feed_page(uid: int, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    k = podcast.active_feed(uid)
    series = podcast.is_series(k)
    eps = podcast.list_episodes(k)
    total = len(eps)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    ttl = podcast.ttl_days(k)
    n_feeds = len(podcast.user_feeds(uid))
    lines = [
        ("📺 " if series else "🎧 ") + (podcast.feed_name(k) if "." in k else "Seu feed"),
        "",
        f"🍿 Assistir no navegador: toca em ▶️ embaixo (já entra logado) · site: "
        f"{tv.home_url().rstrip('/').replace('https://', '')}",
        f"🔗 Feed (app de podcast): {podcast.feed_url(k)}",
        "",
    ]
    if series:
        lines.append(f"📼 {total} episódio(s) · 🗂️ temporada atual: {podcast.season(k)}")
    else:
        lines.append(f"📼 {total} episódio(s) · ⏱️ {'sem prazo' if ttl <= 0 else f'somem em {ttl:g} dias'}"
                     f" · 📌 fixado não some")
    if not total:
        lines += ["", "Vazio. Manda um vídeo aqui (ou toca em 📺 embaixo de um vídeo do bot) que ele vira episódio."
                  if series else "Vazio. Manda um arquivo de áudio aqui que ele entra no feed."]
    else:
        lines += ["", "Toca num episódio pra renomear, fixar ou apagar:"]
    if series:
        lines.append("🖼️ Capa: manda uma foto aqui.")
        if podcast.is_public(k):
            tok = podcast._token(k)
            lines.append(f"🌍 Público: qualquer um com o link de assistir vê · 👀 {podcast.viewers_now(tok)}/"
                         f"{podcast.max_viewers(k)} agora")
    rows = [[_btn(_fmt_ep(k, ep), f"ep:o:{ep['id']}:{page}")]
            for ep in eps[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]]
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(_btn("◀️", f"epl:{page - 1}"))
        nav.append(_btn(f"{page + 1}/{pages}", "noop_user"))
        if page < pages - 1:
            nav.append(_btn("▶️", f"epl:{page + 1}"))
        rows.append(nav)
    if series:
        rows.append([_btn("➕ Pôr vídeos recentes / do histórico", "fd:r")])
        rows.append([_btn(f"⏱️ Só vídeos ≥ {podcast.series_min_minutes(k)} min", "fd:mm"),
                     _btn(f"🤖 Automático: {'✅' if podcast.series_auto(k) else '❌'}", "fd:au")])
        mv = podcast.feed_meta(k).get("max_viewers")
        rows.append([_btn("🧹 Remover duplicados", "fd:dd")])
        rows.append([_btn(f"🌍 Público: {'✅' if podcast.is_public(k) else '❌'}", "fd:pb"),
                     _btn(f"👥 Até {podcast.max_viewers(k)}{' (auto)' if not mv else ''} juntos", "fd:mv")])
        rows.append([_btn(f"➕ Nova temporada ({podcast.season(k) + 1})", "fd:se"),
                     _btn("✏️ Renomear série", "fd:rn")])
    elif "." in k:
        rows.append([_btn("✏️ Renomear feed", "fd:rn")])
    nice = podcast.nice_url(k)
    rows.append([InlineKeyboardButton("▶️ Assistir no navegador (já logado)",
                                         url=tv.magic_link(uid, nice.replace(podcast.PUBLIC_URL, "") or "/"))])
    rows.append([_btn(f"👀 Assistindo agora ({len(podcast.watching(k))})", "fd:w"),
                 _btn(f"📚 Meus feeds ({n_feeds})", "fd:l")])
    pend = podcast.pending_optimize(k)
    if pend:
        rows.append([_btn(f"⚙️ Otimizar {pend} episódio(s) pesado(s)", "myopt")])
    import feedmodels
    if uid == feedmodels.ADMIN_ID and k == str(uid):
        if total:
            rows.append([_btn("🧊 Congelar como modelo (pra outros clonarem)", "mfz")])
        if feedmodels.models():
            rows.append([_btn(f"🧊 Ver modelos ({len(feedmodels.models())})", "mt")])
    elif feedmodels.models() and k == str(uid):
        rows.append([_btn("📚 Clonar um feed pronto", "mql")])
    lines.append("\n/feednovo troca o link · /feedlimpar apaga tudo")
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def episode_page(uid: int, ep: dict, page: int) -> tuple[str, InlineKeyboardMarkup]:
    k = podcast.active_feed(uid)
    left = podcast.expires_in_days(k, ep)
    prazo = "📌 fixado (não some)" if ep.get("pinned") else ("sem prazo" if left is None else f"some em {left:.1f} dias")
    mins = int(ep.get("duration") or 0) // 60
    icon = "📺" if ep.get("mime", "").startswith("video") else "🎧"
    text = (f"{icon} {ep['title']}\n\n⏱️ {mins} min · 💾 {ep['size'] / 1024 / 1024:.0f} MB\n🗓️ {prazo}")
    eid = ep["id"]
    rows = [
        [_btn("✏️ Renomear", f"ep:r:{eid}:{page}"),
         _btn("📌 Desafixar" if ep.get("pinned") else "📌 Fixar", f"ep:p:{eid}:{page}")],
        [_btn("📦 Mover pra outro feed", f"ep:m:{eid}:{page}"), _btn("✂️ Cortar", f"ep:c:{eid}:{page}")],
        [_btn("🗑️ Apagar", f"ep:d:{eid}:{page}")],
        [_btn("⬅️ Voltar", f"epl:{page}")],
    ]
    import ai
    if ai.enabled() and not podcast.is_series(k):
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
    k = podcast.active_feed(uid)
    ep = podcast.get_episode(k, eid)
    text = podcast.get_transcript(k, eid)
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
    if podcast.rename_episode(podcast.active_feed(uid), pending, new):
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
    if data.startswith("rc:"):
        import redcircle
        await redcircle.on_button(update, context, data)
        return
    if data.startswith(("tvok:", "tvno")):
        await tv.on_login_button(update, context)
        return
    if data == "tvout":
        await tv.on_logout_button(update, context)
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
            jobq.run("optimize", context.bot, {"uid": podcast.active_feed(uid), "chat_id": uid}))
        return

    if data.startswith("fd:"):
        await on_feeds_button(update, context, data)
        return

    if data.startswith("epl:"):
        await q.answer()
        await _edit(q, feed_page(uid, int(data.split(":")[1])))
        return

    # ep:<ação>:<id>:<página>
    _, action, eid, page = data.split(":")
    page = int(page)
    k = podcast.active_feed(uid)
    ep = podcast.get_episode(k, eid)
    if not ep:
        await q.answer("Esse episódio não existe mais.")
        await _edit(q, feed_page(uid, page))
        return
    if action == "o":
        await q.answer()
        await _edit(q, episode_page(uid, ep, page))
    elif action == "p":
        on = podcast.toggle_pin(k, eid)
        await q.answer("📌 Fixado: não vai sumir" if on else "Desafixado")
        await _edit(q, episode_page(uid, ep, page))
    elif action == "r":
        context.user_data["rename_ep"] = eid
        await q.answer()
        await context.bot.send_message(
            uid, f"✏️ Manda o novo nome pra “{ep['title'][:60]}” (ou “cancelar”).")
    elif action == "m":  # 📦 escolher o feed de destino
        others = [f for f in podcast.user_feeds(uid) if f != k]
        await q.answer()
        if not others:
            await _edit(q, ("📦 Você só tem um feed. Cria outro em /meusfeeds.",
                            InlineKeyboardMarkup([[_btn("⬅️ Voltar", f"ep:o:{eid}:{page}")]])))
            return
        rows = [[_btn(("📺 " if podcast.is_series(f) else "🎧 ")
                      + (podcast.feed_name(f) if "." in f else "Feed principal"), f"ep:M:{eid}:{i}")]
                for i, f in enumerate(others)]
        rows.append([_btn("⬅️ Voltar", f"ep:o:{eid}:{page}")])
        await _edit(q, (f"📦 Mover “{ep['title'][:60]}” pra qual feed?", InlineKeyboardMarkup(rows)))
    elif action == "M":
        others = [f for f in podcast.user_feeds(uid) if f != k]
        dst = others[page] if page < len(others) else None
        moved = dst and podcast.move_episode(k, eid, dst)
        if not moved:
            await q.answer("Não deu pra mover.", show_alert=True)
            return
        await q.answer(f"📦 Movido pra “{podcast.feed_name(dst) if '.' in dst else 'Feed principal'}”"
                       f" como {moved['title'][:40]}", show_alert=True)
        await _edit(q, feed_page(uid))
    elif action == "c":  # ✂️ cortar: o próximo texto diz como
        context.user_data["cut_ep"] = (k, eid)
        await q.answer()
        dur = int(ep.get("duration") or 0)
        await context.bot.send_message(
            uid, f"✂️ Cortar “{ep['title'][:60]}” ({dur // 3600}:{dur % 3600 // 60:02d}:{dur % 60:02d})\n\n"
                 "Manda:\n• o trecho pra manter: 10:00-45:30\n• ou pra dividir em partes: dividir 30 "
                 "(partes de 30 min)\n\nNão recomprime, é rapidinho. (ou “cancelar”)")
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
            podcast.schedule_summaries(k, [eid], chat_id=uid)
    elif action == "a":  # ❓ perguntar
        if not podcast.get_transcript(k, eid):
            await q.answer("Ainda tô transcrevendo esse episódio. Te aviso quando der pra perguntar.", show_alert=True)
            podcast.schedule_summaries(k, [eid], chat_id=uid)
            return
        context.user_data["ask_ep"] = eid
        await q.answer()
        await context.bot.send_message(uid, f"❓ Manda sua pergunta sobre “{ep['title'][:60]}” (ou “cancelar”).")
    elif action == "D":
        podcast.delete_episode(k, eid)
        await q.answer("🗑️ Apagado")
        await _edit(q, feed_page(uid, page))


# ---------------------------------------------------------------- 📚 vários feeds / séries

def feeds_page(uid: int) -> tuple[str, InlineKeyboardMarkup]:
    act = podcast.active_feed(uid)
    rows = []
    for k in podcast.user_feeds(uid):
        icon = "📺" if podcast.is_series(k) else "🎧"
        name = podcast.feed_name(k) if "." in k else "Feed principal"
        n = len(podcast.list_episodes(k))
        rows.append([_btn(f"{'● ' if k == act else ''}{icon} {name} · {n} ep"[:60], f"fd:o:{k}")])
    rows.append([_btn("➕ Novo feed de podcast", "fd:np"), _btn("➕ Nova série", "fd:ns")])
    if "." in act:
        rows.append([_btn("🗑️ Apagar o feed ativo", "fd:x")])
    text = ("📚 Seus feeds\n\nO marcado com ● é o ativo: é pra ele que vão os áudios/vídeos que você manda "
            "e o botão do feed embaixo dos vídeos. Toca num pra ativar e abrir.\n\n"
            "🎧 podcast = áudio · 📺 série = vídeo com temporadas (o app de podcast mostra T1E1, T1E2…)")
    return text, InlineKeyboardMarkup(rows)


async def cmd_feeds(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text, kb = feeds_page(update.effective_user.id)
    await update.message.reply_text(text, reply_markup=kb)


async def cmd_season(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    k = podcast.active_feed(uid)
    if not podcast.is_series(k):
        await update.message.reply_text("📺 O feed ativo não é uma série. Escolhe uma em /meusfeeds.")
        return
    args = context.args or []
    if args and args[0].isdigit():
        podcast.set_season(k, int(args[0]))
    elif not args:
        await update.message.reply_text(
            f"🗂️ “{podcast.feed_name(k)}” tá na temporada {podcast.season(k)}.\n"
            "Pra mudar: /temporada 2 (os próximos vídeos entram nela, numerados do 1).")
        return
    await update.message.reply_text(f"🗂️ Agora os vídeos entram na temporada {podcast.season(k)} "
                                    f"(próximo: E{podcast.next_episode_number(k, podcast.season(k))}).")


async def on_feed_name_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Nome do feed novo / renomear feed. True = tratou."""
    pend = context.user_data.pop("feed_name", None) if context.user_data is not None else None
    if not pend:
        return False
    uid = update.effective_user.id
    name = (update.message.text or "").strip()
    if not name or name.lower() in ("cancelar", "/cancelar"):
        await update.message.reply_text("Cancelado.")
        return True
    if pend == "rename":
        podcast.rename_feed(podcast.active_feed(uid), name)
        await update.message.reply_text(f"✏️ Agora se chama “{name[:80]}”. Atualiza o feed no app.")
    else:
        k = podcast.create_feed(uid, name, pend)
        import redcircle
        await redcircle.after_feed_created(context, uid, k)
        what = "📺 Série" if pend == "series" else "🎧 Feed"
        how = ("Manda os vídeos aqui (ou toca em 📺 embaixo de um vídeo do bot): cada um vira o próximo episódio "
               "da temporada 1. Nova temporada: /temporada 2. Capa: manda uma foto."
               if pend == "series" else "Os áudios que você mandar agora vão pra ele.")
        await update.message.reply_text(
            f"{what} “{name[:80]}” criado e ativo.\n\n🔗 {podcast.feed_url(k)}\n\n{how}",
            disable_web_page_preview=True)
    text, kb = feed_page(uid)
    await update.message.reply_text(text, reply_markup=kb, disable_web_page_preview=True)
    return True


async def on_feeds_button(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str) -> None:
    q = update.callback_query
    uid = update.effective_user.id
    parts = data.split(":", 2)
    act = parts[1]
    if act == "l":
        await q.answer()
        await _edit(q, feeds_page(uid))
    elif act == "o":
        podcast.set_active(uid, parts[2])
        await q.answer(f"● Ativo: {podcast.feed_name(parts[2]) if '.' in parts[2] else 'feed principal'}")
        await _edit(q, feed_page(uid))
    elif act in ("np", "ns"):
        context.user_data["feed_name"] = "series" if act == "ns" else "podcast"
        await q.answer()
        await q.message.reply_text(("📺 Qual o nome da série?" if act == "ns" else "🎧 Qual o nome do feed novo?")
                                   + " (ou “cancelar”)")
    elif act == "rn":
        context.user_data["feed_name"] = "rename"
        await q.answer()
        await q.message.reply_text("✏️ Qual o novo nome? (ou “cancelar”)")
    elif act == "r":  # lista de recentes pra marcar
        context.user_data["pick"] = set()
        await q.answer()
        await _edit(q, ("🔎 Buscando duração e autor dos vídeos…", InlineKeyboardMarkup([])))
        try:
            await podcast.fill_history_meta(uid, podcast.active_feed(uid))
        except Exception:
            log.exception("falha buscando dados dos vídeos antigos")
        await _edit(q, recent_page(uid, set()))
    elif act == "t":  # marca/desmarca
        pick = context.user_data.setdefault("pick", set())
        pick ^= {parts[2]}
        await q.answer()
        await _edit(q, recent_page(uid, pick))
    elif act == "T":  # marcar todos
        k = podcast.active_feed(uid)
        context.user_data["pick"] = {r["unique"] for r in podcast.candidates(uid, k)}
        await q.answer()
        await _edit(q, recent_page(uid, context.user_data["pick"]))
    elif act == "go":
        k = podcast.active_feed(uid)
        pick = context.user_data.pop("pick", set())
        items = [r for r in podcast.candidates(uid, k) if r["unique"] in pick]
        if not items:
            await q.answer("Marca pelo menos um.")
            return
        await q.answer(f"📺 Adicionando {len(items)}…")
        await _edit(q, feed_page(uid))
        asyncio.get_running_loop().create_task(podcast.add_recent(context.bot, k, uid, items))
    elif act == "mm":  # mínimo de duração: 0 → 5 → 10 → 20 → 0
        k = podcast.active_feed(uid)
        opts = [0, 5, 10, 20]
        cur = podcast.series_min_minutes(k)
        nxt = opts[(opts.index(cur) + 1) % len(opts)] if cur in opts else 5
        podcast.set_series_opt(k, min_minutes=nxt)
        await q.answer("⏱️ Qualquer duração" if not nxt else f"⏱️ Só vídeos com {nxt} min ou mais")
        await _edit(q, feed_page(uid))
    elif act == "au":
        k = podcast.active_feed(uid)
        on = not podcast.series_auto(k)
        podcast.set_series_opt(k, auto=on)
        await q.answer(f"🤖 Ligado: vídeo ≥ {podcast.series_min_minutes(k)} min que o bot te mandar entra sozinho"
                       if on else "🤖 Desligado", show_alert=on)
        await _edit(q, feed_page(uid))
    elif act == "dd":
        k = podcast.active_feed(uid)
        await q.answer("🧹 Procurando duplicados…")
        msg = await q.message.reply_text("🧹 Procurando duplicados…")

        async def run():
            try:
                gone = await podcast.dedupe(k, edit=msg.edit_text)
                text = ("✅ Nenhum duplicado." if not gone else
                        f"🧹 Removi {len(gone)} duplicado(s) e renumerei os episódios:\n"
                        + "\n".join(f"• {e['title'][:70]}" for e in gone[:20]))
                await msg.edit_text(text)
            except Exception:
                log.exception("falha ao remover duplicados")
                await msg.edit_text("❌ Não consegui verificar os duplicados.")
        asyncio.get_running_loop().create_task(run())
    elif act in ("w", "k", "K"):  # 👀 quem tá assistindo / derrubar
        k = podcast.active_feed(uid)
        if act == "k":
            lst = podcast.watching(k)
            i = int(parts[2])
            if i < len(lst):
                podcast.kick(k, lst[i]["dev"])
                await q.answer(f"🚫 Derrubado ({lst[i]['ua']}). Fica barrado {podcast.KICK_MINUTES} min.")
            else:
                await q.answer("Já saiu.")
        elif act == "K":
            n = podcast.kick(k)
            await q.answer(f"🧹 {n} derrubado(s). Barrados por {podcast.KICK_MINUTES} min; a vaga é sua.",
                           show_alert=True)
        else:
            await q.answer()
        await _edit(q, watching_page(uid))
    elif act == "pb":
        k = podcast.active_feed(uid)
        on = not podcast.is_public(k)
        podcast.set_series_opt(k, public=on)
        await q.answer(f"🌍 Público: manda o link ▶️ Assistir pra quem quiser. Até {podcast.max_viewers(k)} "
                       "assistem juntos; quem chegar com a lotação cheia espera vagar." if on else
                       "🔒 Privado de novo", show_alert=on)
        await _edit(q, feed_page(uid))
    elif act == "mv":  # auto → 1 → 2 → 3 → 5 → 10 → auto
        k = podcast.active_feed(uid)
        opts = [0, 1, 2, 3, 5, 10]
        cur = podcast.feed_meta(k).get("max_viewers") or 0
        nxt = opts[(opts.index(cur) + 1) % len(opts)] if cur in opts else 0
        podcast.set_series_opt(k, max_viewers=nxt)
        await q.answer(f"👥 Até {podcast.max_viewers(k)} ao mesmo tempo" + (" (calculado pelo peso dos vídeos)"
                                                                          if not nxt else ""))
        await _edit(q, feed_page(uid))
    elif act == "se":
        k = podcast.active_feed(uid)
        if podcast.is_series(k):
            podcast.set_season(k, podcast.season(k) + 1)
            await q.answer(f"🗂️ Temporada {podcast.season(k)}: os próximos vídeos entram nela")
        await _edit(q, feed_page(uid))
    elif act == "x":
        k = podcast.active_feed(uid)
        await q.answer()
        await _edit(q, (f"🗑️ Apagar “{podcast.feed_name(k)}” e todos os episódios? O link para de funcionar. "
                        "Não dá pra desfazer.",
                        InlineKeyboardMarkup([[_btn("Sim, apagar", "fd:X"), _btn("Cancelar", "fd:l")]])))
    elif act == "X":
        k = podcast.active_feed(uid)
        name = podcast.feed_name(k)
        podcast.delete_feed(k)
        await q.answer(f"🗑️ “{name}” apagado")
        await _edit(q, feeds_page(uid))


def _hms(sec) -> str:
    if sec is None:
        return "?"
    sec = int(sec)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


def _when(ts) -> str:
    if not ts:
        return ""
    from datetime import datetime, timedelta, timezone
    return datetime.fromtimestamp(ts, timezone(timedelta(hours=-3))).strftime("%d/%m")


def recent_page(uid: int, pick: set) -> tuple[str, InlineKeyboardMarkup]:
    k = podcast.active_feed(uid)
    items = podcast.candidates(uid, k)
    mins = podcast.series_min_minutes(k)
    if not items:
        return (f"📺 Nenhum vídeo {'com ' + str(mins) + ' min ou mais ' if mins else ''}fora da série.\n\n"
                "Os vídeos que o bot te mandar aparecem aqui.",
                InlineKeyboardMarkup([[_btn("⬅️ Voltar", "epl:0")]]))
    lines = [f"📺 Pôr em “{podcast.feed_name(k)}” (temporada {podcast.season(k)})",
             f"{'Só ≥ ' + str(mins) + ' min · ' if mins else ''}marca os números embaixo; entram do mais antigo "
             "pro mais novo.", ""]
    btns = []
    for n, r in enumerate(items, 1):
        mark = "✅" if r["unique"] in pick else "⬜"
        info = [f"⏱️ {_hms(r['dur'])}"]
        if r.get("author"):
            info.append(f"@{r['author']}")
        when = _when(r.get("posted") or (0 if r.get("old") else r.get("ts")))
        if when:
            info.append(when)
        if r.get("old"):
            info.append("🕘 antigo")
        lines.append(f"{mark} {n}. {r['title'][:90]}\n      {' · '.join(info)}")
        btns.append(_btn(f"{mark} {n} · {_hms(r['dur'])}", f"fd:t:{r['unique']}"))
    rows = [btns[i:i + 3] for i in range(0, len(btns), 3)]
    rows.append([_btn("☑️ Marcar todos", "fd:T"), _btn(f"➕ Adicionar ({len(pick)})", "fd:go")])
    rows.append([_btn("⬅️ Voltar", "epl:0")])
    if any(r["dur"] is None for r in items):
        lines.append("\n? = duração desconhecida: é checada na hora de adicionar (curto demais é pulado).")
    return "\n".join(lines)[:4000], InlineKeyboardMarkup(rows)


def watching_page(uid: int) -> tuple[str, InlineKeyboardMarkup]:
    import time
    k = podcast.active_feed(uid)
    lst = podcast.watching(k)
    lines = [f"👀 Assistindo “{podcast.feed_name(k) if '.' in k else 'seu feed'}” agora"]
    if podcast.is_public(k):
        lines[0] += f" ({len(lst)}/{podcast.max_viewers(k)})"
    lines.append("")
    rows = []
    now = time.time()
    for i, v in enumerate(lst):
        ip = v["ip"].rsplit(".", 1)[0] + ".x" if v["ip"].count(".") == 3 else v["ip"][:14]
        lines.append(f"{i + 1}. {v['ua']} · {ip} · há {int((now - v['since']) // 60)} min")
        rows.append(_btn(f"🚫 {i + 1}", f"fd:k:{i}"))
    if not lst:
        lines.append("Ninguém agora.")
    kb = [rows[j:j + 4] for j in range(0, len(rows), 4)]
    if lst:
        kb.append([_btn("🧹 Derrubar todos", "fd:K")])
    kb.append([_btn("🔄 Atualizar", "fd:w"), _btn("⬅️ Voltar", "epl:0")])
    lines.append(f"\nDerrubado fica barrado por {podcast.KICK_MINUTES} min (a página dele mostra que a vaga foi liberada).")
    return "\n".join(lines), InlineKeyboardMarkup(kb)


async def on_cut_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """✂️ Cortar/dividir episódio do feed. True = tratou."""
    pend = context.user_data.pop("cut_ep", None) if context.user_data is not None else None
    if not pend:
        return False
    import re

    import tools
    from progress import Progress
    k, eid = pend
    text = (update.message.text or "").strip().lower()
    if not text or text in ("cancelar", "/cancelar"):
        await update.message.reply_text("Cancelado.")
        return True
    ep = podcast.get_episode(k, eid)
    if not ep:
        await update.message.reply_text("Esse episódio não existe mais.")
        return True
    m = re.match(r"dividir\s+(\d+(?:[.,]\d+)?)", text)
    rng = None if m else tools.parse_range(text)
    if not m and not rng:
        context.user_data["cut_ep"] = pend
        await update.message.reply_text("Não entendi. Ex.: 10:00-45:30 ou dividir 30")
        return True
    msg = await update.message.reply_text("✂️ Começando…")

    async def edit(t):
        await msg.edit_text(t)

    async def run():
        try:
            async with Progress(edit, title=f"✂️ {ep['title'][:60]}") as pr:
                if m:
                    mins = float(m.group(1).replace(",", "."))
                    st = f"Dividindo em partes de {mins:g} min…"
                    pr.set(st, 0.0)
                    new = await asyncio.to_thread(podcast.split_episode, k, eid, mins, pr.cb(st))
                    done = (f"✅ Dividido em {len(new)} parte(s):\n" + "\n".join(f"• {e['title'][:70]}" for e in new)
                            if len(new) > 1 else "Já é mais curto que isso, nada pra dividir.")
                else:
                    start, end = rng
                    end = min(end, ep.get("duration") or end)
                    st = f"Mantendo {tools.fmt_time(start)}–{tools.fmt_time(end)}…"
                    pr.set(st, 0.0)
                    e = await asyncio.to_thread(podcast.trim_episode, k, eid, start, end, pr.cb(st))
                    done = f"✅ Cortado: agora tem {tools.fmt_time(e['duration'])}."
            await msg.edit_text(done)
        except Exception:
            log.exception("falha ao cortar episódio")
            await msg.edit_text("❌ Não consegui cortar esse episódio.")
    asyncio.get_running_loop().create_task(run())
    return True

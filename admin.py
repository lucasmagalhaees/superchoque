"""Painel do admin (/admin e páginas), pedidos de acesso, alertas e canal de disparo."""
import asyncio
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

import feedui
import groups
import jobq
import monitor
import podcast
import stats
from config import ADMIN_ID
from users import (
    PERM_KINDS, QUOTAS, SETTINGS, USERS, _move, _names, _save, can, default_quota, display_name,
    RATE_OPTIONS, fill_missing_names, get_quota, is_admin, perm_icons, quota_text, rate_seconds, set_quota,
    set_rate, toggle_perm,
)
from config import COOLDOWN

log = logging.getLogger("x-video-bot.admin")



async def alert_spam(context: ContextTypes.DEFAULT_TYPE, user, reason: str | None) -> None:
    if not reason or user.id == ADMIN_ID:
        return
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("🚫 Bloquear", callback_data=f"bl:{user.id}"),
        InlineKeyboardButton("🗑️ Remover", callback_data=f"rm:{user.id}"),
        InlineKeyboardButton("👌 Deixa", callback_data="ok"),
    ]])
    log.warning("possível spam de %s: %s", user.id, reason)
    await context.bot.send_message(
        ADMIN_ID, f"🚨 Possível spam\n{display_name(user)}\nid: {user.id}\n{reason}", reply_markup=kb,
    )


async def request_access(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if user.id in USERS["blocked"]:
        return
    if user.id in USERS["pending"]:
        await update.message.reply_text("⏳ Seu pedido já tá com o admin, aguarda.")
        return
    _move(user.id, "pending", display_name(user))
    await update.message.reply_text("📨 Pedido de acesso enviado pro admin. Te aviso quando ele aprovar.")
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Aprovar", callback_data=f"ap:{user.id}"),
        InlineKeyboardButton("❌ Recusar", callback_data=f"rc:{user.id}"),
        InlineKeyboardButton("🚫 Bloquear", callback_data=f"bl:{user.id}"),
    ]])
    await context.bot.send_message(
        ADMIN_ID, f"🔔 Pedido de acesso\n{display_name(user)}\nid: {user.id}", reply_markup=kb,
    )


# ---------------------------------------------------------------- painel do admin
# Navegação: /admin (home) → 👥 Usuários · 🎧 Feeds · 📊 Métricas · 💰 Custos · 🖥️ Sistema · 📢 Canal

def _kb(rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(rows)


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text, callback_data=data)


def _home() -> tuple[str, InlineKeyboardMarkup]:
    import breaker
    ch = SETTINGS.get("channel_title")
    paused = breaker.is_paused()
    text = (
        ("⛔ BOT PAUSADO: " + breaker.pause_reason() + "\n\n" if paused else "")
        + "👑 Painel do admin\n\n"
        f"👥 {len(USERS['approved'])} liberado(s) · ⏳ {len(USERS['pending'])} pendente(s) · "
        f"🚫 {len(USERS['blocked'])} bloqueado(s)\n"
        f"📢 Canal: {ch or 'nenhum'}"
    )
    rows = [
        [_btn(f"👥 Usuários{' (' + str(len(USERS['pending'])) + ' ⏳)' if USERS['pending'] else ''}", "dash"),
         _btn("🎧 Feeds", "fl")],
        [_btn("📊 Métricas", "stats"), _btn("💰 Custos", "costs")],
        [_btn("🖥️ Sistema", "sys"), _btn("📢 Canal", "ch")],
        [_btn(f"👥 Grupos ({len(groups.approved_groups())})", "gp")],
        [_btn("▶️ Retomar o bot", "cbr") if paused else _btn("⛔ Pausar o bot (emergência)", "cbp")],
        [_btn("📏 Cota padrão", "qu:def"), _btn("💾 Backup agora", "bk")],
    ]
    return text, _kb(rows)


def _dash() -> tuple[str, InlineKeyboardMarkup]:
    lines = ["👥 Usuários", "Toca no nome pra ver permissões e feed.", ""]
    rows = []
    sections = [("pending", "⏳ Pendentes"), ("approved", "✅ Liberados"), ("blocked", "🚫 Bloqueados")]
    for key, title in sections:
        lines.append(f"{title}: {len(USERS[key])}")
        for uid, name in USERS[key].items():
            if key == "pending":
                rows.append([_btn(f"⏳ {name}", "noop"), _btn("✅", f"ap:{uid}"), _btn("❌", f"rc:{uid}")])
            elif key == "approved":
                rows.append([_btn(f"⚙️ {name}  {perm_icons(uid)}", f"pu:{uid}")])
            else:
                rows.append([_btn(f"🚫 {name}", "noop"), _btn("↩️ Desbloquear", f"ub:{uid}")])
    rows.append([_btn("⬅️ Painel", "home"), _btn("🔄", "dash")])
    return "\n".join(lines), _kb(rows)


def _user_page(uid: int) -> tuple[str, InlineKeyboardMarkup]:
    name = USERS["approved"].get(uid, str(uid))
    rows = [[_btn(f"{label}: {'✅ pode' if can(uid, k) else '❌ não pode'}", f"tg:{uid}:{k}")]
            for k, label in PERM_KINDS.items()]
    q = get_quota(uid)
    qd = f"{q['daily']}/dia" if q["daily"] else "∞/dia"
    qm = f"{q['monthly_mb'] / 1024:g} GB/mês" if q["monthly_mb"] else "∞/mês"
    rows.append([_btn("🎧 Feed dele", f"fu:{uid}"), _btn(f"📏 Cota: {qd} · {qm}", f"qu:{uid}")])
    own = SETTINGS.get("rate", {}).get(str(uid))
    rows.append([_btn(("● " if own is None else "") + f"⏳ Padrão ({COOLDOWN}s)", f"rt:{uid}:d")])
    rows.append([_btn(("● " if own == s else "") + label, f"rt:{uid}:{s}") for s, label in RATE_OPTIONS])
    rows.append([_btn("🗑️ Remover", f"rm:{uid}"), _btn("🚫 Bloquear", f"bl:{uid}")])
    rows.append([_btn("⬅️ Usuários", "dash")])
    gap = rate_seconds(uid)
    return (f"⚙️ {name}\nid: {uid}\n{quota_text(uid)}\n⏳ Rate limit: "
            f"{'sem limite' if gap <= 0 else f'1 link a cada {gap}s'}\n\nPermissões (toca pra trocar):"), _kb(rows)


DAILY_OPTS = [(0, "∞"), (10, "10"), (30, "30"), (100, "100")]
MONTHLY_OPTS = [(0, "∞"), (1024, "1 GB"), (5120, "5 GB"), (20480, "20 GB")]


def _quota_page(target: str) -> tuple[str, InlineKeyboardMarkup]:
    """target = uid (cota da pessoa) ou "def" (cota padrão de todo mundo)."""
    if target == "def":
        q, title = default_quota(), "📏 Cota padrão (vale pra quem não tem cota própria)"
        back = _btn("⬅️ Painel", "home")
    else:
        uid = int(target)
        q = get_quota(uid)
        title = f"📏 Cota de {_names().get(uid, uid)}\n{quota_text(uid)}"
        back = _btn("⬅️ Usuário", f"pu:{uid}")
    rows = [[_btn("Pedidos/dia:", "noop")] + [
                _btn(("● " if q["daily"] == v else "") + lbl, f"qd:{target}:{v}") for v, lbl in DAILY_OPTS],
            [_btn("Tráfego/mês:", "noop")] + [
                _btn(("● " if q["monthly_mb"] == v else "") + lbl, f"qm:{target}:{v}") for v, lbl in MONTHLY_OPTS]]
    if target != "def":
        rows.append([_btn("↩️ Usar a cota padrão", f"qr:{target}")])
    rows.append([back])
    return title + "\n\n∞ = sem limite. Tráfego = vídeos/áudios enviados + episódios tocados no feed.", _kb(rows)


TTL_OPTIONS = [(1, "1 dia"), (7, "7 dias"), (30, "30 dias"), (0, "Sem prazo")]


def _feed_people() -> list[int]:
    return [ADMIN_ID] + [u for u in USERS["approved"] if u != ADMIN_ID]


def _feeds_list() -> tuple[str, InlineKeyboardMarkup]:
    names = _names()
    rows = []
    for uid in _feed_people():
        info = podcast.feed_info(uid)
        ttl = podcast.ttl_days(uid)
        prazo = "∞" if ttl <= 0 else f"{ttl:g}d"
        lock = " 🔒" if podcast.single_device(uid) else ""
        extra = len(podcast.user_feeds(uid)) - 1
        more = f" · +{extra} feed(s)" if extra else ""
        rows.append([_btn(f"🎧 {names.get(uid, uid)} · {info['count']} ep · {prazo}{lock}{more}", f"fu:{uid}")])
    import feedmodels
    rows.append([_btn(f"🧊 Modelos de feed ({len(feedmodels.models())})", "mt")])
    cut = podcast.part_minutes()
    rows.append([_btn(("● " if cut == m else "") + label, f"fc:{m}") for m, label in podcast.CUT_OPTIONS])
    rows.append([_btn("⬅️ Painel", "home")])
    cut_txt = "não corta (episódio inteiro)" if cut <= 0 else f"corta em partes de {cut:g} min"
    return ("🎧 Feeds\nCada pessoa tem o próprio feed e a própria configuração.\n\n"
            f"✂️ Podcasts longos (vale pra todos): {cut_txt}"), _kb(rows)


def _feed_page(uid: int) -> tuple[str, InlineKeyboardMarkup]:
    name = _names().get(uid, str(uid))
    ttl = podcast.ttl_days(uid)
    lock = podcast.single_device(uid)
    info = podcast.feed_info(uid)
    rows = [[_btn(("● " if ttl == d else "") + label, f"fs:{uid}:ttl:{d}") for d, label in TTL_OPTIONS]]
    rows.append([_btn(f"🔒 1 dispositivo por vez: {'✅ ligado' if lock else '❌ desligado'}", f"fs:{uid}:lock")])
    rows.append([_btn("🔑 Gerar link novo", f"fs:{uid}:new"), _btn("🗑️ Limpar episódios", f"fs:{uid}:clr")])
    pend = podcast.pending_optimize(uid)
    if pend:
        rows.append([_btn(f"⚙️ Otimizar {pend} episódio(s) antigo(s)", f"fs:{uid}:opt")])
    rows.append([_btn("⬅️ Feeds", "fl")] + ([_btn("⚙️ Usuário", f"pu:{uid}")] if uid in USERS["approved"] else []))
    prazo = "sem prazo" if ttl <= 0 else f"{ttl:g} dia(s)"
    text = (
        f"🎧 Feed de {name}\n\n"
        f"🔗 {podcast.feed_url(uid)}\n\n"
        f"📼 {info['count']} episódio(s) · {info['bytes'] / 1024 / 1024:.0f} MB\n"
        f"⏱️ Episódios somem depois de: {prazo}\n"
        f"🔒 1 dispositivo por vez: {'ligado' if lock else 'desligado'} "
        f"(janela de {podcast.LOCK_MINUTES:g} min)"
    )
    return text, _kb(rows)


def _channel_page() -> tuple[str, InlineKeyboardMarkup]:
    cid, title = SETTINGS.get("channel_id"), SETTINGS.get("channel_title")
    auto = SETTINGS.get("channel_auto", False)
    if cid:
        text = (
            f"📢 Canal: {title}\n\n"
            "Nos vídeos que você baixar aparece o botão “📢 Postar no canal”.\n"
            f"🤖 Postar automático: {'ligado (todo vídeo seu vai direto)' if auto else 'desligado'}"
        )
        rows = [[_btn(f"🤖 Automático: {'✅' if auto else '❌'}", "cs:auto")],
                [_btn("🔌 Desconectar canal", "cs:off")]]
    else:
        text = (
            "📢 Nenhum canal configurado.\n\n"
            "1. Me adiciona como admin do canal, com permissão de postar.\n"
            "2. Eu te mando aqui um botão pra confirmar o canal.\n\n"
            "Ou manda /canal @nome_do_canal (canal público)."
        )
        rows = []
    rows.append([_btn("⬅️ Painel", "home")])
    return text, _kb(rows)


async def _show(update_or_q, text_kb, edit: bool) -> None:
    text, kb = text_kb
    if edit:
        try:
            await update_or_q.edit_message_text(text, reply_markup=kb, disable_web_page_preview=True)
        except Exception:
            pass  # "message is not modified"
    else:
        await update_or_q.message.reply_text(text, reply_markup=kb, disable_web_page_preview=True)


def _report(fn, back="home", refresh="") -> tuple[str, InlineKeyboardMarkup]:
    return fn(), _kb([[_btn("⬅️ Painel", back), _btn("🔄 Atualizar", refresh)]])


def _stats_page() -> tuple[str, InlineKeyboardMarkup]:
    names = _names()
    rows, row = [], []
    for uid, _, _ in stats.ranking()[:10]:
        row.append(_btn(f"👤 {stats._short(names.get(int(uid), uid))}"[:30], f"su:{uid}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([_btn("⬅️ Painel", "home"), _btn("🔄 Atualizar", "stats")])
    return stats.report(names), _kb(rows)


PAGES = {
    "home": lambda: _home(),
    "dash": lambda: _dash(),
    "fl": lambda: _feeds_list(),
    "ch": lambda: _channel_page(),
    "gp": lambda: groups.groups_page(),
    "stats": lambda: _stats_page(),
    "costs": lambda: _report(lambda: stats.costs_report(_names()), refresh="costs"),
    "sys": lambda: _report(monitor.status_text, refresh="sys"),
}


def admin_cmd(page: str):
    """/admin, /usuarios, /feeds, /stats, /custos, /sistema: abre a página direto."""
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_admin(update):
            return
        await fill_missing_names(context.bot)
        await _show(update, PAGES[page](), edit=False)
    return handler


async def cmd_channel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        return
    if context.args:
        ref = context.args[0]
        try:
            chat = await context.bot.get_chat(ref if ref.startswith("@") or ref.lstrip("-").isdigit() else "@" + ref)
            me = await context.bot.get_chat_member(chat.id, context.bot.id)
            if me.status != "administrator":
                await update.message.reply_text("Ainda não sou admin desse canal. Me adiciona como admin e tenta de novo.")
                return
        except Exception:
            await update.message.reply_text("Não achei esse canal ou não tenho acesso a ele.")
            return
        _set_channel(chat.id, chat.title or ref)
        await update.message.reply_text(f"📢 Canal configurado: {chat.title}")
    await _show(update, _channel_page(), edit=False)


def _set_channel(cid: int | None, title: str | None = None) -> None:
    if cid is None:
        for k in ("channel_id", "channel_title", "channel_auto"):
            SETTINGS.pop(k, None)
    else:
        SETTINGS["channel_id"], SETTINGS["channel_title"] = cid, title
    _save()


async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/pausar: desliga tudo na hora (sem confirmação: é o botão de emergência)."""
    if not is_admin(update):
        return
    import breaker
    n = breaker.pause("pelo admin (/pausar)")
    await update.message.reply_text(
        f"⛔ Bot PAUSADO. {n} tarefa(s) cancelada(s), fila esvaziada. Ninguém recebe nada.\n"
        "Continua pausado mesmo se reiniciar. Pra voltar: /retomar",
        reply_markup=_kb([[_btn("▶️ Retomar", "cbr")]]))


async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        return
    import breaker
    if not breaker.is_paused():
        await update.message.reply_text("O bot não tá pausado.")
        return
    breaker.resume()
    await update.message.reply_text("▶️ Bot retomado.")


async def cmd_backup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        return
    import backup
    await backup.send_backup(context.bot, reason="manual")


async def cmd_restore(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Responde a mensagem do backup com /restaurar."""
    if not is_admin(update):
        return
    import backup
    reply = update.message.reply_to_message
    doc = reply.document if reply else None
    if not doc or not (doc.file_name or "").startswith(backup.PREFIX):
        await update.message.reply_text("Responde a mensagem de um backup (o arquivo .tar.gz) com /restaurar.")
        return
    context.bot_data["restore_file_id"] = doc.file_id
    await update.message.reply_text(
        f"♻️ Restaurar “{doc.file_name}”?\n\nIsso SUBSTITUI usuários, permissões, cotas, métricas, configurações "
        "e a lista de episódios pelo que tá no backup. Os áudios do feed não são mexidos.",
        reply_markup=_kb([[_btn("Sim, restaurar", "rs:ok"), _btn("Cancelar", "ok")]]))


async def on_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Quando me adicionam como admin de um canal, pergunto pro admin se é pra usar ele."""
    if await groups.on_group_membership(update, context):
        return
    cm = update.my_chat_member
    if cm.chat.type != "channel":
        return
    if cm.new_chat_member.status == "administrator":
        await context.bot.send_message(
            ADMIN_ID, f"📢 Virei admin do canal “{cm.chat.title}”. Usar ele pros disparos?",
            reply_markup=_kb([[_btn("✅ Usar esse canal", f"cs:set:{cm.chat.id}"), _btn("Não", "ok")]]),
        )
    elif SETTINGS.get("channel_id") == cm.chat.id:
        _set_channel(None)
        await context.bot.send_message(ADMIN_ID, f"📢 Saí do canal “{cm.chat.title}” (ou perdi o admin). Desconectei.")


async def post_to_channel(bot, chat_id: int, message_id: int) -> bool:
    cid = SETTINGS.get("channel_id")
    if not cid:
        return False
    await bot.copy_message(cid, chat_id, message_id)
    stats._bump(ADMIN_ID, "channel_posts")
    return True


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    # botões do próprio usuário no /feed (episódios, otimizar) não são de admin
    if q.data.startswith(feedui.USER_PREFIXES):
        await feedui.on_user_button(update, context)
        return
    if not is_admin(update):
        await q.answer("Só o admin.", show_alert=True)
        return
    data = q.data

    if data == "noop":
        await q.answer()
        return
    if data == "ok":  # alerta ignorado / "não"
        await q.answer("Ok.")
        try:
            await q.edit_message_reply_markup(None)
        except Exception:
            pass
        return

    if data == "ytu":  # 🔄 atualizar yt-dlp
        import ytdlp_update
        await ytdlp_update.on_button(q, context)
        return
    if data.startswith("bk:"):  # 🔔 lembrete da programação do Bunker
        import pagewatch
        await pagewatch.on_button(q, context, data)
        return
    if data.startswith(("mca:", "mcr:", "mt")):  # 🧊 modelos de feed
        import feedmodels
        await feedmodels.on_admin_button(q, context, data)
        return

    # páginas simples
    if data in PAGES:
        await q.answer()
        if data in ("dash", "fl", "stats", "costs", "home"):
            await fill_missing_names(context.bot)
        await _show(q, PAGES[data](), edit=True)
        return

    if data.startswith("su:"):  # métricas de uma pessoa
        await q.answer()
        await _show(q, (stats.user_report(int(data[3:]), _names()),
                        _kb([[_btn("⬅️ Métricas", "stats"), _btn("🔄", data)]])), edit=True)
        return

    # disparo pro canal (botão embaixo do vídeo)
    if data == "cp":
        try:
            ok = await post_to_channel(context.bot, q.message.chat_id, q.message.message_id)
        except Exception:
            log.exception("falha ao postar no canal")
            await q.answer("❌ Não consegui postar. Ainda sou admin do canal?", show_alert=True)
            return
        if not ok:
            await q.answer("Nenhum canal configurado: /canal", show_alert=True)
            return
        await q.answer("📢 Postado!")
        try:
            await q.edit_message_reply_markup(_kb([[_btn("✅ Postado no canal", "noop")]]))
        except Exception:
            pass
        return

    # canal
    if data.startswith("cs:"):
        parts = data.split(":")
        if parts[1] == "set":
            cid = int(parts[2])
            try:
                chat = await context.bot.get_chat(cid)
                _set_channel(cid, chat.title)
                await q.answer(f"📢 Canal: {chat.title}")
            except Exception:
                await q.answer("Não consegui acessar esse canal.", show_alert=True)
        elif parts[1] == "auto":
            SETTINGS["channel_auto"] = not SETTINGS.get("channel_auto", False)
            _save()
            await q.answer("🤖 Automático " + ("ligado" if SETTINGS["channel_auto"] else "desligado"))
        elif parts[1] == "off":
            _set_channel(None)
            await q.answer("Canal desconectado.")
        await _show(q, _channel_page(), edit=True)
        return

    # ⛔ circuit breaker
    if data in ("cbp", "cbp!", "cbr"):
        import breaker
        if data == "cbp":
            await q.answer()
            await _show(q, ("⛔ Pausar o bot? Ninguém recebe nada e as tarefas em andamento são canceladas, "
                            "até você retomar.", _kb([[_btn("⛔ Sim, pausar", "cbp!"), _btn("Cancelar", "home")]])),
                        edit=True)
            return
        if data == "cbp!":
            n = breaker.pause("pelo admin")
            await q.answer(f"⛔ Pausado ({n} tarefa(s) cancelada(s))", show_alert=True)
        else:
            breaker.resume()
            await q.answer("▶️ Bot retomado")
        await _show(q, _home(), edit=True)
        return

    # grupos: liberar / sair
    if data.startswith(("ga:", "gx:")):
        await groups.admin_group_button(q, context, data)
        return
    if data.startswith("gm:"):  # trocar modo do grupo
        mode = groups.toggle_mode(int(data.split(":")[1]))
        await q.answer(groups.MODES[mode])
        await _show(q, groups.groups_page(), edit=True)
        return
    if data == "gd":  # modo padrão de todos os grupos
        mode = groups.toggle_default_mode()
        await q.answer("Padrão: " + groups.MODES[mode])
        await _show(q, groups.groups_page(), edit=True)
        return
    if data.startswith("gr:"):  # grupo volta pro padrão
        groups.reset_mode(int(data.split(":")[1]))
        await q.answer("Voltou pro padrão")
        await _show(q, groups.groups_page(), edit=True)
        return

    # cotas
    if data.startswith(("qu:", "qd:", "qm:", "qr:")):
        kind, target, *rest = data.split(":")
        uid = None if target == "def" else int(target)
        if kind == "qd":
            set_quota(uid, daily=int(rest[0]))
            await q.answer("Salvo")
        elif kind == "qm":
            set_quota(uid, monthly_mb=int(rest[0]))
            await q.answer("Salvo")
        elif kind == "qr":
            QUOTAS.pop(str(uid), None)
            _save()
            await q.answer("Voltou pra cota padrão")
        else:
            await q.answer()
        await _show(q, _quota_page(target), edit=True)
        return

    # restaurar backup (confirmado)
    if data == "rs:ok":
        import backup
        fid = context.bot_data.pop("restore_file_id", None)
        if not fid:
            await q.answer("Expirou. Manda /restaurar de novo.", show_alert=True)
            return
        await q.answer("♻️ Restaurando…")
        try:
            f = await context.bot.get_file(fid)
            data_bytes = bytes(await f.download_as_bytearray())
            restored = await asyncio.to_thread(backup.restore_backup, data_bytes)
            await q.edit_message_text(f"✅ Restaurado: {len(restored)} arquivo(s). Já tá valendo.")
        except Exception as e:
            log.exception("falha ao restaurar backup")
            await q.edit_message_text(f"❌ Não restaurei: {e}")
        return

    # backup na hora
    if data == "bk":
        await q.answer("💾 Gerando backup…")
        import backup
        await backup.send_backup(context.bot, reason="manual")
        return

    # feed de uma pessoa
    if data.startswith("fu:"):
        await q.answer()
        await _show(q, _feed_page(int(data.split(":")[1])), edit=True)
        return
    if data.startswith("fc:"):
        m = float(data.split(":")[1])
        podcast.set_part_minutes(m)
        await q.answer("✂️ " + ("Episódio inteiro" if m <= 0 else f"Partes de {m:g} min"))
        await _show(q, _feeds_list(), edit=True)
        return
    if data.startswith("fs:"):
        _, uid, action, *rest = data.split(":")
        uid = int(uid)
        if action == "ttl":
            days = float(rest[0])
            podcast.set_ttl_days(uid, days)
            await q.answer("Prazo: " + ("sem prazo" if days <= 0 else f"{days:g} dia(s)"))
        elif action == "lock":
            on = podcast.toggle_single_device(uid)
            await q.answer("🔒 " + ("ligado" if on else "desligado"))
        elif action == "new":
            url = podcast.reset_token(uid)
            await q.answer("🔑 Link novo gerado")
            if uid != ADMIN_ID:
                try:
                    await context.bot.send_message(
                        uid, f"🔑 O link do seu feed mudou:\n{url}\n\nTroca no app de podcast.",
                        disable_web_page_preview=True)
                except Exception:
                    pass
        elif action == "clr":
            await q.answer()
            name = _names().get(uid, uid)
            await _show(q, (f"🗑️ Apagar TODOS os episódios do feed de {name}? Não dá pra desfazer.",
                            _kb([[_btn("Sim, apagar", f"fs:{uid}:clr!"), _btn("Cancelar", f"fu:{uid}")]])),
                        edit=True)
            return
        elif action == "opt":
            await q.answer("⚙️ Otimizando em segundo plano, te aviso quando acabar")

            asyncio.get_running_loop().create_task(jobq.run(
                "optimize", context.bot,
                {"uid": uid, "chat_id": ADMIN_ID, "label": f" do feed de {_names().get(uid, uid)}"}))
        elif action == "clr!":
            n = podcast.clear_feed(uid)
            await q.answer(f"🗑️ {n} episódio(s) apagado(s)")
        await _show(q, _feed_page(uid), edit=True)
        return

    # permissões
    if data.startswith("rt:"):  # rate limit da pessoa
        _, uid, v = data.split(":")
        set_rate(int(uid), None if v == "d" else int(v))
        gap = rate_seconds(int(uid))
        await q.answer("⏳ " + ("sem limite" if gap <= 0 else f"1 link a cada {gap}s"))
        await _show(q, _user_page(int(uid)), edit=True)
        return
    if data.startswith(("pu:", "tg:")):
        parts = data.split(":")
        uid = int(parts[1])
        if uid not in USERS["approved"]:
            await q.answer("Esse usuário não tá mais liberado.")
            await _show(q, _dash(), edit=True)
            return
        if parts[0] == "tg":
            toggle_perm(uid, parts[2])
            await q.answer(f"{PERM_KINDS[parts[2]]}: {'liberado' if can(uid, parts[2]) else 'bloqueado'}")
        else:
            await q.answer()
        await _show(q, _user_page(uid), edit=True)
        return

    # aprovar / recusar / remover / bloquear / desbloquear
    action, uid = data.split(":")
    uid = int(uid)
    name = next((USERS[k][uid] for k in USERS if uid in USERS[k]), str(uid))
    notify = None
    if action == "ap":
        _move(uid, "approved", name)
        notify = "✅ Acesso liberado! Manda /ajuda pra ver o que dá pra fazer."
        msg = f"✅ {name} liberado"
    elif action == "rc":
        _move(uid, None)  # pode pedir de novo depois
        notify = "❌ Seu pedido foi recusado."
        msg = f"❌ {name} recusado"
    elif action == "rm":
        _move(uid, None)
        notify = "Seu acesso foi removido."
        msg = f"🗑️ {name} removido"
    elif action == "bl":
        _move(uid, "blocked", name)  # bloqueado não consegue pedir de novo
        msg = f"🚫 {name} bloqueado"
    elif action == "ub":
        _move(uid, None)
        msg = f"↩️ {name} desbloqueado"
    else:
        await q.answer()
        return
    await q.answer(msg)
    if notify:
        try:
            await context.bot.send_message(uid, notify)
        except Exception:
            log.warning("não consegui avisar %s", uid)
    await _show(q, _dash(), edit=True)

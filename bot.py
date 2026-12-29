"""Superchoque bot: ponto de entrada. Registra os handlers e sobe o bot (polling) + servidor do feed."""
import asyncio
import logging

from telegram import Update
from telegram.ext import (
    Application, CallbackQueryHandler, ChatMemberHandler, CommandHandler, InlineQueryHandler,
    MessageHandler, filters,
)

import ytdlp_update  # tem que vir antes de qualquer import do yt_dlp
import feedmodels
import feedui
import pagewatch
import tv
import backup
import breaker
import jobq
import jobs
import monitor
import follows
import groups
import podcast
import tools
import web  # noqa: F401  (registra as rotas do painel web no servidor do feed)
from admin import (
    admin_cmd, alert_spam, cmd_backup, cmd_channel, cmd_pause, cmd_restore, cmd_resume, on_button,
    on_my_chat_member,
)
from config import ADMIN_ID, DATA_DIR, LOCAL_API, LOCAL_API_URL, TOKEN
from handlers import (
    cmd_download_group, cmd_quality, cmd_quota, handle, help_text, need_perm, on_inline, on_media_button, only_allowed, start,
)
from users import USERS, _names, can

ROUTE_MODULES = (tv,)  # registram rotas web ao importar (/tv, /s)
log = logging.getLogger("x-video-bot")



def logout_cloud_once() -> None:
    """Antes de usar o servidor local, o bot precisa sair da API pública (uma vez só)."""
    marker = DATA_DIR / ".cloud_logged_out"
    if marker.exists():
        return
    import urllib.error
    import urllib.request
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{TOKEN}/logOut", timeout=20) as r:
            log.info("logOut da API pública: %s", r.read().decode())
    except urllib.error.HTTPError as e:
        # 401 = já tinha saído antes; tudo certo
        log.info("logOut da API pública respondeu %s (ok se já tinha saído)", e.code)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("ok")


async def post_init(app) -> None:
    await podcast.start_server(app)
    asyncio.get_running_loop().create_task(monitor.run(app))
    asyncio.get_running_loop().create_task(jobs.weekly_report_loop(app))
    asyncio.get_running_loop().create_task(jobs.heartbeat_loop())
    asyncio.get_running_loop().create_task(backup.backup_loop(app))
    asyncio.get_running_loop().create_task(follows.follow_loop(app))
    asyncio.get_running_loop().create_task(pagewatch.watch_loop(app))
    asyncio.get_running_loop().create_task(pagewatch.remind_loop(app))
    asyncio.get_running_loop().create_task(ytdlp_update.daily_loop(app))
    await jobq.resume(app.bot)  # retoma o que um deploy/restart interrompeu
    # menu de comandos do "/": usuários veem o básico, o admin vê tudo
    from telegram import BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeChat
    user_cmds = [
        BotCommand("start", "Começar / como usar"),
        BotCommand("feed", "Seu feed de podcast (link e episódios)"),
        BotCommand("feednovo", "Gerar link novo do feed"),
        BotCommand("feedlimpar", "Apagar todos os episódios do feed"),
        BotCommand("ajustes", "Qualidade e legenda dos vídeos"),
        BotCommand("buscar", "Buscar nos vídeos já baixados"),
        BotCommand("salvos", "Seus vídeos salvos"),
        BotCommand("favorito", "Grupo favorito (manda dentro do grupo)"),
        BotCommand("seguir", "Seguir canal do YouTube (Shorts novos chegam sozinhos)"),
        BotCommand("seguindo", "Canais que você segue"),
        BotCommand("cota", "Quanto você já usou"),
        BotCommand("tv", "🍿 Superchoque TV: assistir no navegador/TV"),
        BotCommand("meusfeeds", "📚 Meus feeds e séries (criar, trocar o ativo)"),
        BotCommand("temporada", "🗂️ Temporada da série ativa"),
        BotCommand("clonar", "📚 Clonar um feed de podcast pronto"),
        BotCommand("ajuda", "Comandos e dicas"),
    ]
    admin_cmds = user_cmds + [
        BotCommand("admin", "👑 Painel do admin"),
        BotCommand("usuarios", "👥 Usuários e permissões"),
        BotCommand("feeds", "🎧 Feeds de todo mundo"),
        BotCommand("congelar", "🧊 Congelar meu feed como modelo (/congelar Nome)"),
        BotCommand("stats", "📊 Métricas de uso"),
        BotCommand("custos", "💰 Custos do Fly"),
        BotCommand("sistema", "🖥️ CPU, RAM e disco"),
        BotCommand("canal", "📢 Canal pros disparos"),
        BotCommand("web", "🌐 Link do painel web"),
        BotCommand("backup", "💾 Backup dos dados agora"),
        BotCommand("pausar", "⛔ Pausar o bot (emergência)"),
        BotCommand("retomar", "▶️ Retomar o bot"),
    ]
    try:
        await app.bot.set_my_commands(user_cmds, scope=BotCommandScopeAllPrivateChats())
        await app.bot.set_my_commands(admin_cmds, scope=BotCommandScopeChat(ADMIN_ID))
        from telegram import BotCommandScopeAllGroupChats
        await app.bot.set_my_commands([BotCommand("baixar", "Baixar o vídeo de um link (ou responde a mensagem)"),
                                       BotCommand("favorito", "⭐ Usar esse grupo como favorito")],
                                      scope=BotCommandScopeAllGroupChats())
    except Exception:
        log.exception("não consegui registrar o menu de comandos")


def main() -> None:
    builder = (
        Application.builder().token(TOKEN)
        .read_timeout(60).write_timeout(600).concurrent_updates(True)
        .post_init(post_init)
        .rate_limiter(breaker.BreakerLimiter())  # ⛔ circuit breaker em toda chamada da API
    )
    if LOCAL_API:
        logout_cloud_once()
        builder = (
            builder.base_url(f"{LOCAL_API_URL}/bot")
            .base_file_url(f"{LOCAL_API_URL}/file/bot")
            .local_mode(True)
        )
    app = builder.build()
    app.bot_data["alert_spam"] = alert_spam  # usado pelo podcast.py
    app.bot_data["can"] = can
    app.bot_data["names"] = _names  # usado no alerta de feed compartilhado
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("ajuda", only_allowed(
        lambda u, c: u.message.reply_text(help_text(u.effective_user.id, c.bot.username)))))
    for cmd, page in (("admin", "home"), ("usuarios", "dash"), ("feeds", "fl"),
                      ("stats", "stats"), ("custos", "costs"), ("sistema", "sys")):
        app.add_handler(CommandHandler(cmd, admin_cmd(page)))
    app.add_handler(CommandHandler("canal", cmd_channel))
    app.add_handler(CommandHandler("backup", cmd_backup))
    app.add_handler(CommandHandler("pausar", cmd_pause))
    app.add_handler(CommandHandler("retomar", cmd_resume))
    app.add_error_handler(on_error)
    app.add_handler(CommandHandler("restaurar", cmd_restore))
    app.add_handler(CommandHandler("web", cmd_web))
    app.add_handler(CommandHandler(["ajustes", "qualidade"], only_allowed(cmd_quality)))
    app.add_handler(CommandHandler("cota", only_allowed(cmd_quota)))
    app.add_handler(CommandHandler("buscar", only_allowed(tools.cmd_search)))
    app.add_handler(CommandHandler("salvos", only_allowed(tools.cmd_saved)))
    app.add_handler(CommandHandler("favorito", groups.cmd_favorite))  # funciona no grupo e no privado
    app.add_handler(MessageHandler(filters.StatusUpdate.USERS_SHARED, groups.on_user_shared))
    app.add_handler(CommandHandler("baixar", cmd_download_group))
    app.add_handler(CommandHandler("seguir", only_allowed(follows.cmd_follow)))  # checa yt/audio lá dentro
    app.add_handler(CommandHandler("seguindo", only_allowed(follows.cmd_following)))
    app.add_handler(CommandHandler("programacao", pagewatch.cmd_schedule))
    app.add_handler(CommandHandler("ytdlp", ytdlp_update.cmd_ytdlp))
    app.add_handler(ChatMemberHandler(on_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    # botões dos usuários (qualidade, só o áudio, pro feed) antes do roteador geral
    app.add_handler(CallbackQueryHandler(on_media_button, pattern=r"^(q|va|vf|uq|uc|uf|fg|pg|gf|st|sv|rs|sr|sp|un|rf):"))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(CommandHandler("feed", only_allowed(need_perm("audio", feedui.cmd_feed))))
    app.add_handler(CommandHandler("meusfeeds", only_allowed(need_perm("audio", feedui.cmd_feeds))))
    app.add_handler(CommandHandler("tv", only_allowed(need_perm("audio", tv.cmd_tv))))
    app.add_handler(CommandHandler("temporada", only_allowed(need_perm("audio", feedui.cmd_season))))
    app.add_handler(CommandHandler("clonar", only_allowed(need_perm("audio", feedmodels.cmd_clone))))
    app.add_handler(CommandHandler("congelar", feedmodels.cmd_freeze))
    app.add_handler(CommandHandler("feedlimpar", only_allowed(need_perm("audio", podcast.cmd_feed_clear))))
    app.add_handler(CommandHandler("feednovo", only_allowed(need_perm("audio", podcast.cmd_feed_new))))
    # áudio antes do handler de texto/legenda, senão áudio com legenda cai no "não achei link"
    app.add_handler(MessageHandler(
        filters.AUDIO | filters.VOICE | filters.Document.AUDIO, only_allowed(podcast.on_audio),
    ))
    # vídeo/foto no privado: vira episódio / capa da série ativa
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & (filters.VIDEO | filters.Document.VIDEO),
                                   only_allowed(podcast.on_video)))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.PHOTO, only_allowed(podcast.on_photo)))
    app.add_handler(InlineQueryHandler(on_inline))
    app.add_handler(MessageHandler((filters.TEXT | filters.CAPTION) & ~filters.COMMAND, handle))
    log.info("bot no ar (admin: %s, liberados: %d, api: %s)", ADMIN_ID, len(USERS["approved"]),
             "local, até 2 GB" if LOCAL_API else "pública, até 20/50 MB")
    app.run_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)


async def on_error(update, context) -> None:
    """Erro de bot pausado é esperado (envio bloqueado): não polui o log."""
    if isinstance(context.error, breaker.BotPaused):
        return
    log.error("erro não tratado", exc_info=context.error)


async def cmd_web(update: Update, context) -> None:
    if update.effective_user.id != ADMIN_ID:
        return
    await update.message.reply_text(
        f"🌐 Painel web (link de uso único, vale 10 min; o login dura 7 dias):\n{web.login_link()}",
        disable_web_page_preview=True)


if __name__ == "__main__":
    main()

"""👥 Modo grupo e ⭐ grupo favorito.

- Quando alguém liberado adiciona o bot num grupo, o admin aprova. Em grupo aprovado, todo link
  (X, Shorts, TikTok, Instagram) vira vídeo respondendo a mensagem.
  O bot só VÊ as mensagens se a privacidade estiver desligada no @BotFather (/setprivacy → Disable)
  ou se ele for admin do grupo.
- ⭐ Favorito: no grupo, a pessoa manda /favorito. Daí, embaixo dos vídeos no privado aparece
  "⭐ Mandar pra <grupo>" (um toque), e dá pra ligar o envio automático no /ajustes."""
import logging
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from config import ADMIN_ID
from users import PREFS, SETTINGS, _save, can, display_name, get_pref, is_allowed

log = logging.getLogger("x-video-bot.groups")

GROUP_COOLDOWN = 5  # s entre links no mesmo grupo
_last_in_group: dict[int, float] = {}


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text, callback_data=data)


def _groups() -> dict:
    return SETTINGS.setdefault("groups", {})


def group_approved(chat_id: int) -> bool:
    return bool(_groups().get(str(chat_id), {}).get("approved"))


def approved_groups() -> dict[str, dict]:
    return {k: v for k, v in _groups().items() if v.get("approved")}


def set_group(chat_id: int, title: str, approved: bool | None = None, added_by: int | None = None) -> None:
    g = _groups().setdefault(str(chat_id), {})
    g["title"] = title
    if approved is not None:
        g["approved"] = approved
    if added_by:
        g["added_by"] = added_by
    _save()


def remove_group(chat_id: int) -> None:
    _groups().pop(str(chat_id), None)
    for prefs in PREFS.values():  # quem tinha como favorito perde
        if (prefs.get("fav_chat") or {}).get("id") == chat_id:
            prefs.pop("fav_chat", None)
            prefs.pop("fav_auto", None)
    _save()


# ---------------------------------------------------------------- bot entrou/saiu de grupo

async def on_group_membership(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Chamado pelo on_my_chat_member. True se era grupo (e tratou)."""
    cm = update.my_chat_member
    if cm.chat.type not in ("group", "supergroup"):
        return False
    chat, who = cm.chat, cm.from_user
    status = cm.new_chat_member.status
    if status in ("member", "administrator"):
        if group_approved(chat.id):
            return True
        if who and who.id == ADMIN_ID:  # o admin adicionou: já libera
            set_group(chat.id, chat.title or str(chat.id), approved=True, added_by=who.id)
            await context.bot.send_message(chat.id, _hello())
            return True
        if not (who and is_allowed(who.id)):
            await context.bot.send_message(chat.id, "🔒 Esse bot é privado. Saindo 👋")
            await context.bot.leave_chat(chat.id)
            return True
        if not can(who.id, "groups"):  # liberado, mas sem permissão de pôr o bot em grupo
            await context.bot.send_message(chat.id, "🔒 Você não tem permissão pra me adicionar em grupos. Saindo 👋")
            await context.bot.leave_chat(chat.id)
            await context.bot.send_message(
                ADMIN_ID, f"👥 {display_name(who)} tentou me pôr no grupo “{chat.title}”, mas não tem a "
                          "permissão 👥 Pôr em grupos. Saí. (Dá pra liberar em /usuarios → nome.)")
            return True
        set_group(chat.id, chat.title or str(chat.id), approved=False, added_by=who.id)
        await context.bot.send_message(
            ADMIN_ID, f"👥 {display_name(who)} me adicionou no grupo “{chat.title}”. Liberar?",
            reply_markup=InlineKeyboardMarkup([[_btn("✅ Liberar", f"ga:{chat.id}"),
                                                _btn("❌ Sair do grupo", f"gx:{chat.id}")]]))
        await context.bot.send_message(chat.id, "⏳ Esperando o admin liberar o bot aqui.")
    elif status in ("left", "kicked"):
        remove_group(chat.id)
    return True


def _hello() -> str:
    return ("👋 Bot liberado aqui! Manda link do X, Shorts, TikTok ou Instagram que eu respondo com o vídeo.\n"
            "⭐ Quer esse grupo como favorito? Manda /favorito aqui.")


async def admin_group_button(q, context, data: str) -> None:
    """ga:<id> libera · gx:<id> sai do grupo. (Só o admin chega aqui.)"""
    kind, cid = data.split(":")
    cid = int(cid)
    title = _groups().get(str(cid), {}).get("title", str(cid))
    if kind == "ga":
        set_group(cid, title, approved=True)
        await q.answer("✅ Liberado")
        try:
            await context.bot.send_message(cid, _hello())
        except Exception:
            pass
        await q.edit_message_text(f"✅ Grupo “{title}” liberado.")
    else:
        try:
            await context.bot.leave_chat(cid)
        except Exception:
            pass
        remove_group(cid)
        await q.answer("Saí do grupo")
        await q.edit_message_text(f"👋 Saí do grupo “{title}”.")


def groups_page() -> tuple[str, InlineKeyboardMarkup]:
    gs = _groups()
    rows = [[_btn(("✅ " if g.get("approved") else "⏳ ") + g.get("title", k)[:40], "noop"),
             _btn("👋 Sair", f"gx:{k}")] + ([] if g.get("approved") else [_btn("✅", f"ga:{k}")])
            for k, g in gs.items()]
    rows.append([_btn("⬅️ Painel", "home")])
    text = ("👥 Grupos\n\nEm grupo liberado, todo link vira vídeo.\n"
            "O bot só enxerga as mensagens com a privacidade desligada (@BotFather → /setprivacy → Disable) "
            "ou sendo admin do grupo." + ("" if gs else "\n\nNenhum grupo ainda: me adiciona num grupo."))
    return text, InlineKeyboardMarkup(rows)


# ---------------------------------------------------------------- mensagens no grupo

def group_cooldown_ok(chat_id: int) -> bool:
    now = time.monotonic()
    if now - _last_in_group.get(chat_id, -GROUP_COOLDOWN) < GROUP_COOLDOWN:
        return False
    _last_in_group[chat_id] = now
    return True


# ---------------------------------------------------------------- ⭐ favorito

def favorite(uid: int) -> dict | None:
    fav = get_pref(uid, "fav_chat")
    return fav if fav and group_approved(fav.get("id")) else None


async def cmd_favorite(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat, user = update.effective_chat, update.effective_user
    if chat.type == "private":
        fav = favorite(user.id)
        await update.message.reply_text(
            (f"⭐ Seu grupo favorito: {fav['title']}\nPra trocar: manda /favorito dentro do outro grupo. "
             "Envio automático: /ajustes.") if fav else
            "⭐ Pra escolher o favorito, manda /favorito dentro do grupo (o bot tem que estar lá e liberado).")
        return
    if not is_allowed(user.id):
        return
    if not group_approved(chat.id):
        await update.message.reply_text("⏳ O bot ainda não foi liberado nesse grupo.")
        return
    PREFS.setdefault(str(user.id), {})["fav_chat"] = {"id": chat.id, "title": chat.title or str(chat.id)}
    _save()
    await update.message.reply_text(f"⭐ Pronto, {display_name(user)}: “{chat.title}” é seu grupo favorito.")


async def send_to_favorite(bot, uid: int, name: str, from_chat_id: int, message_id: int,
                           caption: str | None) -> str:
    """Copia a mensagem (vídeo) pro grupo favorito, com "enviado por". Devolve o nome do grupo."""
    fav = favorite(uid)
    if not fav:
        raise LookupError("sem favorito")
    cap = ((caption + "\n\n") if caption else "") + f"enviado por {name}"
    await bot.copy_message(fav["id"], from_chat_id, message_id, caption=cap[:1024])
    return fav["title"]

"""⛔ Circuit breaker: desligar o bot pelo próprio Telegram (e desligamento automático se ele enlouquecer).

- /pausar  → o bot para de baixar e de mandar qualquer coisa pra qualquer um (só o admin continua falando
             com ele). Tarefas em andamento são canceladas e a fila é esvaziada. Fica pausado mesmo depois
             de reiniciar/deploy, até /retomar.
- Automático: se o bot mandar mais de BREAKER_MAX_PER_MIN mensagens num minuto (loop, flood), ele se pausa
  sozinho e te avisa com o botão ▶️ Retomar.

O bloqueio é feito no ponto por onde passa TODA chamada pra API do Telegram (rate limiter do PTB), então
vale pra qualquer parte do código, inclusive bugs."""
import logging
import os
import time
from collections import deque

from telegram.ext import BaseRateLimiter

from config import ADMIN_ID

log = logging.getLogger("x-video-bot.breaker")

MAX_PER_MIN = int(os.environ.get("BREAKER_MAX_PER_MIN", "60"))

# chamadas que "mandam" algo pra alguém
SEND_ENDPOINTS = {
    "sendMessage", "sendVideo", "sendAudio", "sendDocument", "sendAnimation", "sendSticker", "sendPhoto",
    "sendVoice", "sendMediaGroup", "copyMessage", "copyMessages", "forwardMessage", "forwardMessages",
    "editMessageText", "editMessageCaption", "editMessageReplyMarkup", "answerInlineQuery",
}
# só estes contam pro limite automático (mensagem NOVA no chat de alguém); edições de progresso e respostas
# do modo inline (uma por letra digitada) não contam, só são bloqueadas quando pausado
COUNTED = {"sendMessage", "sendVideo", "sendAudio", "sendDocument", "sendAnimation", "sendSticker", "sendPhoto",
           "sendVoice", "sendMediaGroup", "copyMessage", "copyMessages", "forwardMessage", "forwardMessages"}


class BotPaused(Exception):
    pass


def _settings() -> dict:
    from users import SETTINGS
    return SETTINGS


def is_paused() -> bool:
    return bool(_settings().get("paused"))


def pause_reason() -> str:
    return _settings().get("paused_reason", "")


def pause(reason: str) -> int:
    """Pausa, cancela tarefas e esvazia a fila. Devolve quantas tarefas cancelou."""
    import jobq
    from users import _save
    s = _settings()
    s["paused"], s["paused_reason"], s["paused_at"] = True, reason, time.time()
    _save()
    n = jobq.cancel_all()
    log.warning("⛔ BOT PAUSADO (%s); %d tarefa(s) cancelada(s)", reason, n)
    return n


def resume() -> None:
    from users import _save
    s = _settings()
    for k in ("paused", "paused_reason", "paused_at"):
        s.pop(k, None)
    _save()
    _sent.clear()
    log.warning("▶️ bot retomado")


_sent: deque = deque()  # timestamps de envios pra não-admin


def _target(data: dict | None) -> int | None:
    if not data:
        return None
    cid = data.get("chat_id")
    try:
        return int(cid) if cid is not None else None
    except (TypeError, ValueError):
        return None  # @canal etc.


class BreakerLimiter(BaseRateLimiter):
    """Passa toda chamada da API por aqui: bloqueia envios com o bot pausado e pausa sozinho se floodar."""

    async def initialize(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass

    async def process_request(self, callback, args, kwargs, endpoint, data, rate_limit_args):
        if endpoint in SEND_ENDPOINTS:
            to = _target(data)
            to_admin = to == ADMIN_ID
            if is_paused() and not to_admin:
                raise BotPaused(f"bot pausado: {endpoint} bloqueado")
            if not to_admin and endpoint in COUNTED:
                now = time.monotonic()
                _sent.append(now)
                while _sent and _sent[0] < now - 60:
                    _sent.popleft()
                if len(_sent) > MAX_PER_MIN and not is_paused():
                    n = pause(f"automático: {len(_sent)} mensagens em 1 min (limite {MAX_PER_MIN})")
                    await _alert_admin(callback, n)
                    raise BotPaused("circuit breaker disparou")
        return await callback(*args, **kwargs)


async def _alert_admin(callback, cancelled: int) -> None:
    """Avisa o admin direto pelo app (sem passar pelo limiter de novo)."""
    try:
        from podcast import _tg_app
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup
        if _tg_app:
            await _tg_app.bot.send_message(
                ADMIN_ID,
                f"⛔ Circuit breaker: o bot mandou mais de {MAX_PER_MIN} mensagens em 1 minuto e se PAUSOU "
                f"sozinho ({cancelled} tarefa(s) cancelada(s)).\nNinguém recebe nada até você retomar.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("▶️ Retomar", callback_data="cbr")]]))
    except Exception:
        log.exception("não consegui avisar o admin do breaker")

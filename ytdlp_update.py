"""🔄 yt-dlp sempre novo, sem deploy.

X, YouTube, TikTok e Instagram mudam direto e o yt-dlp solta versão nova quase todo dia. Em vez de
depender de um deploy, o bot instala a versão nova no volume (/data/pylib, que sobrevive a restart) e
reinicia só o processo do bot quando a fila tá vazia.

- Todo dia de manhã (UPDATE_HOUR, padrão 5h) confere no PyPI e atualiza se tiver versão nova.
- O alerta de "downloads falhando" vem com o botão 🔄 Atualizar agora (e /ytdlp mostra a versão).
- Este módulo tem que ser importado ANTES de qualquer import do yt_dlp (ver o topo do bot.py).
"""
import asyncio
import json
import logging
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("x-video-bot.ytdlp")

PYLIB = Path(os.environ.get("DATA_DIR", "/data")) / "pylib"
UPDATE_HOUR = int(os.environ.get("YTDLP_UPDATE_HOUR", "5"))  # horário de Brasília
TZ = timezone(timedelta(hours=-3))

def _ver(v: str) -> tuple:
    return tuple(int(x) for x in v.replace("-", ".").split(".") if x.isdigit())


def _activate() -> None:
    """Usa o yt-dlp do volume só se ele for mais novo que o da imagem (um deploy novo pode trazer
    uma versão mais nova que a que ficou no volume)."""
    import re
    vf = PYLIB / "yt_dlp" / "version.py"
    if not vf.exists():
        return
    m = re.search(r"__version__\s*=\s*['\"]([^'\"]+)", vf.read_text())
    try:
        from importlib.metadata import version
        image = version("yt-dlp")
    except Exception:
        image = "0"
    if m and _ver(m.group(1)) > _ver(image):
        sys.path.insert(0, str(PYLIB))


_activate()


def current() -> str:
    try:
        from yt_dlp.version import __version__
        return __version__
    except Exception:
        return "?"


def latest() -> str:
    with urllib.request.urlopen("https://pypi.org/pypi/yt-dlp/json", timeout=20) as r:
        return json.loads(r.read())["info"]["version"]


def install() -> str:
    """pip install -U yt-dlp no volume. Devolve a versão instalada lá."""
    PYLIB.mkdir(parents=True, exist_ok=True)
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-U", "--no-deps", "--target", str(PYLIB),
                    "--break-system-packages", "yt-dlp", "yt-dlp-ejs"],
                   check=True, capture_output=True, timeout=300)
    out = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(PYLIB)!r}); "
                          "from yt_dlp.version import __version__ as v; print(v)"],
                         capture_output=True, text=True, timeout=60)
    return out.stdout.strip() or "?"


def restart() -> None:
    """Reinicia só o processo do bot (a fila persistente retoma o que tava rodando)."""
    log.warning("reiniciando o bot pra carregar o yt-dlp novo")
    os.execv(sys.executable, [sys.executable] + sys.argv)


async def _wait_idle(max_wait: int = 1800) -> None:
    import jobq
    t0 = time.time()
    while time.time() - t0 < max_wait:
        if not jobq.pending() and not any(not t.done() for t in jobq._running):
            return
        await asyncio.sleep(30)


async def update_now(bot=None, chat_id: int | None = None, force_restart: bool = True) -> str:
    """Confere e atualiza. Devolve um texto pro admin."""
    cur = current()
    try:
        new = await asyncio.to_thread(latest)
    except Exception as e:
        return f"❌ Não consegui ver a versão nova no PyPI ({e})."
    if _ver(new) <= _ver(cur):
        return f"✅ yt-dlp já tá na mais nova ({cur})."
    try:
        got = await asyncio.to_thread(install)
    except Exception as e:
        log.exception("falha ao instalar yt-dlp")
        return f"❌ Falhou ao instalar o yt-dlp {new}: {e}"
    msg = f"🔄 yt-dlp {cur} → {got}. Reiniciando o bot quando a fila esvaziar (uns segundos)…"
    if bot and chat_id:
        try:
            await bot.send_message(chat_id, msg)
        except Exception:
            pass
    if force_restart:
        await _wait_idle()
        restart()
    return msg


async def daily_loop(app) -> None:
    """Todo dia às UPDATE_HOUR (Brasília) confere o PyPI e atualiza se tiver versão nova."""
    from config import ADMIN_ID
    while True:
        now = datetime.now(TZ)
        nxt = now.replace(hour=UPDATE_HOUR, minute=7, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        await asyncio.sleep((nxt - now).total_seconds())
        try:
            await update_now(app.bot, ADMIN_ID)
        except Exception:
            log.exception("erro na atualização diária do yt-dlp")


async def cmd_ytdlp(update, context) -> None:
    from config import ADMIN_ID
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    if update.effective_user.id != ADMIN_ID:
        return
    try:
        new = await asyncio.to_thread(latest)
    except Exception:
        new = "?"
    await update.message.reply_text(
        f"🔧 yt-dlp: {current()} (mais nova: {new})\nAtualiza sozinho todo dia às {UPDATE_HOUR}h.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Atualizar agora", callback_data="ytu")]]))


async def on_button(q, context) -> None:
    await q.answer("🔄 Conferindo…")
    text = await update_now(context.bot, q.message.chat_id, force_restart=False)
    try:
        await q.edit_message_text((q.message.text or "") + f"\n\n{text}")
    except Exception:
        pass
    if text.startswith("🔄"):
        await _wait_idle()
        restart()

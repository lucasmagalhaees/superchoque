"""📅 Vigia de página: avisa o admin quando a programação do Bunker (bnkr.in/schedule) muda.

A página só abre logado, então usa o cookie de sessão do admin, guardado como secret do Fly
(BNKR_COOKIE) — nunca passa pelo chat. Confere de hora em hora (a programação nova costuma sair na
segunda); quando o texto muda, manda o que entrou. Se o cookie venceu (a página vira a tela de login),
avisa pra trocar.
"""
import asyncio
import difflib
import hashlib
import html
import json
import logging
import os
import re
import urllib.request

from config import ADMIN_ID, DATA_DIR

log = logging.getLogger("x-video-bot.pagewatch")

URL = os.environ.get("BNKR_SCHEDULE_URL", "https://bnkr.in/schedule")
COOKIE = os.environ.get("BNKR_COOKIE", "").strip()
POLL_SECONDS = int(os.environ.get("BNKR_POLL_SECONDS", "3600"))
FILE = DATA_DIR / "pagewatch.json"
LOGIN_MARKERS = ("Esqueci minha senha", "Entrar - Bunker", "Você sobreviveu lá fora")
_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Safari/605.1.15"


def _state() -> dict:
    try:
        return json.loads(FILE.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _save(st: dict) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(st, ensure_ascii=False))


def page_text(raw: str) -> str:
    """Texto visível da página (sem scripts/estilos/tags), uma linha por bloco, sem linhas vazias."""
    raw = re.sub(r"(?is)<(script|style|noscript|svg|head)\b.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h\d|section|article|td|th)>", "\n", raw)
    text = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def fetch() -> str:
    req = urllib.request.Request(URL, headers={"User-Agent": _UA, "Cookie": COOKIE,
                                               "Accept": "text/html", "Accept-Language": "pt-BR,pt"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def is_login_page(text: str) -> bool:
    return any(m in text for m in LOGIN_MARKERS)


def what_changed(old: str, new: str, limit: int = 40) -> str:
    added = [ln[2:] for ln in difflib.ndiff(old.splitlines(), new.splitlines()) if ln.startswith("+ ")]
    if not added:
        return ""
    more = f"\n… +{len(added) - limit} linha(s)" if len(added) > limit else ""
    return "\n".join(f"• {a}" for a in added[:limit]) + more


async def check_once(bot, force: bool = False) -> str:
    """Confere a página. Devolve um resumo do que aconteceu (pro /programacao)."""
    if not COOKIE:
        return "sem cookie"
    st = _state()
    try:
        text = page_text(await asyncio.to_thread(fetch))
    except Exception as e:
        log.warning("programação: falha ao buscar: %s", e)
        return "erro"
    if is_login_page(text):
        if not st.get("expired_warned"):
            st["expired_warned"] = True
            _save(st)
            await bot.send_message(ADMIN_ID, "🔑 O cookie do Bunker venceu: a página da programação pediu login.\n"
                                             "Pega um novo (mesmo jeito de antes) e roda no PC:\n"
                                             "fly secrets set BNKR_COOKIE='…' -a superchoquebot")
        return "cookie vencido"
    digest = hashlib.sha256(text.encode()).hexdigest()
    first = "hash" not in st
    changed = st.get("hash") != digest
    old = st.get("text", "")
    st.update(hash=digest, text=text[:20000], expired_warned=False)
    _save(st)
    if first:
        await bot.send_message(ADMIN_ID, "📅 Vigiando a programação do Bunker. Quando mudar, eu te aviso aqui.\n"
                                         f"{URL}", disable_web_page_preview=True)
        return "primeira leitura"
    if changed:
        diff = what_changed(old, text)
        await bot.send_message(ADMIN_ID, ("📅 Saiu programação nova no Bunker!\n\n" + (diff or "(mudou, mas só "
                                          "tirando coisa)") + f"\n\n🔗 {URL}")[:4000], disable_web_page_preview=True)
        return "mudou"
    return "sem mudança"


async def watch_loop(app) -> None:
    if not COOKIE:
        log.info("programação: sem BNKR_COOKIE, vigia desligado")
        return
    await asyncio.sleep(90)
    while True:
        try:
            await check_once(app.bot)
        except Exception:
            log.exception("erro no vigia da programação")
        await asyncio.sleep(POLL_SECONDS)


async def cmd_schedule(update, context) -> None:
    """/programacao (admin): mostra a última programação lida e confere agora."""
    if update.effective_user.id != ADMIN_ID:
        return
    if not COOKIE:
        await update.message.reply_text("📅 Falta o cookie do Bunker. No PC: fly secrets set BNKR_COOKIE='…' "
                                        "-a superchoquebot (como eu te expliquei no chat).")
        return
    res = await check_once(context.bot)
    text = _state().get("text", "")
    await update.message.reply_text((f"📅 Programação ({res}):\n\n{text}" if text else f"📅 {res}")[:4000],
                                    disable_web_page_preview=True)

"""📅 Vigia de página: avisa o admin quando a programação do Bunker (bnkr.in/schedule) muda.

A agenda vem da API do site (/api/v1/schedule-segments) e só responde logado: o bot usa o cookie de
sessão do admin (secret BNKR_COOKIE no Fly) pra pegar o token em /api/auth/session. Confere de hora em
hora (a programação nova costuma sair na segunda) e avisa o que entrou. Se o cookie vencer, avisa pra trocar.
"""
import asyncio
import json
import logging
import os
import urllib.error
import urllib.request

from config import ADMIN_ID, DATA_DIR

log = logging.getLogger("x-video-bot.pagewatch")

COOKIE = os.environ.get("BNKR_COOKIE", "").strip()
POLL_SECONDS = int(os.environ.get("BNKR_POLL_SECONDS", "3600"))
FILE = DATA_DIR / "pagewatch.json"
_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Safari/605.1.15"


def _state() -> dict:
    try:
        return json.loads(FILE.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _save(st: dict) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(st, ensure_ascii=False))


BASE = os.environ.get("BNKR_BASE", "https://bnkr.in")
DIAS = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]


class Expired(Exception):
    pass


def _get(path: str, headers: dict) -> tuple[int, str]:
    req = urllib.request.Request(BASE + path, headers={"User-Agent": _UA, "Accept": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""


def fetch_segments() -> list[dict]:
    """A agenda vem de /api/v1/schedule-segments, que pede o token da sessão (pego em /api/auth/session
    com o cookie). Sem token = cookie vencido."""
    st, body = _get("/api/auth/session", {"Cookie": COOKIE})
    tok = ((json.loads(body or "{}") or {}).get("accessToken") or {}).get("token") if st == 200 else None
    if not tok:
        raise Expired()
    st, body = _get("/api/v1/schedule-segments", {"Authorization": f"Bearer {tok}"})
    if st == 401:
        raise Expired()
    if st != 200:
        raise RuntimeError(f"agenda respondeu {st}")
    return json.loads(body)


def fmt_segment(seg: dict) -> str:
    from datetime import date
    try:
        d = date.fromisoformat(seg["date"])
        dia = f"{DIAS[d.weekday()]} {d.day:02d}/{d.month:02d}"
    except Exception:
        dia = seg.get("date", "?")
    cat = (seg.get("liveCategory") or {}).get("label") or (seg.get("podcastShow") or {}).get("title") or ""
    return f"{dia} {str(seg.get('time', ''))[:5]} · {seg.get('title', '?')}" + (f" ({cat})" if cat and cat != seg.get("title") else "")


def schedule_text(segs: list[dict]) -> str:
    segs = sorted(segs, key=lambda x: (x.get("date", ""), x.get("time", "")))
    return "\n".join(fmt_segment(x) for x in segs)


def _sig(seg: dict) -> str:
    return f"{seg.get('id')}|{seg.get('updatedAt')}|{seg.get('date')}|{seg.get('time')}|{seg.get('title')}"


async def check_once(bot, force: bool = False) -> str:
    """Confere a agenda. Devolve um resumo do que aconteceu (pro /programacao)."""
    if not COOKIE:
        return "sem cookie"
    st = _state()
    try:
        segs = await asyncio.to_thread(fetch_segments)
    except Expired:
        if not st.get("expired_warned"):
            st["expired_warned"] = True
            _save(st)
            await bot.send_message(ADMIN_ID, "🔑 O cookie do Bunker venceu (dura ~1 mês). Entra no bnkr.in no Chrome, "
                                             "copia o cookie de novo (Copy value) e roda no PowerShell:\n"
                                             "fly secrets set \"BNKR_COOKIE=$(Get-Clipboard)\" -a superchoquebot")
        return "cookie vencido"
    except Exception as e:
        log.warning("programação: falha ao buscar: %s", e)
        return "erro"
    sigs = sorted(_sig(x) for x in segs)
    text = schedule_text(segs)
    first = "sigs" not in st
    old = set(st.get("sigs", []))
    new_ids = {_sig(x) for x in segs} - old
    st.update(sigs=sigs, text=text, segs=segs, expired_warned=False)
    _save(st)
    if first:
        await bot.send_message(ADMIN_ID, f"📅 Vigiando a programação do Bunker. Quando sair coisa nova, eu te aviso.\n\n"
                                         f"{text}\n\n🔔 Toca pra ser lembrado 1 h e 30 min antes:",
                               reply_markup=remind_kb(segs))
        return "primeira leitura"
    if new_ids:
        novos = [x for x in segs if _sig(x) in new_ids]
        msg = ("📅 Programação nova no Bunker!\n\n🆕 " + "\n🆕 ".join(fmt_segment(x) for x in
               sorted(novos, key=lambda x: (x.get("date", ""), x.get("time", ""))))
               + f"\n\nSemana completa:\n{text}\n\n🔗 {BASE}/schedule")
        await bot.send_message(ADMIN_ID, (msg[:3800] + "\n\n🔔 Toca pra ser lembrado 1 h e 30 min antes:"),
                               disable_web_page_preview=True, reply_markup=remind_kb(segs))
        return "mudou"
    return "sem mudança"


# ---------------------------------------------------------------- 🔔 lembretes (1 h e 30 min antes)
REMIND_BEFORE = (60, 30)  # minutos


def _start(seg: dict):
    from datetime import datetime, timedelta, timezone
    try:
        d = datetime.fromisoformat(f"{seg['date']}T{str(seg.get('time') or '00:00:00')[:8]}")
    except Exception:
        return None
    return d.replace(tzinfo=timezone(timedelta(hours=-3)))


def reminders() -> dict:
    return _state().get("reminders", {})


def toggle_reminder(seg: dict) -> bool:
    st = _state()
    rem = st.setdefault("reminders", {})
    key = str(seg["id"])
    if key in rem:
        rem.pop(key)
        on = False
    else:
        rem[key] = {"seg": seg, "sent": []}
        on = True
    _save(st)
    return on


def remind_kb(segs: list[dict]):
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    import time as _t
    rem = reminders()
    rows = []
    for seg in sorted(segs, key=lambda x: (x.get("date", ""), x.get("time", ""))):
        start = _start(seg)
        if start and start.timestamp() < _t.time():
            continue  # já passou
        mark = "🔔" if str(seg["id"]) in rem else "🔕"
        rows.append([InlineKeyboardButton(f"{mark} {fmt_segment(seg)}"[:60], callback_data=f"bk:{seg['id']}")])
    return InlineKeyboardMarkup(rows) if rows else None


async def on_button(q, context, data: str) -> None:
    """bk:<id> liga/desliga o lembrete daquele programa."""
    seg_id = data.split(":", 1)[1]
    segs = _state().get("segs", [])
    seg = next((s for s in segs if str(s.get("id")) == seg_id), None) or reminders().get(seg_id, {}).get("seg")
    if not seg:
        await q.answer("Esse programa não tá mais na agenda.", show_alert=True)
        return
    on = toggle_reminder(seg)
    await q.answer(f"🔔 Vou te lembrar 1 h e 30 min antes: {seg.get('title')}" if on else "🔕 Lembrete tirado",
                   show_alert=on)
    try:
        await q.edit_message_reply_markup(remind_kb(segs or [seg]))
    except Exception:
        pass


async def remind_tick(bot, now: float | None = None) -> int:
    """Manda os lembretes que chegaram na hora. Usa o horário mais novo da agenda (se mudou)."""
    import time as _t
    now = now or _t.time()
    st = _state()
    rem = st.get("reminders", {})
    latest = {str(s.get("id")): s for s in st.get("segs", [])}
    sent = 0
    for key, r in list(rem.items()):
        seg = latest.get(key, r["seg"])
        r["seg"] = seg
        start = _start(seg)
        if not start:
            continue
        left = (start.timestamp() - now) / 60
        if left < -10:  # já começou faz tempo: some
            rem.pop(key)
            continue
        for m in REMIND_BEFORE:
            if m not in r["sent"] and left <= m and left > -5:
                r["sent"].append(m)
                when = "1 hora" if m == 60 else f"{m} min"
                await bot.send_message(ADMIN_ID, f"⏰ Daqui a {when}: {seg.get('title')}\n"
                                                 f"{fmt_segment(seg)}\n\n🔗 {BASE}",
                                       disable_web_page_preview=True)
                sent += 1
                break  # um aviso por vez (se o bot voltou atrasado, não manda os dois juntos)
    _save(st)
    return sent


async def remind_loop(app) -> None:
    while True:
        try:
            await remind_tick(app.bot)
        except Exception:
            log.exception("erro nos lembretes da programação")
        await asyncio.sleep(60)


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
        await update.message.reply_text("📅 Falta o cookie do Bunker. No PC, depois de copiar o cookie: "
                                        'fly secrets set "BNKR_COOKIE=$(Get-Clipboard)" -a superchoquebot')
        return
    res = await check_once(context.bot)
    st = _state()
    text = st.get("text", "")
    kb = remind_kb(st.get("segs", []))
    await update.message.reply_text(
        ((f"📅 Programação ({res}):\n\n{text}" if text else f"📅 {res}")[:3800]
         + ("\n\n🔔 Toca num programa pra ser lembrado 1 h e 30 min antes:" if kb else "")),
        disable_web_page_preview=True, reply_markup=kb)

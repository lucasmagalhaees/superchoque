"""Tarefas periódicas: relatório semanal pro admin e heartbeat pro monitor externo."""
import asyncio
import logging
import shutil
from datetime import datetime, timedelta

import aiohttp

import podcast
import stats
from config import ADMIN_ID, DATA_DIR, HEARTBEAT_URL, WEEKLY_REPORT_DAY, WEEKLY_REPORT_HOUR
from users import USERS, _names

log = logging.getLogger("x-video-bot.jobs")


# ---------------------------------------------------------------- relatório semanal

def next_run(now: datetime, weekday: int = WEEKLY_REPORT_DAY, hour: int = WEEKLY_REPORT_HOUR) -> datetime:
    """Próximo <dia da semana> às <hora>:00 depois de `now`."""
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    target += timedelta(days=(weekday - now.weekday()) % 7)
    if target <= now:
        target += timedelta(days=7)
    return target


def weekly_text(names: dict[int, str]) -> str:
    rows, tot = [], {}
    for uid, u in stats._stats.items():
        week = stats._sum_days(u, 7)
        for k, v in week.items():
            tot[k] = tot.get(k, 0) + v
        n = week.get("x", 0) + week.get("yt", 0) + week.get("audio", 0)
        if n or week.get("bytes"):
            rows.append((n, names.get(int(uid), uid), week))
    rows.sort(key=lambda r: r[0], reverse=True)

    total_items = tot.get("x", 0) + tot.get("yt", 0) + tot.get("audio", 0)
    lines = [
        "🗓️ Resumo da semana",
        "",
        f"📦 {total_items} pedido(s): 🐦 {tot.get('x', 0)} · ▶️ {tot.get('yt', 0)} · 🎧 {tot.get('audio', 0)}",
        f"📤 Tráfego: {stats._mb(tot.get('bytes', 0) + tot.get('served', 0))}",
    ]
    if tot.get("errors"):
        lines.append(f"❌ Erros: {tot['errors']}")
    if tot.get("throttled") or tot.get("shared_block"):
        lines.append(f"⏳ Rate limit: {tot.get('throttled', 0)} · 🔒 feed barrado: {tot.get('shared_block', 0)}")
    lines += ["", "🏆 Quem mais usou:"]
    if rows:
        for i, (n, name, week) in enumerate(rows[:5], 1):
            lines.append(f"{i}. {name}: {n} ({stats._line(week)})")
    else:
        lines.append("ninguém usou essa semana")

    lines += ["", f"👥 {len(USERS['approved'])} liberado(s) · ⏳ {len(USERS['pending'])} pendente(s)"]
    try:
        d = shutil.disk_usage(DATA_DIR)
        lines.append(f"💾 Volume: {100 * d.used / d.total:.0f}% usado ({d.used / 1024 ** 3:.1f} de {d.total / 1024 ** 3:.1f} GB)")
    except OSError:
        pass
    cost = stats.costs_report(names).splitlines()
    proj = next((ln for ln in cost if ln.startswith("Projeção")), None)
    if proj:
        lines.append(f"💰 {proj}")
    lines += ["", "Detalhes: /stats · /custos · /sistema"]
    return "\n".join(lines)


async def weekly_report_loop(app) -> None:
    while True:
        now = datetime.now(stats.TZ)
        target = next_run(now)
        await asyncio.sleep((target - now).total_seconds())
        try:
            await app.bot.send_message(ADMIN_ID, weekly_text(_names()))
        except Exception:
            log.exception("falha no relatório semanal")
        await asyncio.sleep(60)  # não repetir no mesmo minuto


# ---------------------------------------------------------------- heartbeat

async def heartbeat_loop(interval: int = 60) -> None:
    """Pinga HEARTBEAT_URL a cada minuto. Se o bot cair, o ping para e o serviço externo
    (ex.: Healthchecks.io, com integração de Telegram) te avisa."""
    if not HEARTBEAT_URL:
        log.info("HEARTBEAT_URL não configurado: sem aviso externo de bot fora do ar")
        return
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        while True:
            try:
                # só pinga se o servidor do feed também responde (senão o bot tá "meio vivo")
                async with session.get(f"http://127.0.0.1:{podcast.PORT}/health") as h:
                    ok = h.status == 200
                url = HEARTBEAT_URL if ok else HEARTBEAT_URL.rstrip("/") + "/fail"
                async with session.get(url) as r:
                    await r.read()
            except Exception:
                log.warning("heartbeat falhou", exc_info=True)
            await asyncio.sleep(interval)

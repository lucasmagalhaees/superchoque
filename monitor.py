"""Monitor da máquina: CPU, RAM e disco, com alerta pro admin quando bater no teto."""
import asyncio
import logging
import os
import shutil
import time
from collections import deque

log = logging.getLogger("x-video-bot.monitor")

DATA_DIR = os.environ.get("DATA_DIR", "/data")
INTERVAL = 30  # segundos entre leituras

# Limites (ajustáveis pelo fly.toml)
CPU_MAX = float(os.environ.get("ALERT_CPU_PCT", "90"))           # % de uso médio...
CPU_MINUTES = float(os.environ.get("ALERT_CPU_MINUTES", "5"))    # ...sustentado por N minutos
STEAL_MAX = float(os.environ.get("ALERT_STEAL_PCT", "30"))       # CPU "roubada" = Fly limitando a shared-cpu
RAM_MAX = float(os.environ.get("ALERT_RAM_PCT", "90"))
DISK_MAX = float(os.environ.get("ALERT_DISK_PCT", "85"))
DISK_DAYS_MIN = float(os.environ.get("ALERT_DISK_DAYS", "7"))    # alerta se no ritmo atual enche em < N dias
DISK_TREND_MIN_PCT = float(os.environ.get("ALERT_DISK_TREND_PCT", "50"))  # ...e só se já passou de N% usado
REALERT_SECONDS = 3600  # não repete o mesmo alerta antes de 1h

_cpu_hist: deque = deque(maxlen=int(CPU_MINUTES * 60 / INTERVAL) or 1)
_disk_hist: deque = deque(maxlen=24 * 7)  # (ts, usado em /data) a cada hora, 7 dias
_last_disk_sample = 0.0
_prev_cpu = None
_active: dict[str, float] = {}  # alerta -> quando disparou (pra mandar "normalizou" depois)
LABELS = {"cpu": "CPU", "steal": "limitação de CPU do Fly", "ram": "RAM",
          "disk_data": "volume /data", "disk_root": "disco do sistema", "disk_trend": "ritmo de uso do volume"}
_last = {"cpu": 0.0, "steal": 0.0, "ram": 0.0, "ram_used": 0, "ram_total": 0}


def _read_cpu() -> tuple[float, float]:
    """(% uso, % steal) desde a última leitura, a partir do /proc/stat."""
    global _prev_cpu
    with open("/proc/stat") as f:
        vals = [int(x) for x in f.readline().split()[1:]]
    # user nice system idle iowait irq softirq steal ...
    idle = vals[3] + vals[4]
    steal = vals[7] if len(vals) > 7 else 0
    total = sum(vals[:8])
    if _prev_cpu is None:
        _prev_cpu = (total, idle, steal)
        return 0.0, 0.0
    dt = total - _prev_cpu[0] or 1
    busy = 100 * (dt - (idle - _prev_cpu[1]) - (steal - _prev_cpu[2])) / dt
    st = 100 * (steal - _prev_cpu[2]) / dt
    _prev_cpu = (total, idle, steal)
    return max(0.0, busy), max(0.0, st)


def _read_ram() -> tuple[int, int]:
    info = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":")
            info[k] = int(v.split()[0]) * 1024
    total = info["MemTotal"]
    used = total - info.get("MemAvailable", info.get("MemFree", 0))
    return used, total


def _disk(path: str) -> tuple[int, int] | None:
    try:
        u = shutil.disk_usage(path)
        return u.used, u.total
    except OSError:
        return None


def _gb(n: float) -> str:
    return f"{n / 1024 ** 3:.2f} GB"


def _days_to_full() -> float | None:
    """Em quantos dias o /data enche no ritmo atual. None = não tá crescendo / pouca amostra.
    Usa o ritmo de vários dias (capacity, sobrevive a deploy) e só cai pro das últimas horas
    se ele cobrir pelo menos 12 h — senão um lote de episódios de uma noite vira "enche em 4 dias"."""
    d = _disk(DATA_DIR)
    if not d:
        return None
    try:
        import capacity
        rate_day = capacity.disk_rate()
    except Exception:
        rate_day = None
    if rate_day is None:
        if len(_disk_hist) < 3 or _disk_hist[-1][0] - _disk_hist[0][0] < 12 * 3600:
            return None
        (t0, u0), (t1, u1) = _disk_hist[0], _disk_hist[-1]
        rate_day = (u1 - u0) / max(t1 - t0, 1) * 86400
    if rate_day <= 0:
        return None
    return (d[1] - d[0]) / rate_day


def space_hogs(n: int = 4) -> str:
    """Quem mais ocupa o volume (por feed)."""
    try:
        import podcast
        rows = []
        for key, eps in podcast._state["episodes"].items():
            size = sum(e.get("size", 0) for e in eps)
            if size:
                rows.append((size, podcast.feed_name(key) if "." in key else f"feed de {podcast.feed_name(key)}",
                             len(eps)))
        rows.sort(reverse=True)
        return "\n".join(f"• {name}: {_gb(size)} ({cnt} ep)" for size, name, cnt in rows[:n])
    except Exception:
        return ""


def status_text() -> str:
    lines = ["🖥️ Sistema", ""]
    lines.append(f"⚙️ CPU: {_last['cpu']:.0f}%  (steal {_last['steal']:.0f}%)")
    if _last["ram_total"]:
        lines.append(f"🧠 RAM: {_last['ram']:.0f}%  ({_gb(_last['ram_used'])} de {_gb(_last['ram_total'])})")
    for label, path in (("💾 Volume /data", DATA_DIR), ("📦 Disco do sistema", "/")):
        d = _disk(path)
        if d:
            lines.append(f"{label}: {100 * d[0] / d[1]:.0f}%  ({_gb(d[0])} de {_gb(d[1])})")
    try:
        import jobq
        lines.append(f"🧵 Fila: {jobq.stats_line()}")
    except Exception:
        pass
    days = _days_to_full()
    lines.append(f"📈 Volume enche em: {'~%.0f dias' % days if days else 'não tá crescendo (ou medindo)'}")
    hogs = space_hogs()
    if hogs:
        lines.append(f"💾 Quem mais ocupa:\n{hogs}")
    lines += ["", f"Alertas: CPU>{CPU_MAX:g}% por {CPU_MINUTES:g}min · RAM>{RAM_MAX:g}% · "
                  f"disco>{DISK_MAX:g}% · enche em <{DISK_DAYS_MIN:g} dias"]
    if _active:
        lines.append("⚠️ Em alerta agora: " + ", ".join(LABELS.get(k, k) for k in _active))
    return "\n".join(lines)


def _busy_reason() -> str | None:
    """Tem trabalho pesado rodando? (pra explicar alerta de CPU)"""
    try:
        import podcast
        if podcast._TRANSCODE_SEM.locked():
            return "otimização de áudio do feed em andamento"
    except Exception:
        pass
    return None


def _check() -> list[tuple[str, str | None]]:
    """Devolve [(chave, mensagem ou None se normalizou)]."""
    global _last_disk_sample
    events = []

    cpu, steal = _read_cpu()
    _cpu_hist.append((cpu, steal))
    avg_cpu = sum(c for c, _ in _cpu_hist) / len(_cpu_hist)
    avg_steal = sum(s for _, s in _cpu_hist) / len(_cpu_hist)
    _last.update(cpu=cpu, steal=steal)
    full = len(_cpu_hist) == _cpu_hist.maxlen
    events.append(("cpu", f"⚙️ CPU em {avg_cpu:.0f}% há {CPU_MINUTES:g} min. Se for constante, considera "
                          "subir pra shared-cpu-2x." if full and avg_cpu >= CPU_MAX else None))
    busy = _busy_reason()
    events.append(("steal", f"🐢 O Fly tá limitando a CPU (steal {avg_steal:.0f}% há {CPU_MINUTES:g} min): "
                            "a shared-cpu estourou a cota. Downloads e compressão vão ficar lentos."
                            + (f"\nCausa provável: {busy} (normal, volta ao normal quando acabar)." if busy else "")
                   if full and avg_steal >= STEAL_MAX else None))

    used, total = _read_ram()
    ram = 100 * used / total
    _last.update(ram=ram, ram_used=used, ram_total=total)
    events.append(("ram", f"🧠 RAM em {ram:.0f}% ({_gb(used)} de {_gb(total)}). Risco de o processo cair "
                          "por falta de memória." if ram >= RAM_MAX else None))

    for key, label, path in (("disk_data", "Volume /data", DATA_DIR), ("disk_root", "Disco do sistema", "/")):
        d = _disk(path)
        if not d:
            continue
        pct = 100 * d[0] / d[1]
        hint = ("Apaga episódios (/feedlimpar), diminui o prazo no /admin → 🎧 Feed ou aumenta o volume: "
                "fly volumes extend <id> -s <GB>") if key == "disk_data" else "Pode ser arquivo temporário preso; um restart limpa."
        events.append((key, f"💾 {label} em {pct:.0f}% ({_gb(d[0])} de {_gb(d[1])}). {hint}"
                       if pct >= DISK_MAX else None))

    try:
        import capacity
        capacity.sample(cpu, steal, ram, _disk(DATA_DIR))
    except Exception:
        log.exception("falha ao registrar capacidade")
    now = time.time()
    if now - _last_disk_sample >= 3600:
        d = _disk(DATA_DIR)
        if d:
            _disk_hist.append((now, d[0]))
        _last_disk_sample = now
    days = _days_to_full()
    d = _disk(DATA_DIR)
    pct = 100 * d[0] / d[1] if d else 0
    msg = None
    if days is not None and days < DISK_DAYS_MIN and pct >= DISK_TREND_MIN_PCT:
        hogs = space_hogs()
        msg = (f"📈 Volume em {pct:.0f}% ({_gb(d[0])} de {_gb(d[1])}); no ritmo dos últimos dias enche em "
               f"~{days:.0f} dia(s).\n\n💾 Quem mais ocupa:\n{hogs}\n\n"
               "Dá pra: 🧹 Remover duplicados na série, apagar/mover episódios, encurtar o prazo do feed "
               "ou aumentar o volume (Actions → Capacidade)." if hogs else
               f"📈 Volume em {pct:.0f}%; no ritmo dos últimos dias enche em ~{days:.0f} dia(s).")
    events.append(("disk_trend", msg))
    return events


async def run(app) -> None:
    """Loop de monitoramento; manda alerta (e aviso de normalização) pro admin."""
    admin = int(os.environ.get("ADMIN_CHAT_ID", "0"))
    last_sent: dict[str, float] = {}
    while True:
        try:
            for key, msg in await asyncio.to_thread(_check):
                now = time.time()
                if msg:
                    if now - last_sent.get(key, 0) >= REALERT_SECONDS:
                        last_sent[key] = now
                        _active[key] = now
                        log.warning("alerta %s: %s", key, msg)
                        await app.bot.send_message(admin, "🚨 " + msg)
                elif key in _active:
                    del _active[key]
                    last_sent.pop(key, None)
                    await app.bot.send_message(admin, f"✅ Normalizou: {LABELS.get(key, key)}")
        except Exception:
            log.exception("erro no monitor")
        await asyncio.sleep(INTERVAL)

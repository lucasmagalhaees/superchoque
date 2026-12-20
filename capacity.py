"""🩺 Capacidade: quanto dos recursos da máquina já está em uso e se o ritmo atual vai estourar.

O monitor chama sample() a cada 30 s. Aqui juntamos por hora (CPU média/pico, RAM pico) e guardamos
o uso do volume 1x por dia, tudo em /data/capacity.json, pra sobreviver a deploy e dar a tendência.
"""
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

FILE = Path(os.environ.get("DATA_DIR", "/data")) / "capacity.json"
TZ = timezone(timedelta(hours=-3))
KEEP_HOURS = 24 * 14
BUDGET_USD = float(os.environ.get("COST_BUDGET_USD", "10"))  # orçamento mensal pro semáforo do custo

# hours: [[ts_hora, cpu_média, cpu_pico, steal_média, ram_pico_%]]; disk: {"AAAA-MM-DD": [usado, total]}
_state: dict = {"hours": [], "disk": {}}
_bucket: dict = {}


def _load() -> None:
    global _state
    try:
        _state = json.loads(FILE.read_text())
        _state.setdefault("hours", [])
        _state.setdefault("disk", {})
    except (FileNotFoundError, ValueError):
        pass


def _save() -> None:
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_state))
        tmp.replace(FILE)
    except OSError:
        pass


def _flush() -> None:
    b = _bucket
    if not b.get("n"):
        return
    _state["hours"].append([b["hour"], b["cpu"] / b["n"], b["cpu_max"], b["steal"] / b["n"], b["ram_max"]])
    del _state["hours"][:-KEEP_HOURS]
    _bucket.clear()


def sample(cpu: float, steal: float, ram_pct: float, disk: tuple[int, int] | None, now: float | None = None) -> None:
    now = now or time.time()
    hour = int(now // 3600 * 3600)
    if _bucket and _bucket["hour"] != hour:
        _flush()
        if disk:
            day = datetime.fromtimestamp(now, TZ).strftime("%Y-%m-%d")
            _state["disk"][day] = list(disk)
            for d in sorted(_state["disk"])[:-60]:
                del _state["disk"][d]
        _save()
    if not _bucket:
        _bucket.update(hour=hour, n=0, cpu=0.0, cpu_max=0.0, steal=0.0, ram_max=0.0)
        if disk and not _state["disk"]:  # 1ª amostra de todas: já marca o ponto de partida
            _state["disk"][datetime.fromtimestamp(now, TZ).strftime("%Y-%m-%d")] = list(disk)
    b = _bucket
    b["n"] += 1
    b["cpu"] += cpu
    b["steal"] += steal
    b["cpu_max"] = max(b["cpu_max"], cpu)
    b["ram_max"] = max(b["ram_max"], ram_pct)


def _hours(last: int, now: float) -> list:
    cut = now - last * 3600
    rows = [h for h in _state["hours"] if h[0] >= cut]
    if _bucket.get("n"):
        b = _bucket
        rows.append([b["hour"], b["cpu"] / b["n"], b["cpu_max"], b["steal"] / b["n"], b["ram_max"]])
    return rows


def disk_rate() -> float | None:
    """Crescimento do volume em bytes/dia (últimos até 14 dias). None = pouca amostra."""
    days = sorted(_state["disk"].items())[-15:]
    if len(days) < 2:
        return None
    (d0, (u0, _)), (d1, (u1, _)) = days[0], days[-1]
    span = (datetime.strptime(d1, "%Y-%m-%d") - datetime.strptime(d0, "%Y-%m-%d")).days
    return (u1 - u0) / span if span > 0 else None


def _gb(n: float) -> str:
    return f"{n / 1024 ** 3:.1f} GB" if abs(n) >= 1024 ** 3 else f"{n / 1024 ** 2:.0f} MB"


def _light(level: int) -> str:
    return ("🟢", "🟡", "🔴")[level]


def assess(now: float | None = None) -> list[tuple[int, str, str]]:
    """[(nível 0/1/2, linha, conselho)] por recurso."""
    import monitor
    import stats
    now = now or time.time()
    out = []

    # 💾 volume
    d = monitor._disk(monitor.DATA_DIR)
    if d:
        used, total = d
        pct = 100 * used / total
        rate = disk_rate()
        if rate is None:  # sem 2 dias de histórico: usa a tendência das últimas horas do monitor
            days_left = monitor._days_to_full()
            rate_txt = "medindo o ritmo (precisa de ~2 dias)"
        else:
            days_left = (total - used) / rate if rate > 0 else None
            rate_txt = f"{'+' if rate >= 0 else ''}{_gb(rate)}/dia"
        level = 2 if pct >= 85 or (days_left is not None and days_left < 14) else \
            1 if pct >= 70 or (days_left is not None and days_left < 45) else 0
        fim = f"enche em ~{days_left:.0f} dias" if days_left is not None else "não está crescendo"
        out.append((level, f"💾 Volume: {pct:.0f}% ({_gb(used)} de {_gb(total)}) · {rate_txt} · {fim}",
                    "diminui o prazo dos episódios (/admin → 🎧 Feeds) ou aumenta o volume"))

    h24, h7d = _hours(24, now), _hours(24 * 7, now)
    # 🧠 RAM
    ram_now = monitor._last.get("ram", 0)
    if h24 or ram_now:
        p24 = max([h[4] for h in h24] + [ram_now])
        p7 = max([h[4] for h in h7d] + [p24])
        level = 2 if p7 >= 90 else 1 if p7 >= 75 else 0
        out.append((level, f"🧠 RAM: agora {ram_now:.0f}% · pico 24h {p24:.0f}% · pico 7d {p7:.0f}%",
                    "vídeos grandes simultâneos usam muita memória; se repetir, sobe pra 2 GB"))

    # ⚙️ CPU
    if h24:
        avg = sum(h[1] for h in h24) / len(h24)
        peak_h = max(h[1] for h in h24)
        steal = sum(h[3] for h in h24) / len(h24)
        if len(h24) < 2 and _bucket.get("n", 0) < 10:  # acabou de reiniciar: poucas leituras
            out.append((0, "⚙️ CPU: medindo (volta em alguns minutos)", ""))
        else:
            level = 2 if avg >= 70 or steal >= 30 else 1 if avg >= 40 or peak_h >= 85 or steal >= 15 else 0
            out.append((level, f"⚙️ CPU: média 24h {avg:.0f}% · pior hora {peak_h:.0f}% · "
                               f"limitação do Fly {steal:.0f}%",
                        "se ficar assim, downloads e otimização ficam lentos; dá pra subir a CPU"))

    # 💰 custo / tráfego do mês
    c = stats.month_costs()
    pct = 100 * c["projected"] / BUDGET_USD if BUDGET_USD else 0
    level = 2 if pct >= 100 else 1 if pct >= 80 else 0
    out.append((level, f"📤 Tráfego do mês: {c['gb']:.1f} GB → projeção {c['gb_projected']:.1f} GB · "
                       f"custo projetado US$ {c['projected']:.2f} ({pct:.0f}% do orçamento de US$ {BUDGET_USD:g})",
                "veja quem mais gasta abaixo; dá pra pôr cota por usuário"))
    return out


def report(now: float | None = None) -> str:
    items = assess(now)
    worst = max((lv for lv, _, _ in items), default=0)
    verdict = ("🟢 Ritmo saudável: nada vai estourar no ritmo atual.",
               "🟡 Atenção: algum recurso está chegando perto do limite.",
               "🔴 No ritmo atual, algo vai estourar.")[worst]
    lines = ["🩺 Capacidade", verdict, ""]
    for lv, line, tip in items:
        lines.append(f"{_light(lv)} {line}")
        if lv:
            lines.append(f"   ↳ {tip}")
    return "\n".join(lines)


_load()

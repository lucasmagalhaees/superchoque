"""Métricas de uso por usuário + detecção de spam."""
import json
import os
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

STATS_FILE = Path(os.environ.get("DATA_DIR", "/data")) / "stats.json"
TZ = timezone(timedelta(hours=-3))

# Spam: mais de SPAM_MAX pedidos em SPAM_WINDOW segundos, ou SPAM_THROTTLE_MAX
# esbarradas no rate limit nessa janela. Alerta no máximo 1x a cada ALERT_COOLDOWN por usuário.
SPAM_WINDOW = int(os.environ.get("SPAM_WINDOW_SECONDS", "300"))
SPAM_MAX = int(os.environ.get("SPAM_MAX_REQUESTS", "15"))
SPAM_THROTTLE_MAX = int(os.environ.get("SPAM_MAX_THROTTLED", "5"))
ALERT_COOLDOWN = int(os.environ.get("SPAM_ALERT_COOLDOWN_SECONDS", "1800"))

KINDS = ("x", "yt", "audio")

# {uid: {"total": {...}, "days": {"2026-12-18": {...}}, "first": ts, "last": ts}}
# contadores: x, yt, audio, bytes, errors, throttled
_stats: dict = {}
_recent: dict[int, deque] = defaultdict(deque)      # timestamps de pedidos (memória)
_recent_thr: dict[int, deque] = defaultdict(deque)  # timestamps de rate limit (memória)
_last_alert: dict[int, float] = {}
_dirty = False


def _load() -> None:
    global _stats
    try:
        _stats = json.loads(STATS_FILE.read_text())
    except FileNotFoundError:
        _stats = {}


def save(force: bool = False) -> None:
    global _dirty
    if not (_dirty or force):
        return
    STATS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(_stats, indent=1))
    tmp.replace(STATS_FILE)
    _dirty = False


def _today() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d")


def _bump(uid: int, field: str, n: int = 1) -> None:
    global _dirty
    u = _stats.setdefault(str(uid), {"total": {}, "days": {}, "first": time.time()})
    u["last"] = time.time()
    u["total"][field] = u["total"].get(field, 0) + n
    day = u["days"].setdefault(_today(), {})
    day[field] = day.get(field, 0) + n
    # guarda só os últimos 60 dias
    if len(u["days"]) > 60:
        for k in sorted(u["days"])[:-60]:
            del u["days"][k]
    _dirty = True
    save()


def record(uid: int, kind: str, nbytes: int = 0) -> None:
    """Um download/áudio entregue com sucesso."""
    _bump(uid, kind)
    if nbytes:
        _bump(uid, "bytes", nbytes)


def record_blocked(uid: int) -> None:
    """Feed barrado por estar em uso em outro dispositivo."""
    _bump(uid, "shared_block")


def record_error(uid: int) -> None:
    _bump(uid, "errors")


def _window(dq: deque, now: float) -> int:
    while dq and dq[0] < now - SPAM_WINDOW:
        dq.popleft()
    return len(dq)


def hit(uid: int, n: int = 1) -> str | None:
    """Registra n pedidos. Devolve o motivo se for hora de alertar spam."""
    now = time.time()
    dq = _recent[uid]
    dq.extend([now] * n)
    if _window(dq, now) > SPAM_MAX:
        return _maybe_alert(uid, now, f"{len(dq)} pedidos em {SPAM_WINDOW // 60} min")
    return None


def throttled(uid: int) -> str | None:
    """Usuário esbarrou no rate limit. Devolve o motivo se for hora de alertar spam."""
    _bump(uid, "throttled")
    now = time.time()
    dq = _recent_thr[uid]
    dq.append(now)
    if _window(dq, now) >= SPAM_THROTTLE_MAX:
        return _maybe_alert(uid, now, f"esbarrou {len(dq)}x no limite em {SPAM_WINDOW // 60} min")
    return None


def _maybe_alert(uid: int, now: float, reason: str) -> str | None:
    if now - _last_alert.get(uid, 0) < ALERT_COOLDOWN:
        return None
    _last_alert[uid] = now
    return reason


# ---------------------------------------------------------------- relatórios

def _mb(n: int) -> str:
    return f"{n / 1024 / 1024 / 1024:.1f} GB" if n >= 1024 ** 3 else f"{n / 1024 / 1024:.0f} MB"


def _sum_days(u: dict, days: int) -> dict:
    cutoff = (datetime.now(TZ) - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    out: dict = {}
    for d, c in u.get("days", {}).items():
        if d >= cutoff:
            for k, v in c.items():
                out[k] = out.get(k, 0) + v
    return out


def _line(c: dict) -> str:
    parts = [f"🐦{c.get('x', 0)}", f"▶️{c.get('yt', 0)}"]
    if c.get("tt"):
        parts.append(f"🕺{c['tt']}")
    if c.get("ig"):
        parts.append(f"📸{c['ig']}")
    parts.append(f"🎧{c.get('audio', 0)}")
    if c.get("mp3"):
        parts.append(f"🎵{c['mp3']}")
    parts.append(_mb(c.get("bytes", 0)))
    if c.get("errors"):
        parts.append(f"❌{c['errors']}")
    if c.get("throttled"):
        parts.append(f"⏳{c['throttled']}")
    if c.get("shared_block"):
        parts.append(f"🔒{c['shared_block']}")
    return " · ".join(parts)


def _ago(ts: float | None) -> str:
    if not ts:
        return "nunca"
    s = time.time() - ts
    if s < 60:
        return "agora"
    if s < 3600:
        return f"há {int(s // 60)} min"
    if s < 86400:
        return f"há {int(s // 3600)} h"
    return f"há {int(s // 86400)} d"


COUNT_KEYS = ("x", "yt", "tt", "ig", "audio")


def _short(name) -> str:
    """'Fulano (@fulano)' -> '@fulano'; sem @ fica o nome."""
    name = str(name)
    if name.endswith(")") and "(@" in name:
        return name[name.rindex("(@") + 1:-1]
    return name[:24]


def _reqs(c: dict) -> int:
    return sum(c.get(k, 0) for k in COUNT_KEYS)


def _sum_all(days: int) -> dict:
    out: dict = {}
    for u in _stats.values():
        for k, v in _sum_days(u, days).items():
            out[k] = out.get(k, 0) + v
    return out


def ranking() -> list[tuple[str, dict, dict]]:
    """[(uid, semana, usuário)] do mais ativo nos últimos 7 dias pro menos."""
    rows = [(uid, _sum_days(u, 7), u) for uid, u in _stats.items()]
    rows.sort(key=lambda r: (_reqs(r[1]), r[1].get("bytes", 0), r[2].get("last", 0)), reverse=True)
    return rows


def report(names: dict[int, str]) -> str:
    """Painel de métricas: capacidade/ritmo em cima, totais e ranking compacto embaixo."""
    import capacity
    lines = [capacity.report(), ""]
    if not _stats:
        return "\n".join(lines + ["Ninguém usou o bot ainda."])
    today, week, month = _sum_all(1), _sum_all(7), _sum_all(30)
    lines += [
        "📊 Uso (todos)",
        f"  hoje: {_reqs(today)} pedidos · {_mb(today.get('bytes', 0))}",
        f"  7 dias: {_reqs(week)} pedidos · {_mb(week.get('bytes', 0))}",
        f"  30 dias: {_reqs(month)} pedidos · {_mb(month.get('bytes', 0))}",
        "",
        "👥 Quem mais usou (7 dias) — toca no nome pra ver o detalhe",
    ]
    total_week = _reqs(week) or 1
    rank = ranking()
    for i, (uid, wk, u) in enumerate(rank[:10], 1):
        n = _reqs(wk)
        lines.append(f"  {i}. {_short(names.get(int(uid), uid))} — {n} ({n / total_week:.0%}) · "
                     f"{_mb(wk.get('bytes', 0))} · {_ago(u.get('last'))}")
    if len(rank) > 10:
        lines.append(f"  … +{len(rank) - 10} pessoa(s)")
    return "\n".join(lines)[:4000]


def user_report(uid: int, names: dict[int, str]) -> str:
    u = _stats.get(str(uid))
    name = names.get(uid, uid)
    if not u:
        return f"👤 {name}\n\nAinda não usou o bot."
    m = month_costs()
    mine = next((b for b, x, _ in m["per_user"] if str(x) == str(uid)), 0)
    share = f"{mine / m['egress_total']:.0%}" if m["egress_total"] else "0%"
    return "\n".join([
        f"👤 {name}",
        f"visto {_ago(u.get('last'))}",
        "🐦 X · ▶️ Shorts · 🕺 TikTok · 📸 Insta · 🎧 áudios · volume · ❌ erros · ⏳ rate limit · 🔒 feed barrado",
        "",
        f"hoje: {_line(u.get('days', {}).get(_today(), {}))}",
        f"7 dias: {_line(_sum_days(u, 7))}",
        f"30 dias: {_line(_sum_days(u, 30))}",
        f"total: {_line(u.get('total', {}))}",
        "",
        f"📤 Tráfego no mês: {_mb(mine)} ({share} do total, US$ {mine / 1024 ** 3 * EGRESS_USD_GB:.3f})",
    ])


_load()


# ---------------------------------------------------------------- custos (estimativa)
# Preços do Fly.io (dez/2026). Ajusta pelo fly.toml se mudar a máquina/volume ou o preço.
MACHINE_USD_MONTH = float(os.environ.get("COST_MACHINE_USD_MONTH", "6.70"))  # shared-cpu-1x 1GB
VOLUME_GB = float(os.environ.get("COST_VOLUME_GB", "5"))
VOLUME_USD_GB = float(os.environ.get("COST_VOLUME_USD_GB", "0.15"))
EGRESS_USD_GB = float(os.environ.get("COST_EGRESS_USD_GB", "0.02"))  # saída, América do Norte


def record_served(uid: int, nbytes: int) -> None:
    """Bytes que o feed RSS entregou pro app de podcast (também é tráfego de saída)."""
    if nbytes > 0:
        _bump(uid, "served", nbytes)


def _month_days(u: dict, prefix: str) -> dict:
    out: dict = {}
    for d, c in u.get("days", {}).items():
        if d.startswith(prefix):
            for k, v in c.items():
                out[k] = out.get(k, 0) + v
    return out


def month_costs() -> dict:
    """Custo e tráfego do mês: até agora e projeção no ritmo atual."""
    now = datetime.now(TZ)
    prefix = now.strftime("%Y-%m")
    # dias no mês
    nxt = (now.replace(day=28) + timedelta(days=4)).replace(day=1)
    days_in_month = (nxt - timedelta(days=1)).day
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    # bot no ar desde o 1º registro (se foi no meio do mês, só conta dali pra frente)
    first = min((u.get("first", time.time()) for u in _stats.values()), default=time.time())
    start = max(month_start, datetime.fromtimestamp(first, TZ))
    elapsed = (now - start).total_seconds() / 86400
    frac = max(elapsed / days_in_month, 1 / (days_in_month * 24))

    fixed_month = MACHINE_USD_MONTH + VOLUME_GB * VOLUME_USD_GB
    per_user = []
    egress_total = 0
    for uid, u in _stats.items():
        m = _month_days(u, prefix)
        b = m.get("bytes", 0) + m.get("served", 0)
        egress_total += b
        per_user.append((b, uid, m))
    per_user.sort(reverse=True)

    gb = egress_total / 1024 ** 3
    egress_cost = gb * EGRESS_USD_GB
    so_far = fixed_month * frac + egress_cost
    # projeção do tráfego usa no mínimo 1 dia de amostra, senão explode no 1º dia
    projected = fixed_month + egress_cost / max(frac, 1 / days_in_month)
    return {"now": now, "fixed": fixed_month, "egress_total": egress_total, "gb": gb, "egress_cost": egress_cost,
            "so_far": so_far, "projected": projected, "per_user": per_user,
            "gb_projected": gb / max(frac, 1 / days_in_month)}


def costs_report(names: dict[int, str]) -> str:
    c = month_costs()
    now, gb, egress_cost, so_far, projected = c["now"], c["gb"], c["egress_cost"], c["so_far"], c["projected"]
    per_user, egress_total = c["per_user"], c["egress_total"]

    lines = [
        f"💰 Custos — {now.strftime('%m/%Y')} (estimativa)",
        "",
        f"Até agora: US$ {so_far:.2f}",
        f"Projeção do mês: US$ {projected:.2f}",
        "",
        "Fixos (mês cheio):",
        f"  🖥️ máquina: US$ {MACHINE_USD_MONTH:.2f}",
        f"  💾 volume {VOLUME_GB:g} GB: US$ {VOLUME_GB * VOLUME_USD_GB:.2f}",
        "Variável:",
        f"  📤 tráfego de saída: {gb:.2f} GB → US$ {egress_cost:.2f}",
        "",
        "Por usuário (tráfego do mês):",
    ]
    for b, uid, m in per_user:
        if not b:
            continue
        share = b / egress_total if egress_total else 0
        lines.append(
            f"  👤 {names.get(int(uid), uid)}: {_mb(b)} (US$ {b / 1024 ** 3 * EGRESS_USD_GB:.3f}, {share:.0%})"
        )
    if not egress_total:
        lines.append("  ninguém gerou tráfego ainda")
    lines += [
        "",
        "Download do X/YouTube e upload de áudio pro bot são entrada (grátis).",
        "Conta real: fly.io/dashboard → Billing.",
    ]
    return "\n".join(lines)[:4000]



# ---------------------------------------------------------------- uso (pra cota)
COUNTED = ("x", "yt", "tt", "ig", "audio", "mp3", "cut", "gif", "sticker")


def usage(uid: int) -> dict:
    """Pedidos de hoje e tráfego (MB) do mês, pra checar a cota."""
    u = _stats.get(str(uid), {})
    today = u.get("days", {}).get(_today(), {})
    month = datetime.now(TZ).strftime("%Y-%m")
    mbytes = sum(c.get("bytes", 0) + c.get("served", 0)
                 for d, c in u.get("days", {}).items() if d.startswith(month))
    return {"today": sum(today.get(k, 0) for k in COUNTED), "month_mb": mbytes / 1024 / 1024}


def daily_series(days: int = 30) -> list[dict]:
    """Totais por dia (todos os usuários), do mais antigo pro mais novo. Pro gráfico do painel web."""
    out = []
    now = datetime.now(TZ)
    for i in range(days - 1, -1, -1):
        d = (now - timedelta(days=i)).strftime("%Y-%m-%d")
        row = {"day": d}
        for u in _stats.values():
            for k, v in u.get("days", {}).get(d, {}).items():
                row[k] = row.get(k, 0) + v
        out.append(row)
    return out



# ---------------------------------------------------------------- saúde dos downloads
# Guarda o resultado dos últimos downloads por fonte (memória). Se começar a falhar em sequência,
# geralmente é o site mudando algo: o alerta manda atualizar o yt-dlp (rodar o workflow Deploy).
FAIL_STREAK = int(os.environ.get("ALERT_DOWNLOAD_FAIL_STREAK", "4"))
_outcomes: dict[str, deque] = defaultdict(lambda: deque(maxlen=20))
_last_dl_alert: dict[str, float] = {}


def record_outcome(source: str, ok: bool) -> str | None:
    """Registra sucesso/falha de um download. Devolve o texto do alerta quando for hora de avisar."""
    dq = _outcomes[source]
    dq.append(ok)
    streak = 0
    for v in reversed(dq):
        if v:
            break
        streak += 1
    if streak >= FAIL_STREAK and time.time() - _last_dl_alert.get(source, 0) > 6 * 3600:
        _last_dl_alert[source] = time.time()
        return source
    return None

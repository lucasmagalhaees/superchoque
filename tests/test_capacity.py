import capacity
import monitor
import stats

GB = 1024 ** 3


def test_ritmo_do_volume_e_veredito(monkeypatch):
    capacity._state.update(hours=[], disk={"2026-12-10": [1.9 * GB, 5 * GB], "2026-12-20": [2 * GB, 5 * GB]})
    capacity._bucket.clear()
    assert abs(capacity.disk_rate() - GB / 100) < 10
    monkeypatch.setattr(monitor, "_disk", lambda p: (2 * GB, 5 * GB))
    capacity.sample(20, 1, 50, None, now=1_000_000)
    txt = capacity.report(now=1_000_000)
    assert "🟢 Ritmo saudável" in txt and "enche em ~300 dias" in txt and "40%" in txt
    # volume crescendo rápido: vai estourar
    capacity._state["disk"] = {"2026-12-18": [1 * GB, 5 * GB], "2026-12-20": [4 * GB, 5 * GB]}
    monkeypatch.setattr(monitor, "_disk", lambda p: (4 * GB, 5 * GB))
    assert "🔴" in capacity.report(now=1_000_000)


def test_agrega_por_hora():
    capacity._state.update(hours=[], disk={})
    capacity._bucket.clear()
    for i in range(4):
        capacity.sample(10 * i, 0, 30 + i, (GB, 5 * GB), now=3600 * 100 + i)
    capacity.sample(5, 0, 20, (GB, 5 * GB), now=3600 * 101)  # virou a hora
    h = capacity._state["hours"][-1]
    assert h[1] == 15 and h[2] == 30 and h[4] == 33


def test_metricas_compactas_com_ranking(monkeypatch):
    monkeypatch.setattr(stats, "_stats", {})
    stats.record(801, "x", 5 * 1024 * 1024)
    stats.record(801, "x")
    stats.record(802, "yt")
    txt = stats.report({801: "Fulano (@fulano)", 802: "Beltrano"})
    assert "🩺 Capacidade" in txt and "1. @fulano — 2 (67%)" in txt and "2. Beltrano — 1" in txt
    assert "@fulano" in stats.user_report(801, {801: "Fulano (@fulano)"})


def test_alerta_do_volume_nao_dispara_por_lote_de_poucas_horas(monkeypatch):
    monkeypatch.setattr(monitor, "_disk", lambda p: (3 * GB, 20 * GB))
    monkeypatch.setattr(capacity, "disk_rate", lambda: None)
    monitor._disk_hist.clear()
    for h in range(4):  # +2 GB/hora por 3 h (lote de série)
        monitor._disk_hist.append((1000 + h * 3600, (1 + 2 * h) * GB))
    assert monitor._days_to_full() is None          # menos de 12 h de amostra: não extrapola
    monkeypatch.setattr(capacity, "disk_rate", lambda: 0.5 * GB)
    assert round(monitor._days_to_full()) == 34     # ritmo de vários dias: 17 GB livres / 0.5 GB/dia

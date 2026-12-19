from datetime import datetime

import jobs
import stats


def test_spam_dispara_uma_vez():
    reasons = [stats.hit(900) for _ in range(6)]
    assert sum(1 for r in reasons if r) == 1


def test_custos_tem_projecao():
    stats.record(901, "x", 500 * 1024 * 1024)
    txt = stats.costs_report({901: "Fulano"})
    assert "Projeção do mês" in txt and "Fulano" in txt


def test_proximo_relatorio_domingo_20h():
    sab = datetime(2026, 12, 19, 10, 0, tzinfo=stats.TZ)  # sábado
    assert jobs.next_run(sab, 6, 20) == datetime(2026, 12, 20, 20, 0, tzinfo=stats.TZ)
    dom_depois = datetime(2026, 12, 20, 21, 0, tzinfo=stats.TZ)
    assert jobs.next_run(dom_depois, 6, 20) == datetime(2026, 12, 27, 20, 0, tzinfo=stats.TZ)


def test_resumo_semanal():
    stats.record(902, "yt", 1024)
    txt = jobs.weekly_text({902: "Ciclano"})
    assert "Resumo da semana" in txt and "Ciclano" in txt


def test_alerta_de_downloads_falhando():
    import stats
    for _ in range(stats.FAIL_STREAK - 1):
        assert stats.record_outcome("zz", False) is None
    assert stats.record_outcome("zz", False) == "zz"
    assert stats.record_outcome("zz", False) is None  # não repete em seguida
    stats.record_outcome("zz", True)
    assert stats.record_outcome("zz", False) is None  # sequência zerou

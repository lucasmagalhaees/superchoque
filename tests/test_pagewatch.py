import asyncio

import pagewatch

S1 = [{"id": 116, "title": "Bunker Swim: Attack on Titan #4", "date": "2026-12-21", "time": "21:00:00",
       "liveCategory": {"label": "Bunker Swim"}, "updatedAt": "a"}]
S2 = S1 + [{"id": 120, "title": "Cine Ano Novo", "date": "2026-12-30", "time": "20:30:00",
            "liveCategory": {"label": "Cine Bunker"}, "updatedAt": "b"}]


def test_formata_agenda():
    assert pagewatch.fmt_segment(S1[0]) == "Seg 21/12 21:00 · Bunker Swim: Attack on Titan #4 (Bunker Swim)"
    assert pagewatch.schedule_text(S2).splitlines()[1].startswith("Qua 30/12 20:30 · Cine Ano Novo")


def test_avisa_novidade_e_cookie_vencido(monkeypatch, tmp_path):
    monkeypatch.setattr(pagewatch, "FILE", tmp_path / "pw.json")
    monkeypatch.setattr(pagewatch, "COOKIE", "sess=1")
    seq = [S1, S1, S2, "expired", "expired"]

    def fake():
        v = seq.pop(0)
        if v == "expired":
            raise pagewatch.Expired()
        return v
    monkeypatch.setattr(pagewatch, "fetch_segments", fake)
    sent = []

    class Bot:
        async def send_message(self, chat, text, **k):
            sent.append(text)
    res = [asyncio.run(pagewatch.check_once(Bot())) for _ in range(5)]
    assert res == ["primeira leitura", "sem mudança", "mudou", "cookie vencido", "cookie vencido"]
    assert "🆕 Qua 30/12 20:30 · Cine Ano Novo" in sent[1] and "🆕 Seg" not in sent[1]
    assert sum("venceu" in s for s in sent) == 1


def test_pega_token_da_sessao_e_chama_api(monkeypatch):
    calls = []

    def fake_get(path, headers):
        calls.append((path, headers))
        if path == "/api/auth/session":
            return 200, '{"accessToken": {"type": "bearer", "token": "TOK"}}'
        return 200, '[{"id": 1}]'
    monkeypatch.setattr(pagewatch, "_get", fake_get)
    monkeypatch.setattr(pagewatch, "COOKIE", "c=1")
    assert pagewatch.fetch_segments() == [{"id": 1}]
    assert calls[1] == ("/api/v1/schedule-segments", {"Authorization": "Bearer TOK"})
    monkeypatch.setattr(pagewatch, "_get", lambda p, h: (200, "{}"))
    try:
        pagewatch.fetch_segments()
        assert False
    except pagewatch.Expired:
        pass


def test_lembrete_1h_e_30min_antes(monkeypatch, tmp_path):
    monkeypatch.setattr(pagewatch, "FILE", tmp_path / "pw.json")
    seg = {"id": 200, "title": "Live do Ano", "date": "2026-12-31", "time": "21:00:00", "liveCategory": {"label": "X"}}
    pagewatch._save({"segs": [seg]})
    assert pagewatch.toggle_reminder(seg) is True
    start = pagewatch._start(seg).timestamp()
    sent = []

    class Bot:
        async def send_message(self, chat, text, **k):
            sent.append(text)
    tick = lambda t: asyncio.run(pagewatch.remind_tick(Bot(), now=t))  # noqa: E731
    assert tick(start - 2 * 3600) == 0
    assert tick(start - 59 * 60) == 1 and "Daqui a 1 hora" in sent[-1]
    assert tick(start - 50 * 60) == 0                      # não repete
    assert tick(start - 29 * 60) == 1 and "30 min" in sent[-1]
    assert tick(start + 20 * 60) == 0 and pagewatch.reminders() == {}  # passou: some
    # botão liga/desliga e só mostra o que não passou
    kb = pagewatch.remind_kb([seg])
    assert kb is None or "Live do Ano" in str(kb.inline_keyboard)

import asyncio
import time
import types

import ai
import podcast


def test_parse_json_e_formatacao():
    s = ai._parse_json('blá {"resumo": "Fala de IA.", "topicos": ["RAG"], "capitulos": [{"inicio": "00:00", "titulo": "Intro"}]}')
    assert s["resumo"] == "Fala de IA."
    txt = ai.format_summary("Ep 1", s)
    assert "• RAG" in txt and "00:00 Intro" in txt
    assert ai._parse_json("sem json nenhum")["resumo"] == "sem json nenhum"


def _setup_ep():
    podcast._state = {"tokens": {}, "episodes": {"9": []}, "settings": {}, "user_settings": {}, "owners": {}}
    (podcast.MEDIA_DIR / "9").mkdir(parents=True, exist_ok=True)
    (podcast.MEDIA_DIR / "9" / "e1.mp3").write_bytes(b"x")
    podcast._state["episodes"]["9"].append({"id": "e1", "title": "Ep 1", "file": "e1.mp3", "mime": "audio/mpeg",
                                            "size": 1, "duration": 600, "ts": time.time()})


def test_job_transcreve_resume_e_rss(monkeypatch):
    _setup_ep()

    async def fake_tr(path, progress=None):
        return "texto falado do episódio"

    async def fake_sum(title, text, dur):
        return {"resumo": "Resumo top", "topicos": [], "capitulos": [{"inicio": "01:00", "titulo": "Parte A"}]}
    monkeypatch.setattr(ai, "transcribe", fake_tr)
    monkeypatch.setattr(ai, "summarize", fake_sum)
    monkeypatch.setattr(ai, "TRANSCRIBE_API_KEY", "k")
    sent = []

    class Bot:
        async def send_message(self, chat, text, **k):
            sent.append(text)
    asyncio.run(podcast._job_transcribe(Bot(), {"uid": "9", "ep_id": "e1", "chat_id": 9}, False))
    assert podcast.get_transcript(9, "e1") == "texto falado do episódio"
    assert "Resumo top" in sent[0]
    xml = podcast._rss("9", podcast._token(9), "@x")
    assert "<description>Resumo top" in xml and "01:00 Parte A" in xml
    podcast.delete_episode(9, "e1")
    assert podcast.get_transcript(9, "e1") is None


def test_pergunta_sobre_episodio(monkeypatch):
    import feedui
    _setup_ep()
    podcast.transcript_path(9, "e1").write_text("no episódio falamos de café")

    async def fake_ask(title, text, q):
        assert "café" in text
        return "Falaram de café."
    monkeypatch.setattr(ai, "ask", fake_ask)
    out = []

    class Msg:
        text = "do que falaram?"

        async def reply_text(self, t, **k):
            class M:
                async def edit_text(self, t, **k):
                    out.append(t)
            return M()
    upd = types.SimpleNamespace(message=Msg(), effective_user=types.SimpleNamespace(id=9))
    ctx = types.SimpleNamespace(user_data={"ask_ep": "e1"})
    assert asyncio.run(feedui.on_ask_text(upd, ctx)) is True
    assert out == ["Falaram de café."]
    assert asyncio.run(feedui.on_ask_text(upd, ctx)) is False  # sem pergunta pendente

import asyncio

import pagewatch

PAGE1 = "<html><head><title>Bunker</title><script>x=1</script></head><body><h1>Semana 1</h1><ul><li>Seg 20h · Cast A</li></ul></body></html>"
PAGE2 = "<html><body><h1>Semana 2</h1><ul><li>Seg 20h · Cast A</li><li>Qua 21h · Live B</li></ul></body></html>"
LOGIN = "<html><title>Entrar - Bunker</title><body>Esqueci minha senha</body></html>"


def test_texto_e_diff():
    t1, t2 = pagewatch.page_text(PAGE1), pagewatch.page_text(PAGE2)
    assert "x=1" not in t1 and "Seg 20h · Cast A" in t1
    d = pagewatch.what_changed(t1, t2)
    assert "• Semana 2" in d and "• Qua 21h · Live B" in d and "Cast A" not in d
    assert pagewatch.is_login_page(pagewatch.page_text(LOGIN))


def test_avisa_mudanca_e_cookie_vencido(monkeypatch, tmp_path):
    monkeypatch.setattr(pagewatch, "FILE", tmp_path / "pw.json")
    monkeypatch.setattr(pagewatch, "COOKIE", "sess=1")
    pages = [PAGE1, PAGE1, PAGE2, LOGIN, LOGIN]
    monkeypatch.setattr(pagewatch, "fetch", lambda: pages.pop(0))
    sent = []

    class Bot:
        async def send_message(self, chat, text, **k):
            sent.append(text)
    res = [asyncio.run(pagewatch.check_once(Bot())) for _ in range(5)]
    assert res == ["primeira leitura", "sem mudança", "mudou", "cookie vencido", "cookie vencido"]
    assert "Saiu programação nova" in sent[1] and "Live B" in sent[1]
    assert sum("venceu" in s for s in sent) == 1  # avisa uma vez só

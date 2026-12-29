import asyncio

import ytdlp_update as yu


def test_versoes():
    assert yu._ver("2026.12.20") > yu._ver("2026.12.3")
    assert yu._ver("2026.12.20.1") > yu._ver("2026.12.20")


def test_ja_atualizado_nao_instala(monkeypatch):
    monkeypatch.setattr(yu, "current", lambda: "2026.12.20")
    monkeypatch.setattr(yu, "latest", lambda: "2026.12.20")
    monkeypatch.setattr(yu, "install", lambda: (_ for _ in ()).throw(AssertionError("não devia instalar")))
    assert "já tá na mais nova" in asyncio.run(yu.update_now())


def test_versao_nova_instala_e_reinicia(monkeypatch):
    called = []
    monkeypatch.setattr(yu, "current", lambda: "2026.12.1")
    monkeypatch.setattr(yu, "latest", lambda: "2026.12.28")
    monkeypatch.setattr(yu, "install", lambda: called.append("install") or "2026.12.28")
    monkeypatch.setattr(yu, "restart", lambda: called.append("restart"))

    async def idle(*a, **k):
        pass
    monkeypatch.setattr(yu, "_wait_idle", idle)
    msg = asyncio.run(yu.update_now())
    assert "2026.12.1 → 2026.12.28" in msg and called == ["install", "restart"]


def test_volume_so_vale_se_for_mais_novo(tmp_path, monkeypatch):
    import sys
    (tmp_path / "yt_dlp").mkdir()
    (tmp_path / "yt_dlp" / "version.py").write_text("__version__ = '1999.01.01'\n")
    monkeypatch.setattr(yu, "PYLIB", tmp_path)
    yu._activate()
    assert str(tmp_path) not in sys.path  # mais velho que o da imagem: ignora
    (tmp_path / "yt_dlp" / "version.py").write_text("__version__ = '2999.01.01'\n")
    yu._activate()
    assert sys.path[0] == str(tmp_path)
    sys.path.remove(str(tmp_path))

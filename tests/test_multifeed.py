import asyncio
import shutil
import subprocess

import pytest

import feedui
import podcast


@pytest.fixture(autouse=True)
def sem_stats(monkeypatch):
    monkeypatch.setattr(podcast.stats, "record", lambda *a, **k: None)


def test_varios_feeds_e_ativo():
    uid = 6100
    assert podcast.user_feeds(uid) == ["6100"] and podcast.active_feed(uid) == "6100"
    k = podcast.create_feed(uid, "Histórias", "podcast")
    assert podcast.active_feed(uid) == k and podcast.owner_of(k) == uid
    assert podcast.feed_url(k) != podcast.feed_url(uid)
    s = podcast.create_feed(uid, "Minha Série", "series")
    assert podcast.user_feeds(uid) == ["6100", k, s] and podcast.is_series(s) and podcast.ttl_days(s) == 0
    podcast.set_active(uid, k)
    text, kb = feedui.feeds_page(uid)
    assert "● 🎧 Histórias" in str(kb.inline_keyboard)
    assert podcast.delete_feed(k) and podcast.active_feed(uid) == "6100"
    assert not podcast.delete_feed("6100")  # principal não apaga


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sem ffmpeg")
def test_serie_com_temporadas_no_rss(tmp_path):
    uid = 6200
    s = podcast.create_feed(uid, "Lost", "series")

    def video(name, secs):
        f = tmp_path / name
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=160x120:d={secs}",
                        "-c:v", "libx264", "-preset", "ultrafast", str(f)], check=True)
        return f

    async def edit(*a, **k):
        pass

    async def go():
        for i in range(2):
            w = tmp_path / f"w{i}"
            w.mkdir()
            await podcast.ingest_video(s, video(f"a{i}.mp4", 2 + i), w, "", edit)
        podcast.set_season(s, 2)
        w = tmp_path / "w9"
        w.mkdir()
        await podcast.ingest_video(s, video("b.mp4", 5), w, "O retorno", edit)
    asyncio.run(go())
    eps = podcast._state["episodes"][s]
    assert [(e["season"], e["episode"]) for e in eps] == [(1, 1), (1, 2), (2, 1)]
    assert eps[-1]["title"] == "T2E1 · O retorno" and eps[-1]["mime"] == "video/mp4"
    xml = podcast._rss(s, podcast._token(s), "@x")
    assert "<itunes:type>serial</itunes:type>" in xml and "<itunes:season>2</itunes:season>" in xml
    assert "<title>Lost</title>" in xml and 'type="video/mp4"' in xml and "/thumb/" in xml


def test_titulo_do_episodio_tira_marcador_de_parte():
    assert podcast.series_title("🎞️ Episódio 2/6\n\nLive do fulano\nmais texto", None) == "Live do fulano"
    assert podcast.series_title(None, "S01E03 - Piloto.mp4") != ""


def test_recentes_filtra_por_duracao_e_ja_na_serie():
    import types
    uid = 6300
    s = podcast.create_feed(uid, "Lives", "series")
    for i, dur in enumerate([60, 400, 900, 1800]):
        v = types.SimpleNamespace(file_id=f"f{i}", file_unique_id=f"u{i}", duration=dur, file_size=10)
        podcast.remember_video(uid, v, f"🎞️ Episódio {i + 1}/4\n\nLive {i}")
    got = podcast.recent_for(uid, s)
    assert [r["unique"] for r in got] == ["u3", "u2", "u1"]  # 60 s fica de fora (mín. 5 min)
    assert got[0]["title"] == "Live 3"
    podcast._state["episodes"].setdefault(s, []).append({"id": "e", "title": "x", "file": "x", "src": "u2",
                                                          "ts": 1, "season": 1, "episode": 1})
    assert [r["unique"] for r in podcast.recent_for(uid, s)] == ["u3", "u1"]  # já tá na série
    podcast.set_series_opt(s, min_minutes=20)
    assert [r["unique"] for r in podcast.recent_for(uid, s)] == ["u3"]
    text, kb = feedui.recent_page(uid, {"u3"})
    assert "✅ 1 · 30:00" in str(kb.inline_keyboard) and "Live 3" in text


def test_historico_do_cache_entra_na_lista():
    import downloader
    from config import ADMIN_ID
    s = podcast.create_feed(ADMIN_ID, "Antigos", "series")
    downloader._cache.clear()
    downloader._cache["https://x.com/a/status/1|best"] = {"ids": ["FA"], "post": {"title": "Velho 1"}}
    downloader._cache["https://x.com/a/status/2|best"] = {"ids": ["FB1", "FB2"], "post": {"title": "Velho 2"}}
    h = podcast.history_for(ADMIN_ID, s)
    assert [r["title"] for r in h] == ["Velho 2 (1/2)", "Velho 2 (2/2)", "Velho 1"]
    assert all(r["dur"] is None for r in h)
    assert sorted(h, key=lambda r: r["ts"])[0]["title"] == "Velho 1"  # mais antigo entra primeiro
    assert podcast.history_for(4321, podcast.create_feed(4321, "X", "series")) == []  # outro usuário: só salvos


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sem ffmpeg")
def test_pagina_assistir_e_miniatura(tmp_path):
    uid = 6400
    s = podcast.create_feed(uid, "Série <Web>", "series")
    f = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:d=3",
                    "-c:v", "libx264", "-preset", "ultrafast", str(f)], check=True)

    async def edit(*a, **k):
        pass
    w = tmp_path / "w"
    w.mkdir()
    msg = asyncio.run(podcast.ingest_video(s, f, w, "Piloto </script>", edit))
    assert "/serie/" in msg
    ep = podcast._state["episodes"][s][-1]
    assert podcast._thumb_path(s, ep).exists()
    html = podcast.watch_html(s, podcast._token(s))
    assert '"season": 1' in html and "Série &lt;Web&gt;" in html and "Piloto <\\/script>" in html
    assert f"/media/{podcast._token(s)}/{ep['file']}" in html


def test_publico_pilha_de_espectadores():
    s = podcast.create_feed(6500, "Pública", "series")
    podcast.set_series_opt(s, public=True, max_viewers=3)
    tok = podcast._token(s)
    assert not podcast.single_device(s)
    t = 1000.0
    assert all(podcast.admit(s, tok, d, t) for d in ("a", "b", "c"))
    assert not podcast.admit(s, tok, "d", t + 1)        # 4º chegou com a pilha cheia: ele sai
    assert podcast.admit(s, tok, "b", t + 2)            # quem já tava continua
    assert podcast.viewers_now(tok, t + 2) == 3
    assert podcast.admit(s, tok, "d", t + 200)          # depois que os outros saíram (sem ping), entra
    podcast.set_series_opt(s, max_viewers=0)
    assert 1 <= podcast.max_viewers(s) <= 10            # automático


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sem ffmpeg")
def test_duplicado_por_impressao_digital(tmp_path):
    def enc(name, src, extra):
        f = tmp_path / name
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", src, "-c:v", "libx264",
                        "-preset", "ultrafast", *extra, str(f)], check=True)
        return f
    a = enc("a.mp4", "mandelbrot=size=320x240:rate=25,trim=duration=12", ["-crf", "20"])
    b = enc("b.mp4", "mandelbrot=size=320x240:rate=25,trim=duration=12,scale=160:120", ["-crf", "35"])
    c = enc("c.mp4", "testsrc2=size=320x240:rate=25:d=12", [])
    fp = {n: podcast.video_fingerprint(f, 12) for n, f in (("a", a), ("b", b), ("c", c))}
    ep = {n: {"vfp": fp[n], "duration": 12} for n in fp}
    assert podcast.same_video(ep["a"], ep["b"])       # mesma coisa, outra qualidade/tamanho
    assert not podcast.same_video(ep["a"], ep["c"])   # outro vídeo, mesma duração

    s = podcast.create_feed(6600, "Dup", "series")

    async def edit(*a, **k):
        pass

    async def go():
        out = []
        for n, f in (("a", a), ("c", c), ("b", b)):
            w = tmp_path / f"w{n}"
            w.mkdir()
            out.append(await podcast.ingest_video(s, f, w, n, edit))
        return out
    msgs = asyncio.run(go())
    assert "já tá na série" in msgs[2]
    assert [e["title"] for e in podcast._state["episodes"][s]] == ["T1E1 · a", "T1E2 · c"]
    # duplicado que entrou antes da impressão existir: o 🧹 acha e renumera
    first = podcast._state["episodes"][s][0]
    dup = dict(first, id="zz", file="zz.mp4", ts=first["ts"] + 999, title="T1E3 · copia", episode=3, sha="x")
    dup.pop("vfp")
    shutil.copy(podcast.MEDIA_DIR / s / first["file"], podcast.MEDIA_DIR / s / "zz.mp4")
    podcast._state["episodes"][s].append(dup)
    gone = asyncio.run(podcast.dedupe(s))
    assert [e["id"] for e in gone] == ["zz"]
    assert [e["episode"] for e in podcast._state["episodes"][s]] == [1, 2]



def test_link_do_feed_vira_pagina_no_navegador():
    from aiohttp.test_utils import make_mocked_request
    req = make_mocked_request("GET", "/feed/x.xml", headers={"Accept": "text/html,application/xhtml+xml,*/*"})
    assert podcast._wants_html(req)
    for acc in ("application/rss+xml", "*/*", ""):
        assert not podcast._wants_html(make_mocked_request("GET", "/feed/x.xml", headers={"Accept": acc}))
    assert not podcast._wants_html(make_mocked_request("GET", "/feed/x.xml?rss=1", headers={"Accept": "text/html"}))


def test_derrubar_quem_ta_assistindo():
    s = podcast.create_feed(6700, "Cheia", "series")
    podcast.set_series_opt(s, public=True, max_viewers=2)
    tok = podcast._token(s)
    t = 5000.0
    assert podcast.admit(s, tok, "tv", t, "1.2.3.4", "AppleTV11,1")
    assert podcast.admit(s, tok, "cel", t, "5.6.7.8", "Mozilla (iPhone)")
    assert not podcast.admit(s, tok, "eu", t)                       # lotado
    assert [v["ua"] for v in podcast.watching(s, t)] == ["Apple TV", "iPhone"]
    podcast.kick(s, "cel")
    assert podcast.admit(s, tok, "eu", t + 1)                       # vaga liberada pra mim
    assert not podcast.admit(s, tok, "cel", t + 2)                  # derrubado fica barrado
    assert podcast.kick(s) == 2 and podcast.watching(s, t + 3) == []
    text, kb = feedui.watching_page(6700)
    assert "Ninguém" in text


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sem ffmpeg")
def test_mover_cortar_e_dividir(tmp_path):
    uid = 6800
    s = podcast.create_feed(uid, "Origem", "series")
    d = podcast.create_feed(uid, "Destino", "series")
    podcast.set_active(uid, s)
    f = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=25:d=20",
                    "-c:v", "libx264", "-g", "25", "-preset", "ultrafast", str(f)], check=True)

    async def edit(*a, **k):
        pass

    def add(name):
        w = tmp_path / name
        w.mkdir()
        asyncio.run(podcast.ingest_video(s, f, w, name, edit))
    add("a")
    eps = podcast._state["episodes"][s]
    eid = eps[0]["id"]
    # dividir em partes de 5 s → 4 episódios seguidos
    new = podcast.split_episode(s, eid, 5 / 60)
    assert len(new) >= 3 and [e["episode"] for e in podcast._state["episodes"][s]] == list(range(1, len(new) + 1))
    assert all((podcast.MEDIA_DIR / s / e["file"]).exists() for e in new)
    # cortar um trecho
    e = podcast.trim_episode(s, new[0]["id"], 1, 3)
    assert 1 <= e["duration"] <= 4
    # mover pra outra série: entra como T1E1 lá e a origem renumera
    moved = podcast.move_episode(s, new[1]["id"], d)
    assert moved["title"].startswith("T1E1 · ") and (podcast.MEDIA_DIR / d / moved["file"]).exists()
    assert [x["episode"] for x in podcast._state["episodes"][s]] == list(range(1, len(new)))
    # mover pro feed principal: perde o T1E1 e fica fixado
    back = podcast.move_episode(d, moved["id"], str(uid))
    assert not back["title"].startswith("T1E") and back["pinned"] and "season" not in back

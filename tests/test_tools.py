import asyncio
import shutil
import subprocess
import types

import pytest

import tools

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sem ffmpeg")


def test_intervalo():
    assert tools.parse_range("0:10-0:25") == (10, 25)
    assert tools.parse_range("10 - 25") == (10, 25)
    assert tools.parse_range("1:02:03 até 1:02:30") == (3723, 3750)
    assert tools.parse_range("1:00–1:30,5") == (60, 90.5)
    assert tools.parse_range("0:30-0:10") is None
    assert tools.parse_range("bom dia") is None


@pytest.fixture
def video(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("sem ffmpeg")
    v = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=720x1280:r=30:d=20",
                    "-f", "lavfi", "-i", "sine=d=20", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", "-shortest", str(v)], check=True)
    return v


@needs_ffmpeg
def test_cortar(video, tmp_path):
    out = tools.cut_video(video, tmp_path / "c.mp4", 5, 12)
    import downloader
    assert abs(downloader.video_meta(out)["duration"] - 7) <= 1


@needs_ffmpeg
def test_gif_e_sticker(video, tmp_path):
    import downloader
    gif = tools.make_gif(video, tmp_path / "g.mp4")
    assert downloader.video_meta(gif)["duration"] <= tools.GIF_SECONDS
    try:
        st = tools.make_sticker(video, tmp_path / "s.webm")
    except subprocess.CalledProcessError:
        pytest.skip("ffmpeg sem libvpx")
    assert st.stat().st_size <= tools.STICKER_MAX_BYTES


def test_salvos():
    assert tools.toggle_saved(7, "abc", "Macaco") is True
    assert tools.saved_list(7)[0]["title"] == "Macaco"
    text, kb = tools.saved_page(7)
    assert "Macaco" in kb.inline_keyboard[0][0].text
    assert tools.toggle_saved(7, "abc", "Macaco") is False


def test_buscar():
    import downloader
    downloader.cache_put("https://x.com/m/status/1|1080", {"ids": ["a"], "post": {
        "text": "Macaco irritado com o cachorro", "title": "Macaco irritado", "author": "@pimenta",
        "url": "https://x.com/m/status/1"}})
    downloader.cache_put("https://x.com/m/status/2|1080", {"ids": ["b"], "post": {
        "text": "Outra coisa", "title": "Outra", "author": "@x", "url": "https://x.com/m/status/2"}})
    r = tools.search("macaco cachorro")
    assert len(r) == 1 and r[0]["author"] == "@pimenta"
    assert downloader.link_get(r[0]["lid"])["url"] == "https://x.com/m/status/1"
    assert tools.search("nada disso") == []


def test_resposta_com_tempo_dispara_corte(monkeypatch):
    calls = []

    async def fake_run(kind, bot, payload):
        calls.append((kind, payload))
    monkeypatch.setattr(tools.jobq, "run", fake_run)

    class Msg:
        text = "0:05-0:12"
        chat_id = 1
        message_id = 3
        reply_to_message = types.SimpleNamespace(video=types.SimpleNamespace(file_id="VID"), animation=None,
                                                 document=None, video_note=None)

        async def reply_text(self, t, **k):
            return types.SimpleNamespace(message_id=4)
    upd = types.SimpleNamespace(message=Msg(), effective_user=types.SimpleNamespace(id=1))
    assert asyncio.run(tools.maybe_cut(upd, types.SimpleNamespace(bot=None))) is True
    assert calls[0][0] == "cut" and calls[0][1]["start"] == 5 and calls[0][1]["file_id"] == "VID"
    Msg.text = "oi"
    assert asyncio.run(tools.maybe_cut(upd, types.SimpleNamespace(bot=None))) is False

import asyncio
import shutil
import subprocess

import pytest

import progress


def test_barra_e_render():
    assert progress.bar(0.5, 10) == "▓▓▓▓▓░░░░░ 50%"
    p = progress.Progress(None, "Título")
    p.set("Baixando", 0.25)
    assert "Título" in p.render() and "25%" in p.render()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sem ffmpeg")
def test_ffmpeg_reporta_fracao(tmp_path):
    seen = []
    out = tmp_path / "o.mp4"
    progress.ffmpeg_run(["ffmpeg", "-v", "error", "-y", "-re", "-f", "lavfi", "-i", "testsrc=size=160x120:d=4",
                         "-c:v", "libx264", "-preset", "ultrafast", str(out)], 4, seen.append)
    assert out.exists() and seen[-1] == 1.0 and any(0 < f < 1 for f in seen)
    with pytest.raises(subprocess.CalledProcessError):
        progress.ffmpeg_run(["ffmpeg", "-v", "error", "-i", str(tmp_path / "nao.mp4"), str(out)], 4, seen.append)


def test_atualiza_mensagem():
    sent = []

    async def edit(t):
        sent.append(t)

    async def go():
        async with progress.Progress(edit, interval=0.05) as pr:
            pr.set("Etapa", 0.5)
            await asyncio.sleep(0.12)
    asyncio.run(go())
    assert any("50%" in t for t in sent)

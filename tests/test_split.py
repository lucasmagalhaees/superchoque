import shutil
import subprocess

import pytest

import downloader


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sem ffmpeg")
def test_divide_sem_recomprimir(tmp_path):
    src = tmp_path / "long.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25",
                    "-f", "lavfi", "-i", "sine", "-t", "60", "-c:v", "libx264", "-g", "25", "-preset",
                    "ultrafast", "-c:a", "aac", "-shortest", str(src)], check=True)
    limit = src.stat().st_size // 3
    parts = downloader.split_video(src, limit)
    assert len(parts) >= 3 and all(p.stat().st_size <= limit for p in parts)
    total = sum(downloader.duration(p) for p in parts)
    assert abs(total - downloader.duration(src)) < 2

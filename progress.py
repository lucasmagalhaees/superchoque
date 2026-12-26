"""Barrinha de progresso pra tudo que demora.

- bar(0.4)                → "▓▓▓▓▓░░░░░░░ 40%"
- Progress(edit, título)  → guarda a etapa e a fração (pode ser mexido de outra thread) e atualiza
  a mensagem do Telegram a cada ~3 s (o Telegram limita edições, então não é a cada %).
- ffmpeg_run(cmd, dur, cb) → roda o ffmpeg chamando cb(fração) pelo -progress.
"""
import asyncio
import os
import re
import subprocess
import tempfile
import time


def bar(frac: float, width: int = 12) -> str:
    frac = max(0.0, min(1.0, frac or 0.0))
    n = int(round(frac * width))
    return "▓" * n + "░" * (width - n) + f" {frac * 100:.0f}%"


class Progress:
    def __init__(self, edit, title: str = "", interval: float = 3.0):
        self.edit, self.title, self.interval = edit, title, interval
        self.stage, self.frac, self.extra = "", None, ""
        self._last, self._task, self._t0 = None, None, time.monotonic()

    def set(self, stage: str | None = None, frac: float | None = None, extra: str | None = None) -> None:
        if stage is not None and stage != self.stage:
            self.stage, self._t0 = stage, time.monotonic()
        self.frac = frac
        if extra is not None:
            self.extra = extra

    def cb(self, stage: str):
        """Callback pra passar pra funções que reportam só a fração (0..1)."""
        return lambda f: self.set(stage, f)

    def render(self) -> str:
        lines = [self.title] if self.title else []
        if self.stage:
            lines.append(self.stage)
        if self.frac is not None:
            eta = ""
            spent = time.monotonic() - self._t0
            if 0.03 < self.frac < 1 and spent > 5:
                left = spent * (1 - self.frac) / self.frac
                eta = f" · falta ~{int(left // 60)}min" if left >= 60 else f" · falta ~{int(left)}s"
            lines.append(bar(self.frac) + eta)
        if self.extra:
            lines.append(self.extra)
        return "\n".join(lines)

    async def flush(self) -> None:
        text = self.render()
        if text and text != self._last and self.edit:
            try:
                await self.edit(text)
                self._last = text
            except Exception:
                pass

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self.interval)
            await self.flush()

    async def __aenter__(self):
        self._task = asyncio.get_running_loop().create_task(self._loop())
        await self.flush()
        return self

    async def __aexit__(self, *exc):
        if self._task:
            self._task.cancel()
        return False


_TIME = re.compile(r"out_time_(?:us|ms)=(\d+)")


def ffmpeg_run(cmd: list[str], dur: float, cb=None, offset: float = 0.0, span: float = 1.0) -> None:
    """subprocess.run(cmd, check=True) do ffmpeg, mas chamando cb(offset + span * fração) no caminho."""
    if not cb or not dur:
        subprocess.run(cmd, check=True, capture_output=True)
        return
    full = [cmd[0], "-progress", "pipe:1", "-nostats"] + cmd[1:]
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(full, stdout=subprocess.PIPE, stderr=err, text=True)
        for line in proc.stdout:
            m = _TIME.match(line.strip())
            if m:
                cb(offset + span * min(1.0, int(m.group(1)) / 1e6 / dur))
        rc = proc.wait()
        if rc != 0:
            err.seek(0)
            raise subprocess.CalledProcessError(rc, full, stderr=err.read()[-2000:])
    cb(offset + span)


def copy_with_progress(src, dst, cb=None, chunk: int = 8 << 20) -> None:
    """Copia arquivo grande (ex.: /tmp → volume) reportando a fração."""
    total = os.path.getsize(src) or 1
    done = 0
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        while True:
            b = fi.read(chunk)
            if not b:
                break
            fo.write(b)
            done += len(b)
            if cb:
                cb(done / total)
    os.unlink(src)

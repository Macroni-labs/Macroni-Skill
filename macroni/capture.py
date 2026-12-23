"""Screen capture using Macroni's platform backend (macro_recorder.osapi).

Produces JPEG-encoded frames the brain can send to a vision-capable provider,
plus a change gate so the planner only acts on new screenshots.
"""

from __future__ import annotations

import io
import threading
import time
from dataclasses import dataclass

from PIL import Image

from macro_recorder import get_primary_screen_size, osapi
from macro_recorder.computer import ComputerController


@dataclass
class Frame:
    """One captured screenshot."""

    seq: int
    t: float  # seconds since capture started
    width: int
    height: int
    jpeg: bytes  # JPEG-encoded RGB pixels
    changed: bool = False  # true if this frame differs meaningfully from the last


class Capturer:
    """Polls the screen on a background thread and hands the latest frame to
    subscribers. Change-gated: only keeps frames that differ from the
    previous one, but emits a heartbeat frame at least every ``heartbeat_s``."""

    def __init__(
        self,
        *,
        fps: float = 4.0,
        max_edge: int = 1280,
        jpeg_quality: int = 70,
        change_threshold: float = 1.5,
        heartbeat_s: float = 2.0,
    ) -> None:
        self._lock = threading.Lock()
        self._backend = ComputerController(osapi, get_primary_screen_size())
        self._fps = fps
        self._max_edge = max_edge
        self._jpeg_quality = jpeg_quality
        self._change_threshold = change_threshold
        self._heartbeat_s = heartbeat_s
        self._frame: Frame | None = None
        self._seq = 0
        self._start = time.monotonic()
        self._last_kept: Image.Image | None = None
        self._last_kept_t: float | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.stats = {"grabs": 0, "kept": 0, "errors": 0}
        self.last_error: str | None = None

    # ------------------------------------------------------------------ start/stop
    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="macroni-capture", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        self._thread = None

    # ------------------------------------------------------------------ frame access
    def newest(self) -> Frame | None:
        with self._lock:
            return self._frame

    def wait_first(self, timeout: float = 5.0) -> Frame | None:
        deadline = time.monotonic() + timeout
        while True:
            f = self.newest()
            if f is not None:
                return f
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(0.05, remaining))

    # ------------------------------------------------------------------ internals
    def _loop(self) -> None:
        period = 1.0 / self._fps
        next_t = time.monotonic()
        while not self._stop.is_set():
            try:
                self._grab_once()
            except Exception as exc:  # keep capturing through transient errors
                self.last_error = type(exc).__name__
                self.stats["errors"] += 1
            next_t += period
            now = time.monotonic()
            if next_t <= now:
                next_t = now + period
            self._stop.wait(next_t - now)

    def _grab_once(self) -> None:
        img = self._backend.screenshot()
        img = self._resize(img)
        with io.BytesIO() as buf:
            img.convert("RGB").save(buf, "JPEG", quality=self._jpeg_quality)
            jpeg = buf.getvalue()
        now = time.monotonic()
        kept = self._should_keep(img, now)
        with self._lock:
            self._seq += 1
            self._frame = Frame(
                seq=self._seq,
                t=now - self._start,
                width=img.width,
                height=img.height,
                jpeg=jpeg,
                changed=kept,
            )
            if kept:
                self._last_kept = img
                self._last_kept_t = now
                self.stats["kept"] += 1
        self.stats["grabs"] += 1

    def _should_keep(self, img: Image.Image, now: float) -> bool:
        if self._last_kept is None:
            return True
        if self._last_kept_t is not None and now - self._last_kept_t >= self._heartbeat_s:
            return True
        return self._changed(img, self._last_kept)

    @staticmethod
    def _changed(a: Image.Image, b: Image.Image) -> bool:
        if a.size != b.size:
            return True
        ga = a.convert("L").resize((64, 64))
        gb = b.convert("L").resize((64, 64))
        diff = 0.0
        pa = list(ga.getdata())
        pb = list(gb.getdata())
        for x, y in zip(pa, pb, strict=False):  # noqa: B905
            diff += abs(int(x) - int(y))
        return (diff / len(pa)) > 1.5

    @staticmethod
    def _resize(img: Image.Image) -> Image.Image:
        w, h = img.size
        edge = max(w, h)
        if edge > 1280:
            scale = 1280 / edge
            img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))))
        return img


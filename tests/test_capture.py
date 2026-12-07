"""Unit tests for ScreenCaptureService encoding, grid rendering, fallback frames, and MJPEG framing."""

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace

from PIL import Image
import pytest

import app.capture as capture_mod
from app.capture import ScreenCaptureService, _draw_coordinate_grid
from app.models import MonitorInfo


def _sample_monitor(width: int = 1280, height: int = 720) -> MonitorInfo:
    return MonitorInfo(
        id=1,
        name="Monitor 1 — Test Display",
        left=0,
        top=0,
        width=width,
        height=height,
        dpi=96,
        scale_percent=100,
    )


def test_draw_coordinate_grid_preserves_size_and_mode() -> None:
    base = Image.new("RGB", (800, 600), color=(20, 30, 40))
    gridded = _draw_coordinate_grid(base, step=200)
    assert gridded.size == (800, 600)
    assert gridded.mode == "RGB"
    # Grid lines must alter pixel values along x=200
    assert gridded.getpixel((200, 300)) != (20, 30, 40)


@pytest.mark.parametrize("fmt", ["jpeg", "png"])
def test_render_unavailable_frame_produces_valid_image_with_exact_monitor_dimensions(fmt: str) -> None:
    svc = ScreenCaptureService()
    mon = _sample_monitor(1920, 1080)
    raw = svc._render_unavailable_frame(mon, reason="BitBlt blocked", fmt=fmt, quality=75)

    img = Image.open(io.BytesIO(raw))
    assert img.size == (1920, 1080)
    assert img.format == ("PNG" if fmt == "png" else "JPEG")


def test_capture_bytes_jpeg_png_grid_and_downscale(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = ScreenCaptureService()
    mon = _sample_monitor(1600, 900)
    monkeypatch.setattr(svc, "get_monitor", lambda _id: mon)

    # Synthetic BGRX buffer matching 1600x900
    raw_bgra = bytes([60, 40, 20, 255]) * (1600 * 900)

    class _FakeMSS:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def grab(self, _rect):
            return SimpleNamespace(size=(1600, 900), bgra=raw_bgra)

    monkeypatch.setattr(capture_mod, "_MSS_CLS", _FakeMSS)

    data, ctype, returned_mon = svc.capture_bytes(monitor_id=1, fmt="png", grid=True, max_width=800)
    assert ctype == "image/png"
    assert returned_mon.id == 1
    img = Image.open(io.BytesIO(data))
    assert img.size == (800, 450)
    assert img.format == "PNG"


def test_capture_bytes_wraps_mss_failure_in_runtime_error(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = ScreenCaptureService()
    mon = _sample_monitor(1280, 720)
    monkeypatch.setattr(svc, "get_monitor", lambda _id: mon)

    class _FailingMSS:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def grab(self, _rect):
            raise OSError("BitBlt failed")

    monkeypatch.setattr(capture_mod, "_MSS_CLS", _FailingMSS)

    with pytest.raises(RuntimeError, match="Screen capture unavailable"):
        svc.capture_bytes(monitor_id=1)


def test_mjpeg_stream_emits_valid_multipart_jpeg_and_cleans_up_on_close(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = ScreenCaptureService()
    mon = _sample_monitor(640, 360)
    monkeypatch.setattr(svc, "get_monitor", lambda _id: mon)

    raw_bgra = bytes([10, 20, 30, 255]) * (640 * 360)
    closed = {"flag": False}

    class _FakeStreamMSS:
        def grab(self, _rect):
            return SimpleNamespace(size=(640, 360), bgra=raw_bgra)

        def close(self):
            closed["flag"] = True

    monkeypatch.setattr(capture_mod, "_MSS_CLS", _FakeStreamMSS)

    async def _read_two_frames() -> list[bytes]:
        gen = svc.mjpeg_stream(monitor_id=1, fps=30, quality=75)
        frames = [await anext(gen), await anext(gen)]
        await gen.aclose()
        return frames

    frames = asyncio.run(_read_two_frames())
    assert len(frames) == 2
    assert closed["flag"] is True

    for chunk in frames:
        assert chunk.startswith(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ")
        header, payload = chunk.split(b"\r\n\r\n", 1)
        declared_len = int(header.split(b"Content-Length: ")[1])
        jpeg_bytes = payload[:-2]  # strip trailing \r\n
        assert len(jpeg_bytes) == declared_len
        assert jpeg_bytes.startswith(b"\xff\xd8")
        assert jpeg_bytes.endswith(b"\xff\xd9")

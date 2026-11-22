"""Snímání plochy pro obousměrný stream Mac ↔ Windows.

Mac: AVFoundation (Capture screen) ~60 fps — CGDisplayCreateImage jen jako fallback.
Windows: Desktop Duplication API přes dxcam, fallback mss.
"""

from __future__ import annotations

import sys
import threading
import time
from typing import Protocol

import numpy as np


class DesktopCapturer(Protocol):
    backend: str
    # True = kurzor už je ve snímku (AVFoundation capture_cursor / dxcam).
    draws_cursor: bool

    def grab_bgr(self) -> np.ndarray: ...

    def close(self) -> None: ...


def _scale_bgr(bgr: np.ndarray, target_width: int | None) -> np.ndarray:
    """Rychlý downscale — cv2.INTER_AREA, jinak numpy nearest (bez pomalého mean)."""
    height, width = bgr.shape[:2]
    if not target_width or width <= target_width:
        return bgr
    new_w = int(target_width)
    new_h = max(1, int(round(height * (new_w / float(width)))))
    try:
        import cv2  # type: ignore

        return cv2.resize(bgr, (new_w, new_h), interpolation=cv2.INTER_AREA)
    except Exception:
        pass
    # Celé číslo: průměr bloků (3440→1720).
    if width % new_w == 0 and height % new_h == 0:
        sx, sy = width // new_w, height // new_h
        return np.ascontiguousarray(
            bgr.reshape(new_h, sy, new_w, sx, 3).mean(axis=(1, 3)).astype(np.uint8)
        )
    # Nearest — o řád rychlejší než 2×2 average na 3440→1920.
    ys = (np.arange(new_h) * height // new_h).astype(np.intp)
    xs = (np.arange(new_w) * width // new_w).astype(np.intp)
    return np.ascontiguousarray(bgr[ys][:, xs])


class MssCapturer:
    backend = "mss"
    draws_cursor = False

    def __init__(self, fallback: bool = False):
        import mss

        self._sct = mss.mss()
        monitors = self._sct.monitors
        self._monitor = monitors[1] if len(monitors) > 1 else monitors[0]
        if fallback:
            self.backend = "mss/FALLBACK"

    def grab_bgr(self) -> np.ndarray:
        shot = self._sct.grab(self._monitor)
        bgra = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(
            (shot.height, shot.width, 4)
        )
        return np.ascontiguousarray(bgra[:, :, :3])

    def close(self) -> None:
        try:
            self._sct.close()
        except Exception:
            pass


def _dxcam_release_all() -> None:
    """Zruš staré DXGI instance — jinak create() hlásí already created a padá."""
    try:
        import dxcam  # type: ignore

        if hasattr(dxcam, "clean_up"):
            dxcam.clean_up()
            return
        factory = getattr(dxcam, "_DXFactory__factory", None) or getattr(
            dxcam, "__factory", None
        )
        if factory is not None and hasattr(factory, "clean_up"):
            factory.clean_up()
    except Exception:
        pass


class DxcamCapturer:
    """Windows Desktop Duplication API (dxcam)."""

    backend = "dxcam/DesktopDuplication"
    draws_cursor = False

    def __init__(self, fps: float = 60.0, width: int | None = None):
        import dxcam  # type: ignore

        self._width = int(width) if width else None
        _dxcam_release_all()
        # BGRA první: dxcam nepotřebuje cv2 (BGR/numpy bez Cython kernelů padá na cv2).
        has_cv2 = False
        try:
            import cv2  # noqa: F401

            has_cv2 = True
        except Exception:
            has_cv2 = False

        create_attempts: list[dict] = [
            {"output_idx": 0, "output_color": "BGRA"},
            {"output_idx": 0, "output_color": "BGRA", "processor_backend": "numpy"},
        ]
        if has_cv2:
            create_attempts.extend(
                (
                    {
                        "output_idx": 0,
                        "output_color": "BGR",
                        "processor_backend": "cv2",
                    },
                    {"output_idx": 0, "output_color": "BGR"},
                )
            )

        cam = None
        last_error: Exception | None = None
        for create_kwargs in create_attempts:
            try:
                cam = dxcam.create(**create_kwargs)
                if cam is not None:
                    self._output_color = str(create_kwargs.get("output_color", "BGRA"))
                    break
            except TypeError:
                continue
            except Exception as error:
                last_error = error
                _dxcam_release_all()
                cam = None
                continue
        if cam is None:
            raise RuntimeError(f"dxcam.create selhal: {last_error}")
        self._streaming = False
        # Capture rate follows the selected stream profile. Keep 60 fps as a
        # compatibility fallback for older dxcam builds / displays.
        target_fps = max(30, min(120, int(round(float(fps)))))
        rates = list(dict.fromkeys((target_fps, min(60, target_fps))))
        start_options = [
            {"target_fps": rate, "video_mode": True} for rate in rates
        ] + [{"target_fps": rate} for rate in rates]
        for kwargs in start_options:
            try:
                cam.start(**kwargs)
                self._streaming = True
                break
            except TypeError:
                continue
            except Exception as error:
                last_error = error
                continue
        test = None
        try:
            if self._streaming and hasattr(cam, "get_latest_frame"):
                # Počkej na první snímek z DD smyčky.
                for _ in range(40):
                    test = cam.get_latest_frame()
                    if test is not None:
                        break
                    time.sleep(0.01)
            if test is None:
                test = cam.grab()
        except Exception as error:
            try:
                if self._streaming:
                    cam.stop()
            except Exception:
                pass
            try:
                cam.release()
            except Exception:
                pass
            _dxcam_release_all()
            raise RuntimeError(f"dxcam nevrací snímky: {error}") from error
        if test is None:
            try:
                if self._streaming:
                    cam.stop()
            except Exception:
                pass
            try:
                cam.release()
            except Exception:
                pass
            _dxcam_release_all()
            raise RuntimeError(f"dxcam nevrací snímky: {last_error}")
        self._cam = cam
        self._last = self._to_bgr(test)
        print(
            f"dxcam OK: color={self._output_color} stream={self._streaming} "
            f"{self._last.shape[1]}x{self._last.shape[0]}"
        )

    def _to_bgr(self, frame: np.ndarray) -> np.ndarray:
        """BGRA 3440×1440 → zmenšené BGR jedním průchodem swscale (C).

        Dřív numpy kopie bez alfy + cv2.resize ≈ 35+ ms/snímek → jen ~16 fps.
        """
        arr = np.ascontiguousarray(frame)
        height, width = arr.shape[:2]
        tw, th = width, height
        if self._width and width > self._width:
            tw = int(self._width) - (int(self._width) % 2)
            th = max(2, int(round(height * tw / float(width))))
            th -= th % 2
        if arr.ndim == 3 and arr.shape[2] == 4:
            try:
                import av

                src = av.VideoFrame.from_ndarray(arr, format="bgra")
                out = src.reformat(
                    width=tw, height=th, format="bgr24",
                    interpolation="FAST_BILINEAR",
                )
                return np.ascontiguousarray(out.to_ndarray(format="bgr24"))
            except Exception:
                arr = np.ascontiguousarray(arr[:, :, :3])
        return _scale_bgr(arr, self._width)

    def grab_bgr(self) -> np.ndarray:
        frame = None
        if self._streaming and hasattr(self._cam, "get_latest_frame"):
            frame = self._cam.get_latest_frame()
        if frame is None:
            frame = self._cam.grab()
        if frame is None:
            return self._last
        self._last = self._to_bgr(frame)
        return self._last

    def close(self) -> None:
        try:
            if self._cam is not None and getattr(self, "_streaming", False):
                self._cam.stop()
        except Exception:
            pass
        try:
            if self._cam is not None and hasattr(self._cam, "release"):
                self._cam.release()
        except Exception:
            pass
        try:
            del self._cam
        except Exception:
            pass
        self._cam = None
        _dxcam_release_all()


def _avfoundation_screen_targets() -> list[str]:
    """Možné AVFoundation vstupy pro plochu (jméno i index z ffmpeg)."""
    targets: list[str] = ["Capture screen 0", "Capture screen"]
    try:
        import subprocess

        result = subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-f",
                "avfoundation",
                "-list_devices",
                "true",
                "-i",
                "",
            ],
            capture_output=True,
            text=True,
            timeout=8,
        )
        text = (result.stderr or "") + (result.stdout or "")
        in_video = False
        for line in text.splitlines():
            lower = line.lower()
            if "avfoundation video devices" in lower:
                in_video = True
                continue
            if "avfoundation audio devices" in lower:
                break
            if not in_video:
                continue
            if "capture screen" not in lower:
                continue
            after = line.split("]", 1)[-1].strip() if "]" in line else ""
            if after:
                targets.insert(0, after)
            # index v posledních [] před jménem, např. [4] Capture screen 0
            parts = line.split("]")
            if len(parts) >= 2:
                idx = parts[-2].rsplit("[", 1)[-1].strip()
                if idx.isdigit():
                    targets.insert(0, idx)
    except Exception:
        pass
    seen: set[str] = set()
    ordered: list[str] = []
    for item in targets:
        key = item.lower()
        if key in seen:
            continue
        seen.add(key)
        ordered.append(item)
    return ordered


class AvfoundationCapturer:
    """macOS AVFoundation screen capture — typicky 60 fps i na Retině."""

    backend = "AVFoundation"
    draws_cursor = True

    def __init__(self, width: int | None = None, fps: float = 60.0):
        import av

        self._av = av
        self._width = int(width) if width else None
        self._fps = max(30, min(120, int(round(float(fps)))))
        self._container = None
        self._stream = None
        self._open()

    def _open(self) -> None:
        last_error: Exception | None = None
        base_opts = {
            "framerate": str(self._fps),
            "pixel_format": "bgr0",
            "capture_cursor": "1",
            "capture_mouse_clicks": "0",
        }
        rates = list(dict.fromkeys((self._fps, min(60, self._fps))))
        for target in _avfoundation_screen_targets():
            for rate in rates:
                probe_opts = dict(base_opts, framerate=str(rate))
                try:
                    probe = self._av.open(
                        f"{target}:none", format="avfoundation", options=probe_opts
                    )
                    pw = int(probe.streams.video[0].width)
                    ph = int(probe.streams.video[0].height)
                    probe.close()
                except Exception as error:
                    last_error = error
                    continue

                # NIKDY neposílat video_size: AVFoundation u obrazovky dál dodává
                # plné rozlišení, ffmpeg ho ale označí menším → špatná šířka
                # řádku = vodorovný šum. Zmenšuje se až v grab_bgr (swscale).
                opts = dict(probe_opts)

                try:
                    container = self._av.open(
                        f"{target}:none", format="avfoundation", options=opts
                    )
                    stream = container.streams.video[0]
                    self._container = container
                    self._stream = stream
                    self._fps = rate
                    self.backend = f"AVFoundation/{target}"
                    _ = self.grab_bgr()
                    print(
                        f"Capture: {self.backend} "
                        f"{stream.width}x{stream.height} @{self._fps}"
                    )
                    return
                except Exception as error:
                    last_error = error
                    try:
                        if self._container is not None:
                            self._container.close()
                    except Exception:
                        pass
                    self._container = None
                    self._stream = None
        raise RuntimeError(f"AVFoundation screen selhal: {last_error}")

    def grab_bgr(self) -> np.ndarray:
        if self._container is None or self._stream is None:
            raise RuntimeError("AVFoundation není otevřený")
        deadline = time.perf_counter() + 1.0
        while time.perf_counter() < deadline:
            try:
                for packet in self._container.demux(self._stream):
                    for frame in packet.decode():
                        # Zmenšení + převod v jednom kroku přes swscale (C) —
                        # bez plného Retina ndarray a pomalého numpy škálování.
                        if self._width and frame.width > self._width:
                            tw = int(self._width) - (int(self._width) % 2)
                            th = max(2, int(round(frame.height * tw / float(frame.width))))
                            th -= th % 2
                            frame = frame.reformat(
                                width=tw, height=th, format="bgr24",
                                interpolation="FAST_BILINEAR",
                            )
                        bgr = frame.to_ndarray(format="bgr24")
                        return np.ascontiguousarray(bgr)
            except self._av.error.BlockingIOError:
                time.sleep(0.0004)
                continue
        raise RuntimeError("AVFoundation timeout (žádný snímek)")

    def close(self) -> None:
        if self._container is not None:
            try:
                self._container.close()
            except Exception:
                pass
        self._container = None
        self._stream = None


class CGDisplayCapturer:
    """macOS CGDisplayCreateImage — pomalý fallback, když AVFoundation nejde."""

    backend = "CGDisplayCreateImage"
    draws_cursor = False

    def __init__(self):
        import ctypes
        import ctypes.util

        cg_path = ctypes.util.find_library("CoreGraphics")
        cf_path = ctypes.util.find_library("CoreFoundation")
        if not cg_path or not cf_path:
            raise RuntimeError("CoreGraphics/CoreFoundation nenalezeno")
        self._cg = ctypes.CDLL(cg_path)
        self._cf = ctypes.CDLL(cf_path)
        self._cg.CGMainDisplayID.restype = ctypes.c_uint32
        self._cg.CGDisplayPixelsWide.argtypes = [ctypes.c_uint32]
        self._cg.CGDisplayPixelsWide.restype = ctypes.c_size_t
        self._cg.CGDisplayCreateImage.argtypes = [ctypes.c_uint32]
        self._cg.CGDisplayCreateImage.restype = ctypes.c_void_p
        for name in (
            "CGImageGetWidth",
            "CGImageGetHeight",
            "CGImageGetBytesPerRow",
        ):
            fn = getattr(self._cg, name)
            fn.argtypes = [ctypes.c_void_p]
            fn.restype = ctypes.c_size_t
        self._cg.CGImageGetDataProvider.argtypes = [ctypes.c_void_p]
        self._cg.CGImageGetDataProvider.restype = ctypes.c_void_p
        self._cg.CGDataProviderCopyData.argtypes = [ctypes.c_void_p]
        self._cg.CGDataProviderCopyData.restype = ctypes.c_void_p
        self._cf.CFDataGetBytePtr.argtypes = [ctypes.c_void_p]
        self._cf.CFDataGetBytePtr.restype = ctypes.c_void_p
        self._cf.CFRelease.argtypes = [ctypes.c_void_p]
        self._display = self._cg.CGMainDisplayID()
        self._logical_w = int(self._cg.CGDisplayPixelsWide(self._display)) or 1
        # Ověř první snímek.
        _ = self.grab_bgr()

    def grab_bgr(self) -> np.ndarray:
        import ctypes

        img = self._cg.CGDisplayCreateImage(self._display)
        if not img:
            raise RuntimeError("CGDisplayCreateImage selhal (oprávnění?)")
        try:
            w = int(self._cg.CGImageGetWidth(img))
            h = int(self._cg.CGImageGetHeight(img))
            bpr = int(self._cg.CGImageGetBytesPerRow(img))
            data = self._cg.CGDataProviderCopyData(self._cg.CGImageGetDataProvider(img))
            if not data:
                raise RuntimeError("CGDataProviderCopyData selhal")
            try:
                ptr = self._cf.CFDataGetBytePtr(data)
                need = h * bpr
                raw = np.ctypeslib.as_array((ctypes.c_ubyte * need).from_address(ptr))
                bgra = (
                    np.frombuffer(raw, dtype=np.uint8, count=need)
                    .reshape(h, bpr)[:, : w * 4]
                    .reshape(h, w, 4)
                )
                # Retina: stáhni na logické pixely (1470 místo 2940) — vyšší fps.
                scale = max(1, int(round(w / float(self._logical_w))))
                if scale > 1:
                    bgr = np.ascontiguousarray(bgra[::scale, ::scale, :3])
                else:
                    bgr = np.ascontiguousarray(bgra[:, :, :3])
                return bgr
            finally:
                self._cf.CFRelease(data)
        finally:
            self._cf.CFRelease(img)

    def close(self) -> None:
        return


class ScalingCapturer:
    """Obalí capturer a případně ořízne šířku podle preference."""

    def __init__(self, inner: DesktopCapturer, width: int | None):
        self._inner = inner
        self._width = width
        self.backend = inner.backend
        self.draws_cursor = bool(getattr(inner, "draws_cursor", False))

    def grab_bgr(self) -> np.ndarray:
        return _scale_bgr(self._inner.grab_bgr(), self._width)

    def close(self) -> None:
        self._inner.close()


def create_capturer(width: int | None = None, fps: float = 60.0) -> DesktopCapturer:
    """Vybere nejlepší backend pro aktuální OS."""
    errors: list[str] = []
    capturer: DesktopCapturer | None = None

    if sys.platform == "win32":
        try:
            capturer = DxcamCapturer(fps=fps, width=width)
            print(f"Capture: {capturer.backend}")
        except Exception as error:
            errors.append(f"dxcam: {error}")
            capturer = None
    elif sys.platform == "darwin":
        # AVFoundation ≫ CGDisplayCreateImage (60 fps vs ~10–15 fps pod zátěží).
        try:
            capturer = AvfoundationCapturer(width=width, fps=fps)
        except Exception as error:
            errors.append(f"AVFoundation: {error}")
            capturer = None
        if capturer is None:
            try:
                capturer = CGDisplayCapturer()
                print(f"Capture: {capturer.backend} (fallback)")
            except Exception as error:
                errors.append(f"CG: {error}")
                capturer = None

    if capturer is None:
        # Na Windows je mss nouzový režim — musí být vidět v UI (mss/FALLBACK).
        capturer = MssCapturer(fallback=bool(errors) or sys.platform == "win32")
        detail = f" ({'; '.join(errors)})" if errors else ""
        print(f"Capture: {capturer.backend}{detail}")
        if errors and sys.platform == "win32":
            print(
                "VAROVÁNÍ: Desktop Duplication selhal — stream bude pomalejší. "
                "Zkontroluj dxcam/OpenCV (spustit.bat)."
            )
        elif errors and sys.platform == "darwin":
            print(f"VAROVÁNÍ: Rychlý Mac capture selhal → {capturer.backend}. {detail}")

    # AVFoundation už škáluje přes video_size — ScalingCapturer jen když ještě ne.
    if width and not isinstance(capturer, (AvfoundationCapturer, DxcamCapturer)):
        return ScalingCapturer(capturer, width)
    if width and isinstance(capturer, AvfoundationCapturer):
        # Jistota, kdyby device ignoroval video_size.
        if not getattr(capturer, "_width", None):
            return ScalingCapturer(capturer, width)
    return capturer


class LatestFramePump:
    """Vlákno drží vždy jen nejnovější BGR snímek (nízká latence)."""

    def __init__(self, capturer: DesktopCapturer):
        self._capturer = capturer
        self._latest: np.ndarray | None = None
        self._latest_id = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._refs = 0

    @property
    def backend(self) -> str:
        return self._capturer.backend

    @property
    def is_fallback(self) -> bool:
        return (
            "FALLBACK" in self.backend
            or self.backend == "mss"
            or "CGDisplayCreateImage" in self.backend
        )

    def frame_size(self) -> tuple[int, int]:
        with self._lock:
            if self._latest is None:
                return (0, 0)
            h, w = self._latest.shape[:2]
            return int(w), int(h)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="desktop-capture", daemon=True
        )
        self._thread.start()

    def _loop(self) -> None:
        draws_cursor = bool(getattr(self._capturer, "draws_cursor", False))
        overlay_cursor_bgr = None
        if not draws_cursor:
            try:
                from stream_control import overlay_cursor_bgr as _overlay

                overlay_cursor_bgr = _overlay
            except Exception:
                overlay_cursor_bgr = None
        try:
            import stream_log
        except Exception:
            stream_log = None  # type: ignore
        while not self._stop.is_set():
            try:
                t0 = time.perf_counter()
                frame = self._capturer.grab_bgr()
                if overlay_cursor_bgr is not None:
                    try:
                        frame = overlay_cursor_bgr(frame)
                    except Exception:
                        pass
                with self._lock:
                    self._latest = frame
                    self._latest_id += 1
                if stream_log is not None:
                    stream_log.tick("cap_frame")
                    dt_ms = (time.perf_counter() - t0) * 1000
                    if dt_ms > 35:
                        stream_log.tick("cap_slow")
                        if dt_ms > 80:
                            stream_log.event(
                                "cap_slow", f"{dt_ms:.0f}ms {self.backend}"
                            )
                # AVFoundation už čeká na frame; u CG dej krátkou pauzu.
                # dxcam ve streaming režimu taky blokuje do dalšího snímku —
                # extra 8 ms pauza srážela Windows capture na ~25 fps.
                if "AVFoundation" in self.backend or getattr(
                    self._capturer, "_streaming", False
                ):
                    pause = 0.0
                else:
                    elapsed = time.perf_counter() - t0
                    pause = 0.008 if elapsed < 0.012 else 0.001
                if pause > 0 and self._stop.wait(pause):
                    break
            except Exception as error:
                if stream_log is not None:
                    stream_log.tick("cap_err")
                    stream_log.event("cap_err", str(error))
                if self._stop.wait(0.02):
                    break

    def get(self) -> tuple[np.ndarray | None, int]:
        with self._lock:
            return self._latest, self._latest_id

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        self._capturer.close()


_shared_pump: LatestFramePump | None = None
_shared_width: int | None = None
_shared_fps: float | None = None
_shared_lock = threading.Lock()


def acquire_shared_pump(
    width: int | None = None, fps: float = 60.0
) -> LatestFramePump:
    """Jeden capturer na proces — WebRTC reconnect nesmí znovu tvořit DXGI."""
    global _shared_pump, _shared_width, _shared_fps
    fps = max(30.0, min(120.0, float(fps)))
    with _shared_lock:
        if _shared_pump is not None and (_shared_width != width or _shared_fps != fps):
            _shared_pump.close()
            _shared_pump = None
        if _shared_pump is None:
            capturer = create_capturer(width, fps)
            _shared_pump = LatestFramePump(capturer)
            _shared_width = width
            _shared_fps = fps
            _shared_pump.start()
            print(f"Capture pump: {_shared_pump.backend}")
        _shared_pump._refs += 1
        return _shared_pump


def release_shared_pump() -> None:
    global _shared_pump, _shared_width, _shared_fps
    with _shared_lock:
        if _shared_pump is None:
            return
        _shared_pump._refs = max(0, _shared_pump._refs - 1)
        if _shared_pump._refs > 0:
            return
        _shared_pump.close()
        _shared_pump = None
        _shared_width = None
        _shared_fps = None

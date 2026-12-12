"""Obousměrný WebRTC stream plochy Mac ↔ Windows (signaling :50007).

Stejná app = host i klient (Parsec model): naslouchá na :50007 a zároveň
může PIP připojit na druhé PC. Obě strany můžou mít otevřené okno té druhé.

Mac → Windows: AVFoundation capture + libx264.
Windows → Mac: Desktop Duplication (dxcam) + libx264.
(HW encode se vrátí až po stabilním obraze.)
"""

from __future__ import annotations

import asyncio
import fractions
import json
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable

import numpy as np
from aiohttp import ClientSession, ClientTimeout, WSMsgType, web
from aiortc import (
    RTCPeerConnection,
    RTCRtpSender,
    RTCSessionDescription,
    VideoStreamTrack,
)
from aiortc.mediastreams import VIDEO_CLOCK_RATE, VIDEO_TIME_BASE
from av import VideoFrame

import stream_control
import stream_log
from desktop_capture import (
    LatestFramePump,
    acquire_shared_pump,
    release_shared_pump,
)

SIGNAL_PORT = 50007
_SIGNAL_TOKEN_SALT = b"monitor-signal-v1:"


def derive_signal_token(secret: str) -> str:
    """Odvoď token pro WS /signal ze společného hesla (nesdílí plaintext)."""
    import hashlib

    text = str(secret or "").strip()
    if not text:
        return ""
    return hashlib.sha256(_SIGNAL_TOKEN_SALT + text.encode("utf-8")).hexdigest()[:32]
MIN_STREAM_FPS = 60.0
# Auto = max šířka pro použitelný obraz; „native“ v ⚙ = plné rozlišení zdroje.
AUTO_MAX_WIDTH = 1920
# aiortc Python RTP: bezpečný strop ~15 Mb/s. SW x264 potřebuje víc bitů
# než RustDesk HW — proto RD vzorec × SW_SCALE (jinak ~4 Mb/s = rozmazaný text).
DEFAULT_BITRATE_BPS = 10_000_000
MIN_ENCODER_BITRATE_BPS = 2_000_000
MAX_ENCODER_BITRATE_BPS = 15_000_000
# RustDesk base_bitrate je pro NVENC/VT; libx264 zerolatency ≈ 2.5× žíznivější.
SW_BITRATE_SCALE = 2.5
UDP_SOCKET_BUFFER = 8 * 1024 * 1024
# Vynucený keyframe (PLI) max 1× za tuto dobu — jinak při ztrátách vzniká
# smyčka: ztráta → PLI → velký keyframe → další ztráty.
MIN_FORCED_KEYFRAME_INTERVAL_S = 0.5
# RustDesk video_qos: první chvíli nesnižovat bitrate.
QOS_PROTECT_S = 8.0
# Floor výš — REMB nesmí shodit ostrost textu na „kostky“.
QOS_MIN_RATIO = {
    "best": 0.75,
    "balanced": 0.65,
    "speed": 0.45,
}
# Quality ratios (vyšší než holý RD — desktop text).
BR_BEST = 2.0
BR_BALANCED = 1.35
BR_SPEED = 0.85
QUALITY_RATIOS = {
    "best": BR_BEST,
    "balanced": BR_BALANCED,
    "speed": BR_SPEED,
}
# RustDesk libs/scrap codec.rs — RESOLUTION_PRESETS (kbps).
_RD_RESOLUTION_PRESETS: tuple[tuple[int, int, int], ...] = (
    (640, 480, 400),
    (800, 600, 500),
    (1024, 768, 800),
    (1280, 720, 1000),
    (1366, 768, 1100),
    (1440, 900, 1300),
    (1600, 900, 1500),
    (1920, 1080, 2073),
    (2048, 1080, 2200),
    (2560, 1440, 3000),
    (3440, 1440, 4000),
    (3840, 2160, 5000),
    (7680, 4320, 12000),
)
CONTROL_CHANNEL = "vibe"
INPUT_CHANNEL = "vibe-input"
FILE_CHUNK_BYTES = 12_000
CLIP_MAX_CHARS = stream_control.CLIP_MAX_CHARS
FILE_BUFFER_HIGH = 256_000
FILE_BUFFER_OK = 64_000
# mm/mw můžou ztratit paket; kliky a klávesy musí jít spolehlivým kanálem.
_UNRELIABLE_INPUT = frozenset({"mm", "mw"})
_RELIABLE_INPUT = frozenset({"md", "mu", "kd", "ku"})
_INPUT_TYPES = _UNRELIABLE_INPUT | _RELIABLE_INPUT

FrameCallback = Callable[[np.ndarray], None]
StatusCallback = Callable[[str], None]
BitrateCallback = Callable[[float], None]
ControlCallback = Callable[[dict[str, Any]], None]
FileProgressCallback = Callable[[str, int, int], None]  # name, sent, total

_LAST_ENCODER_NAME = "?"


def _path_name_from_ack(reply: dict[str, Any] | None) -> str:
    if not reply:
        return ""
    path = str(reply.get("path") or "")
    if not path:
        return ""
    return path.replace("\\", "/").rstrip("/").split("/")[-1]


def normalize_quality(value: str | None) -> str:
    text = str(value or "best").strip().lower()
    if text in ("speed", "low", "fast"):
        return "speed"
    if text in ("balanced", "normal", "medium"):
        return "balanced"
    return "best"


def base_bitrate_kbps(width: int, height: int) -> int:
    """RustDesk `base_bitrate` — kbps podle nejbližšího resolution presetu."""
    w = max(1, int(width))
    h = max(1, int(height))
    pixels = w * h
    best = min(
        _RD_RESOLUTION_PRESETS,
        key=lambda preset: abs(preset[0] * preset[1] - pixels),
    )
    preset_pixels = best[0] * best[1]
    preset_br = best[2]
    return max(100, int(round(preset_br * (pixels / preset_pixels))))


def calc_bitrate_bps(
    width: int,
    height: int,
    quality: str = "balanced",
    *,
    h264: bool = True,
    allow_hw: bool = False,
) -> int:
    """RustDesk `calc_bitrate` + SW_SCALE (HW čísla nestačí pro libx264 desktop)."""
    ratio = QUALITY_RATIOS.get(normalize_quality(quality), BR_BALANCED)
    base = float(base_bitrate_kbps(width, height)) * float(ratio)
    threshold = 2000.0
    decay = 0.001
    if h264:
        factor = (
            1.0 + 1.0 / (1.0 + (base - threshold) * decay)
            if base > threshold
            else 2.0
        )
    else:
        factor = (
            1.0 + 0.5 / (1.0 + (base - threshold) * decay)
            if base > threshold
            else 1.5
        )
    kbps = float(base * factor)
    if not allow_hw:
        kbps *= SW_BITRATE_SCALE
    bps = max(MIN_ENCODER_BITRATE_BPS, min(MAX_ENCODER_BITRATE_BPS, int(kbps * 1000)))
    return bps


def _encoder_candidates(*, allow_hw: bool = True) -> list[str]:
    """Jako RustDesk: nejdřív HW (NVENC/VT/AMF/QSV), pak libx264 fallback."""
    if not allow_hw:
        return ["libx264"]
    names: list[str] = []
    if sys.platform == "win32":
        names.extend(["h264_nvenc", "h264_amf", "h264_qsv"])
    elif sys.platform == "darwin":
        names.append("h264_videotoolbox")
    names.append("libx264")
    return names


def _x264_profile(quality: str) -> dict[str, Any]:
    """Nižší CRF + aq-mode=3 = ostřejší text na ploše (RD CQP idea → x264)."""
    q = normalize_quality(quality)
    if q == "best":
        return {
            "crf": 16,
            "preset": "veryfast",
            "profile": "high",
            "profile_cap": "High",
            "extra": "aq-mode=3:aq-strength=1.2:deblock=-1,-1",
        }
    if q == "speed":
        return {
            "crf": 22,
            "preset": "ultrafast",
            "profile": "baseline",
            "profile_cap": "Baseline",
            "extra": "aq-mode=3",
        }
    return {
        "crf": 18,
        "preset": "veryfast",
        "profile": "high",
        "profile_cap": "High",
        "extra": "aq-mode=3:aq-strength=1.0",
    }


def _open_video_encoder(
    width: int,
    height: int,
    bitrate: int,
    fps: float = 60.0,
    *,
    quality: str = "balanced",
    allow_hw: bool = False,
):
    import av

    bitrate = max(MIN_ENCODER_BITRATE_BPS, min(MAX_ENCODER_BITRATE_BPS, int(bitrate)))
    kbps = max(400, bitrate // 1000)
    frame_rate = max(30, min(120, int(round(float(fps)))))
    quality = normalize_quality(quality)
    last_error: Exception | None = None
    global _LAST_ENCODER_NAME

    for name in _encoder_candidates(allow_hw=allow_hw):
        if name not in av.codecs_available:
            continue
        try:
            if name == "libx264":
                ctx = av.CodecContext.create("libx264", "w")
                ctx.width = width
                ctx.height = height
                ctx.pix_fmt = "yuv420p"
                ctx.bit_rate = bitrate
                ctx.framerate = fractions.Fraction(frame_rate, 1)
                ctx.time_base = fractions.Fraction(1, frame_rate)
                prof = _x264_profile(quality)
                # VBV strop = bitrate; buf větší = méně škrcení ostrých framů.
                # Pozor: x264 volby jen přes „x264-params“.
                parts = [
                    f"crf={prof['crf']}",
                    f"vbv-maxrate={kbps}",
                    f"vbv-bufsize={max(kbps, kbps // 2)}",
                    f"keyint={frame_rate * 2}",
                    f"min-keyint={frame_rate}",
                    "scenecut=0",
                    "rc-lookahead=0",
                    "sync-lookahead=0",
                    "sliced-threads=1",
                    "bframes=0",
                ]
                extra = str(prof.get("extra") or "").strip()
                if extra:
                    parts.append(extra)
                x264_params = ":".join(parts)
                ctx.options = {
                    "preset": prof["preset"],
                    "tune": "zerolatency",
                    "profile": prof["profile"],
                    "level": "51",
                    "threads": "0",
                    "x264-params": x264_params,
                }
                ctx.profile = prof["profile_cap"]
                _LAST_ENCODER_NAME = f"libx264/{quality}"
                stream_log.event(
                    "encoder",
                    f"{_LAST_ENCODER_NAME} @ {kbps}kb/s {width}x{height} @{frame_rate}",
                )
                return ctx

            # HW path jako RustDesk — Annex-B + SPS/PPS řeší _encode_frame.
            ctx = av.CodecContext.create(name, "w")
            ctx.width = width
            ctx.height = height
            ctx.pix_fmt = "nv12" if "videotoolbox" in name or "nvenc" in name else "yuv420p"
            # VT/NVENC umí yuv420p přes swscale uvnitř FFmpeg — jistota kompatibility.
            try:
                ctx.pix_fmt = "yuv420p"
            except Exception:
                pass
            ctx.bit_rate = bitrate
            ctx.framerate = fractions.Fraction(frame_rate, 1)
            ctx.time_base = fractions.Fraction(1, frame_rate)
            opts: dict[str, str] = {
                "g": str(frame_rate * 2),
                "bf": "0",
            }
            if "nvenc" in name:
                # RustDesk: Best → CQP, jinak CBR; low-latency preset.
                if quality == "best":
                    opts.update(
                        {
                            "rc": "constqp",
                            "qp": "18",
                            "preset": "p5",
                            "tune": "ll",
                            "zerolatency": "1",
                            "profile": "high",
                        }
                    )
                elif quality == "speed":
                    opts.update(
                        {
                            "rc": "cbr",
                            "preset": "p1",
                            "tune": "ull",
                            "zerolatency": "1",
                        }
                    )
                else:
                    opts.update(
                        {
                            "rc": "cbr",
                            "preset": "p4",
                            "tune": "ll",
                            "zerolatency": "1",
                            "profile": "high",
                        }
                    )
            elif "videotoolbox" in name:
                # realtime + vyšší bitrate = ostřejší text; profile main.
                opts.update(
                    {
                        "realtime": "1",
                        "allow_sw": "0",
                        "profile": "main",
                    }
                )
                if quality == "best":
                    opts["profile"] = "high"
            elif "amf" in name:
                opts.update(
                    {
                        "usage": "ultralowlatency",
                        "quality": "quality" if quality == "best" else "speed",
                        "rc": "cqp" if quality == "best" else "cbr",
                    }
                )
                if quality == "best":
                    opts["qp_i"] = "18"
                    opts["qp_p"] = "18"
            elif "qsv" in name:
                opts.update(
                    {
                        "look_ahead": "0",
                        "bf": "0",
                        "preset": "veryfast" if quality != "best" else "medium",
                    }
                )
            ctx.options = opts
            _LAST_ENCODER_NAME = f"{name}/{quality}"
            stream_log.event(
                "encoder",
                f"{_LAST_ENCODER_NAME} @ {kbps}kb/s {width}x{height} @{frame_rate}",
            )
            return ctx
        except Exception as error:
            last_error = error
            stream_log.event("encoder_fail", f"{name}: {error}")
            continue

    if last_error is not None:
        raise last_error
    raise RuntimeError("Žádný H.264 enkóder není dostupný")


def last_encoder_name() -> str:
    return _LAST_ENCODER_NAME


def _tune_aiortc_codecs() -> None:
    """aiortc defaultně maže 30 fps, ~1–3 Mb/s; REMB soft-clamp podle RustDesk QoS."""
    try:
        from aiortc.codecs import h264, vpx
    except Exception:
        return
    h264.MAX_FRAME_RATE = 120
    h264.MAX_BITRATE = MAX_ENCODER_BITRATE_BPS
    h264.MIN_BITRATE = MIN_ENCODER_BITRATE_BPS
    h264.DEFAULT_BITRATE = DEFAULT_BITRATE_BPS
    vpx.MAX_FRAME_RATE = 120
    vpx.MAX_BITRATE = MAX_ENCODER_BITRATE_BPS
    vpx.MIN_BITRATE = MIN_ENCODER_BITRATE_BPS
    vpx.DEFAULT_BITRATE = DEFAULT_BITRATE_BPS

    def _soft_bitrate_prop(cls) -> None:
        try:
            def _get(self) -> int:  # type: ignore[no-untyped-def]
                return int(getattr(self, "_forced_bitrate", DEFAULT_BITRATE_BPS))

            def _set(self, bitrate: int) -> None:  # type: ignore[no-untyped-def]
                # Soft adaptive: REMB smí klesat k flooru; ceiling = session target.
                # Prvních QOS_PROTECT_S drží target (RustDesk new-connection protect).
                target = int(
                    getattr(self, "_session_target", DEFAULT_BITRATE_BPS)
                )
                floor = int(
                    getattr(self, "_session_bitrate_floor", MIN_ENCODER_BITRATE_BPS)
                )
                protect_until = float(getattr(self, "_qos_protect_until", 0.0) or 0.0)
                want = int(bitrate)
                if time.monotonic() < protect_until:
                    self._forced_bitrate = max(floor, target)
                    stream_log.tick("qos_protect")
                    return
                clamped = max(floor, min(target, want))
                prev = int(getattr(self, "_forced_bitrate", target))
                if abs(clamped - prev) / max(1, prev) > 0.08:
                    stream_log.event(
                        "qos_br",
                        f"{prev // 1000}→{clamped // 1000}kb/s "
                        f"(floor={floor // 1000} target={target // 1000})",
                    )
                self._forced_bitrate = clamped

            cls.target_bitrate = property(_get, _set)  # type: ignore[method-assign]
        except Exception:
            pass

    try:
        from aiortc.codecs.h264 import H264Encoder
        from aiortc.codecs.vpx import Vp8Encoder

        _soft_bitrate_prop(H264Encoder)
        _soft_bitrate_prop(Vp8Encoder)
    except Exception:
        pass

    try:
        from aiortc.jitterbuffer import JitterBuffer
        from aiortc.rtcrtpreceiver import RTCRtpReceiver

        _orig_init = RTCRtpReceiver.__init__

        def _init(self, kind, transport):  # type: ignore[no-untyped-def]
            _orig_init(self, kind, transport)
            # REMB estimator necháme — soft clamp je v target_bitrate setteru.
            # Capacity musí stačit na 1 velký keyframe (jinak se nikdy nesloží).
            if kind == "video":
                self._RTCRtpReceiver__jitter_buffer = JitterBuffer(
                    capacity=512, prefetch=0, is_video=True
                )

        RTCRtpReceiver.__init__ = _init  # type: ignore[method-assign]

        _orig_pli = RTCRtpReceiver._send_rtcp_pli
        _orig_nack = RTCRtpReceiver._send_rtcp_nack

        async def _send_rtcp_pli(self, media_ssrc):  # type: ignore[no-untyped-def]
            stream_log.tick("rx_pli")
            await _orig_pli(self, media_ssrc)

        async def _send_rtcp_nack(self, media_ssrc, lost):  # type: ignore[no-untyped-def]
            stream_log.tick("rx_nack", len(lost))
            await _orig_nack(self, media_ssrc, lost)

        RTCRtpReceiver._send_rtcp_pli = _send_rtcp_pli  # type: ignore[method-assign]
        RTCRtpReceiver._send_rtcp_nack = _send_rtcp_nack  # type: ignore[method-assign]
    except Exception as error:
        print(f"Receiver latency patch selhal: {error}")

    # Stock decoder_worker — žádný custom numpy/coalesce (způsoboval šum).

    try:
        import socket as _socket

        from aioice.ice import StunProtocol

        _orig_made = StunProtocol.connection_made

        def _connection_made(self, transport):  # type: ignore[no-untyped-def]
            sock = transport.get_extra_info("socket")
            if sock is not None:
                for opt in (_socket.SO_RCVBUF, _socket.SO_SNDBUF):
                    try:
                        sock.setsockopt(_socket.SOL_SOCKET, opt, UDP_SOCKET_BUFFER)
                    except OSError:
                        pass
                try:
                    rcv = sock.getsockopt(_socket.SOL_SOCKET, _socket.SO_RCVBUF)
                    stream_log.event("udp_buf", f"rcvbuf={rcv // 1024} KB")
                except OSError:
                    pass
            _orig_made(self, transport)

        StunProtocol.connection_made = _connection_made  # type: ignore[method-assign]
    except Exception as error:
        print(f"UDP buffer patch selhal: {error}")

    try:
        from aiortc import rtcrtpsender as _sender_mod

        _sender_mod.RTP_HISTORY_SIZE = 2048
        from aiortc import rtcrtpreceiver as _receiver_mod

        _receiver_mod.RTP_HISTORY_SIZE = 512
    except Exception as error:
        print(f"RTP history patch selhal: {error}")

    # REMB propustit (soft clamp v property); PLI/NACK jen logovat.
    try:
        from aiortc import rtcrtpsender
        from aiortc.rtp import RTCP_PSFB_APP, RTCP_PSFB_PLI, RtcpPsfbPacket, RtcpRtpfbPacket

        _orig_rtcp = rtcrtpsender.RTCRtpSender._handle_rtcp_packet

        async def _handle_rtcp_packet(self, packet):  # type: ignore[no-untyped-def]
            if isinstance(packet, RtcpPsfbPacket):
                if packet.fmt == RTCP_PSFB_APP:
                    stream_log.tick("rx_remb")
                elif packet.fmt == RTCP_PSFB_PLI:
                    stream_log.tick("tx_pli")
                    # Při PLI storm radši snížit target než posílat obří KF dokola.
                    encoder = getattr(self, "_RTCRtpSender__encoder", None)
                    if encoder is not None:
                        target = int(
                            getattr(encoder, "_session_target", DEFAULT_BITRATE_BPS)
                        )
                        floor = int(
                            getattr(
                                encoder,
                                "_session_bitrate_floor",
                                MIN_ENCODER_BITRATE_BPS,
                            )
                        )
                        cur = int(
                            getattr(encoder, "_forced_bitrate", target)
                        )
                        if time.monotonic() >= float(
                            getattr(encoder, "_qos_protect_until", 0.0) or 0.0
                        ):
                            reduced = max(floor, int(cur * 0.85))
                            if reduced < cur:
                                encoder._forced_bitrate = reduced
                                stream_log.tick("qos_fps")
                                stream_log.event(
                                    "qos_pli_br",
                                    f"{cur // 1000}→{reduced // 1000}kb/s",
                                )
            elif isinstance(packet, RtcpRtpfbPacket):
                stream_log.tick("tx_nack", len(getattr(packet, "lost", []) or []))
            await _orig_rtcp(self, packet)

        rtcrtpsender.RTCRtpSender._handle_rtcp_packet = _handle_rtcp_packet  # type: ignore[method-assign]
    except Exception as error:
        print(f"REMB/QoS patch selhal: {error}")

    try:
        import av
        from aiortc.codecs.h264 import H264Encoder

        def _split_annex_b_nals(data: bytes) -> list[bytes]:
            if not data:
                return []
            # Najdi start kódy 00 00 01 / 00 00 00 01.
            starts: list[int] = []
            i = 0
            n = len(data)
            while i + 3 < n:
                if data[i : i + 3] == b"\x00\x00\x01":
                    starts.append(i)
                    i += 3
                    continue
                if data[i : i + 4] == b"\x00\x00\x00\x01":
                    starts.append(i)
                    i += 4
                    continue
                i += 1
            if not starts:
                return [data]
            nals: list[bytes] = []
            for idx, start in enumerate(starts):
                end = starts[idx + 1] if idx + 1 < len(starts) else n
                # payload bez start kódu
                sc = 4 if data[start : start + 4] == b"\x00\x00\x00\x01" else 3
                nal = data[start + sc : end]
                if nal:
                    nals.append(nal)
            return nals

        def _annex_b(data: bytes, codec_name: str) -> bytes:
            """HW často dává AVCC — WebRTC potřebuje Annex-B."""
            if not data or "libx264" in codec_name:
                return data
            # Už Annex-B?
            if data.startswith(b"\x00\x00\x00\x01") or data.startswith(b"\x00\x00\x01"):
                return data
            try:
                bsf = av.BitStreamFilterContext("h264_mp4toannexb")
                packets = []
                packet = av.Packet(data)
                for out in bsf.filter(packet):
                    packets.append(bytes(out))
                for out in bsf.flush():
                    packets.append(bytes(out))
                if packets:
                    return b"".join(packets)
            except Exception as error:
                stream_log.event("annexb_fail", str(error))
            return data

        def _cache_sps_pps(self, annex: bytes) -> None:
            for nal in _split_annex_b_nals(annex):
                if not nal:
                    continue
                ntype = nal[0] & 0x1F
                if ntype == 7:
                    self._h264_sps = nal
                elif ntype == 8:
                    self._h264_pps = nal

        def _ensure_sps_pps(self, annex: bytes, is_key: bool) -> bytes:
            """Jako RustDesk/WebRTC: IDR bez SPS/PPS = šum — doplň cache."""
            self._cache_sps_pps(annex)
            if not is_key:
                return annex
            has_sps = has_pps = False
            for nal in _split_annex_b_nals(annex):
                ntype = nal[0] & 0x1F
                if ntype == 7:
                    has_sps = True
                elif ntype == 8:
                    has_pps = True
            sps = getattr(self, "_h264_sps", None)
            pps = getattr(self, "_h264_pps", None)
            if (has_sps and has_pps) or sps is None or pps is None:
                return annex
            out = bytearray()
            out += b"\x00\x00\x00\x01" + sps
            out += b"\x00\x00\x00\x01" + pps
            out += annex
            stream_log.tick("sps_pps_inject")
            return bytes(out)

        def _encode_frame(self, frame, force_keyframe):  # type: ignore[no-untyped-def]
            bitrate = max(
                MIN_ENCODER_BITRATE_BPS,
                min(MAX_ENCODER_BITRATE_BPS, int(self.target_bitrate)),
            )
            frame_rate = max(
                30, min(120, int(getattr(self, "_session_fps", 60)))
            )
            quality = normalize_quality(
                str(getattr(self, "_session_quality", "best"))
            )
            allow_hw = bool(getattr(self, "_session_allow_hw", True))
            if self.codec and (
                frame.width != self.codec.width
                or frame.height != self.codec.height
                or int(getattr(self, "_codec_fps", 60)) != frame_rate
                or str(getattr(self, "_codec_quality", "")) != quality
                or bool(getattr(self, "_codec_allow_hw", True)) != allow_hw
                or abs(bitrate - int(self.codec.bit_rate or 0)) / max(1, bitrate) > 0.18
            ):
                self.buffer_data = b""
                self.buffer_pts = None
                try:
                    self.codec.close()
                except Exception:
                    pass
                self.codec = None

            self._frame_index = getattr(self, "_frame_index", 0) + 1
            if force_keyframe:
                now_kf = time.monotonic()
                if now_kf - getattr(self, "_last_forced_kf", 0.0) < MIN_FORCED_KEYFRAME_INTERVAL_S:
                    force_keyframe = False
                    stream_log.tick("pli_skip")
                else:
                    self._last_forced_kf = now_kf
            if force_keyframe:
                frame.pict_type = av.video.frame.PictureType.I
            else:
                frame.pict_type = av.video.frame.PictureType.NONE

            if self.codec is None:
                try:
                    self.codec = _open_video_encoder(
                        frame.width,
                        frame.height,
                        bitrate,
                        frame_rate,
                        quality=quality,
                        allow_hw=allow_hw,
                    )
                except Exception as error:
                    stream_log.event("encoder_open_fail", str(error))
                    self.codec = _open_video_encoder(
                        frame.width,
                        frame.height,
                        bitrate,
                        frame_rate,
                        quality=quality,
                        allow_hw=False,
                    )
                self._forced_bitrate = bitrate
                self._codec_fps = frame_rate
                self._codec_quality = quality
                self._codec_allow_hw = allow_hw
                self._codec_name = last_encoder_name()
                self._hw_warmup_until = time.monotonic() + 3.0
                self._hw_empty = 0
                self._h264_sps = None
                self._h264_pps = None

            data_to_send = b""
            got_key = False
            t_enc = time.perf_counter()
            try:
                for package in self.codec.encode(frame):
                    if package.is_keyframe:
                        got_key = True
                        stream_log.tick("enc_key")
                    data_to_send += bytes(package)
            except Exception as error:
                stream_log.event("enc_err", str(error))
                empty = getattr(self, "_hw_empty", 0) + 1
                self._hw_empty = empty
                # VT warm-up / občasný fail — neházej hned SW (RustDesk 3-strike).
                if empty >= 8 or time.monotonic() > float(
                    getattr(self, "_hw_warmup_until", 0.0)
                ):
                    try:
                        self.codec.close()
                    except Exception:
                        pass
                    self.codec = None
                    self._session_allow_hw = False
                    stream_log.event("encoder_fallback_sw", str(error))
                return
            enc_ms = (time.perf_counter() - t_enc) * 1000
            stream_log.tick("enc_frame")
            if enc_ms > 25:
                stream_log.tick("enc_slow")
                if enc_ms > 50:
                    stream_log.event("enc_slow", f"{enc_ms:.0f}ms")
            if not data_to_send:
                # VideoToolbox warm-up: prázdný výstup ≠ chyba (~0.5–1 s).
                self._hw_empty = getattr(self, "_hw_empty", 0) + 1
                if (
                    "videotoolbox" in str(getattr(self, "_codec_name", ""))
                    and time.monotonic()
                    < float(getattr(self, "_hw_warmup_until", 0.0))
                ):
                    stream_log.tick("enc_warmup")
                    return
                if self._hw_empty >= 12:
                    stream_log.event("encoder_fallback_sw", "empty_output")
                    try:
                        self.codec.close()
                    except Exception:
                        pass
                    self.codec = None
                    self._session_allow_hw = False
                return
            self._hw_empty = 0
            codec_name = str(getattr(self, "_codec_name", "libx264"))
            data_to_send = _annex_b(data_to_send, codec_name)
            data_to_send = _ensure_sps_pps(self, data_to_send, got_key or force_keyframe)
            yield from H264Encoder._packetize(
                H264Encoder._split_bitstream(data_to_send)
            )

        H264Encoder._encode_frame = _encode_frame  # type: ignore[method-assign]
    except Exception as error:
        print(f"H264 encode patch selhal: {error}")


_tune_aiortc_codecs()


def _h264_encode_available() -> bool:
    try:
        import av

        return any(
            name in av.codecs_available
            for name in _encoder_candidates(allow_hw=True)
        )
    except Exception:
        return False


def _prefer_codec(pc: RTCPeerConnection, codec: str | None) -> None:
    """Seřadí kodeky podle preference. 'auto' / 'h264_hw' → H264."""
    text = str(codec or "auto").lower()
    if text in ("auto", "", "h264_hw"):
        if not _h264_encode_available():
            return
        text = "h264"
    want = {
        "h264": "H264",
        "vp8": "VP8",
        "vp9": "VP9",
        "av1": "AV1",
    }.get(text)
    if not want:
        return
    if want == "H264" and not _h264_encode_available():
        return
    try:
        caps = RTCRtpSender.getCapabilities("video")
    except Exception:
        return
    if not caps or not caps.codecs:
        return
    ordered = sorted(
        caps.codecs,
        key=lambda c: (0 if want in c.mimeType.upper() else 1, c.mimeType),
    )
    for tr in pc.getTransceivers():
        if tr.kind == "video":
            try:
                tr.setCodecPreferences(ordered)
            except Exception:
                pass


def _force_sender_bitrate(
    pc: RTCPeerConnection,
    bps: int,
    fps: float = 60.0,
    *,
    quality: str = "balanced",
    allow_hw: bool = False,
    session_started: float | None = None,
) -> None:
    """Nastav session target + QoS floor (RustDesk-like). Nesmí přepsat REMB na pevnou hodnotu."""
    quality = normalize_quality(quality)
    target = max(
        MIN_ENCODER_BITRATE_BPS, min(MAX_ENCODER_BITRATE_BPS, int(bps))
    )
    min_ratio = QOS_MIN_RATIO.get(quality, 0.4)
    floor = max(MIN_ENCODER_BITRATE_BPS, int(target * min_ratio))
    started = float(session_started if session_started is not None else time.monotonic())
    protect_until = started + QOS_PROTECT_S
    for sender in pc.getSenders():
        encoder = getattr(sender, "_RTCRtpSender__encoder", None)
        if encoder is None:
            continue
        try:
            encoder._session_target = target
            encoder._session_bitrate = target  # zpětná kompatibilita
            encoder._session_bitrate_floor = floor
            encoder._session_fps = max(30, min(120, int(round(float(fps)))))
            encoder._session_quality = quality
            encoder._session_allow_hw = bool(allow_hw)
            encoder._qos_protect_until = protect_until
        except Exception:
            pass
        # Při protect / pod floorem vytáhni nahoru; jinak nech REMB.
        try:
            current = int(getattr(encoder, "_forced_bitrate", 0) or 0)
        except Exception:
            current = 0
        if time.monotonic() < protect_until or current < floor or current <= 0:
            if hasattr(encoder, "target_bitrate"):
                encoder.target_bitrate = target
        codec = getattr(encoder, "codec", None)
        if codec is not None and hasattr(codec, "bit_rate"):
            try:
                # VBV strop může zůstat na targetu i když REMB dočasně snížil tok.
                codec.bit_rate = max(floor, min(target, int(getattr(encoder, "_forced_bitrate", target))))
            except Exception:
                pass


MAC_SCREEN_HINT = (
    "Na Macu: Nastavení → Soukromí → Nahrávání obrazovky → plus → přidej Terminal "
    "(nebo iTerm). Cursor nestačí, když spouštíš ./spustit.command. Pak Vibe úplně "
    "ukonči a spusť znovu."
)


def mac_screen_access() -> bool:
    """True, když macOS dovolí snímat celou plochu (ne jen naše okna)."""
    if sys.platform != "darwin":
        return True
    try:
        import ctypes
        import ctypes.util

        path = ctypes.util.find_library("CoreGraphics")
        if not path:
            return True
        cg = ctypes.CDLL(path)
        preflight = getattr(cg, "CGPreflightScreenCaptureAccess", None)
        if preflight is None:
            return True
        preflight.restype = ctypes.c_bool
        return bool(preflight())
    except Exception:
        return True


def ensure_mac_screen_access() -> bool:
    """Vyžádá oprávnění. Dialog často nepřijde — je potřeba přidat Terminal ručně přes +."""
    if sys.platform != "darwin":
        return True
    if mac_screen_access():
        return True
    try:
        import ctypes
        import ctypes.util

        path = ctypes.util.find_library("CoreGraphics")
        if path:
            cg = ctypes.CDLL(path)
            request = getattr(cg, "CGRequestScreenCaptureAccess", None)
            if request is not None:
                request.restype = ctypes.c_bool
                request()
    except Exception:
        pass
    allowed = mac_screen_access()
    if not allowed:
        print(MAC_SCREEN_HINT)
    return allowed


def local_ipv4_addresses() -> set[str]:
    found = {"127.0.0.1", "0.0.0.0"}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except Exception:
        pass
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("8.8.8.8", 80))
        found.add(probe.getsockname()[0])
        probe.close()
    except Exception:
        pass
    return found


def normalize_stream_host(host: str) -> str:
    """Vlastní LAN IP na stejném Macu často nejde — použij localhost."""
    text = (host or "").strip()
    if not text:
        return text
    if text.lower() in ("localhost", "127.0.0.1"):
        return "127.0.0.1"
    if text in local_ipv4_addresses():
        return "127.0.0.1"
    return text


def friendly_connect_error(error: BaseException, host: str) -> str:
    text = str(error)
    if "Connect call failed" in text or "Cannot connect to host" in text:
        return (
            f"Nejde se připojit na {host}:{SIGNAL_PORT}. "
            "Na tom PC musí běžet Monitor a firewall musí povolit port 50007."
        )
    return f"Chyba: {error}"


def _target_width(value: str | None) -> int | None:
    """auto → max 1920 (kvalita/fps). native → plný zdroj. Jinak daná šířka."""
    text = str(value or "auto")
    if text in ("auto", ""):
        return AUTO_MAX_WIDTH
    if text == "native":
        return None
    try:
        return int(text)
    except ValueError:
        return AUTO_MAX_WIDTH


def _target_fps(value: str | None) -> float:
    text = str(value or "auto")
    if text in ("auto", ""):
        return MIN_STREAM_FPS
    try:
        return max(MIN_STREAM_FPS, float(text))
    except ValueError:
        return MIN_STREAM_FPS


def _target_bitrate_bps(value: str | None) -> int | None:
    """Explicitní Mb/s z UI; None = spočítat z RustDesk base_bitrate × quality."""
    text = str(value or "auto")
    if text in ("auto", ""):
        return None
    try:
        return max(
            MIN_ENCODER_BITRATE_BPS,
            min(MAX_ENCODER_BITRATE_BPS, int(float(text) * 1_000_000)),
        )
    except ValueError:
        return None


def _session_bitrate_bps(
    prefs: dict | None,
    width: int,
    height: int,
) -> tuple[int, str, bool]:
    """(bps, quality, allow_hw) z prefs — RD vzorec nebo ruční Mb/s."""
    prefs = prefs or {}
    quality = normalize_quality(str(prefs.get("quality") or "best"))
    codec = str(prefs.get("codec") or "auto").lower()
    # RustDesk default = HW. SW jen při explicitním "h264" (software).
    allow_hw = codec not in ("h264", "h264_sw", "software", "sw", "libx264")
    manual = _target_bitrate_bps(prefs.get("bitrate"))
    if manual is not None:
        return manual, quality, allow_hw
    w = width if width > 0 else AUTO_MAX_WIDTH
    h = height if height > 0 else int(w * 9 / 16)
    bps = calc_bitrate_bps(w, h, quality, h264=True, allow_hw=allow_hw)
    return bps, quality, allow_hw


class DesktopVideoTrack(VideoStreamTrack):
    """Snímá primární monitor (CG / Desktop Duplication) a posílá BGR do WebRTC."""

    kind = "video"

    def __init__(self, width: int | None = None, fps: float = MIN_STREAM_FPS):
        super().__init__()
        self._fps = max(MIN_STREAM_FPS, float(fps))
        self._ptime = 1.0 / self._fps
        self._width = width
        self._pump: LatestFramePump | None = None
        self._started = False
        self._sent_id = -1

    def start(self):
        if self._started:
            return
        if sys.platform == "darwin" and not mac_screen_access():
            raise PermissionError(MAC_SCREEN_HINT)
        self._pump = acquire_shared_pump(self._width, self._fps)
        self._started = True

    async def next_timestamp(self) -> tuple[int, fractions.Fraction]:
        now = time.monotonic()
        if not hasattr(self, "_timestamp"):
            self._start = now
            self._timestamp = 0
        else:
            self._timestamp = int((now - self._start) * VIDEO_CLOCK_RATE)
        return self._timestamp, VIDEO_TIME_BASE

    async def recv(self) -> VideoFrame:
        if not self._started:
            self.start()
        assert self._pump is not None
        now = time.perf_counter()
        next_frame_at = getattr(self, "_next_frame_at", now)
        if now < next_frame_at:
            await asyncio.sleep(next_frame_at - now)
            now = time.perf_counter()
        # Do not build a backlog after a slow encode/capture interval.
        self._next_frame_at = max(next_frame_at, now) + self._ptime
        t0 = time.perf_counter()
        bgr: np.ndarray | None = None
        cur_id = self._sent_id
        # Čekej na nový grab — u pomalého CG (~50ms) neenkóduj 60×/s stejný frame.
        # Max čekání ~2 periody, ať WebRTC clock úplně neusne.
        deadline = time.perf_counter() + max(self._ptime * 2.0, 0.032)
        while time.perf_counter() < deadline:
            bgr, cur_id = self._pump.get()
            if bgr is not None and cur_id != self._sent_id:
                break
            await asyncio.sleep(0.001)
        if bgr is None:
            bgr, cur_id = self._pump.get()
        if bgr is None:
            bgr = np.zeros((180, 320, 3), dtype=np.uint8)
        # Stejný snímek znovu: krátká pauza místo full encode zátěže.
        if cur_id == self._sent_id and bgr is not None:
            await asyncio.sleep(max(0.0, self._ptime - (time.perf_counter() - t0)))
            bgr, cur_id = self._pump.get()
            if bgr is None:
                bgr = np.zeros((180, 320, 3), dtype=np.uint8)
        self._sent_id = cur_id
        pts, time_base = await self.next_timestamp()
        frame = VideoFrame.from_ndarray(bgr, format="bgr24")
        frame.pts = pts
        frame.time_base = time_base
        dt_ms = (time.perf_counter() - t0) * 1000
        stream_log.tick("vid_frame")
        if dt_ms > 40:
            stream_log.tick("vid_slow")
            if dt_ms > 80:
                stream_log.event("vid_slow", f"{dt_ms:.0f}ms")
        return frame

    def close(self):
        if self._pump is not None:
            release_shared_pump()
            self._pump = None
        self._started = False

    @property
    def capture_backend(self) -> str:
        if self._pump is None:
            return "?"
        return self._pump.backend

    @property
    def capture_fallback(self) -> bool:
        return bool(self._pump is not None and self._pump.is_fallback)

    @property
    def frame_size(self) -> tuple[int, int]:
        if self._pump is None:
            return (0, 0)
        return self._pump.frame_size()


def _attach_host_control(
    pc: RTCPeerConnection,
    send_reply: Callable[[dict], Any],
    on_peer_gone: Callable[[str], Any] | None = None,
    on_channel: Callable[[Any], Any] | None = None,
) -> None:
    """Host přijímá DataChannel od klienta a aplikuje vstup/schránku/soubory.

    Quartz/Win input nesmí bločit asyncio loop (jinak umřou WS heartbeaty → shodí stream).
    """
    import queue as queue_mod

    pending_mm: dict[str, Any] | None = None
    mm_handle: asyncio.TimerHandle | None = None
    # (msg, reply_channel | None)
    input_q: queue_mod.SimpleQueue[
        tuple[dict[str, Any], Any] | None
    ] = queue_mod.SimpleQueue()
    stop_input = threading.Event()
    live_channels: set[Any] = set()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    def _notify_gone(reason: str) -> None:
        if on_peer_gone is None:
            return
        try:
            on_peer_gone(reason)
        except Exception:
            pass

    def _register_channel(channel: Any) -> None:
        live_channels.add(channel)
        if on_channel is not None:
            try:
                on_channel(channel)
            except Exception:
                pass

    def _send_channel_reply(channel: Any, reply: dict[str, Any]) -> None:
        def _do() -> None:
            try:
                send_reply(reply)
            except Exception:
                pass
            if channel is None:
                return
            if getattr(channel, "readyState", None) != "open":
                return
            try:
                channel.send(json.dumps(reply, ensure_ascii=False))
            except Exception:
                pass

        if loop is not None:
            try:
                loop.call_soon_threadsafe(_do)
                return
            except Exception:
                pass
        _do()

    def _apply(msg: dict[str, Any], channel: Any) -> None:
        try:
            reply = stream_control.handle_control_message(msg)
        except Exception as error:
            reply = {"t": "error", "message": str(error)}
        if reply is not None:
            _send_channel_reply(channel, reply)

    @pc.on("connectionstatechange")
    def _host_pc_state():  # type: ignore[no-untyped-def]
        stream_log.event("host_pc", str(pc.connectionState))
        if pc.connectionState in ("closed", "failed"):
            stop_input.set()
            try:
                input_q.put_nowait(None)
            except Exception:
                pass
            _notify_gone(f"pc_{pc.connectionState}")

    @pc.on("iceconnectionstatechange")
    def _host_ice_state():  # type: ignore[no-untyped-def]
        stream_log.event("host_ice", str(pc.iceConnectionState))
        if pc.iceConnectionState in ("closed", "failed"):
            _notify_gone(f"ice_{pc.iceConnectionState}")

    def _input_worker() -> None:
        while not stop_input.is_set():
            try:
                item = input_q.get()
            except Exception:
                break
            if item is None:
                if stop_input.is_set():
                    break
                continue
            msg, channel = item
            kind = str(msg.get("t") or "")
            if kind == "mm":
                last = msg
                ch = channel
                while True:
                    try:
                        nxt = input_q.get_nowait()
                    except queue_mod.Empty:
                        break
                    if nxt is None:
                        if stop_input.is_set():
                            return
                        continue
                    nmsg, nch = nxt
                    if str(nmsg.get("t") or "") == "mm":
                        last, ch = nmsg, nch
                    else:
                        _apply(last, ch)
                        _apply(nmsg, nch)
                        last = None  # type: ignore[assignment]
                        break
                if last is not None:
                    _apply(last, ch)
                continue
            _apply(msg, channel)

    threading.Thread(
        target=_input_worker, name="vibe-input", daemon=True
    ).start()

    def _enqueue(msg: dict[str, Any], channel: Any = None) -> None:
        try:
            input_q.put_nowait((msg, channel))
        except Exception:
            pass

    def _flush_mm() -> None:
        nonlocal pending_mm, mm_handle
        mm_handle = None
        msg = pending_mm
        pending_mm = None
        if msg is not None:
            _enqueue(msg, None)

    def _on_control_message(channel, message) -> None:  # type: ignore[no-untyped-def]
        nonlocal pending_mm, mm_handle
        try:
            if isinstance(message, bytes):
                text = message.decode("utf-8", errors="replace")
            else:
                text = str(message)
            msg = json.loads(text)
        except Exception:
            return
        if not isinstance(msg, dict):
            return
        kind = str(msg.get("t") or "")
        if kind == "bye":
            stream_log.event("host_bye", "viewer")
            _notify_gone("bye")
            return
        if kind == "mm":
            pending_mm = msg
            if mm_handle is None:
                try:
                    running = asyncio.get_running_loop()
                    mm_handle = running.call_soon(_flush_mm)
                except RuntimeError:
                    _flush_mm()
            return
        _enqueue(msg, channel)

    @pc.on("datachannel")
    def on_datachannel(channel):  # type: ignore[no-untyped-def]
        stream_log.channel_state(getattr(channel, "label", "?"), "host-accept")
        # aiortc často dává kanál už ve stavu open — event "open" už nepřijde.
        if getattr(channel, "readyState", None) == "open":
            _register_channel(channel)
            stream_log.channel_state(getattr(channel, "label", "?"), "open")

        @channel.on("open")
        def _host_ch_open():  # type: ignore[no-untyped-def]
            _register_channel(channel)
            stream_log.channel_state(getattr(channel, "label", "?"), "open")

        @channel.on("close")
        def _host_ch_close():  # type: ignore[no-untyped-def]
            live_channels.discard(channel)
            stream_log.channel_state(getattr(channel, "label", "?"), "close")
            # Viewer zavřel stream — hned pusť encode/capture.
            if not live_channels:
                _notify_gone("channels_closed")

        @channel.on("message")
        def on_message(message):  # type: ignore[no-untyped-def]
            _on_control_message(channel, message)


class StreamRuntime:
    """Jeden asyncio loop: WS vysílač na :50007 a libovolný počet viewerů."""

    def __init__(self, port: int = SIGNAL_PORT):
        self.port = port
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready = threading.Event()
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        # Host může obsluhovat víc klientů najednou (Parsec model) a zároveň
        # sám být klientem přes _viewers.
        self._senders: dict[str, dict[str, Any]] = {}
        self._viewers: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._signal_token = ""

    def set_signal_token(self, token: str) -> None:
        self._signal_token = str(token or "").strip()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        if self.running:
            return
        if sys.platform == "darwin":
            ensure_mac_screen_access()
        self._ready.clear()
        self._thread = threading.Thread(target=self._thread_main, name="stream-rtc", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=10):
            raise RuntimeError("Stream server se nespustil")

    def stop(self):
        loop = self._loop
        if loop is not None and loop.is_running():
            fut = asyncio.run_coroutine_threadsafe(self._shutdown(), loop)
            try:
                fut.result(timeout=6)
            except Exception:
                pass
            loop.call_soon_threadsafe(loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=6)
        self._thread = None
        self._loop = None

    def watch(
        self,
        host: str,
        prefs: dict | None,
        on_frame: FrameCallback,
        on_status: StatusCallback,
        on_bitrate: BitrateCallback | None = None,
        on_control: ControlCallback | None = None,
    ) -> str:
        self.start()
        if self._loop is None:
            raise RuntimeError("Stream runtime neběží")
        viewer_id = f"{host}:{time.time_ns()}"
        with self._lock:
            self._viewers[viewer_id] = {
                "host": host,
                "pc": None,
                "task": None,
                "channel": None,
                "input_channel": None,
            }
        fut = asyncio.run_coroutine_threadsafe(
            self._watch(
                viewer_id,
                host.strip(),
                prefs or {},
                on_frame,
                on_status,
                on_bitrate,
                on_control,
            ),
            self._loop,
        )
        with self._lock:
            self._viewers[viewer_id]["future"] = fut
        return viewer_id

    def hangup(self, viewer_id: str | None):
        if not viewer_id or self._loop is None:
            return
        fut = asyncio.run_coroutine_threadsafe(self._hangup(viewer_id), self._loop)
        try:
            fut.result(timeout=4)
        except Exception:
            pass

    def send_control(
        self,
        viewer_id: str | None,
        payload: dict[str, Any],
        *,
        wait: bool = False,
    ) -> bool:
        """Pošli JSON přes DataChannel. Myš = wait=False (neblokuje UI)."""
        if not viewer_id or self._loop is None:
            stream_log.tick("send_no_runtime")
            return False
        kind = str(payload.get("t") or "")
        stream_log.tick(f"ui_{kind}")
        # Obří schránka by zahltí kanál a „sekla“ vstup.
        if kind == "clip":
            text = str(payload.get("text") or "")
            if len(text) > CLIP_MAX_CHARS:
                payload = {**payload, "text": text[:CLIP_MAX_CHARS]}
                stream_log.event("clip_trim", f"len={len(text)}")
        fut = asyncio.run_coroutine_threadsafe(
            self._send_control(viewer_id, payload), self._loop
        )
        if not wait and kind in _INPUT_TYPES:
            return True
        try:
            ok = bool(
                fut.result(
                    timeout=2 if wait or kind not in _UNRELIABLE_INPUT else 0.05
                )
            )
            if not ok:
                stream_log.tick(f"send_fail_{kind}")
            return ok
        except Exception as error:
            stream_log.tick(f"send_exc_{kind}")
            stream_log.event("send_exc", f"{kind}: {error}")
            return False

    def send_file(
        self,
        viewer_id: str | None,
        path: str,
        *,
        purpose: str = "drop",
        on_progress: FileProgressCallback | None = None,
        wait: bool = False,
    ) -> bool:
        """Pošli soubor bez limitu velikosti. wait=False = fire-and-forget."""
        if not viewer_id or self._loop is None:
            return False
        fut = asyncio.run_coroutine_threadsafe(
            self._send_file(viewer_id, path, purpose=purpose, on_progress=on_progress),
            self._loop,
        )
        if not wait:
            def _done(f):
                try:
                    f.result()
                except Exception as error:
                    stream_log.event("file_send_err", str(error))

            fut.add_done_callback(_done)
            return True
        try:
            # Timeout podle velikosti (~50 KB/s minimum) + rezerva; min 5 min.
            from pathlib import Path as _P

            size = _P(path).stat().st_size if _P(path).is_file() else 0
            timeout = max(300.0, size / 50_000.0 + 60.0)
            return bool(fut.result(timeout=timeout))
        except Exception as error:
            stream_log.event("file_send_err", str(error))
            return False

    def send_clip_image(
        self,
        viewer_id: str | None,
        png: bytes,
        *,
        seq: Any = None,
        wait: bool = False,
    ) -> bool:
        if not viewer_id or self._loop is None or not png:
            return False
        fut = asyncio.run_coroutine_threadsafe(
            self._send_clip_image(viewer_id, png, seq=seq), self._loop
        )
        if not wait:
            fut.add_done_callback(lambda f: f.exception() and None)
            return True
        try:
            return bool(fut.result(timeout=120))
        except Exception:
            return False

    async def _send_control(self, viewer_id: str, payload: dict[str, Any]) -> bool:
        kind = str(payload.get("t") or "")
        with self._lock:
            entry = self._viewers.get(viewer_id)
            if entry is None:
                return False
            if kind == "mm":
                entry["pending_mm"] = payload
                if entry.get("mm_scheduled"):
                    return True
                entry["mm_scheduled"] = True
            input_ch = entry.get("input_channel")
            ctrl_ch = entry.get("channel")

        if kind == "mm":
            # Nech krátce naběhnout další mm eventy, pošli jen poslední.
            await asyncio.sleep(0.008)
            with self._lock:
                entry = self._viewers.get(viewer_id)
                if entry is None:
                    return False
                payload = entry.pop("pending_mm", payload)
                entry["mm_scheduled"] = False
                input_ch = entry.get("input_channel")
                ctrl_ch = entry.get("channel")
            ok = await self._channel_send(input_ch or ctrl_ch, payload)
            with self._lock:
                entry = self._viewers.get(viewer_id)
                leftover = None if entry is None else entry.get("pending_mm")
            if leftover is not None:
                asyncio.create_task(self._send_control(viewer_id, leftover))
            return ok

        # Kliky/klávesy jen na jeden kanál — dvojí md/mu hned zavře kontextové menu.
        if kind in _RELIABLE_INPUT:
            return await self._channel_send(input_ch or ctrl_ch, payload)

        if kind in _UNRELIABLE_INPUT:
            return await self._channel_send(input_ch or ctrl_ch, payload)
        return await self._channel_send(ctrl_ch or input_ch, payload)

    async def _channel_send(self, channel, payload: dict[str, Any]) -> bool:
        kind = str(payload.get("t") or "?")
        if channel is None:
            stream_log.tick(f"ch_none_{kind}")
            return False
        state = getattr(channel, "readyState", None)
        if state != "open":
            stream_log.tick(f"ch_{state}_{kind}")
            stream_log.event("channel_closed", f"{getattr(channel, 'label', '?')}={state} {kind}")
            return False
        try:
            buffered = int(getattr(channel, "bufferedAmount", 0) or 0)
            if buffered > 64_000:
                stream_log.tick("buf_hi")
                stream_log.event(
                    "buf",
                    f"{getattr(channel, 'label', '?')}={buffered}B before {kind}",
                )
            elif buffered > 8_000:
                stream_log.tick("buf_mid")
            channel.send(json.dumps(payload, ensure_ascii=False))
            stream_log.tick(f"tx_{kind}")
            return True
        except Exception as error:
            stream_log.tick(f"tx_err_{kind}")
            stream_log.event("tx_err", f"{kind}: {error}")
            return False

    async def _wait_channel_buffer(self, channel: Any) -> bool:
        """Počkej, až DataChannel vypustí frontu — velké soubory jinak zahltí kanál."""
        if channel is None:
            return False
        while True:
            state = getattr(channel, "readyState", None)
            if state != "open":
                return False
            buffered = int(getattr(channel, "bufferedAmount", 0) or 0)
            if buffered <= FILE_BUFFER_OK:
                return True
            if buffered > FILE_BUFFER_HIGH:
                await asyncio.sleep(0.05)
            else:
                await asyncio.sleep(0.01)

    def _viewer_control_channel(self, viewer_id: str):
        with self._lock:
            entry = self._viewers.get(viewer_id)
            if entry is None:
                return None
            return entry.get("channel") or entry.get("input_channel")

    async def _send_file(
        self,
        viewer_id: str,
        path: str,
        *,
        purpose: str = "drop",
        on_progress: FileProgressCallback | None = None,
    ) -> bool:
        import base64
        from pathlib import Path

        file_path = Path(path)
        if not file_path.is_file():
            return False
        file_id = f"f{time.time_ns()}"
        size = file_path.stat().st_size
        name = file_path.name
        stream_log.event("file_tx", f"{name} size={size} purpose={purpose}")
        if not await self._send_control(
            viewer_id,
            {
                "t": "file_meta",
                "id": file_id,
                "name": name,
                "size": size,
                "purpose": purpose,
            },
        ):
            return False
        offset = 0
        last_report = 0
        channel = self._viewer_control_channel(viewer_id)
        with file_path.open("rb") as handle:
            while True:
                if not await self._wait_channel_buffer(channel):
                    return False
                chunk = handle.read(FILE_CHUNK_BYTES)
                if not chunk:
                    break
                ok = await self._send_control(
                    viewer_id,
                    {
                        "t": "file_chunk",
                        "id": file_id,
                        "off": offset,
                        "data": base64.b64encode(chunk).decode("ascii"),
                    },
                )
                if not ok:
                    return False
                offset += len(chunk)
                stream_log.tick("file_bytes")
                if on_progress is not None and (
                    offset - last_report >= stream_control.FILE_PROGRESS_EVERY
                    or offset >= size
                ):
                    last_report = offset
                    try:
                        on_progress(name, offset, size)
                    except Exception:
                        pass
                await asyncio.sleep(0)
        ok = await self._send_control(
            viewer_id, {"t": "file_done", "id": file_id, "size": size, "purpose": purpose}
        )
        if ok and on_progress is not None:
            try:
                on_progress(name, size, size)
            except Exception:
                pass
        return ok

    async def _send_clip_image(
        self, viewer_id: str, png: bytes, *, seq: Any = None
    ) -> bool:
        import base64

        png = stream_control._png_soft_limit(bytes(png))
        img_id = f"i{time.time_ns()}"
        size = len(png)
        stream_log.event("clip_img_tx", f"bytes={size}")
        meta: dict[str, Any] = {"t": "clip_img_meta", "id": img_id, "size": size}
        if seq is not None:
            meta["seq"] = seq
        if not await self._send_control(viewer_id, meta):
            return False
        channel = self._viewer_control_channel(viewer_id)
        offset = 0
        while offset < size:
            if not await self._wait_channel_buffer(channel):
                return False
            chunk = png[offset : offset + FILE_CHUNK_BYTES]
            ok = await self._send_control(
                viewer_id,
                {
                    "t": "clip_img_chunk",
                    "id": img_id,
                    "off": offset,
                    "data": base64.b64encode(chunk).decode("ascii"),
                },
            )
            if not ok:
                return False
            offset += len(chunk)
            await asyncio.sleep(0)
        done: dict[str, Any] = {"t": "clip_img_done", "id": img_id, "size": size}
        if seq is not None:
            done["seq"] = seq
        stream_log.tick("tx_clip")
        return await self._send_control(viewer_id, done)

    async def _host_send_control(self, sender_id: str, payload: dict[str, Any]) -> bool:
        with self._lock:
            entry = self._senders.get(sender_id)
            channel = None if entry is None else entry.get("channel")
        return await self._channel_send(channel, payload)

    async def _host_send_file(
        self,
        sender_id: str,
        path: str,
        *,
        purpose: str = "drop",
    ) -> bool:
        import base64
        from pathlib import Path

        file_path = Path(path)
        if not file_path.is_file():
            return False
        file_id = f"f{time.time_ns()}"
        size = file_path.stat().st_size
        name = file_path.name
        stream_log.event("file_tx_host", f"{name} size={size} purpose={purpose}")
        if not await self._host_send_control(
            sender_id,
            {
                "t": "file_meta",
                "id": file_id,
                "name": name,
                "size": size,
                "purpose": purpose,
            },
        ):
            return False
        with self._lock:
            entry = self._senders.get(sender_id)
            channel = None if entry is None else entry.get("channel")
        offset = 0
        with file_path.open("rb") as handle:
            while True:
                if not await self._wait_channel_buffer(channel):
                    return False
                chunk = handle.read(FILE_CHUNK_BYTES)
                if not chunk:
                    break
                ok = await self._host_send_control(
                    sender_id,
                    {
                        "t": "file_chunk",
                        "id": file_id,
                        "off": offset,
                        "data": base64.b64encode(chunk).decode("ascii"),
                    },
                )
                if not ok:
                    return False
                offset += len(chunk)
                stream_log.tick("file_bytes")
                await asyncio.sleep(0)
        return await self._host_send_control(
            sender_id,
            {"t": "file_done", "id": file_id, "size": size, "purpose": purpose},
        )

    async def _host_send_clip_image(
        self, sender_id: str, png: bytes, *, seq: Any = None
    ) -> bool:
        import base64

        png = stream_control._png_soft_limit(bytes(png))
        img_id = f"i{time.time_ns()}"
        size = len(png)
        meta: dict[str, Any] = {"t": "clip_img_meta", "id": img_id, "size": size}
        if seq is not None:
            meta["seq"] = seq
        if not await self._host_send_control(sender_id, meta):
            return False
        with self._lock:
            entry = self._senders.get(sender_id)
            channel = None if entry is None else entry.get("channel")
        offset = 0
        while offset < size:
            if not await self._wait_channel_buffer(channel):
                return False
            chunk = png[offset : offset + FILE_CHUNK_BYTES]
            ok = await self._host_send_control(
                sender_id,
                {
                    "t": "clip_img_chunk",
                    "id": img_id,
                    "off": offset,
                    "data": base64.b64encode(chunk).decode("ascii"),
                },
            )
            if not ok:
                return False
            offset += len(chunk)
            await asyncio.sleep(0)
        done: dict[str, Any] = {"t": "clip_img_done", "id": img_id, "size": size}
        if seq is not None:
            done["seq"] = seq
        stream_log.tick("tx_clip")
        return await self._host_send_control(sender_id, done)

    async def _host_push_clipboard(self, sender_id: str, snap: dict[str, Any]) -> None:
        kind = str(snap.get("kind") or "")
        if kind == "text":
            text = str(snap.get("text") or "")
            if len(text) > CLIP_MAX_CHARS:
                text = text[:CLIP_MAX_CHARS]
            await self._host_send_control(
                sender_id, {"t": "clip", "text": text, "seq": snap.get("fp")}
            )
            stream_log.tick("tx_clip")
            return
        if kind == "image":
            png = snap.get("png") or b""
            if png:
                await self._host_send_clip_image(sender_id, png, seq=snap.get("fp"))
            return
        if kind == "files":
            for path in snap.get("paths") or []:
                await self._host_send_file(sender_id, str(path), purpose="clipboard")

    async def _host_clipboard_loop(self, sender_id: str) -> None:
        last_fp = ""
        while True:
            await asyncio.sleep(0.7)
            with self._lock:
                if sender_id not in self._senders:
                    return
                entry = self._senders.get(sender_id)
                channel = None if entry is None else entry.get("channel")
            if channel is None or getattr(channel, "readyState", None) != "open":
                continue
            applied_fp = stream_control.take_applied_clipboard_fp()
            if applied_fp:
                last_fp = applied_fp
            if stream_control.clipboard_echo_suppressed():
                continue
            try:
                snap = stream_control.read_clipboard_snapshot()
            except Exception as error:
                stream_log.event("clip_host_err", str(error))
                continue
            fp = stream_control.clipboard_fingerprint(snap)
            if not snap or not fp or fp == last_fp:
                continue
            last_fp = fp
            snap = {**snap, "fp": fp}
            stream_log.event("clip_host", f"{snap.get('kind')} fp={fp}")
            try:
                await self._host_push_clipboard(sender_id, snap)
            except Exception as error:
                stream_log.event("clip_host_push_err", str(error))

    def _thread_main(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._serve())
            self._ready.set()
            loop.run_forever()
        except Exception:
            self._ready.set()
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            loop.close()

    async def _serve(self):
        app = web.Application()
        app.router.add_get("/signal", self._handle_signal)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        self._site = web.TCPSite(
            self._runner, "0.0.0.0", self.port, reuse_address=True, reuse_port=False
        )
        try:
            await self._site.start()
        except OSError as error:
            text = str(error).lower()
            if "address already in use" in text or "10048" in text or "48" in text:
                raise OSError(
                    f"Port {self.port} užívá jiný proces. Zavři druhou kopii Monitor a spusť znovu."
                ) from error
            raise
        print(f"Stream server naslouchá na 0.0.0.0:{self.port}")

    async def _shutdown(self):
        for viewer_id in list(self._viewers):
            await self._hangup(viewer_id)
        await self._close_sender()
        if self._site is not None:
            await self._site.stop()
            self._site = None
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    async def _close_sender(self, sender_id: str | None = None, reason: str = ""):
        if sender_id is None:
            ids = list(self._senders)
        else:
            ids = [sender_id] if sender_id in self._senders else []
        for sid in ids:
            entry = self._senders.pop(sid, None)
            if entry is None:
                continue
            if reason:
                stream_log.event("host_close", f"{sid} {reason}")
            clip_task = entry.get("clip_task")
            if clip_task is not None and not clip_task.done():
                clip_task.cancel()
            pc = entry.get("pc")
            track = entry.get("track")
            if pc is not None:
                try:
                    await pc.close()
                except Exception:
                    pass
            if track is not None:
                try:
                    track.close()
                except Exception:
                    pass

    async def _close_dead_senders(self) -> None:
        """Zruš sendery s mrtvým PC — jinak zůstane encode běžet naprázdno."""
        dead: list[str] = []
        with self._lock:
            items = list(self._senders.items())
        for sid, entry in items:
            pc = entry.get("pc")
            state = getattr(pc, "connectionState", "closed") if pc else "closed"
            ice = getattr(pc, "iceConnectionState", "closed") if pc else "closed"
            if state in ("closed", "failed") or ice in ("closed", "failed"):
                dead.append(sid)
        for sid in dead:
            await self._close_sender(sid, reason="prune_dead")

    async def _wait_pc_dead(
        self, pc: RTCPeerConnection, *, label: str = "host_pc"
    ) -> str:
        """Čekej na konec peer connection / ICE (včetně stuck 'disconnected')."""
        disconnected_since: float | None = None
        while True:
            conn = pc.connectionState
            ice = pc.iceConnectionState
            if conn in ("closed", "failed"):
                stream_log.event(label, f"done={conn} ice={ice}")
                return f"pc_{conn}"
            if ice in ("closed", "failed"):
                stream_log.event(label, f"done={conn} ice={ice}")
                return f"ice_{ice}"
            if ice == "disconnected" or conn == "disconnected":
                if disconnected_since is None:
                    disconnected_since = time.monotonic()
                    stream_log.event(label, f"disconnected ice={ice}")
                elif time.monotonic() - disconnected_since >= 3.0:
                    stream_log.event(label, "disconnect_timeout_3s")
                    return "disconnect_timeout"
            else:
                disconnected_since = None
            await asyncio.sleep(0.2)

    async def _handle_signal(self, request: web.Request):
        # Auth: query ?token= / hlavička X-Monitor-Token. Bez tokenu na serveru
        # povol jen loopback (vývoj); jinak 401.
        expected = str(self._signal_token or "").strip()
        provided = str(
            request.rel_url.query.get("token")
            or request.headers.get("X-Monitor-Token")
            or ""
        ).strip()
        peer = request.remote or ""
        is_loopback = peer in ("127.0.0.1", "::1", "localhost")
        if expected:
            import hmac as _hmac

            if not provided or not _hmac.compare_digest(provided, expected):
                raise web.HTTPUnauthorized(text="signaling token required")
        elif not is_loopback:
            raise web.HTTPUnauthorized(text="signaling token not configured")
        # Delší heartbeat — při zátěži encode nesmí WS spadnout a shodit stream.
        ws = web.WebSocketResponse(heartbeat=30, autoping=True)
        await ws.prepare(request)
        sender_id = f"s{time.time_ns()}"
        stream_log.event("host_ws", f"connect {sender_id}")
        pc: RTCPeerConnection | None = None
        track: DesktopVideoTrack | None = None
        pc_watch: asyncio.Task | None = None
        session_over = asyncio.Event()

        async def _pc_watch_and_stop(peer: RTCPeerConnection) -> None:
            """Hned po smrti PC uvolni track/encode — nečekej na konec WS."""
            reason = await self._wait_pc_dead(peer)
            stream_log.event("host_pc_stop", reason)
            await self._close_sender(sender_id, reason=reason)
            session_over.set()
            if not ws.closed:
                try:
                    await ws.close()
                except Exception:
                    pass

        def _peer_gone(reason: str) -> None:
            if session_over.is_set():
                return
            stream_log.event("host_peer_gone", reason)
            session_over.set()
            try:
                asyncio.get_running_loop().create_task(
                    self._close_sender(sender_id, reason=reason)
                )
            except Exception:
                pass
            if not ws.closed:
                try:
                    asyncio.create_task(ws.close())
                except Exception:
                    pass

        try:
            # Nové připojení — zruš mrtvé sendery (jinak enc_frame=120 = 2× encode).
            await self._close_dead_senders()
            async for msg in ws:
                if session_over.is_set():
                    break
                if msg.type != WSMsgType.TEXT:
                    if msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                        stream_log.event(
                            "host_ws",
                            f"{msg.type.name} code={getattr(msg, 'data', '')!r}",
                        )
                        break
                    continue
                data = json.loads(msg.data)
                if data.get("type") != "offer":
                    continue
                if pc_watch is not None and not pc_watch.done():
                    pc_watch.cancel()
                await self._close_sender(sender_id, reason="new_offer")
                session_over.clear()
                pc = None
                track = None
                try:
                    if sys.platform == "darwin" and not mac_screen_access():
                        ensure_mac_screen_access()
                        await ws.send_str(
                            json.dumps({"type": "error", "message": MAC_SCREEN_HINT})
                        )
                        continue
                    prefs = data.get("prefs") or {}
                    track = DesktopVideoTrack(
                        width=_target_width(prefs.get("resolution")),
                        fps=_target_fps(prefs.get("fps")),
                    )
                    track.start()
                    fw0, fh0 = track.frame_size
                    target_bps, quality, allow_hw = _session_bitrate_bps(
                        prefs, fw0 or AUTO_MAX_WIDTH, fh0 or int(AUTO_MAX_WIDTH * 9 / 16)
                    )
                    stream_log.event(
                        "qos_session",
                        f"q={quality} hw={allow_hw} "
                        f"br={target_bps // 1000}kb/s {fw0}x{fh0}",
                    )
                    pc = RTCPeerConnection()
                    host_replies: list[dict] = []

                    def _queue_reply(msg: dict) -> None:
                        host_replies.append(msg)

                    def _on_host_channel(channel) -> None:
                        label = str(getattr(channel, "label", "") or "")
                        with self._lock:
                            entry = self._senders.get(sender_id)
                            if entry is None:
                                return
                            if label == CONTROL_CHANNEL or label == "vibe":
                                entry["channel"] = channel
                            elif label == INPUT_CHANNEL:
                                entry["input_channel"] = channel
                            else:
                                # Neznámý label — použij jako control, pokud ještě není.
                                entry.setdefault("channel", channel)

                    _attach_host_control(
                        pc,
                        _queue_reply,
                        on_peer_gone=_peer_gone,
                        on_channel=_on_host_channel,
                    )
                    self._senders[sender_id] = {
                        "pc": pc,
                        "track": track,
                        "replies": host_replies,
                        "channel": None,
                        "input_channel": None,
                        "clip_task": None,
                    }
                    if stream_control.VIBE_CLIPBOARD_ENABLED:
                        clip_task = asyncio.create_task(
                            self._host_clipboard_loop(sender_id)
                        )
                        self._senders[sender_id]["clip_task"] = clip_task
                    pc.addTrack(track)
                    _prefer_codec(pc, prefs.get("codec"))
                    await pc.setRemoteDescription(
                        RTCSessionDescription(sdp=data["sdp"], type="offer")
                    )
                    answer = await pc.createAnswer()
                    await pc.setLocalDescription(answer)
                    capture = track.capture_backend
                    fw, fh = track.frame_size
                    await ws.send_str(
                        json.dumps(
                            {
                                "type": "answer",
                                "sdp": pc.localDescription.sdp,
                                "capture": capture,
                                "encoder": ",".join(_encoder_candidates()[:2]),
                                "fallback": track.capture_fallback,
                                "width": fw,
                                "height": fh,
                                "role": "host",
                            }
                        )
                    )
                    stream_log.event(
                        "host_answer",
                        f"{capture} {fw}x{fh} fps={prefs.get('fps')} q={quality}",
                    )
                    # Po skutečné velikosti snímku přepočítej RD bitrate (auto).
                    if _target_bitrate_bps(prefs.get("bitrate")) is None and fw > 0 and fh > 0:
                        target_bps, quality, allow_hw = _session_bitrate_bps(
                            prefs, fw, fh
                        )

                    session_t0 = time.monotonic()

                    async def _hold_bitrate(
                        peer=pc,
                        bps=target_bps,
                        q=quality,
                        hw=allow_hw,
                        t0=session_t0,
                    ):
                        while peer.connectionState not in (
                            "closed",
                            "failed",
                            "disconnected",
                        ):
                            _force_sender_bitrate(
                                peer,
                                bps,
                                track._fps,
                                quality=q,
                                allow_hw=hw,
                                session_started=t0,
                            )
                            await asyncio.sleep(0.5)

                    asyncio.create_task(_hold_bitrate())
                    pc_watch = asyncio.create_task(_pc_watch_and_stop(pc))
                except Exception as error:
                    await self._close_sender(sender_id, reason=f"setup:{error}")
                    pc = None
                    track = None
                    try:
                        await ws.send_str(
                            json.dumps(
                                {
                                    "type": "error",
                                    "message": f"Vysílač: {error}",
                                }
                            )
                        )
                    except Exception:
                        pass

            # WS skončil — média nech běžet, dokud peer/ICE neumře.
            # (dřívější grace_timeout_5s shodil zdravý stream; WS často spadne
            # jen proto, že viewer nečetl ping/pong během done.wait)
            if not session_over.is_set() and pc is not None:
                stream_log.event(
                    "host_ws",
                    f"ended_keep_media state={pc.connectionState}",
                )
                try:
                    await session_over.wait()
                except asyncio.CancelledError:
                    raise
        finally:
            if pc_watch is not None and not pc_watch.done():
                pc_watch.cancel()
            await self._close_sender(sender_id, reason="signal_finally")
            if not ws.closed:
                try:
                    await ws.close()
                except Exception:
                    pass
        return ws

    async def _watch(
        self,
        viewer_id: str,
        host: str,
        prefs: dict,
        on_frame: FrameCallback,
        on_status: StatusCallback,
        on_bitrate: BitrateCallback | None = None,
        on_control: ControlCallback | None = None,
    ):
        on_status("Připojování…")
        if not host:
            on_status("Chybí adresa")
            await self._hangup(viewer_id)
            return
        target = normalize_stream_host(host)
        pc = RTCPeerConnection()
        # Vstup: nespolehlivý/unordered = bez fronty a HOL blockingu (sekání myši).
        input_channel = pc.createDataChannel(
            INPUT_CHANNEL, ordered=False, maxRetransmits=0
        )
        channel = pc.createDataChannel(CONTROL_CHANNEL, ordered=True)
        with self._lock:
            if viewer_id in self._viewers:
                self._viewers[viewer_id]["pc"] = pc
                self._viewers[viewer_id]["channel"] = channel
                self._viewers[viewer_id]["input_channel"] = input_channel

        done = asyncio.Event()
        stats_task: asyncio.Task | None = None
        path_label = ""

        @pc.on("connectionstatechange")
        def _on_pc_state():  # type: ignore[no-untyped-def]
            stream_log.event("pc", str(pc.connectionState))

        @pc.on("iceconnectionstatechange")
        def _on_ice_state():  # type: ignore[no-untyped-def]
            stream_log.event("ice", str(pc.iceConnectionState))

        @input_channel.on("open")
        def _on_input_open():  # type: ignore[no-untyped-def]
            stream_log.channel_state(INPUT_CHANNEL, "open")

        @input_channel.on("close")
        def _on_input_close():  # type: ignore[no-untyped-def]
            stream_log.channel_state(INPUT_CHANNEL, "close")

        @channel.on("open")
        def _on_channel_open():  # type: ignore[no-untyped-def]
            stream_log.channel_state(CONTROL_CHANNEL, "open")

        @channel.on("close")
        def _on_channel_close():  # type: ignore[no-untyped-def]
            stream_log.channel_state(CONTROL_CHANNEL, "close")

        def _handle_inbound_control(message) -> None:  # type: ignore[no-untyped-def]
            try:
                if isinstance(message, bytes):
                    text = message.decode("utf-8", errors="replace")
                else:
                    text = str(message)
                msg = json.loads(text)
            except Exception:
                return
            if not isinstance(msg, dict):
                return
            # Soubory/schránka přicházející z hosta (např. clip push / file push).
            kind = str(msg.get("t") or "")
            if kind in ("file_meta", "file_chunk", "file_done"):
                try:
                    reply = stream_control.handle_file_message(msg)
                    if reply is not None and channel.readyState == "open":
                        channel.send(json.dumps(reply, ensure_ascii=False))
                    if kind == "file_done" and on_status is not None:
                        name = _path_name_from_ack(reply) if reply else ""
                        on_status(
                            f"Soubor uložen · {name or stream_control.drop_directory().name}"
                        )
                    elif (
                        kind == "file_chunk"
                        and reply is not None
                        and on_status is not None
                        and reply.get("received") is not None
                    ):
                        recv = int(reply.get("received") or 0)
                        total = int(reply.get("size") or 0)
                        if total > 0:
                            pct = min(100, int(recv * 100 / total))
                            on_status(f"Stahuji soubor… {pct} %")
                except Exception as error:
                    if on_status is not None:
                        on_status(f"Soubor: {error}")
            elif (
                stream_control.VIBE_CLIPBOARD_ENABLED
                and kind in ("clip_img_meta", "clip_img_chunk", "clip_img_done")
            ):
                try:
                    reply = stream_control.handle_clip_image_message(msg)
                    if reply is not None and channel.readyState == "open":
                        channel.send(json.dumps(reply, ensure_ascii=False))
                    if kind == "clip_img_done" and on_status is not None:
                        on_status("Schránka · obrázek")
                except Exception as error:
                    if on_status is not None:
                        on_status(f"Schránka: {error}")
            if on_control is not None:
                try:
                    on_control(msg)
                except Exception:
                    pass

        @channel.on("message")
        def _on_channel_message(message):  # type: ignore[no-untyped-def]
            _handle_inbound_control(message)

        async def bitrate_loop():
            # aiortc: bytesReceived je u transport, ne u inbound-rtp
            last_bytes: int | None = None
            last_t: float | None = None
            while not done.is_set():
                await asyncio.sleep(0.5)
                try:
                    report = await pc.getStats()
                except Exception:
                    continue
                total = 0
                for stat in report.values():
                    kind = getattr(stat, "type", None)
                    if kind == "transport" and hasattr(stat, "bytesReceived"):
                        total = max(total, int(stat.bytesReceived))
                    elif kind == "inbound-rtp" and hasattr(stat, "bytesReceived"):
                        total = max(total, int(stat.bytesReceived))
                now = time.monotonic()
                if (
                    last_bytes is not None
                    and last_t is not None
                    and now > last_t
                    and on_bitrate is not None
                ):
                    mbps = (total - last_bytes) * 8.0 / (now - last_t) / 1_000_000.0
                    # V stats: bitrate_t=140 ≈ 14.0 Mb/s
                    stream_log.tick("bitrate_t", max(0, int(round(mbps * 10))))
                    try:
                        on_bitrate(max(0.0, mbps))
                    except Exception:
                        pass
                last_bytes, last_t = total, now

        @pc.on("track")
        def on_track(track):
            async def consume():
                live = False
                misses = 0
                on_status("Načítám obraz…")
                exit_reason = "unknown"
                try:
                    while True:
                        state = pc.connectionState
                        if state in ("failed", "closed"):
                            exit_reason = f"pc_{state}"
                            break
                        try:
                            frame = await asyncio.wait_for(track.recv(), timeout=3.0)
                            misses = 0
                        except asyncio.TimeoutError:
                            misses += 1
                            stream_log.tick("rx_timeout")
                            if misses == 2:
                                on_status("Čekám na keyframe…")
                            elif misses >= 6 and not live:
                                on_status(
                                    "Dekódování selhává. Restartuj Monitor na vysílači."
                                )
                                exit_reason = "decode_timeout"
                                break
                            continue
                        except Exception as error:
                            # Přechodné chyby dekódu / fronty nesmí shodit relaci.
                            if "MediaStreamError" in type(error).__name__:
                                exit_reason = "mediastream"
                                break
                            stream_log.tick("rx_err")
                            await asyncio.sleep(0.05)
                            continue
                        queue = getattr(track, "_queue", None)
                        if queue is not None:
                            while True:
                                try:
                                    nxt = queue.get_nowait()
                                except asyncio.QueueEmpty:
                                    break
                                if nxt is None:
                                    exit_reason = "track_ended"
                                    return
                                frame = nxt
                        try:
                            # Převod YUV→RGB mimo event loop — jinak blokuje čtení
                            # paketů a NACK (zpoždění, ztráty). Vždy vlastní kopie.
                            rgb = await asyncio.get_running_loop().run_in_executor(
                                None,
                                lambda f=frame: np.ascontiguousarray(
                                    f.to_ndarray(format="rgb24").copy()
                                ),
                            )
                            on_frame(rgb)
                            stream_log.tick("rx_frame")
                        except Exception:
                            continue
                        if not live:
                            live = True
                            label = path_label or "Živě"
                            on_status(label if label.startswith("Živě") else f"Živě · {label}")
                except asyncio.CancelledError:
                    exit_reason = "cancelled"
                    raise
                except Exception as error:
                    exit_reason = f"exc:{error}"
                    on_status("Odpojeno")
                finally:
                    stream_log.event("viewer_consume", exit_reason)
                    if not live:
                        on_status("Odpojeno")
                    done.set()

            task = asyncio.create_task(consume())
            with self._lock:
                if viewer_id in self._viewers:
                    self._viewers[viewer_id]["task"] = task

        from urllib.parse import quote

        token = str(self._signal_token or "").strip()
        url = f"ws://{target}:{self.port}/signal"
        if token:
            url = f"{url}?token={quote(token, safe='')}"
        try:
            timeout = ClientTimeout(total=12, connect=5)
            headers = {"X-Monitor-Token": token} if token else None
            async with ClientSession(timeout=timeout) as session:
                async with session.ws_connect(
                    url, heartbeat=30, autoping=True, headers=headers
                ) as ws:
                    pc.addTransceiver("video", direction="recvonly")
                    _prefer_codec(pc, prefs.get("codec"))
                    offer = await pc.createOffer()
                    await pc.setLocalDescription(offer)
                    await ws.send_str(
                        json.dumps(
                            {
                                "type": "offer",
                                "sdp": pc.localDescription.sdp,
                                "prefs": prefs,
                            }
                        )
                    )
                    answered = asyncio.Event()

                    async def _ws_reader() -> None:
                        """Pořád čti WS — jinak aiohttp heartbeat nevidí pong a shodí spojení."""
                        nonlocal path_label
                        async for msg in ws:
                            if msg.type != WSMsgType.TEXT:
                                if msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                                    stream_log.event(
                                        "viewer_ws",
                                        f"{msg.type.name} answered={answered.is_set()}",
                                    )
                                    break
                                continue
                            data = json.loads(msg.data)
                            kind = data.get("type")
                            if kind == "answer":
                                await pc.setRemoteDescription(
                                    RTCSessionDescription(
                                        sdp=data["sdp"], type="answer"
                                    )
                                )
                                capture = str(data.get("capture") or "").strip()
                                fallback = bool(data.get("fallback")) or (
                                    "FALLBACK" in capture
                                    or capture == "mss"
                                    or "CGDisplayCreateImage" in capture
                                )
                                if fallback:
                                    path_label = f"FALLBACK {capture}"
                                    on_status(
                                        f"Varování · {capture} (pomalý capture)"
                                    )
                                elif capture:
                                    path_label = capture
                                    on_status(f"Host OK · {capture}")
                                if not answered.is_set():
                                    answered.set()
                            elif kind == "error":
                                on_status(
                                    str(data.get("message") or "Chyba streamu")
                                )
                                break

                    ws_task = asyncio.create_task(_ws_reader())
                    try:
                        await asyncio.wait_for(answered.wait(), timeout=12)
                    except asyncio.TimeoutError:
                        on_status("Host neodpověděl (signaling)")
                        ws_task.cancel()
                        return
                    stats_task = asyncio.create_task(bitrate_loop())
                    # Čekej na konec videa; WS reader běží paralelně (ping/pong).
                    await done.wait()
                    if not ws_task.done():
                        ws_task.cancel()
                        try:
                            await ws_task
                        except Exception:
                            pass
        except Exception as error:
            stream_log.event("viewer_ws", f"exc:{error}")
            on_status(friendly_connect_error(error, target))
        finally:
            done.set()
            if stats_task is not None:
                stats_task.cancel()
            stream_log.event("viewer_hangup", viewer_id)
            await self._hangup(viewer_id)

    async def _hangup(self, viewer_id: str):
        with self._lock:
            entry = self._viewers.pop(viewer_id, None)
        if entry is None:
            return
        # Řekni hostu ať hned pustí encode — nespoléhej jen na ICE.
        bye = {"t": "bye"}
        for key in ("input_channel", "channel"):
            channel = entry.get(key)
            if channel is None:
                continue
            if getattr(channel, "readyState", None) != "open":
                continue
            try:
                channel.send(json.dumps(bye, ensure_ascii=False))
                stream_log.event("viewer_bye", getattr(channel, "label", "?"))
            except Exception:
                pass
        task = entry.get("task")
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except Exception:
                pass
        pc = entry.get("pc")
        if pc is not None:
            try:
                await pc.close()
            except Exception:
                pass
        stream_log.event("viewer_hangup_done", viewer_id)


_runtime: StreamRuntime | None = None
_runtime_lock = threading.Lock()


def get_runtime() -> StreamRuntime:
    global _runtime
    with _runtime_lock:
        if _runtime is None:
            _runtime = StreamRuntime()
        return _runtime

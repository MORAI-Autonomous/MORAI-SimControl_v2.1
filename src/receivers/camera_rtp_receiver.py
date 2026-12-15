"""Receives the simulator's "CameraRtpVideo" interface: H.264 (RFC 6184) or H.265 (RFC 7798) over RTP/UDP.

The simulator sends one access unit per camera frame, split into RTP packets (single NAL units and
fragmentation units, payload type 96 by default), with the marker bit on the last packet and SPS/PPS
(and VPS for H.265) repeated before every keyframe. The codec is not announced on this port, so it is
told from the first NAL headers.

A sequence gap drops the frame being built and waits for the next keyframe, since the frames after a
loss refer to frames this receiver never got.
"""

from __future__ import annotations

import socket
import struct
import threading
import time
from typing import Callable, List, Optional

import numpy as np

START = b"\x00\x00\x00\x01"
H264, H265 = "h264", "hevc"

# NAL types that make a frame decodable on its own (with the parameter sets sent before it)
_H264_KEY = {5, 7}            # IDR, SPS
_H265_KEY = {19, 20, 21, 32, 33}  # IDR_W_RADL, IDR_N_LP, CRA, VPS, SPS


def guess_codec(payload: bytes) -> Optional[str]:
    """H.264 or H.265 from the first bytes of an RTP payload (None when it cannot tell yet).

    An H.265 NAL header is two bytes with nuh_temporal_id_plus1 = 1 in the second; the types the simulator
    sends (VPS 32, SPS 33, PPS 34, IDR 19/20, TRAIL 0/1, AP 48, FU 49) give a first byte this table holds.
    Those first bytes are not H.264 types the simulator sends (1, 5, 7, 8, FU-A 28, STAP-A 24 with
    nal_ref_idc set), so the two do not overlap here.
    """
    if len(payload) < 2:
        return None
    b0, b1 = payload[0], payload[1]
    if b0 & 0x80:
        return None
    h265_type = (b0 >> 1) & 0x3F
    if b1 == 0x01 and h265_type in (0, 1, 19, 20, 21, 32, 33, 34, 39, 48, 49):
        return H265
    if (b0 & 0x1F) in (1, 5, 6, 7, 8, 9, 24, 28):
        return H264
    return None


class RtpDepacketizer:
    """RTP packets in, Annex-B access units out. No sockets: the receiver feeds it and tests drive it."""

    def __init__(self) -> None:
        self.codec: Optional[str] = None
        self.packets = 0
        self.lost = 0
        self.units = 0
        self._seq: Optional[int] = None
        self._ts: Optional[int] = None
        self._nals: List[bytes] = []
        self._frag: Optional[bytearray] = None
        self._broken = False   # a packet of the frame being built is missing
        self._synced = False   # a keyframe has come since the last loss

    def push(self, packet: bytes) -> Optional[tuple]:
        """One RTP packet. Returns (access_unit, is_key) when a frame is complete, else None."""
        if len(packet) < 12 or packet[0] >> 6 != 2:
            return None
        b0, b1 = packet[0], packet[1]
        cc, has_ext, has_pad = b0 & 0x0F, b0 & 0x10, b0 & 0x20
        marker = bool(b1 & 0x80)
        seq, ts = struct.unpack_from(">HI", packet, 2)
        off = 12 + 4 * cc
        if has_ext:
            if len(packet) < off + 4:
                return None
            off += 4 + 4 * struct.unpack_from(">H", packet, off + 2)[0]
        end = len(packet) - (packet[-1] if has_pad else 0)
        payload = packet[off:end]
        if not payload:
            return None
        self.packets += 1

        if self._seq is not None and seq != (self._seq + 1) & 0xFFFF:
            self.lost += (seq - self._seq - 1) & 0xFFFF
            self._broken = True
            self._synced = False
        self._seq = seq
        if self._ts is not None and ts != self._ts:
            # A new timestamp without a marker before it: the previous frame lost its last packet
            if self._nals or self._frag:
                self._broken = True
            self._reset_frame()
        self._ts = ts

        if self.codec is None:
            self.codec = guess_codec(payload)
            if self.codec is None:
                return None
        self._take(payload)

        if not marker:
            return None
        nals, broken = self._nals, self._broken
        self._reset_frame()
        self._ts = None
        if broken or not nals:
            return None
        key = any(self._nal_type(n) in (_H264_KEY if self.codec == H264 else _H265_KEY) for n in nals)
        if not self._synced:
            if not key:
                return None
            self._synced = True
        self.units += 1
        return b"".join(START + n for n in nals), key

    def _reset_frame(self) -> None:
        self._nals, self._frag, self._broken = [], None, False

    def _nal_type(self, nal: bytes) -> int:
        return nal[0] & 0x1F if self.codec == H264 else (nal[0] >> 1) & 0x3F

    def _take(self, p: bytes) -> None:
        if self.codec == H264:
            t = p[0] & 0x1F
            if t == 24:                                  # STAP-A: [size16 NAL]...
                self._aggregate(p, 1)
            elif t == 28 and len(p) > 2:                 # FU-A
                fu = p[1]
                if fu & 0x80:
                    self._frag = bytearray([(p[0] & 0xE0) | (fu & 0x1F)]) + p[2:]
                elif self._frag is not None:
                    self._frag += p[2:]
                else:
                    self._broken = True
                if fu & 0x40 and self._frag is not None:
                    self._nals.append(bytes(self._frag))
                    self._frag = None
            elif 1 <= t <= 23:
                self._nals.append(bytes(p))
        else:
            t = (p[0] >> 1) & 0x3F
            if t == 48:                                  # AP: 2-byte header then [size16 NAL]...
                self._aggregate(p, 2)
            elif t == 49 and len(p) > 3:                 # FU: 2-byte header, FU header
                fu = p[2]
                if fu & 0x80:
                    head = bytes([(p[0] & 0x81) | ((fu & 0x3F) << 1), p[1]])
                    self._frag = bytearray(head) + p[3:]
                elif self._frag is not None:
                    self._frag += p[3:]
                else:
                    self._broken = True
                if fu & 0x40 and self._frag is not None:
                    self._nals.append(bytes(self._frag))
                    self._frag = None
            elif t < 48:
                self._nals.append(bytes(p))

    def _aggregate(self, p: bytes, off: int) -> None:
        while off + 2 <= len(p):
            n = struct.unpack_from(">H", p, off)[0]
            off += 2
            if n == 0 or off + n > len(p):
                self._broken = True
                return
            self._nals.append(bytes(p[off:off + n]))
            off += n


class CameraRtpReceiver(threading.Thread):
    def __init__(self, ip: str = "0.0.0.0", port: int = 5004,
                 on_frame: Optional[Callable[[np.ndarray, dict], None]] = None) -> None:
        super().__init__(daemon=True)
        self.ip, self.port, self.on_frame = ip, port, on_frame
        self.running = False
        self.error: Optional[str] = None
        self.rtp = RtpDepacketizer()
        self.decoded = 0
        self.decode_errors = 0
        self.fps = 0.0
        self.mbps = 0.0
        self.last_data = 0.0  # time of the last datagram, decodable or not
        self._fps_t = time.time()
        self._fps_count = 0
        self._fps_bytes = 0

    def stop(self) -> None:
        self.running = False

    def run(self) -> None:
        try:
            import av  # PyAV: pip install av
        except ImportError:
            self.error = "PyAV is missing (pip install av)"
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
        except OSError:
            pass
        try:
            sock.bind((self.ip, self.port))
        except OSError as e:
            self.error = f"bind {self.port}: {e}"
            sock.close()
            return
        sock.settimeout(0.5)
        self.running = True
        decoder = None
        try:
            while self.running:
                try:
                    data, _ = sock.recvfrom(65535)
                except socket.timeout:
                    continue
                except OSError:
                    break
                self.last_data = time.time()
                self._fps_bytes += len(data)
                got = self.rtp.push(data)
                if got is None:
                    continue
                unit, key = got
                if decoder is None:
                    decoder = av.CodecContext.create(self.rtp.codec, "r")
                try:
                    frames = decoder.decode(av.Packet(unit))
                except Exception:
                    self.decode_errors += 1
                    self.rtp._synced = False
                    continue
                for frame in frames:
                    self._emit(frame, key)
        finally:
            sock.close()

    def _emit(self, frame, key: bool) -> None:
        self.decoded += 1
        self._fps_count += 1
        now = time.time()
        if now - self._fps_t >= 1.0:
            dt = now - self._fps_t
            self.fps = self._fps_count / dt
            self.mbps = self._fps_bytes * 8 / dt / 1e6
            self._fps_t, self._fps_count, self._fps_bytes = now, 0, 0
        if self.on_frame is None:
            return
        info = {"codec": "H.264" if self.rtp.codec == H264 else "H.265", "width": frame.width,
                "height": frame.height, "keyframe": key, "lost": self.rtp.lost,
                "decode_errors": self.decode_errors, "mbps": self.mbps}
        try:
            self.on_frame(frame.to_ndarray(format="bgr24"), info)
        except Exception as e:
            print(f"[CameraRtpReceiver] on_frame error: {e}")

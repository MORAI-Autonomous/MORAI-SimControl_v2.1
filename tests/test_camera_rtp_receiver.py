"""CameraRtpVideo receiver: RTP packets made here the way the simulator makes them (RFC 6184 / 7798)."""

from pathlib import Path
from fractions import Fraction
import struct
import sys
import unittest

import numpy as np

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from receivers.camera_rtp_receiver import H264, H265, RtpDepacketizer, guess_codec

MTU = 1200


def split_nals(annexb: bytes):
    out = []
    for p in annexb.split(b"\x00\x00\x01"):
        p = p.rstrip(b"\x00")
        if p:
            out.append(p)
    return out


def packetize(nals, codec, seq, ts):
    pkts = []
    for i, nal in enumerate(nals):
        last = i == len(nals) - 1
        if len(nal) <= MTU:
            chunks = [(nal, last)]
        elif codec == H264:
            ind = (nal[0] & 0xE0) | 28
            body, chunks, off = nal[1:], [], 0
            while off < len(body):
                part = body[off:off + MTU - 2]
                s, e = off == 0, off + len(part) >= len(body)
                fu = (0x80 if s else 0) | (0x40 if e else 0) | (nal[0] & 0x1F)
                chunks.append((bytes([ind, fu]) + part, last and e))
                off += len(part)
        else:
            t = (nal[0] >> 1) & 0x3F
            h0, h1 = (nal[0] & 0x81) | (49 << 1), nal[1]
            body, chunks, off = nal[2:], [], 0
            while off < len(body):
                part = body[off:off + MTU - 3]
                s, e = off == 0, off + len(part) >= len(body)
                fu = (0x80 if s else 0) | (0x40 if e else 0) | t
                chunks.append((bytes([h0, h1, fu]) + part, last and e))
                off += len(part)
        for payload, marker in chunks:
            hdr = struct.pack(">BBHII", 0x80, (0x80 if marker else 0) | 96, seq & 0xFFFF, ts, 0x1234)
            pkts.append(hdr + payload)
            seq += 1
    return pkts, seq


def encode(codec_name, n=6):
    import av
    try:
        enc = av.CodecContext.create(codec_name, "w")
    except Exception:
        return None
    enc.width, enc.height, enc.pix_fmt = 160, 96, "yuv420p"
    enc.time_base = Fraction(1, 30)
    enc.options = {"g": "3"}
    units = []
    for i in range(n):
        img = np.full((96, 160, 3), (i * 40) % 255, np.uint8)
        f = av.VideoFrame.from_ndarray(img, format="bgr24").reformat(format="yuv420p")
        f.pts = i
        units += [bytes(p) for p in enc.encode(f)]
    units += [bytes(p) for p in enc.encode(None)]
    return units


class RtpTest(unittest.TestCase):
    def run_codec(self, enc_name, codec, drop=None):
        try:
            import av
        except ImportError:
            self.skipTest("PyAV missing")
        units = encode(enc_name)
        if not units:
            self.skipTest(f"{enc_name} encoder missing")
        rtp, seq, got, n = RtpDepacketizer(), 100, [], 0
        dec = av.CodecContext.create(codec, "r")
        for k, au in enumerate(units):
            pkts, seq = packetize(split_nals(au), codec, seq, 3000 * k)
            for p in pkts:
                n += 1
                if drop is not None and n == drop:
                    continue
                r = rtp.push(p)
                if r:
                    got.append(r)
                    dec.decode(av.Packet(r[0]))  # raises if the unit is not decodable
        self.assertEqual(rtp.codec, codec)
        return units, got, rtp

    def test_h264(self):
        units, got, _ = self.run_codec("libx264", H264)
        self.assertEqual(len(got), len(units))
        self.assertTrue(got[0][1])

    def test_h265(self):
        units, got, _ = self.run_codec("libx265", H265)
        self.assertEqual(len(got), len(units))

    def test_loss_waits_for_keyframe(self):
        units, got, rtp = self.run_codec("libx264", H264, drop=2)
        self.assertGreater(rtp.lost, 0)
        self.assertLess(len(got), len(units))
        self.assertTrue(got[0][1])

    def test_guess(self):
        self.assertEqual(guess_codec(bytes([0x67, 0x42])), H264)
        self.assertEqual(guess_codec(bytes([0x7C, 0x85])), H264)
        self.assertEqual(guess_codec(bytes([0x40, 0x01])), H265)
        self.assertEqual(guess_codec(bytes([0x62, 0x01])), H265)


if __name__ == "__main__":
    unittest.main()

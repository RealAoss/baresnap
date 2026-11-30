"""Write small, valid HEIC files for the tests, in pure Python.

There is no HEVC encoder that the tests can rely on everywhere (the usual one,
x265, is GPL and is exactly what baresnap does not ship), so this module
writes the picture as HEVC "PCM" blocks: raw 8-bit samples inside a minimal
but standard HEVC bitstream (Main profile, one I slice, 16x16 blocks). The
result is wrapped in a HEIF container with an optional EXIF item and an
optional rotation (``irot``), like an iPhone photo. Any HEIF reader (libheif
with libde265, Apple, Windows) decodes it.

Only for tests: the files are not compressed at all.
"""

from __future__ import annotations

import struct

from PIL import Image

CTB = 16  # coding block size (and PCM block size)


# -- bits ----------------------------------------------------------------------

class Bits:
    def __init__(self) -> None:
        self.bits: list[int] = []

    def u(self, n: int, v: int) -> None:
        for i in range(n - 1, -1, -1):
            self.bits.append((v >> i) & 1)

    def ue(self, v: int) -> None:
        v += 1
        n = v.bit_length()
        self.u(n - 1, 0)
        self.u(n, v)

    def se(self, v: int) -> None:
        self.ue(2 * v - 1 if v > 0 else -2 * v)

    def align_zero(self) -> None:
        while len(self.bits) % 8:
            self.bits.append(0)

    def trailing(self) -> None:
        self.bits.append(1)
        self.align_zero()

    def bytes(self) -> bytes:
        assert len(self.bits) % 8 == 0
        return bytes(int("".join(map(str, self.bits[i:i + 8])), 2) for i in range(0, len(self.bits), 8))


def _nal(nal_type: int, rbsp: bytes) -> bytes:
    out = bytearray([nal_type << 1, 1])
    zeros = 0
    for b in rbsp:  # emulation prevention
        if zeros >= 2 and b <= 3:
            out.append(3)
            zeros = 0
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


def _ptl(w: Bits) -> None:
    w.u(2, 0)            # general_profile_space
    w.u(1, 0)            # general_tier_flag
    w.u(5, 1)            # general_profile_idc: Main
    w.u(32, 0x60000000)  # compatibility flags 1 and 2
    w.u(1, 1)            # progressive_source
    w.u(1, 0)            # interlaced_source
    w.u(1, 0)            # non_packed_constraint
    w.u(1, 1)            # frame_only_constraint
    w.u(32, 0)
    w.u(12, 0)           # 44 reserved bits
    w.u(8, 93)           # general_level_idc: 3.1


def _vps() -> bytes:
    w = Bits()
    w.u(4, 0); w.u(1, 1); w.u(1, 1); w.u(6, 0); w.u(3, 0); w.u(1, 1); w.u(16, 0xFFFF)
    _ptl(w)
    w.u(1, 1); w.ue(0); w.ue(0); w.ue(0)
    w.u(6, 0); w.ue(0); w.u(1, 0); w.u(1, 0)
    w.trailing()
    return _nal(32, w.bytes())


def _sps(width: int, height: int) -> bytes:
    w = Bits()
    w.u(4, 0); w.u(3, 0); w.u(1, 1)
    _ptl(w)
    w.ue(0)                  # sps id
    w.ue(1)                  # chroma 4:2:0
    w.ue(width); w.ue(height)
    w.u(1, 0)                # no conformance window
    w.ue(0); w.ue(0)         # 8-bit
    w.ue(0)                  # log2_max_poc_lsb - 4
    w.u(1, 1); w.ue(0); w.ue(0); w.ue(0)
    w.ue(1)                  # min coding block 16
    w.ue(0)                  # CTB 16
    w.ue(0)                  # min transform 4
    w.ue(2)                  # max transform 16
    w.ue(0); w.ue(0)
    w.u(1, 0)                # scaling lists
    w.u(1, 0)                # amp
    w.u(1, 0)                # sao
    w.u(1, 1)                # pcm
    w.u(4, 7); w.u(4, 7)     # pcm bit depth 8 / 8
    w.ue(1)                  # min pcm block 16
    w.ue(0)                  # max pcm block 16
    w.u(1, 1)                # pcm loop filter disabled
    w.ue(0)                  # short-term ref pic sets
    w.u(1, 0); w.u(1, 0); w.u(1, 0)
    w.u(1, 0)                # vui
    w.u(1, 0)                # extensions
    w.trailing()
    return _nal(33, w.bytes())


def _pps() -> bytes:
    w = Bits()
    w.ue(0); w.ue(0)
    w.u(1, 0); w.u(1, 0); w.u(3, 0); w.u(1, 0); w.u(1, 0)
    w.ue(0); w.ue(0)
    w.se(0)                  # init_qp - 26
    w.u(1, 0); w.u(1, 0); w.u(1, 0)
    w.se(0); w.se(0)
    w.u(1, 0); w.u(1, 0); w.u(1, 0); w.u(1, 0); w.u(1, 0); w.u(1, 0); w.u(1, 0)
    w.u(1, 1)                # deblocking control present
    w.u(1, 0)                # override enabled
    w.u(1, 1)                # deblocking disabled
    w.u(1, 0); w.u(1, 0)
    w.ue(0)
    w.u(1, 0); w.u(1, 0)
    w.trailing()
    return _nal(34, w.bytes())


# -- CABAC (H.265 9.3.4.3) -------------------------------------------------------

_LPS = [
    [128, 176, 208, 240], [128, 167, 197, 227], [128, 158, 187, 216], [123, 150, 178, 205],
    [116, 142, 169, 195], [111, 135, 160, 185], [105, 128, 152, 175], [100, 122, 144, 166],
    [95, 116, 137, 158], [90, 110, 130, 150], [85, 104, 123, 142], [81, 99, 117, 135],
    [77, 94, 111, 128], [73, 89, 105, 122], [69, 85, 100, 116], [66, 80, 95, 110],
    [62, 76, 90, 104], [59, 72, 86, 99], [56, 69, 81, 94], [53, 65, 77, 89],
    [51, 62, 73, 85], [48, 59, 69, 80], [46, 56, 66, 76], [43, 53, 63, 72],
    [41, 50, 59, 69], [39, 48, 56, 65], [37, 45, 54, 62], [35, 43, 51, 59],
    [33, 41, 48, 56], [32, 39, 46, 53], [30, 37, 43, 50], [29, 35, 41, 48],
    [27, 33, 39, 45], [26, 31, 37, 43], [24, 30, 35, 41], [23, 28, 33, 39],
    [22, 27, 32, 37], [21, 26, 30, 35], [20, 24, 29, 33], [19, 23, 27, 31],
    [18, 22, 26, 30], [17, 21, 25, 28], [16, 20, 23, 27], [15, 19, 22, 25],
    [14, 18, 21, 24], [14, 17, 20, 23], [13, 16, 19, 22], [12, 15, 18, 21],
    [12, 14, 17, 20], [11, 14, 16, 19], [11, 13, 15, 18], [10, 12, 15, 17],
    [10, 12, 14, 16], [9, 11, 13, 15], [9, 11, 12, 14], [8, 10, 12, 14],
    [8, 9, 11, 13], [7, 9, 11, 12], [7, 9, 10, 12], [7, 8, 10, 11],
    [6, 8, 9, 11], [6, 7, 9, 10], [6, 7, 8, 9], [2, 2, 2, 2]]
_MPS_NEXT = [min(i + 1, 62) for i in range(63)] + [63]
_LPS_NEXT = [0, 0, 1, 2, 2, 4, 4, 5, 6, 7, 8, 9, 9, 11, 11, 12, 13, 13, 15, 15, 16, 16, 18, 18, 19, 19,
             21, 21, 22, 22, 23, 24, 24, 25, 26, 26, 27, 27, 28, 29, 29, 30, 30, 30, 31, 32, 32, 33,
             33, 33, 34, 34, 35, 35, 35, 36, 36, 36, 37, 37, 37, 38, 38, 63]


class Cabac:
    def __init__(self, w: Bits) -> None:
        self.w = w
        self.reset()

    def reset(self) -> None:
        self.low, self.range, self.first, self.outstanding = 0, 510, True, 0

    def _put(self, b: int) -> None:
        if self.first:
            self.first = False
        else:
            self.w.u(1, b)
        while self.outstanding:
            self.w.u(1, 1 - b)
            self.outstanding -= 1

    def _renorm(self) -> None:
        while self.range < 256:
            if self.low < 256:
                self._put(0)
            elif self.low >= 512:
                self.low -= 512
                self._put(1)
            else:
                self.low -= 256
                self.outstanding += 1
            self.range <<= 1
            self.low <<= 1

    def decision(self, ctx: list, b: int) -> None:
        state, mps = ctx
        lps = _LPS[state][(self.range >> 6) & 3]
        self.range -= lps
        if b != mps:
            self.low += self.range
            self.range = lps
            if state == 0:
                ctx[1] = 1 - mps
            ctx[0] = _LPS_NEXT[state]
        else:
            ctx[0] = _MPS_NEXT[state]
        self._renorm()

    def terminate(self, b: int) -> None:
        self.range -= 2
        if b:
            self.low += self.range
            self.range = 2
            self._renorm()
            self._put((self.low >> 9) & 1)
            self.w.u(2, ((self.low >> 7) & 3) | 1)
        else:
            self._renorm()


def _ctx(init_value: int, qp: int = 26) -> list:
    m = (init_value >> 4) * 5 - 45
    n = ((init_value & 15) << 3) - 16
    pre = max(1, min(126, ((m * qp) >> 4) + n))
    return [pre - 64, 1] if pre > 63 else [63 - pre, 0]


def _slice(ycc: Image.Image) -> bytes:
    width, height = ycc.size
    y, cb, cr = ycc.split()
    cb = cb.resize((width // 2, height // 2), Image.Resampling.BOX)
    cr = cr.resize((width // 2, height // 2), Image.Resampling.BOX)
    w = Bits()
    w.u(1, 1)        # first slice segment in picture
    w.u(1, 0)        # no_output_of_prior_pics
    w.ue(0)          # pps id
    w.ue(2)          # I slice
    w.se(0)          # slice_qp_delta
    w.trailing()     # byte_alignment()
    cabac = Cabac(w)
    part_mode = _ctx(184)
    cols, rows = width // CTB, height // CTB
    for r in range(rows):
        for c in range(cols):
            cabac.decision(part_mode, 1)   # PART_2Nx2N
            cabac.terminate(1)             # pcm_flag
            w.align_zero()                 # pcm_alignment_zero_bit
            x0, y0 = c * CTB, r * CTB
            for plane, x, yy, s in ((y, x0, y0, CTB), (cb, x0 // 2, y0 // 2, CTB // 2),
                                    (cr, x0 // 2, y0 // 2, CTB // 2)):
                for v in plane.crop((x, yy, x + s, yy + s)).tobytes():
                    w.u(8, v)
            cabac.reset()
            last = r == rows - 1 and c == cols - 1
            cabac.terminate(1 if last else 0)  # end_of_slice_segment_flag
    w.align_zero()   # the flush above already wrote the stop bit
    return _nal(19, w.bytes())  # IDR_W_RADL


# -- HEIF container --------------------------------------------------------------

def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def _full(kind: bytes, version: int, flags: int, payload: bytes) -> bytes:
    return _box(kind, struct.pack(">I", (version << 24) | flags) + payload)


def _hvcc(vps: bytes, sps: bytes, pps: bytes) -> bytes:
    p = bytes([1, 0x01]) + struct.pack(">I", 0x60000000) + bytes([0x90, 0, 0, 0, 0, 0]) + bytes([93])
    p += struct.pack(">H", 0xF000) + bytes([0xFC, 0xFD, 0xF8, 0xF8]) + struct.pack(">H", 0) + bytes([0x0F])
    p += bytes([3])
    for nal_type, nal in ((32, vps), (33, sps), (34, pps)):
        p += bytes([0x80 | nal_type]) + struct.pack(">HH", 1, len(nal)) + nal
    return _box(b"hvcC", p)


def heic_bytes(img: Image.Image, exif: bytes | None = None, rotate: int = 0) -> bytes:
    """A HEIC file holding ``img`` (cropped to multiples of 16 pixels).

    ``exif``: raw EXIF (with or without the ``Exif\\0\\0`` prefix) stored as an
    EXIF item. ``rotate``: 0, 90, 180 or 270 degrees anticlockwise, stored as
    an ``irot`` property, which readers apply when they decode.
    """
    img = img.convert("RGB")
    width, height = img.size[0] // CTB * CTB, img.size[1] // CTB * CTB
    if not width or not height:
        raise ValueError("the picture must be at least 16x16 pixels")
    ycc = img.crop((0, 0, width, height)).convert("YCbCr")
    vps, sps, pps = _vps(), _sps(width, height), _pps()
    picture = struct.pack(">I", len(sl := _slice(ycc))) + sl
    exif_item = None
    if exif is not None:
        if not exif.startswith(b"Exif\x00\x00"):
            exif = b"Exif\x00\x00" + exif
        exif_item = struct.pack(">I", 6) + exif

    ftyp = _box(b"ftyp", b"heic" + struct.pack(">I", 0) + b"mif1heic")

    def meta(pic_at: int, exif_at: int) -> bytes:
        hdlr = _full(b"hdlr", 0, 0, struct.pack(">I", 0) + b"pict" + b"\x00" * 12 + b"\x00")
        pitm = _full(b"pitm", 0, 0, struct.pack(">H", 1))
        items = [(1, pic_at, len(picture))] + ([(2, exif_at, len(exif_item))] if exif_item else [])
        iloc = _full(b"iloc", 0, 0, bytes([0x44, 0x00]) + struct.pack(">H", len(items)) + b"".join(
            struct.pack(">HHHII", i, 0, 1, at, n) for i, at, n in items))
        infe = [_full(b"infe", 2, 0, struct.pack(">HH", 1, 0) + b"hvc1" + b"\x00")]
        if exif_item:
            infe.append(_full(b"infe", 2, 0, struct.pack(">HH", 2, 0) + b"Exif" + b"\x00"))
        iinf = _full(b"iinf", 0, 0, struct.pack(">H", len(infe)) + b"".join(infe))
        iref = _full(b"iref", 0, 0, _box(b"cdsc", struct.pack(">HHH", 2, 1, 1))) if exif_item else b""
        props = [_hvcc(vps, sps, pps), _full(b"ispe", 0, 0, struct.pack(">II", width, height)),
                 _box(b"colr", b"nclx" + struct.pack(">HHH", 1, 13, 6) + bytes([0x80]))]
        assoc = [0x81, 0x02, 0x83]
        if rotate % 360:
            props.append(_box(b"irot", bytes([(rotate // 90) % 4])))
            assoc.append(0x84)
        ipco = _box(b"ipco", b"".join(props))
        ipma = _full(b"ipma", 0, 0, struct.pack(">IHB", 1, 1, len(assoc)) + bytes(assoc))
        iprp = _box(b"iprp", ipco + ipma)
        return _full(b"meta", 0, 0, hdlr + pitm + iloc + iinf + iref + iprp)

    head = len(ftyp) + len(meta(0, 0)) + 8
    exif_at = head + len(picture)
    body = picture + (exif_item or b"")
    return ftyp + meta(head, exif_at) + _box(b"mdat", body)

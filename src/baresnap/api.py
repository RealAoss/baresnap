"""The functions behind the window.

Every function takes plain JSON values and returns a JSON-ready dict, so the
same code serves the desktop window (pywebview) and the browser fallback
(a local HTTP server). Nothing here touches the network, and nothing here
writes to an input file: clean copies are created with exclusive open, so an
existing file is never overwritten.

How a photo is cleaned
----------------------
* JPEG, upright, not resized: the file is copied segment by segment and every
  metadata segment (EXIF, XMP, IPTC/Photoshop, comments, maker data, extra
  images after the end of the picture) is left out. The compressed picture
  data is copied byte for byte, so there is no quality loss.
* WebP, upright, not resized: the same at the RIFF chunk level (EXIF and XMP
  chunks are left out).
* Everything else (a rotation flag to apply, a resize, PNG, TIFF, or when
  you turn the lossless option off): the pixels are decoded, turned upright,
  optionally resized, and written into a brand-new image with only the
  colour profile attached. JPEG and WebP are then re-encoded at the chosen
  quality; PNG and TIFF are lossless formats, so their pixels stay the same.
"""

from __future__ import annotations

import io
import math
import os
import re
import struct

from PIL import Image

# -- limits and formats ------------------------------------------------------

MAX_FILES = 1000
MAX_FILE_BYTES = 300 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 250_000_000  # larger images are refused (decompression bombs)

EXTENSIONS = {".jpg": "JPEG", ".jpeg": "JPEG", ".jpe": "JPEG", ".jfif": "JPEG",
              ".png": "PNG", ".webp": "WEBP", ".tif": "TIFF", ".tiff": "TIFF"}
OUT_EXT = {".jpe": ".jpg", ".jfif": ".jpg", ".tiff": ".tiff"}

_HEIC = ("HEIC/HEIF photos are not supported. On an iPhone, share the photo as JPEG "
         "(or set Settings > Camera > Formats > Most Compatible) and clean that copy.")
_RAW = "camera RAW files are not supported: export a JPEG from your photo app first"
_VIDEO = "videos are not supported: baresnap handles still photos only"
UNSUPPORTED = {
    **{e: _HEIC for e in (".heic", ".heif", ".hif")},
    ".avif": "AVIF is not supported yet",
    ".gif": "GIF is not supported",
    **{e: _RAW for e in (".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf", ".srw", ".pef", ".raw")},
    **{e: _VIDEO for e in (".mp4", ".mov", ".m4v", ".avi", ".mkv", ".3gp", ".webm")},
}

QUALITY_DEFAULT = 90


class UserError(ValueError):
    """A message meant for the person using the app."""


# -- small helpers -----------------------------------------------------------

def _clip(s: str, n: int = 120) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _text(v) -> str:
    """A readable string from an EXIF value (str, bytes, UTF-16 XP tags...)."""
    if v is None:
        return ""
    if isinstance(v, bytes):
        if v[:8] in (b"ASCII\x00\x00\x00", b"UNICODE\x00", b"JIS\x00\x00\x00\x00\x00", b"\x00" * 8):
            head, v = v[:8], v[8:]
            if head == b"UNICODE\x00":
                for enc in ("utf-16-be", "utf-16-le"):
                    try:
                        return v.decode(enc).strip("\x00 ").strip()
                    except UnicodeDecodeError:
                        pass
        try:
            return v.decode("utf-8").strip("\x00 ").strip()
        except UnicodeDecodeError:
            return v.decode("latin-1").strip("\x00 ").strip()
    if isinstance(v, (tuple, list)):
        if v and all(isinstance(x, int) and 0 <= x < 256 for x in v):  # XP* tags as a byte list
            return _xp(bytes(v))
        return ", ".join(_text(x) for x in v)
    return str(v).strip("\x00 ").strip()


def _xp(v) -> str:
    if isinstance(v, (tuple, list)):
        v = bytes(v)
    if isinstance(v, bytes):
        try:
            return v.decode("utf-16-le").strip("\x00 ").strip()
        except UnicodeDecodeError:
            return ""
    return _text(v)


def _human(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


# -- JPEG segments -----------------------------------------------------------

def _jpeg_segments(data: bytes):
    """Split a JPEG into (marker, start, end) pieces up to EOI.

    Returns (segments, end_of_image). Scan data after SOS is part of the SOS
    piece. Raises UserError for a file that is not a readable JPEG.
    """
    if data[:2] != b"\xff\xd8":
        raise UserError("not a JPEG file")
    segs = [(0xD8, 0, 2)]
    i, n = 2, len(data)
    while i < n:
        if data[i] != 0xFF:
            raise UserError("the JPEG file is damaged (bad marker)")
        start = i
        while i < n and data[i] == 0xFF:
            i += 1
        if i >= n:
            break
        m = data[i]
        i += 1
        if m == 0xD9:
            segs.append((m, start, i))
            return segs, i
        if 0xD0 <= m <= 0xD7 or m == 0x01:
            segs.append((m, start, i))
            continue
        if i + 2 > n:
            break
        length = int.from_bytes(data[i:i + 2], "big")
        end = i + length
        if length < 2 or end > n:
            raise UserError("the JPEG file is damaged (bad segment length)")
        if m == 0xDA:  # start of scan: entropy-coded data runs to the next real marker
            j = end
            while True:
                j = data.find(b"\xff", j)
                if j < 0 or j + 1 >= n:
                    raise UserError("the JPEG file is cut short (no end marker)")
                nxt = data[j + 1]
                if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:
                    j += 2
                elif nxt == 0xFF:
                    j += 1
                else:
                    break
            segs.append((m, start, j))
            i = j
            continue
        segs.append((m, start, end))
        i = end
    raise UserError("the JPEG file is cut short (no end marker)")


def _payload(data: bytes, seg) -> bytes:
    _, start, end = seg
    return data[start + 4:end]


def _keep_jpeg_segment(data: bytes, seg) -> bool:
    m = seg[0]
    if m == 0xFE:  # COM
        return False
    if 0xE0 <= m <= 0xEF:
        p = _payload(data, seg)
        return ((m == 0xE0 and p.startswith(b"JFIF\x00"))
                or (m == 0xE2 and p.startswith(b"ICC_PROFILE\x00"))
                or (m == 0xEE and p.startswith(b"Adobe")))  # colour transform flag, needed to decode
    return True


def _jpeg_app_label(m: int, p: bytes):
    """What a metadata segment is, for the report (None for picture data)."""
    if m == 0xFE:
        return "comment"
    if not 0xE0 <= m <= 0xEF:
        return None
    if m == 0xE0:
        return None if p.startswith(b"JFIF\x00") else ("thumbnail" if p.startswith(b"JFXX\x00") else "app")
    if m == 0xE1:
        if p.startswith(b"Exif\x00"):
            return "exif"
        if p.startswith(b"http://ns.adobe.com/xap/1.0/") or p.startswith(b"http://ns.adobe.com/xmp/extension/"):
            return "xmp"
        return "app"
    if m == 0xE2:
        if p.startswith(b"ICC_PROFILE\x00"):
            return None
        if p.startswith(b"MPF\x00"):
            return "mpf"
        return "app"
    if m == 0xED:
        return "iptc" if b"8BIM\x04\x04" in p else "photoshop"
    if m == 0xEE and p.startswith(b"Adobe"):
        return None
    return "app"


def _min_exif(date: str | None) -> bytes:
    """EXIF that holds only the date taken (for "keep date taken")."""
    e = Image.Exif()
    e.get_ifd(0x8769)[0x9003] = date
    return e.tobytes()


def _jpeg_strip(data: bytes, exif: bytes | None = None) -> bytes:
    segs, _ = _jpeg_segments(data)
    out = [b"\xff\xd8"]
    exif_done = exif is None
    for seg in segs[1:]:
        m, start, end = seg
        if m == 0xD9:
            break
        if not _keep_jpeg_segment(data, seg):
            continue
        if not exif_done and not (m == 0xE0):
            out.append(b"\xff\xe1" + (len(exif) + 2).to_bytes(2, "big") + exif)
            exif_done = True
        out.append(data[start:end])
    out.append(b"\xff\xd9")
    return b"".join(out)


# -- WebP chunks -------------------------------------------------------------

def _webp_chunks(data: bytes):
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise UserError("not a WebP file")
    chunks, i, n = [], 12, len(data)
    while i + 8 <= n:
        fourcc = data[i:i + 4]
        size = int.from_bytes(data[i + 4:i + 8], "little")
        payload = data[i + 8:i + 8 + size]
        if len(payload) < size:
            raise UserError("the WebP file is damaged")
        chunks.append((fourcc, payload))
        i += 8 + size + (size & 1)
    return chunks


def _webp_strip(data: bytes, size, has_alpha: bool, exif: bytes | None = None) -> bytes:
    keep = (b"VP8X", b"ICCP", b"ALPH", b"VP8 ", b"VP8L")
    chunks = [(f, p) for f, p in _webp_chunks(data) if f in keep]
    if exif and exif.startswith(b"Exif\x00\x00"):
        exif = exif[6:]
    if chunks and chunks[0][0] == b"VP8X":
        flags = chunks[0][1][0] & ~0x0C  # clear EXIF and XMP flags
        if exif:
            flags |= 0x08
        chunks[0] = (b"VP8X", bytes([flags]) + chunks[0][1][1:])
    elif exif:
        w, h = size
        flags = 0x08 | (0x10 if has_alpha else 0)
        vp8x = bytes([flags, 0, 0, 0]) + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little")
        chunks.insert(0, (b"VP8X", vp8x))
    if exif:
        chunks.append((b"EXIF", exif))
    body = b"".join(f + len(p).to_bytes(4, "little") + p + (b"\x00" if len(p) & 1 else b"") for f, p in chunks)
    return b"RIFF" + (len(body) + 4).to_bytes(4, "little") + b"WEBP" + body


# -- reading metadata --------------------------------------------------------

def _has_thumbnail(raw: bytes | None) -> bool:
    """True when the EXIF block has a second IFD (the embedded thumbnail)."""
    if not raw:
        return False
    if raw.startswith(b"Exif\x00\x00"):
        raw = raw[6:]
    if len(raw) < 8 or raw[:2] not in (b"II", b"MM"):
        return False
    e = "<" if raw[:2] == b"II" else ">"
    try:
        off = struct.unpack(e + "I", raw[4:8])[0]
        n = struct.unpack(e + "H", raw[off:off + 2])[0]
        pos = off + 2 + 12 * n
        ifd1 = struct.unpack(e + "I", raw[pos:pos + 4])[0]
        if not ifd1 or ifd1 + 2 > len(raw):
            return False
        n1 = struct.unpack(e + "H", raw[ifd1:ifd1 + 2])[0]
        tags = {struct.unpack(e + "H", raw[ifd1 + 2 + 12 * k:ifd1 + 4 + 12 * k])[0] for k in range(n1)}
    except struct.error:
        return False
    return bool(tags & {0x0201, 0x0202, 0x0111, 0x0117}) or n1 > 0


def _dms(v):
    try:
        if isinstance(v, (int, float)):
            val = float(v)
        else:
            parts = [float(x) for x in v]
            parts += [0.0] * (3 - len(parts))
            val = parts[0] + parts[1] / 60 + parts[2] / 3600
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return None if math.isnan(val) or math.isinf(val) else val


def _gps_location(gps) -> dict | None:
    lat, lon = _dms(gps.get(2)), _dms(gps.get(4))
    if lat is None or lon is None:
        return None
    if _text(gps.get(1, "N")).upper().startswith("S"):
        lat = -lat
    if _text(gps.get(3, "E")).upper().startswith("W"):
        lon = -lon
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return {"lat": round(lat, 3), "lon": round(lon, 3), "text": f"{lat:.3f}, {lon:.3f}"}


_XMP_COORD = re.compile(r"(\d+(?:\.\d+)?)(?:,(\d+(?:\.\d+)?))?(?:,(\d+(?:\.\d+)?))?\s*([NSEW])")


def _xmp_location(xmp: str) -> dict | None:
    def grab(name):
        m = re.search(name + r'(?:="|>)([^"<]+)', xmp)
        if not m:
            return None
        c = _XMP_COORD.fullmatch(m.group(1).strip())
        if not c:
            return None
        d = float(c.group(1))
        if c.group(2):
            d += float(c.group(2)) / 60
        if c.group(3):
            d += float(c.group(3)) / 3600
        return -d if c.group(4) in "SW" else d
    lat, lon = grab("GPSLatitude"), grab("GPSLongitude")
    if lat is None or lon is None:
        return None
    return {"lat": round(lat, 3), "lon": round(lon, 3), "text": f"{lat:.3f}, {lon:.3f}"}


_XMP_FIELDS = [("creator", "dc:creator"), ("rights", "dc:rights"), ("software", "CreatorTool"),
               ("dates", "DateCreated"), ("edit history", "xmpMM:History"), ("location", "GPSLatitude"),
               ("location", "photoshop:City"), ("people", "mwg-rs:Regions"), ("description", "dc:description")]

ORIENTATION_TEXT = {2: "mirrored", 3: "upside down", 4: "mirrored upside down",
                    5: "mirrored and turned", 6: "turned 90° clockwise", 7: "mirrored and turned",
                    8: "turned 90° anticlockwise"}
TRANSPOSE = {2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180,
             4: Image.Transpose.FLIP_TOP_BOTTOM, 5: Image.Transpose.TRANSPOSE,
             6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE, 8: Image.Transpose.ROTATE_90}

# EXIF tags that only describe the pixels (not counted as "other data")
_STRUCTURAL = {256, 257, 258, 259, 262, 273, 274, 277, 278, 279, 282, 283, 284, 296, 317, 320, 322,
               323, 324, 325, 338, 339, 513, 514, 529, 530, 531, 532, 34665, 34853, 40965, 34675}
_IDENTITY_IFD0 = {0x010F, 0x0110, 0x0131, 0x0132, 0x013B, 0x8298, 0x010E, 0x000B,
                  0x9C9B, 0x9C9C, 0x9C9D, 0x9C9E, 0x9C9F, 0xA430, 0xA431, 0xA434}
_IDENTITY_EXIF = {0x9003, 0x9004, 0x9286, 0x927C, 0xA430, 0xA431, 0xA432, 0xA433, 0xA434, 0xA420}


def _date_taken(ex) -> str | None:
    sub = ex.get_ifd(0x8769)
    for v in (sub.get(0x9003), sub.get(0x9004), ex.get(0x0132)):
        t = _text(v)
        if t and t.strip("0: "):
            return t
    return None


def _orientation(ex) -> int:
    try:
        o = int(ex.get(0x0112, 1))
    except (TypeError, ValueError):
        return 1
    return o if 1 <= o <= 8 else 1


def _read(path: str) -> tuple[str, bytes]:
    if not isinstance(path, str) or not path.strip():
        raise UserError("no file given")
    p = os.path.abspath(os.path.expanduser(path.strip().strip('"')))
    ext = os.path.splitext(p)[1].lower()
    if ext in UNSUPPORTED:
        raise UserError(UNSUPPORTED[ext])
    if not os.path.isfile(p):
        raise UserError(f"file not found: {os.path.basename(p) or p}")
    size = os.path.getsize(p)
    if size > MAX_FILE_BYTES:
        raise UserError(f"the file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
    with open(p, "rb") as fh:
        return p, fh.read()


def _open(data: bytes) -> Image.Image:
    try:
        img = Image.open(io.BytesIO(data))
    except Image.DecompressionBombError:
        raise UserError("the picture is too large (more than 250 megapixels)") from None
    except Exception:
        if data[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftypmsf1", b"ftyphevc"):
            raise UserError(_HEIC) from None
        raise UserError("this is not a photo baresnap can read (JPEG, PNG, WebP or TIFF)") from None
    fmt = "JPEG" if img.format == "MPO" else img.format
    if fmt not in ("JPEG", "PNG", "WEBP", "TIFF"):
        raise UserError(f"{img.format or 'this'} files are not supported (JPEG, PNG, WebP or TIFF only)")
    if fmt in ("WEBP", "PNG") and getattr(img, "is_animated", False):
        raise UserError("animated images are not supported")
    if fmt == "TIFF" and getattr(img, "n_frames", 1) > 1:
        raise UserError("multi-page TIFF files are not supported")
    return img


def _metadata(img: Image.Image, data: bytes) -> dict:
    """Everything personal or identifying that baresnap can see in a file."""
    fmt = "JPEG" if img.format == "MPO" else img.format
    ex = img.getexif()
    sub = ex.get_ifd(0x8769)
    gps = ex.get_ifd(0x8825)
    out = {"location": None, "gps_tags": bool(gps), "camera": "", "serial": "", "date": "",
           "software": "", "author": [], "thumbnail": False, "xmp": False, "iptc": False,
           "extras": [], "orientation": _orientation(ex)}

    out["location"] = _gps_location(gps) if gps else None
    if gps and gps.get(6) is not None and out["location"]:
        alt = _dms(gps.get(6))
        if alt is not None:
            out["location"]["altitude"] = round(alt, 1)

    make, model = _text(ex.get(0x010F)), _text(ex.get(0x0110))
    out["camera"] = model if make and model.lower().startswith(make.lower().split()[0]) else " ".join(x for x in (make, model) if x)
    lens = _text(sub.get(0xA434))
    if lens:
        out["camera"] = (out["camera"] + " · " if out["camera"] else "") + lens
    out["serial"] = _text(sub.get(0xA431)) or _text(ex.get(0xA431))
    out["date"] = _date_taken(ex) or ""
    out["software"] = _text(ex.get(0x0131)) or _text(ex.get(0x000B))

    author = []
    for tag, label in ((0x013B, "artist"), (0x9C9D, "author")):
        v = _xp(ex.get(tag)) if tag >= 0x9C9B else _text(ex.get(tag))
        if v:
            author.append(f"{label}: {v}")
    owner = _text(sub.get(0xA430)) or _text(ex.get(0xA430))
    if owner:
        author.append(f"owner: {owner}")
    if _text(ex.get(0x8298)):
        author.append(f"copyright: {_text(ex.get(0x8298))}")
    for tag, label in ((0x010E, "description"), (0x9C9B, "title"), (0x9C9C, "comment"),
                       (0x9C9E, "keywords"), (0x9C9F, "subject")):
        v = _xp(ex.get(tag)) if tag >= 0x9C9B else _text(ex.get(tag))
        if v:
            author.append(f"{label}: {v}")
    if _text(sub.get(0x9286)):
        author.append(f"comment: {_text(sub.get(0x9286))}")
    if _text(sub.get(0xA420)):
        author.append(f"image ID: {_text(sub.get(0xA420))}")
    if out["serial"]:
        author.append(f"camera serial number: {out['serial']}")
    com = img.info.get("comment")
    if com:
        author.append(f"file comment: {_text(com)}")

    extras = out["extras"]
    if 0x927C in sub:
        extras.append("maker notes (camera-specific data, may include serial numbers)")
    other = [t for t in ex if t not in _STRUCTURAL and t not in _IDENTITY_IFD0]
    other += [t for t in sub if t not in _IDENTITY_EXIF]
    if other:
        extras.append(f"camera settings ({len(other)} EXIF tags: exposure, lens, flash...)")

    raw_exif = img.info.get("exif")
    xmp = img.info.get("xmp")
    if fmt == "JPEG":
        try:
            segs, eoi = _jpeg_segments(data)
        except UserError:
            segs, eoi = [], len(data)
            extras.append("the file structure is damaged, so not every block could be checked")
        kinds = [_jpeg_app_label(m, _payload(data, (m, s, e))) for m, s, e in segs]
        if "xmp" in kinds and not xmp:
            xmp = b"".join(_payload(data, seg) for seg, k in zip(segs, kinds) if k == "xmp")
        if "thumbnail" in kinds:
            out["thumbnail"] = True
        out["iptc"] = "iptc" in kinds
        if "photoshop" in kinds:
            extras.append("Photoshop data block")
        if "mpf" in kinds:
            extras.append("multi-picture data (extra images such as previews or depth maps)")
        n_app = kinds.count("app")
        if n_app:
            extras.append(f"{n_app} other application data block{'s' if n_app > 1 else ''}")
        tail = data[eoi:]
        if tail.strip(b"\x00\xff\r\n"):
            extras.append(f"{_human(len(tail))} of extra data after the picture")
    elif fmt == "PNG":
        text = dict(getattr(img, "text", {}) or {})
        x = text.pop("XML:com.adobe.xmp", None)
        xmp = xmp or x
        for k, v in text.items():
            author.append(f"text '{k}': {_clip(_text(v), 60)}")
    elif fmt == "WEBP":
        names = [f for f, _ in _webp_chunks(data)]
        if b"XMP " in names and not xmp:
            xmp = dict(_webp_chunks(data)).get(b"XMP ")
        unknown = [f for f in names if f not in (b"VP8X", b"ICCP", b"ALPH", b"VP8 ", b"VP8L", b"EXIF", b"XMP ",
                                                  b"ANIM", b"ANMF")]
        if unknown:
            extras.append(f"{len(unknown)} other data chunk{'s' if len(unknown) > 1 else ''}")
    elif fmt == "TIFF":
        tags = getattr(img, "tag_v2", {})
        xmp = xmp or tags.get(700)
        out["iptc"] = 33723 in tags
        if 34377 in tags:
            extras.append("Photoshop data block")
        raw_exif = None

    if raw_exif and _has_thumbnail(raw_exif):
        out["thumbnail"] = True
    if xmp:
        out["xmp"] = True
        s = xmp.decode("utf-8", "replace") if isinstance(xmp, bytes) else str(xmp)
        found = []
        for label, needle in _XMP_FIELDS:
            if needle in s and label not in found:
                found.append(label)
        out["xmp_fields"] = found
        if not out["location"]:
            out["location"] = _xmp_location(s)
            if out["location"]:
                out["location"]["source"] = "XMP"
    if out["iptc"]:
        extras.append("IPTC block (captions, names, places, copyright)")
    if out["orientation"] != 1:
        extras.append(f"rotation flag: {ORIENTATION_TEXT[out['orientation']]}")
    out["author"] = [_clip(a) for a in author]
    out["camera"] = _clip(out["camera"])
    out["software"] = _clip(out["software"])
    out["has_location"] = bool(out["location"] or out["gps_tags"])
    out["clean"] = not (out["has_location"] or out["camera"] or out["date"] or out["software"] or author
                        or out["thumbnail"] or out["xmp"] or out["iptc"]
                        or [e for e in extras if not e.startswith("rotation flag")])
    return out


def inspect(path: str) -> dict:
    """Size, dimensions and the hidden data of one photo."""
    p, data = _read(path)
    img = _open(data)
    with img:
        w, h = img.size
        meta = _metadata(img, data)
        icc = bool(img.info.get("icc_profile"))
        fmt = "JPEG" if img.format == "MPO" else img.format
    if meta["orientation"] in (5, 6, 7, 8):
        w, h = h, w
    return {"path": p, "name": os.path.basename(p), "folder": os.path.dirname(p), "format": fmt,
            "size": len(data), "size_text": _human(len(data)), "width": w, "height": h,
            "icc": icc, **meta}


# -- choosing files ----------------------------------------------------------

def expand(paths) -> dict:
    """Turn picked files and folders into a list of photo paths.

    A folder contributes the supported photos directly inside it (not in
    subfolders), skipping earlier ``.clean.`` copies.
    """
    if isinstance(paths, str):
        paths = [paths]
    if not isinstance(paths, list):
        raise UserError("expected a list of paths")
    files, skipped, seen = [], [], set()

    def add(p):
        key = os.path.normcase(p)
        if key not in seen:
            seen.add(key)
            files.append(p)

    for raw in paths:
        if not isinstance(raw, str) or not raw.strip():
            continue
        p = os.path.abspath(os.path.expanduser(raw.strip().strip('"')))
        if os.path.isdir(p):
            try:
                names = sorted(os.listdir(p), key=str.lower)
            except OSError as exc:
                skipped.append({"name": os.path.basename(p), "reason": f"cannot open the folder: {exc.strerror}"})
                continue
            for name in names:
                full = os.path.join(p, name)
                ext = os.path.splitext(name)[1].lower()
                if not os.path.isfile(full):
                    continue
                if ext in EXTENSIONS:
                    if ".clean." in name.lower() or ".clean-" in name.lower():
                        continue
                    add(full)
                elif ext in UNSUPPORTED:
                    skipped.append({"name": name, "reason": UNSUPPORTED[ext]})
        elif os.path.isfile(p):
            ext = os.path.splitext(p)[1].lower()
            if ext in UNSUPPORTED:
                skipped.append({"name": os.path.basename(p), "reason": UNSUPPORTED[ext]})
            elif ext in EXTENSIONS:
                add(p)
            else:
                skipped.append({"name": os.path.basename(p), "reason": "not a JPEG, PNG, WebP or TIFF file"})
        else:
            skipped.append({"name": os.path.basename(p) or p, "reason": "not found"})
        if len(files) > MAX_FILES:
            raise UserError(f"at most {MAX_FILES} photos at a time")
    return {"files": files, "skipped": skipped}


def scan(paths) -> dict:
    """expand() and inspect() in one call (fine for a handful of photos)."""
    e = expand(paths)
    infos, skipped = [], list(e["skipped"])
    for p in e["files"]:
        try:
            infos.append(inspect(p))
        except UserError as exc:
            skipped.append({"name": os.path.basename(p), "reason": str(exc)})
    return {"files": infos, "skipped": skipped}


# -- cleaning ----------------------------------------------------------------

def _options(options) -> dict:
    o = dict(options or {})
    try:
        quality = int(o.get("quality") or QUALITY_DEFAULT)
        max_side = int(o.get("max_side") or 0)
    except (TypeError, ValueError):
        raise UserError("quality and size must be numbers") from None
    if not 30 <= quality <= 100:
        raise UserError("quality must be between 30 and 100")
    if max_side and not 64 <= max_side <= 20000:
        raise UserError("the long side must be between 64 and 20000 pixels")
    out_dir = o.get("out_dir") or None
    if out_dir:
        out_dir = os.path.abspath(os.path.expanduser(str(out_dir).strip().strip('"')))
        if not os.path.isdir(out_dir):
            raise UserError("the output folder does not exist")
    return {"keep_date": bool(o.get("keep_date")), "quality": quality, "max_side": max_side,
            "lossless": o.get("lossless", True) is not False, "out_dir": out_dir}


def _fresh(im: Image.Image) -> Image.Image:
    """A new image with the same pixels and nothing else attached."""
    new = Image.frombytes(im.mode, im.size, im.tobytes())
    if im.mode in ("P", "PA") and im.palette is not None:
        mode = im.palette.mode
        new.putpalette(im.getpalette(mode), mode)
    new.info = {}
    return new


def _write_new(folder: str, stem: str, ext: str, data: bytes) -> str:
    """Write to ``stem.clean.ext`` (or ``stem.clean-2.ext``...), never over a file."""
    for k in range(1, 1000):
        name = f"{stem}.clean{ext}" if k == 1 else f"{stem}.clean-{k}{ext}"
        path = os.path.join(folder, name)
        try:
            with open(path, "xb") as fh:
                fh.write(data)
            return path
        except FileExistsError:
            continue
    raise UserError("too many cleaned copies of this file already exist")


def _encode(img: Image.Image, fmt: str, o: dict, orient: int, exif: bytes | None) -> tuple[bytes, Image.Image]:
    img.load()
    icc = img.info.get("icc_profile")
    transparency = img.info.get("transparency")
    dpi = img.info.get("dpi")
    im = img
    if orient in TRANSPOSE:
        im = im.transpose(TRANSPOSE[orient])
    if o["max_side"] and max(im.size) > o["max_side"]:
        if im.mode in ("P", "PA", "1"):
            im = im.convert("RGBA" if transparency is not None or im.mode == "PA" else "RGB")
            transparency = None
        elif im is img:
            im = im.copy()
        im.thumbnail((o["max_side"], o["max_side"]), Image.Resampling.LANCZOS)
    clean = _fresh(im)
    kw = {}
    if icc:
        kw["icc_profile"] = icc
    if exif:
        kw["exif"] = exif
    if dpi:
        try:
            kw["dpi"] = tuple(float(x) for x in dpi)
        except (TypeError, ValueError):
            pass
    buf = io.BytesIO()
    if fmt == "JPEG":
        if clean.mode not in ("RGB", "L", "CMYK"):
            clean = clean.convert("RGB")
        clean.save(buf, "JPEG", quality=o["quality"], optimize=True, **kw)
    elif fmt == "WEBP":
        kw.pop("dpi", None)
        clean.save(buf, "WEBP", quality=o["quality"], method=4, **kw)
    elif fmt == "PNG":
        if transparency is not None and clean.mode in ("P", "L", "RGB"):
            kw["transparency"] = transparency
        clean.save(buf, "PNG", **kw)
    else:  # TIFF
        if transparency is not None:
            pass  # TIFF keeps alpha in the pixels; palette transparency is not carried
        clean.save(buf, "TIFF", compression="tiff_lzw", **kw)
    return buf.getvalue(), clean


def clean_one(path: str, options=None) -> dict:
    """Write a clean copy of one photo and verify it. Never touches the original."""
    o = _options(options)
    p, data = _read(path)
    img = _open(data)
    with img:
        fmt = "JPEG" if img.format == "MPO" else img.format
        ex = img.getexif()
        orient = _orientation(ex)
        date = _date_taken(ex) if o["keep_date"] else None
        exif = _min_exif(date) if date else None
        w, h = img.size
        resize = bool(o["max_side"]) and max(w, h) > o["max_side"]

        method, why, out, damaged = "re-encoded", "", None, False
        if fmt in ("JPEG", "WEBP") and o["lossless"] and orient == 1 and not resize:
            try:
                if fmt == "JPEG":
                    out = _jpeg_strip(data, exif)
                else:
                    out = _webp_strip(data, img.size, "A" in img.mode, exif)
                method, why = "lossless", "metadata removed without re-encoding the picture"
                out_size = (w, h)
            except UserError:
                damaged = True  # odd file structure: fall back to decoding the pixels
        if out is None:
            out, done = _encode(img, fmt, o, orient, exif)
            out_size = done.size
            reasons = ["file structure damaged"] if damaged else []
            if orient != 1:
                reasons.append("turned upright")
            if resize:
                reasons.append(f"resized to {out_size[0]}×{out_size[1]}")
            if fmt in ("PNG", "TIFF"):
                method = "re-saved"
                why = "; ".join(reasons + [f"{fmt} is lossless: the pixels are unchanged"
                                           if not reasons else f"saved as lossless {fmt}"])
            else:
                if not o["lossless"] and not reasons:
                    reasons.append("re-encoding chosen")
                why = "; ".join(reasons) + f"; re-encoded at quality {o['quality']}"

    folder = o["out_dir"] or os.path.dirname(p)
    stem, ext = os.path.splitext(os.path.basename(p))
    ext = OUT_EXT.get(ext.lower(), ext.lower())
    target = _write_new(folder, stem, ext, out)
    check = verify(target, o["keep_date"])
    return {"path": p, "name": os.path.basename(p), "out_path": target, "out_name": os.path.basename(target),
            "before": len(data), "after": len(out), "before_text": _human(len(data)), "after_text": _human(len(out)),
            "width": out_size[0], "height": out_size[1], "method": method, "why": why,
            "kept_date": date if o["keep_date"] else None, "verify": check}


def clean(paths, options=None) -> dict:
    """clean_one() for many files; one failure does not stop the rest."""
    e = expand(paths)
    results = []
    for p in e["files"]:
        try:
            results.append(clean_one(p, options))
        except UserError as exc:
            results.append({"path": p, "name": os.path.basename(p), "error": str(exc)})
    ok = sum(1 for r in results if "error" not in r and r["verify"]["ok"])
    return {"results": results, "ok": ok, "failed": len(results) - ok, "skipped": e["skipped"]}


# -- checking a file ---------------------------------------------------------

def verify(path: str, keep_date: bool = False) -> dict:
    """Re-read a file and list any metadata left in it (empty list = clean)."""
    p, data = _read(path)
    problems = []
    img = _open(data)
    with img:
        fmt = "JPEG" if img.format == "MPO" else img.format
        ex = img.getexif()
        sub = ex.get_ifd(0x8769)
        gps = ex.get_ifd(0x8825)
        has_location = bool(gps) or 0x8825 in ex
        if has_location:
            problems.append("GPS location")
        if fmt == "TIFF":
            left = [t for t in ex if t not in _STRUCTURAL]
        else:
            left = [t for t in ex if not (keep_date and t == 0x8769)]
        left_sub = [t for t in sub if not (keep_date and t == 0x9003)]
        if left or left_sub:
            problems.append(f"{len(left) + len(left_sub)} EXIF tag(s)")
        if _has_thumbnail(img.info.get("exif")):
            problems.append("embedded thumbnail")
        if img.info.get("xmp"):
            problems.append("XMP")
        if img.info.get("comment"):
            problems.append("comment")
        if fmt == "PNG" and getattr(img, "text", None):
            problems.append("PNG text")
        if fmt == "TIFF":
            tags = getattr(img, "tag_v2", {})
            for tag, label in ((700, "XMP"), (33723, "IPTC"), (34377, "Photoshop data")):
                if tag in tags and label not in problems:
                    problems.append(label)
        if fmt == "JPEG":
            segs, eoi = _jpeg_segments(data)
            for m, s, e in segs:
                kind = _jpeg_app_label(m, _payload(data, (m, s, e)))
                if kind == "exif" and keep_date:
                    continue
                if kind:
                    label = {"exif": "EXIF", "xmp": "XMP", "iptc": "IPTC", "photoshop": "Photoshop data",
                             "comment": "comment", "mpf": "multi-picture data", "thumbnail": "thumbnail"}.get(kind, "application data")
                    if label not in problems:
                        problems.append(label)
            if data[eoi:].strip(b"\x00\xff\r\n"):
                problems.append("data after the picture")
        if fmt == "WEBP":
            for f, _ in _webp_chunks(data):
                if f == b"XMP " and "XMP" not in problems:
                    problems.append("XMP")
                elif f == b"EXIF" and not keep_date and "EXIF" not in problems:
                    problems.append("EXIF")
        size = img.size
    return {"ok": not problems, "has_location": has_location, "problems": problems,
            "width": size[0], "height": size[1]}


# -- dispatch ----------------------------------------------------------------

def formats() -> dict:
    return {
        "supported": ["JPEG", "PNG", "WebP", "TIFF"],
        "extensions": sorted(EXTENSIONS),
        "not_supported": "HEIC/HEIF, AVIF, GIF, camera RAW and video are not handled.",
        "max_files": MAX_FILES,
    }


def versions() -> dict:
    import PIL
    from . import __version__
    return {"baresnap": __version__, "pillow": PIL.__version__}


class Api:
    """One object per window."""

    def __init__(self) -> None:
        self._table = {
            "expand": expand,
            "inspect": inspect,
            "scan": scan,
            "clean_one": clean_one,
            "clean": clean,
            "verify": verify,
            "formats": formats,
            "versions": versions,
        }

    def dispatch(self, name: str, args) -> dict:
        """Run one call; errors come back as ``{"error": message}``."""
        fn = self._table.get(name)
        if fn is None:
            return {"error": f"unknown call {name!r}"}
        if not isinstance(args, list):
            return {"error": "arguments must be a list"}
        try:
            return {"result": fn(*args)}
        except UserError as exc:
            return {"error": str(exc)}
        except TypeError as exc:
            return {"error": f"bad arguments for {name}: {exc}"}
        except OSError as exc:
            return {"error": f"could not read or write the file: {exc.strerror or exc}"}
        except Exception as exc:  # a library bug must not close the window
            return {"error": f"{type(exc).__name__}: {exc}"}

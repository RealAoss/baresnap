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
* HEIC/HEIF (iPhone): decoded with libheif and libde265 (through ``pi-heif``,
  which has no encoder) and always saved as a new JPEG at the chosen
  quality, upright. baresnap never writes HEIC.
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import struct
import urllib.error
import urllib.request
import webbrowser

from PIL import Image

from . import __version__

# -- HEIC support (optional) ---------------------------------------------------
# pi-heif is the decode-only build of pillow-heif: its wheels carry libheif and
# libde265 (both LGPL) and no HEVC encoder, so no GPL code (x265) is involved.
try:
    import pi_heif

    pi_heif.register_heif_opener(thumbnails=True, depth_images=True, aux_images=True)
    HEIC = True
except Exception:  # not installed, or its native libraries cannot load here
    pi_heif = None
    HEIC = False

# -- limits and formats ------------------------------------------------------

MAX_FILES = 1000
MAX_FILE_BYTES = 300 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 250_000_000  # larger images are refused (decompression bombs)

HEIC_EXT = (".heic", ".heif", ".hif")
EXTENSIONS = {".jpg": "JPEG", ".jpeg": "JPEG", ".jpe": "JPEG", ".jfif": "JPEG",
              ".png": "PNG", ".webp": "WEBP", ".tif": "TIFF", ".tiff": "TIFF",
              **({e: "HEIF" for e in HEIC_EXT} if HEIC else {})}
OUT_EXT = {".jpe": ".jpg", ".jfif": ".jpg", ".tiff": ".tiff", **{e: ".jpg" for e in HEIC_EXT}}
FORMATS_TEXT = "JPEG, PNG, WebP, TIFF or HEIC" if HEIC else "JPEG, PNG, WebP or TIFF"

UNSUPPORTED = {
    **({} if HEIC else {e: "heic" for e in HEIC_EXT}),
    ".avif": "avif",
    ".gif": "gif",
    **{e: "raw" for e in (".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf", ".srw", ".pef", ".raw")},
    **{e: "video" for e in (".mp4", ".mov", ".m4v", ".avi", ".mkv", ".3gp", ".webm")},
}

QUALITY_DEFAULT = 90

REPO = "RealAoss/baresnap"
RELEASES_API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
_RELEASE_URL = re.compile(r"https://github\.com/RealAoss/baresnap/releases(/[A-Za-z0-9._\-/]*)?")

# Messages for the person, by stable code. The window translates the codes;
# the English text is the fallback (and what the browser API returns).
ERRORS = {
    "heic": ("HEIC/HEIF photos are not supported in this copy of baresnap. On an iPhone, share the photo "
             "as JPEG (or set Settings > Camera > Formats > Most Compatible) and clean that copy."),
    "heic_decode": "this HEIC photo could not be decoded",
    "avif": "AVIF is not supported yet",
    "gif": "GIF is not supported",
    "raw": "camera RAW files are not supported: export a JPEG from your photo app first",
    "video": "videos are not supported: baresnap handles still photos only",
    "no_file": "no file given",
    "not_found": "file not found: {name}",
    "too_large_file": "the file is larger than {mb} MB",
    "too_many_pixels": "the picture is too large (more than 250 megapixels)",
    "not_photo": "this is not a photo baresnap can read ({formats})",
    "format": "{fmt} files are not supported ({formats} only)",
    "animated": "animated images are not supported",
    "multipage": "multi-page TIFF files are not supported",
    "not_jpeg": "not a JPEG file",
    "jpeg_marker": "the JPEG file is damaged (bad marker)",
    "jpeg_length": "the JPEG file is damaged (bad segment length)",
    "jpeg_cut": "the JPEG file is cut short (no end marker)",
    "not_webp": "not a WebP file",
    "webp_damaged": "the WebP file is damaged",
    "paths_type": "expected a list of paths",
    "folder_unreadable": "cannot open the folder: {err}",
    "too_many_files": "at most {n} photos at a time",
    "wrong_type": "not a {formats} file",
    "missing": "not found",
    "numbers": "quality and size must be numbers",
    "quality_range": "quality must be between 30 and 100",
    "side_range": "the long side must be between 64 and 20000 pixels",
    "no_out_dir": "the output folder does not exist",
    "too_many_copies": "too many cleaned copies of this file already exist",
    "bad_url": "only the baresnap release page on GitHub can be opened",
    "unknown_call": "unknown call {name}",
    "args_type": "arguments must be a list",
    "bad_args": "bad arguments for {name}: {err}",
    "io": "could not read or write the file: {err}",
    "internal": "{err}",
}


class UserError(ValueError):
    """A message meant for the person using the app, with a stable code."""

    def __init__(self, code: str, **params) -> None:
        self.code, self.params = code, {k: str(v) for k, v in params.items()}
        super().__init__(ERRORS[code].format(**self.params))


def _skip(name: str, code: str, **params) -> dict:
    """One skipped file for the list: English reason plus code and params."""
    p = {k: str(v) for k, v in params.items()}
    return {"name": name, "reason": ERRORS[code].format(**p), "code": code, "params": p}


def _skip_exc(name: str, exc: UserError) -> dict:
    return {"name": name, "reason": str(exc), "code": exc.code, "params": exc.params}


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
        raise UserError("not_jpeg")
    segs = [(0xD8, 0, 2)]
    i, n = 2, len(data)
    while i < n:
        if data[i] != 0xFF:
            raise UserError("jpeg_marker")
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
            raise UserError("jpeg_length")
        if m == 0xDA:  # start of scan: entropy-coded data runs to the next real marker
            j = end
            while True:
                j = data.find(b"\xff", j)
                if j < 0 or j + 1 >= n:
                    raise UserError("jpeg_cut")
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
    raise UserError("jpeg_cut")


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
        raise UserError("not_webp")
    chunks, i, n = [], 12, len(data)
    while i + 8 <= n:
        fourcc = data[i:i + 4]
        size = int.from_bytes(data[i + 4:i + 8], "little")
        payload = data[i + 8:i + 8 + size]
        if len(payload) < size:
            raise UserError("webp_damaged")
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
        if isinstance(v, (int, float)) or not isinstance(v, (tuple, list)):
            val = float(v)  # a single number, such as an IFDRational altitude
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
        raise UserError("no_file")
    p = os.path.abspath(os.path.expanduser(path.strip().strip('"')))
    ext = os.path.splitext(p)[1].lower()
    if ext in UNSUPPORTED:
        raise UserError(UNSUPPORTED[ext])
    if not os.path.isfile(p):
        raise UserError("not_found", name=os.path.basename(p) or p)
    size = os.path.getsize(p)
    if size > MAX_FILE_BYTES:
        raise UserError("too_large_file", mb=MAX_FILE_BYTES // (1024 * 1024))
    with open(p, "rb") as fh:
        return p, fh.read()


_HEIF_BRANDS = (b"ftypheic", b"ftypheix", b"ftypheim", b"ftypheis", b"ftyphevc", b"ftyphevx",
                b"ftypmif1", b"ftypmsf1")


def _fmt(img: Image.Image) -> str:
    return "JPEG" if img.format == "MPO" else img.format


def _open(data: bytes) -> Image.Image:
    try:
        img = Image.open(io.BytesIO(data))
    except Image.DecompressionBombError:
        raise UserError("too_many_pixels") from None
    except Exception:
        if data[4:12] in _HEIF_BRANDS:
            raise UserError("heic_decode" if HEIC else "heic") from None
        raise UserError("not_photo", formats=FORMATS_TEXT) from None
    fmt = _fmt(img)
    if fmt not in ("JPEG", "PNG", "WEBP", "TIFF", "HEIF"):
        img.close()
        raise UserError("format", fmt=img.format or "this", formats=FORMATS_TEXT)
    if fmt in ("WEBP", "PNG") and getattr(img, "is_animated", False):
        raise UserError("animated")
    if fmt == "TIFF" and getattr(img, "n_frames", 1) > 1:
        raise UserError("multipage")
    return img


def _item(k: str, text: str, **params) -> dict:
    return {"k": k, "text": text, **{a: str(b) for a, b in params.items()}}


def _metadata(img: Image.Image, data: bytes) -> dict:
    """Everything personal or identifying that baresnap can see in a file.

    ``author`` and ``extras`` are English sentences; ``author_items`` and
    ``extra_items`` say the same with a stable key ``k`` (for translation).
    """
    fmt = _fmt(img)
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

    author = []  # (key, English label, value)
    for tag, key in ((0x013B, "artist"), (0x9C9D, "author")):
        v = _xp(ex.get(tag)) if tag >= 0x9C9B else _text(ex.get(tag))
        if v:
            author.append((key, key, v))
    owner = _text(sub.get(0xA430)) or _text(ex.get(0xA430))
    if owner:
        author.append(("owner", "owner", owner))
    if _text(ex.get(0x8298)):
        author.append(("copyright", "copyright", _text(ex.get(0x8298))))
    for tag, key in ((0x010E, "description"), (0x9C9B, "title"), (0x9C9C, "comment"),
                     (0x9C9E, "keywords"), (0x9C9F, "subject")):
        v = _xp(ex.get(tag)) if tag >= 0x9C9B else _text(ex.get(tag))
        if v:
            author.append((key, key, v))
    if _text(sub.get(0x9286)):
        author.append(("comment", "comment", _text(sub.get(0x9286))))
    if _text(sub.get(0xA420)):
        author.append(("image_id", "image ID", _text(sub.get(0xA420))))
    if out["serial"]:
        author.append(("serial", "camera serial number", out["serial"]))
    com = img.info.get("comment")
    if com:
        author.append(("file_comment", "file comment", _text(com)))

    extras = []  # items from _item()
    if 0x927C in sub:
        extras.append(_item("maker_notes", "maker notes (camera-specific data, may include serial numbers)"))
    other = [t for t in ex if t not in _STRUCTURAL and t not in _IDENTITY_IFD0]
    other += [t for t in sub if t not in _IDENTITY_EXIF]
    if other:
        extras.append(_item("camera_settings", f"camera settings ({len(other)} EXIF tags: exposure, lens, flash...)",
                            n=len(other)))

    raw_exif = img.info.get("exif")
    xmp = img.info.get("xmp")
    if fmt == "JPEG":
        try:
            segs, eoi = _jpeg_segments(data)
        except UserError:
            segs, eoi = [], len(data)
            extras.append(_item("damaged", "the file structure is damaged, so not every block could be checked"))
        kinds = [_jpeg_app_label(m, _payload(data, (m, s, e))) for m, s, e in segs]
        if "xmp" in kinds and not xmp:
            xmp = b"".join(_payload(data, seg) for seg, k in zip(segs, kinds) if k == "xmp")
        if "thumbnail" in kinds:
            out["thumbnail"] = True
        out["iptc"] = "iptc" in kinds
        if "photoshop" in kinds:
            extras.append(_item("photoshop", "Photoshop data block"))
        if "mpf" in kinds:
            extras.append(_item("mpf", "multi-picture data (extra images such as previews or depth maps)"))
        n_app = kinds.count("app")
        if n_app:
            extras.append(_item("app_blocks", f"{n_app} other application data block{'s' if n_app > 1 else ''}", n=n_app))
        tail = data[eoi:]
        if tail.strip(b"\x00\xff\r\n"):
            extras.append(_item("trailer", f"{_human(len(tail))} of extra data after the picture",
                                size=_human(len(tail))))
    elif fmt == "PNG":
        text = dict(getattr(img, "text", {}) or {})
        x = text.pop("XML:com.adobe.xmp", None)
        xmp = xmp or x
        for k, v in text.items():
            author.append(("png_text", f"text '{k}'", _clip(_text(v), 60)))
    elif fmt == "WEBP":
        names = [f for f, _ in _webp_chunks(data)]
        if b"XMP " in names and not xmp:
            xmp = dict(_webp_chunks(data)).get(b"XMP ")
        unknown = [f for f in names if f not in (b"VP8X", b"ICCP", b"ALPH", b"VP8 ", b"VP8L", b"EXIF", b"XMP ",
                                                  b"ANIM", b"ANMF")]
        if unknown:
            extras.append(_item("chunks", f"{len(unknown)} other data chunk{'s' if len(unknown) > 1 else ''}",
                                n=len(unknown)))
    elif fmt == "TIFF":
        tags = getattr(img, "tag_v2", {})
        xmp = xmp or tags.get(700)
        out["iptc"] = 33723 in tags
        if 34377 in tags:
            extras.append(_item("photoshop", "Photoshop data block"))
        raw_exif = None
    elif fmt == "HEIF":
        # Everything besides the main picture is left behind when it is saved as JPEG.
        if img.info.get("thumbnails"):
            out["thumbnail"] = True
        if img.info.get("depth_images"):
            extras.append(_item("depth", "depth map (from portrait mode)"))
        n_aux = sum(len(v) if isinstance(v, (list, tuple)) else 1 for v in (img.info.get("aux") or {}).values())
        if n_aux:
            extras.append(_item("aux", f"{n_aux} auxiliary image{'s' if n_aux > 1 else ''} (such as an HDR gain map)",
                                n=n_aux))
        n_meta = len(img.info.get("metadata") or [])
        if n_meta:
            extras.append(_item("heif_meta", f"{n_meta} other metadata block{'s' if n_meta > 1 else ''}", n=n_meta))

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
        extras.append(_item("iptc", "IPTC block (captions, names, places, copyright)"))
    if out["orientation"] != 1:
        extras.append(_item("rotation", f"rotation flag: {ORIENTATION_TEXT[out['orientation']]}",
                            o=out["orientation"]))
    out["author"] = [_clip(f"{label}: {v}") for _, label, v in author]
    out["author_items"] = [{"k": k, "label": label, "v": _clip(v)} for k, label, v in author]
    out["extras"] = [e["text"] for e in extras]
    out["extra_items"] = extras
    out["camera"] = _clip(out["camera"])
    out["software"] = _clip(out["software"])
    out["has_location"] = bool(out["location"] or out["gps_tags"])
    out["clean"] = not (out["has_location"] or out["camera"] or out["date"] or out["software"] or author
                        or out["thumbnail"] or out["xmp"] or out["iptc"]
                        or [e for e in extras if e["k"] != "rotation"])
    return out


def inspect(path: str) -> dict:
    """Size, dimensions and the hidden data of one photo."""
    p, data = _read(path)
    img = _open(data)
    with img:
        w, h = img.size  # a HEIC is already upright here (libheif applies its rotation)
        meta = _metadata(img, data)
        icc = bool(img.info.get("icc_profile"))
        fmt = _fmt(img)
    if meta["orientation"] in (5, 6, 7, 8):
        w, h = h, w
    return {"path": p, "name": os.path.basename(p), "folder": os.path.dirname(p),
            "format": "HEIC" if fmt == "HEIF" else fmt,
            "size": len(data), "size_text": _human(len(data)), "width": w, "height": h,
            "icc": icc, "as_jpeg": fmt == "HEIF", **meta}


# -- choosing files ----------------------------------------------------------

def expand(paths) -> dict:
    """Turn picked files and folders into a list of photo paths.

    A folder contributes the supported photos directly inside it (not in
    subfolders), skipping earlier ``.clean.`` copies.
    """
    if isinstance(paths, str):
        paths = [paths]
    if not isinstance(paths, list):
        raise UserError("paths_type")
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
                skipped.append(_skip(os.path.basename(p), "folder_unreadable", err=exc.strerror or exc))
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
                    skipped.append(_skip(name, UNSUPPORTED[ext]))
        elif os.path.isfile(p):
            ext = os.path.splitext(p)[1].lower()
            if ext in UNSUPPORTED:
                skipped.append(_skip(os.path.basename(p), UNSUPPORTED[ext]))
            elif ext in EXTENSIONS:
                add(p)
            else:
                skipped.append(_skip(os.path.basename(p), "wrong_type", formats=FORMATS_TEXT))
        else:
            skipped.append(_skip(os.path.basename(p) or p, "missing"))
        if len(files) > MAX_FILES:
            raise UserError("too_many_files", n=MAX_FILES)
    return {"files": files, "skipped": skipped}


def scan(paths) -> dict:
    """expand() and inspect() in one call (fine for a handful of photos)."""
    e = expand(paths)
    infos, skipped = [], list(e["skipped"])
    for p in e["files"]:
        try:
            infos.append(inspect(p))
        except UserError as exc:
            skipped.append(_skip_exc(os.path.basename(p), exc))
    return {"files": infos, "skipped": skipped}


# -- cleaning ----------------------------------------------------------------

def _options(options) -> dict:
    o = dict(options or {})
    try:
        quality = int(o.get("quality") or QUALITY_DEFAULT)
        max_side = int(o.get("max_side") or 0)
    except (TypeError, ValueError):
        raise UserError("numbers") from None
    if not 30 <= quality <= 100:
        raise UserError("quality_range")
    if max_side and not 64 <= max_side <= 20000:
        raise UserError("side_range")
    out_dir = o.get("out_dir") or None
    if out_dir:
        out_dir = os.path.abspath(os.path.expanduser(str(out_dir).strip().strip('"')))
        if not os.path.isdir(out_dir):
            raise UserError("no_out_dir")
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
    raise UserError("too_many_copies")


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
    """Write a clean copy of one photo and verify it. Never touches the original.

    ``why`` is an English sentence; ``why_items`` says the same as keys
    (``k``) with their numbers, for translation.
    """
    o = _options(options)
    p, data = _read(path)
    img = _open(data)
    with img:
        fmt = _fmt(img)
        ex = img.getexif()
        orient = _orientation(ex)  # always 1 for HEIC: libheif has already turned it
        date = _date_taken(ex) if o["keep_date"] else None
        exif = _min_exif(date) if date else None
        w, h = img.size
        resize = bool(o["max_side"]) and max(w, h) > o["max_side"]

        method, why, out, damaged = "re-encoded", [], None, False
        if fmt in ("JPEG", "WEBP") and o["lossless"] and orient == 1 and not resize:
            try:
                if fmt == "JPEG":
                    out = _jpeg_strip(data, exif)
                else:
                    out = _webp_strip(data, img.size, "A" in img.mode, exif)
                method = "lossless"
                why = [_item("lossless", "metadata removed without re-encoding the picture")]
                out_size = (w, h)
            except UserError:
                damaged = True  # odd file structure: fall back to decoding the pixels
        if out is None:
            if fmt == "HEIF":
                try:
                    img.load()
                except Exception:
                    raise UserError("heic_decode") from None
            out_fmt = "JPEG" if fmt == "HEIF" else fmt
            out, done = _encode(img, out_fmt, o, orient, exif)
            out_size = done.size
            if damaged:
                why.append(_item("damaged", "file structure damaged"))
            if orient != 1:
                why.append(_item("upright", "turned upright"))
            if resize:
                why.append(_item("resized", f"resized to {out_size[0]}×{out_size[1]}", w=out_size[0], h=out_size[1]))
            if fmt == "HEIF":
                method = "converted"
                why.append(_item("heic_jpeg", f"HEIC saved as JPEG at quality {o['quality']}", q=o["quality"]))
            elif fmt in ("PNG", "TIFF"):
                method = "re-saved"
                why.append(_item("lossless_fmt", f"{fmt} is lossless: the pixels are unchanged", fmt=fmt)
                           if not why else _item("saved_lossless", f"saved as lossless {fmt}", fmt=fmt))
            else:
                if not o["lossless"] and not why:
                    why.append(_item("chosen", "re-encoding chosen"))
                why.append(_item("quality", f"re-encoded at quality {o['quality']}", q=o["quality"]))

    folder = o["out_dir"] or os.path.dirname(p)
    stem, ext = os.path.splitext(os.path.basename(p))
    ext = OUT_EXT.get(ext.lower(), ext.lower())
    target = _write_new(folder, stem, ext, out)
    check = verify(target, o["keep_date"])
    return {"path": p, "name": os.path.basename(p), "out_path": target, "out_name": os.path.basename(target),
            "before": len(data), "after": len(out), "before_text": _human(len(data)), "after_text": _human(len(out)),
            "width": out_size[0], "height": out_size[1], "method": method,
            "why": "; ".join(x["text"] for x in why), "why_items": why,
            "kept_date": date if o["keep_date"] else None, "verify": check}


def clean(paths, options=None) -> dict:
    """clean_one() for many files; one failure does not stop the rest."""
    e = expand(paths)
    results = []
    for p in e["files"]:
        try:
            results.append(clean_one(p, options))
        except UserError as exc:
            results.append({"path": p, "name": os.path.basename(p), "error": str(exc),
                            "code": exc.code, "params": exc.params})
    ok = sum(1 for r in results if "error" not in r and r["verify"]["ok"])
    return {"results": results, "ok": ok, "failed": len(results) - ok, "skipped": e["skipped"]}


# -- checking a file ---------------------------------------------------------

_PROBLEM_TEXT = {"gps": "GPS location", "exif_tags": "{n} EXIF tag(s)", "thumbnail": "embedded thumbnail",
                 "xmp": "XMP", "comment": "comment", "png_text": "PNG text", "iptc": "IPTC",
                 "photoshop": "Photoshop data", "exif": "EXIF", "mpf": "multi-picture data",
                 "app": "application data", "trailer": "data after the picture"}


def verify(path: str, keep_date: bool = False) -> dict:
    """Re-read a file and list any metadata left in it (empty list = clean).

    ``problems`` are English labels; ``problem_items`` the same as keys.
    """
    p, data = _read(path)
    found: list[dict] = []

    def add(k, **params):
        if not any(x["k"] == k for x in found):
            found.append(_item(k, _PROBLEM_TEXT[k].format(**params), **params))

    img = _open(data)
    with img:
        fmt = _fmt(img)
        ex = img.getexif()
        sub = ex.get_ifd(0x8769)
        gps = ex.get_ifd(0x8825)
        has_location = bool(gps) or 0x8825 in ex
        if has_location:
            add("gps")
        if fmt == "TIFF":
            left = [t for t in ex if t not in _STRUCTURAL]
        else:
            left = [t for t in ex if not (keep_date and t == 0x8769)]
        left_sub = [t for t in sub if not (keep_date and t == 0x9003)]
        if left or left_sub:
            add("exif_tags", n=len(left) + len(left_sub))
        if _has_thumbnail(img.info.get("exif")):
            add("thumbnail")
        if img.info.get("xmp"):
            add("xmp")
        if img.info.get("comment"):
            add("comment")
        if fmt == "PNG" and getattr(img, "text", None):
            add("png_text")
        if fmt == "TIFF":
            tags = getattr(img, "tag_v2", {})
            for tag, k in ((700, "xmp"), (33723, "iptc"), (34377, "photoshop")):
                if tag in tags:
                    add(k)
        if fmt == "JPEG":
            segs, eoi = _jpeg_segments(data)
            for m, s, e in segs:
                kind = _jpeg_app_label(m, _payload(data, (m, s, e)))
                if kind == "exif" and keep_date:
                    continue
                if kind:
                    add({"exif": "exif", "xmp": "xmp", "iptc": "iptc", "photoshop": "photoshop", "comment": "comment",
                         "mpf": "mpf", "thumbnail": "thumbnail"}.get(kind, "app"))
            if data[eoi:].strip(b"\x00\xff\r\n"):
                add("trailer")
        if fmt == "WEBP":
            for f, _ in _webp_chunks(data):
                if f == b"XMP ":
                    add("xmp")
                elif f == b"EXIF" and not keep_date:
                    add("exif")
        if fmt == "HEIF" and (img.info.get("thumbnails") or img.info.get("depth_images") or img.info.get("aux")):
            add("app")
        size = img.size
    return {"ok": not found, "has_location": has_location, "problems": [x["text"] for x in found],
            "problem_items": found, "width": size[0], "height": size[1]}


# -- update check --------------------------------------------------------------

def _version_tuple(text) -> tuple[int, ...] | None:
    """(0, 2, 0) from "v0.2.0" or "0.2.0"; None when it is not a version."""
    m = re.fullmatch(r"\s*v?(\d+(?:\.\d+){0,3})(?:[-+.][0-9A-Za-z.\-+]*)?\s*", str(text or ""))
    if not m:
        return None
    parts = [int(x) for x in m.group(1).split(".")]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def check_update() -> dict:
    """Ask GitHub for the latest release. Runs only when the person clicks.

    Never raises: problems come back as ``{"status": "error", "reason": ...}``
    with reason ``offline``, ``rate_limited``, ``no_release`` or ``bad_response``.
    """
    current = __version__
    out = {"current": current, "url": RELEASES_PAGE + "/latest"}
    req = urllib.request.Request(RELEASES_API, headers={
        "User-Agent": f"baresnap/{current}", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            raw = res.read(1_000_000)
    except urllib.error.HTTPError as exc:
        exc.close()
        reason = {403: "rate_limited", 429: "rate_limited", 404: "no_release"}.get(exc.code, "bad_response")
        return {**out, "status": "error", "reason": reason}
    except Exception:  # URLError, timeout, no network, proxy trouble ...
        return {**out, "status": "error", "reason": "offline"}
    try:
        data = json.loads(raw.decode("utf-8"))
        tag = str(data["tag_name"]).strip()
    except (ValueError, KeyError, TypeError, AttributeError):
        return {**out, "status": "error", "reason": "bad_response"}
    latest = _version_tuple(tag)
    if latest is None:
        return {**out, "status": "error", "reason": "bad_response"}
    url = data.get("html_url")
    if isinstance(url, str) and _RELEASE_URL.fullmatch(url):
        out["url"] = url
    newer = latest > (_version_tuple(current) or (0, 0, 0))
    return {**out, "status": "newer" if newer else "current", "latest": tag[1:] if tag[:1] in "vV" else tag}


def open_release(url) -> dict:
    """Open a baresnap release page in the default browser; nothing else."""
    url = str(url or "")
    if not _RELEASE_URL.fullmatch(url):
        raise UserError("bad_url")
    webbrowser.open(url)
    return {"opened": url}


# -- dispatch ----------------------------------------------------------------

def formats() -> dict:
    return {
        "supported": ["JPEG", "PNG", "WebP", "TIFF"] + (["HEIC"] if HEIC else []),
        "extensions": sorted(EXTENSIONS),
        "heic": HEIC,
        "not_supported": ("AVIF, GIF, camera RAW and video are not handled." if HEIC
                          else "HEIC/HEIF, AVIF, GIF, camera RAW and video are not handled."),
        "max_files": MAX_FILES,
    }


def versions() -> dict:
    import PIL
    out = {"baresnap": __version__, "pillow": PIL.__version__, "heic": HEIC}
    if HEIC:
        try:
            info = pi_heif.libheif_info()
            out["libheif"] = info.get("libheif", "")
            out["decoders"] = sorted((info.get("decoders") or {}).values())
            out["encoders"] = sorted((info.get("encoders") or {}).values())
        except Exception:
            pass
    return out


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
            "check_update": check_update,
            "open_release": open_release,
        }

    def dispatch(self, name: str, args) -> dict:
        """Run one call; errors come back as ``{"error": message, "code": ..., "params": {...}}``."""
        try:
            fn = self._table.get(name)
            if fn is None:
                raise UserError("unknown_call", name=repr(name))
            if not isinstance(args, list):
                raise UserError("args_type")
            try:
                return {"result": fn(*args)}
            except TypeError as exc:
                raise UserError("bad_args", name=name, err=exc) from None
            except OSError as exc:
                raise UserError("io", err=exc.strerror or exc) from None
        except UserError as exc:
            return {"error": str(exc), "code": exc.code, "params": exc.params}
        except Exception as exc:  # a library bug must not close the window
            err = f"{type(exc).__name__}: {exc}"
            return {"error": err, "code": "internal", "params": {"err": err}}

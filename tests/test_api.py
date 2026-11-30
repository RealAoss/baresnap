import hashlib
import io
import json
import os
import shutil
import struct
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from PIL import Image, ImageCms, PngImagePlugin  # noqa: E402

from baresnap import api  # noqa: E402
from baresnap.app import make_server  # noqa: E402

# A made-up place: 51.5007 N, 0.1246 W
GPS = {1: "N", 2: (51.0, 30.0, 2.52), 3: "W", 4: (0.0, 7.0, 28.56), 6: 12.0}


def exif_bytes(orientation=1, gps=True, date="2024:05:06 07:08:09"):
    e = Image.Exif()
    e[0x010F] = "Canon"
    e[0x0110] = "Canon EOS 5D Mark IV"
    e[0x0131] = "Example Editor 2.1"
    e[0x013B] = "Jane Example"
    e[0x8298] = "(c) Jane Example"
    e[0x0112] = orientation
    sub = e.get_ifd(0x8769)
    sub[0x9003] = date
    sub[0xA431] = "0123456789"
    sub[0x829A] = 0.01  # exposure time: an ordinary camera setting
    if gps:
        g = e.get_ifd(0x8825)
        g.update(GPS)
    return e.tobytes()


def halves(size=(40, 20)):
    """Left half red, right half blue: shows which way a picture was turned."""
    im = Image.new("RGB", size, (255, 0, 0))
    im.paste((0, 0, 255), (size[0] // 2, 0, size[0], size[1]))
    return im


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def write(path, data):
    with open(path, "wb") as fh:
        fh.write(data)


def add_jpeg_segments(data: bytes, extra: bytes, trailer: bytes = b"") -> bytes:
    """Insert raw segments right after SOI and append bytes after EOI."""
    return data[:2] + extra + data[2:] + trailer


def seg(marker: int, payload: bytes) -> bytes:
    return bytes([0xFF, marker]) + (len(payload) + 2).to_bytes(2, "big") + payload


def exif_with_thumbnail() -> bytes:
    """Hand-made little-endian EXIF: IFD0 with Make, IFD1 pointing to a JPEG thumbnail."""
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "green").save(buf, "JPEG")
    thumb = buf.getvalue()
    ifd0 = 8
    ifd1 = ifd0 + 2 + 12 + 4
    thumb_at = ifd1 + 2 + 2 * 12 + 4
    tiff = b"II*\x00" + struct.pack("<I", ifd0)
    tiff += struct.pack("<H", 1) + struct.pack("<HHI4s", 0x010F, 2, 2, b"X\x00\x00\x00") + struct.pack("<I", ifd1)
    tiff += struct.pack("<H", 2)
    tiff += struct.pack("<HHII", 0x0201, 4, 1, thumb_at) + struct.pack("<HHII", 0x0202, 4, 1, len(thumb))
    tiff += struct.pack("<I", 0) + thumb
    return b"Exif\x00\x00" + tiff


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="baresnap test ")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def jpeg(self, name="photo.jpg", orientation=1, size=(40, 20), gps=True, **kw):
        path = os.path.join(self.dir, name)
        halves(size).save(path, "JPEG", quality=95, exif=exif_bytes(orientation, gps), **kw)
        return path


class InspectTests(Base):
    def test_reads_gps_camera_date_and_more(self):
        p = self.jpeg(orientation=6)
        r = api.inspect(p)
        self.assertTrue(r["has_location"])
        self.assertEqual((r["location"]["lat"], r["location"]["lon"]), (51.501, -0.125))
        self.assertEqual(r["location"]["text"], "51.501, -0.125")
        self.assertEqual(r["camera"], "Canon EOS 5D Mark IV")
        self.assertEqual(r["date"], "2024:05:06 07:08:09")
        self.assertEqual(r["software"], "Example Editor 2.1")
        joined = " | ".join(r["author"])
        self.assertIn("Jane Example", joined)
        self.assertIn("copyright", joined)
        self.assertIn("0123456789", joined)
        self.assertEqual(r["orientation"], 6)
        self.assertEqual((r["width"], r["height"]), (20, 40))  # as it will look upright
        self.assertFalse(r["clean"])

    def test_png_text_chunks(self):
        p = os.path.join(self.dir, "shot.png")
        info = PngImagePlugin.PngInfo()
        info.add_text("Author", "Jane Example")
        info.add_text("Comment", "at home")
        info.add_itxt("Description", "مرحبا")
        halves().save(p, "PNG", pnginfo=info, exif=exif_bytes())
        r = api.inspect(p)
        joined = " | ".join(r["author"])
        self.assertIn("'Author'", joined)
        self.assertIn("at home", joined)
        self.assertIn("مرحبا", joined)
        self.assertTrue(r["has_location"])

    def test_xmp_iptc_comment_thumbnail_and_trailer(self):
        p = self.jpeg(gps=False)
        with open(p, "rb") as fh:
            data = fh.read()
        xmp = (b'http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta><rdf:Description dc:creator="Jane" '
               b'exif:GPSLatitude="48,51.5N" exif:GPSLongitude="2,21.0E"/></x:xmpmeta>')
        extra = (seg(0xE1, exif_with_thumbnail()) + seg(0xE1, xmp)
                 + seg(0xED, b"Photoshop 3.0\x008BIM\x04\x04\x00\x00\x00\x00\x00\x05\x1c\x02x\x00\x01A")
                 + seg(0xFE, b"secret comment"))
        with open(p, "wb") as fh:
            fh.write(add_jpeg_segments(data, extra, trailer=b"TRAILER-DATA" * 10))
        r = api.inspect(p)
        self.assertTrue(r["thumbnail"])
        self.assertTrue(r["xmp"])
        self.assertTrue(r["iptc"])
        self.assertIn("creator", r["xmp_fields"])
        self.assertEqual(r["location"]["text"], "48.858, 2.350")
        self.assertTrue(any("secret comment" in a for a in r["author"]))
        self.assertTrue(any("after the picture" in e for e in r["extras"]))
        c = api.clean_one(p)
        self.assertTrue(c["verify"]["ok"], c["verify"])
        self.assertEqual(c["method"], "lossless")
        with open(c["out_path"], "rb") as fh:
            out = fh.read()
        for needle in (b"Jane", b"secret", b"TRAILER", b"Photoshop", b"Exif"):
            self.assertNotIn(needle, out)

    def test_raw_video_and_broken_heic_are_refused(self):
        for name, code in (("IMG_0001.HEIC", "not_photo"), ("a.dng", "raw"), ("clip.mov", "video"), ("b.avif", "avif")):
            p = os.path.join(self.dir, name)
            write(p, b"\x00" * 32)
            with self.assertRaises(api.UserError) as cm:
                api.inspect(p)
            if api.HEIC or code != "not_photo":
                self.assertEqual(cm.exception.code, code)
        r = api.expand([self.dir])
        self.assertEqual([os.path.basename(f) for f in r["files"]], ["IMG_0001.HEIC"] if api.HEIC else [])
        codes = {s["name"]: s["code"] for s in r["skipped"]}
        self.assertEqual((codes["a.dng"], codes["clip.mov"]), ("raw", "video"))
        self.assertIn("RAW", next(s["reason"] for s in r["skipped"] if s["name"] == "a.dng"))

    def test_not_a_photo(self):
        p = os.path.join(self.dir, "fake.jpg")
        write(p, b"hello")
        with self.assertRaises(api.UserError):
            api.inspect(p)


class CleanTests(Base):
    def test_lossless_jpeg_keeps_pixels_and_original(self):
        p = self.jpeg()
        before = sha(p)
        r = api.clean_one(p)
        self.assertEqual(r["out_name"], "photo.clean.jpg")
        self.assertEqual(r["method"], "lossless")
        self.assertTrue(r["verify"]["ok"], r["verify"])
        self.assertFalse(r["verify"]["has_location"])
        self.assertEqual(sha(p), before)
        with Image.open(p) as a, Image.open(r["out_path"]) as b:
            self.assertEqual(a.tobytes(), b.tobytes())
            self.assertEqual(len(b.getexif()), 0)
        self.assertLess(r["after"], r["before"])
        self.assertFalse(api.verify(p)["ok"])
        self.assertTrue(api.verify(p)["has_location"])

    def test_lossless_progressive_and_restart_markers(self):
        for name, kw in (("prog.jpg", {"progressive": True}), ("rst.jpg", {"restart_marker_blocks": 1})):
            p = os.path.join(self.dir, name)
            Image.effect_noise((64, 48), 60).convert("RGB").save(p, "JPEG", exif=exif_bytes(), **kw)
            r = api.clean_one(p)
            self.assertEqual(r["method"], "lossless")
            self.assertTrue(r["verify"]["ok"], r["verify"])
            with Image.open(p) as a, Image.open(r["out_path"]) as b:
                self.assertEqual(a.tobytes(), b.tobytes())

    def test_orientation_is_applied_to_pixels(self):
        p = self.jpeg(orientation=6)
        r = api.clean_one(p)
        self.assertEqual(r["method"], "re-encoded")
        self.assertIn("upright", r["why"])
        self.assertTrue(r["verify"]["ok"], r["verify"])
        with Image.open(r["out_path"]) as im:
            self.assertEqual(im.size, (20, 40))
            self.assertNotIn(0x0112, im.getexif())
            top, bottom = im.convert("RGB").getpixel((10, 5)), im.convert("RGB").getpixel((10, 34))
        # 6 = "turn 90 degrees clockwise to view": the left (red) half ends up on top
        self.assertGreater(top[0], 200)
        self.assertLess(top[2], 60)
        self.assertGreater(bottom[2], 200)

    def test_resize_and_quality(self):
        p = self.jpeg(size=(400, 300))
        r = api.clean_one(p, {"max_side": 100, "quality": 70})
        self.assertEqual((r["width"], r["height"]), (100, 75))
        self.assertIn("quality 70", r["why"])
        with Image.open(r["out_path"]) as im:
            self.assertEqual(im.size, (100, 75))
        small = self.jpeg("small.jpg", size=(50, 40))
        r2 = api.clean_one(small, {"max_side": 100})
        self.assertEqual(r2["method"], "lossless")  # never made larger
        self.assertEqual((r2["width"], r2["height"]), (50, 40))

    def test_lossless_off_reencodes(self):
        r = api.clean_one(self.jpeg(), {"lossless": False, "quality": 80})
        self.assertEqual(r["method"], "re-encoded")
        self.assertTrue(r["verify"]["ok"])

    def test_keep_date_only(self):
        for orientation in (1, 6):  # lossless path and re-encode path
            p = self.jpeg(f"o{orientation}.jpg", orientation=orientation)
            r = api.clean_one(p, {"keep_date": True})
            self.assertTrue(r["verify"]["ok"], r["verify"])
            self.assertEqual(r["kept_date"], "2024:05:06 07:08:09")
            after = api.inspect(r["out_path"])
            self.assertEqual(after["date"], "2024:05:06 07:08:09")
            self.assertFalse(after["has_location"])
            self.assertEqual((after["camera"], after["software"], after["author"]), ("", "", []))
            self.assertFalse(api.verify(r["out_path"])["ok"])  # a date is EXIF when you did not ask for it

    def test_icc_profile_is_kept(self):
        icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        for orientation in (1, 6):
            p = self.jpeg(f"icc{orientation}.jpg", orientation=orientation, icc_profile=icc)
            r = api.clean_one(p)
            with Image.open(r["out_path"]) as im:
                self.assertEqual(im.info.get("icc_profile"), icc)

    def test_png_is_cleaned_without_changing_pixels(self):
        p = os.path.join(self.dir, "shot.png")
        info = PngImagePlugin.PngInfo()
        info.add_text("Author", "Jane Example")
        info.add_text("parameters", "a prompt")
        im = Image.new("RGBA", (30, 20), (10, 20, 30, 128))
        im.save(p, "PNG", pnginfo=info, exif=exif_bytes())
        r = api.clean_one(p)
        self.assertEqual(r["out_name"], "shot.clean.png")
        self.assertTrue(r["verify"]["ok"], r["verify"])
        with Image.open(r["out_path"]) as out:
            self.assertEqual(out.tobytes(), im.tobytes())
            self.assertFalse(getattr(out, "text", {}))

    def test_png_palette_with_transparency(self):
        p = os.path.join(self.dir, "pal.png")
        im = Image.new("P", (16, 16), 1)
        im.putpalette([0, 0, 0, 255, 0, 0] + [0] * 762)
        im.info["transparency"] = 0
        im.save(p, "PNG", transparency=0)
        r = api.clean_one(p)
        with Image.open(r["out_path"]) as out:
            self.assertEqual(out.mode, "P")
            self.assertEqual(out.info.get("transparency"), 0)
            self.assertEqual(out.convert("RGB").getpixel((3, 3)), (255, 0, 0))

    def test_webp_lossless_strip(self):
        p = os.path.join(self.dir, "w.webp")
        halves().save(p, "WEBP", quality=90, exif=exif_bytes(), xmp=b"<x:xmpmeta>Jane</x:xmpmeta>")
        self.assertTrue(api.inspect(p)["has_location"])
        r = api.clean_one(p)
        self.assertEqual(r["method"], "lossless")
        self.assertTrue(r["verify"]["ok"], r["verify"])
        with Image.open(p) as a, Image.open(r["out_path"]) as b:
            self.assertEqual(a.tobytes(), b.tobytes())
        r2 = api.clean_one(p, {"keep_date": True})
        self.assertTrue(r2["verify"]["ok"], r2["verify"])
        self.assertEqual(api.inspect(r2["out_path"])["date"], "2024:05:06 07:08:09")

    def test_tiff(self):
        p = os.path.join(self.dir, "scan.tif")
        halves().save(p, "TIFF", exif=exif_bytes())  # Pillow drops exif= when tiffinfo= is also given
        self.assertTrue(api.inspect(p)["has_location"])
        r = api.clean_one(p)
        self.assertTrue(r["verify"]["ok"], r["verify"])
        with Image.open(p) as a, Image.open(r["out_path"]) as b:
            self.assertEqual(a.convert("RGB").tobytes(), b.convert("RGB").tobytes())

    def test_non_ascii_names_and_folder(self):
        folder = os.path.join(self.dir, "صور العائلة 2024")
        os.mkdir(folder)
        p = os.path.join(folder, "رحلة البحر.jpg")
        halves().save(p, "JPEG", exif=exif_bytes())
        Image.new("RGB", (4, 4)).save(os.path.join(folder, "old.clean.jpg"))  # earlier output: skipped
        e = api.expand([folder])
        self.assertEqual(e["files"], [p])
        res = api.clean([folder])
        self.assertEqual(res["ok"], 1)
        self.assertEqual(res["results"][0]["out_name"], "رحلة البحر.clean.jpg")
        self.assertTrue(os.path.isfile(os.path.join(folder, "رحلة البحر.clean.jpg")))

    def test_never_overwrites(self):
        p = self.jpeg("x.jpg")
        taken = os.path.join(self.dir, "x.clean.jpg")
        with open(taken, "wb") as fh:
            fh.write(b"someone else's file")
        r1 = api.clean_one(p)
        r2 = api.clean_one(p)
        self.assertEqual((r1["out_name"], r2["out_name"]), ("x.clean-2.jpg", "x.clean-3.jpg"))
        with open(taken, "rb") as fh:
            self.assertEqual(fh.read(), b"someone else's file")

    def test_output_folder(self):
        out = os.path.join(self.dir, "to share")
        os.mkdir(out)
        p = self.jpeg("y.jpeg")
        r = api.clean_one(p, {"out_dir": out})
        self.assertEqual(os.path.dirname(r["out_path"]), out)
        self.assertEqual(r["out_name"], "y.clean.jpeg")
        with self.assertRaises(api.UserError):
            api.clean_one(p, {"out_dir": os.path.join(self.dir, "missing")})

    def test_bad_options(self):
        p = self.jpeg()
        with self.assertRaises(api.UserError):
            api.clean_one(p, {"quality": 5})
        with self.assertRaises(api.UserError):
            api.clean_one(p, {"max_side": "big"})

    def test_batch_reports_failures(self):
        good = self.jpeg("good.jpg")
        bad = os.path.join(self.dir, "bad.jpg")
        write(bad, b"not a jpeg")
        res = api.clean([good, bad])
        self.assertEqual((res["ok"], res["failed"]), (1, 1))
        self.assertIn("error", res["results"][1])


class DispatchTests(unittest.TestCase):
    def test_errors_never_raise(self):
        a = api.Api()
        self.assertEqual(a.dispatch("nope", []), {"error": "unknown call 'nope'", "code": "unknown_call",
                                                  "params": {"name": "'nope'"}})
        out = a.dispatch("inspect", ["/no/such/file.jpg"])
        self.assertEqual((out["code"], out["params"]), ("not_found", {"name": "file.jpg"}))
        self.assertEqual(a.dispatch("inspect", "not a list")["code"], "args_type")
        self.assertEqual(a.dispatch("inspect", [1, 2, 3, 4])["code"], "bad_args")
        self.assertEqual(a.dispatch("clean_one", ["x.jpg", {"quality": 5}])["code"], "quality_range")
        self.assertEqual(a.dispatch("versions", [])["result"]["baresnap"], "0.2.0")

    def test_every_code_has_a_message(self):
        for code, text in api.ERRORS.items():
            self.assertTrue(text)
        self.assertEqual(str(api.UserError("too_many_files", n=5)), "at most 5 photos at a time")


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, cls.token = make_server(0, "test-token")
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def post(self, body, token="test-token", host=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api", data=json.dumps(body).encode(),
                                     headers={"X-Baresnap-Token": token, "Content-Type": "application/json"})
        if host:
            req.add_header("Host", host)
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as exc:
            exc.close()
            return exc.code, None

    def test_page_carries_the_token(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/", timeout=10) as res:
            self.assertIn(b'content="test-token"', res.read())

    def test_call(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, "صورة.jpg")
            halves().save(p, "JPEG", exif=exif_bytes())
            status, out = self.post({"name": "inspect", "args": [p]})
            self.assertEqual(status, 200)
            self.assertTrue(out["result"]["has_location"])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_wrong_token_or_host_is_refused(self):
        self.assertEqual(self.post({"name": "versions", "args": []}, token="guess")[0], 403)
        self.assertEqual(self.post({"name": "versions", "args": []}, host="evil.example:80")[0], 403)


if __name__ == "__main__":
    unittest.main()

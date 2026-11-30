"""HEIC/HEIF photos: read (decode only), shown like other photos, saved as JPEG.

The test photos are written by ``heic_maker`` (pure Python, see there), so no
HEVC encoder is needed. When pillow-heif is installed *and* can load its x265
encoder here, one more test also uses a normally compressed HEIC from it;
otherwise that test is skipped. pillow-heif is never used by baresnap itself.
"""

import hashlib
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))
sys.path.insert(0, HERE)

from PIL import Image  # noqa: E402

from baresnap import api  # noqa: E402
import heic_maker  # noqa: E402

NEEDS_HEIC = unittest.skipUnless(api.HEIC, "pi-heif (the decode-only HEIC reader) is not installed or cannot load here")

# A made-up beach: 25.2000 N, 55.2700 E
GPS = {1: "N", 2: (25.0, 12.0, 0.0), 3: "E", 4: (55.0, 16.0, 12.0), 6: 3.0}


def iphone_exif(orientation=1, date="2026:06:01 10:20:30"):
    e = Image.Exif()
    e[0x010F] = "Apple"
    e[0x0110] = "iPhone 15"
    e[0x0131] = "18.1"
    e[0x0112] = orientation
    sub = e.get_ifd(0x8769)
    sub[0x9003] = date
    sub[0xA434] = "iPhone 15 back dual wide camera 6.86mm f/1.6"
    sub[0x829A] = 0.008
    e.get_ifd(0x8825).update(GPS)
    return e.tobytes()


def halves(size=(64, 32)):
    """Left half red, right half blue."""
    im = Image.new("RGB", size, (255, 0, 0))
    im.paste((0, 0, 255), (size[0] // 2, 0, size[0], size[1]))
    return im


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def pillow_heif_writer():
    """The pillow_heif module when it can really encode HEIC here, else None."""
    try:
        import pillow_heif
        if not pillow_heif.libheif_info().get("HEIF"):
            return None
        return pillow_heif
    except Exception:  # not installed, or its DLLs are blocked or missing
        return None


@NEEDS_HEIC
class HeicTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="baresnap heic ")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def heic(self, name="IMG_0001.HEIC", img=None, exif=None, rotate=0):
        path = os.path.join(self.dir, name)
        data = heic_maker.heic_bytes(img or halves(), exif=iphone_exif() if exif is None else exif, rotate=rotate)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def test_no_hevc_encoder_is_loaded(self):
        # The decode-only build: libheif can read HEIC but has no HEVC (x265) encoder.
        v = api.versions()
        self.assertTrue(v["heic"])
        self.assertTrue(any("libde265" in d for d in v["decoders"]), v)
        self.assertFalse(any("x265" in e.lower() for e in v["encoders"]), v)
        import pi_heif
        self.assertEqual(pi_heif.libheif_info()["HEIF"], "")

    def test_location_and_camera_are_shown(self):
        r = api.inspect(self.heic())
        self.assertEqual(r["format"], "HEIC")
        self.assertTrue(r["as_jpeg"])
        self.assertTrue(r["has_location"])
        self.assertEqual(r["location"]["text"], "25.200, 55.270")
        self.assertEqual(r["location"]["altitude"], 3.0)
        self.assertTrue(r["camera"].startswith("Apple iPhone 15 · iPhone 15 back"), r["camera"])
        self.assertIn("camera_settings", [e["k"] for e in r["extra_items"]])
        self.assertEqual(r["date"], "2026:06:01 10:20:30")
        self.assertEqual(r["software"], "18.1")
        self.assertEqual((r["width"], r["height"]), (64, 32))
        self.assertFalse(r["clean"])

    def test_saved_as_jpeg_without_metadata(self):
        p = self.heic()
        before = sha(p)
        r = api.clean_one(p, {"quality": 70})
        self.assertEqual(r["out_name"], "IMG_0001.clean.jpg")
        self.assertEqual(r["method"], "converted")
        self.assertIn("HEIC saved as JPEG at quality 70", r["why"])
        self.assertEqual(r["why_items"][-1]["k"], "heic_jpeg")
        self.assertTrue(r["verify"]["ok"], r["verify"])
        self.assertFalse(r["verify"]["has_location"])
        self.assertEqual(sha(p), before)  # the original is untouched
        with Image.open(r["out_path"]) as im:
            self.assertEqual(im.format, "JPEG")
            self.assertEqual(im.size, (64, 32))
            self.assertEqual(len(im.getexif()), 0)
            px = im.convert("RGB")
            left, right = px.getpixel((8, 16)), px.getpixel((56, 16))
        self.assertGreater(left[0], 200)
        self.assertLess(left[2], 60)
        self.assertGreater(right[2], 200)
        with open(r["out_path"], "rb") as fh:
            out = fh.read()
        for needle in (b"Apple", b"iPhone", b"Exif", b"ftyp"):
            self.assertNotIn(needle, out)

    def test_quality_setting_is_used(self):
        noisy = Image.effect_noise((128, 128), 80).convert("RGB")
        p = self.heic("noise.heic", img=noisy)
        low = api.clean_one(p, {"quality": 40})
        high = api.clean_one(p, {"quality": 95})
        self.assertEqual(high["out_name"], "noise.clean-2.jpg")
        self.assertLess(low["after"], high["after"])

    def test_rotated_iphone_photo_ends_up_upright(self):
        # Stored sideways with "turn 90 degrees clockwise": an irot box (270 anticlockwise)
        # plus EXIF orientation 6, as an iPhone writes it. It must be turned once, not twice.
        p = self.heic("portrait.heic", exif=iphone_exif(orientation=6), rotate=270)
        info = api.inspect(p)
        self.assertEqual((info["width"], info["height"]), (32, 64))
        r = api.clean_one(p)
        self.assertTrue(r["verify"]["ok"], r["verify"])
        with Image.open(r["out_path"]) as im:
            self.assertEqual(im.size, (32, 64))
            self.assertNotIn(0x0112, im.getexif())
            px = im.convert("RGB")
            top, bottom = px.getpixel((16, 8)), px.getpixel((16, 56))
        self.assertGreater(top[0], 200)       # the left (red) half is now on top
        self.assertGreater(bottom[2], 200)

    def test_keep_date_and_resize(self):
        p = self.heic("big.heif", img=halves((256, 128)))
        r = api.clean_one(p, {"keep_date": True, "max_side": 64})
        self.assertEqual(r["out_name"], "big.clean.jpg")
        self.assertEqual((r["width"], r["height"]), (64, 32))
        self.assertEqual(r["kept_date"], "2026:06:01 10:20:30")
        self.assertTrue(r["verify"]["ok"], r["verify"])
        after = api.inspect(r["out_path"])
        self.assertEqual(after["date"], "2026:06:01 10:20:30")
        self.assertFalse(after["has_location"])
        self.assertEqual(after["camera"], "")

    def test_folder_with_heic_and_arabic_names(self):
        folder = os.path.join(self.dir, "صور الرحلة")
        os.mkdir(folder)
        self.heic(os.path.join("صور الرحلة", "الشاطئ.HEIC"))
        self.heic(os.path.join("صور الرحلة", "two.hif"))
        e = api.expand([folder])
        self.assertEqual(sorted(os.path.basename(f) for f in e["files"]), ["two.hif", "الشاطئ.HEIC"])
        res = api.clean([folder])
        self.assertEqual(res["ok"], 2)
        self.assertTrue(os.path.isfile(os.path.join(folder, "الشاطئ.clean.jpg")))
        self.assertEqual(api.expand([folder])["files"], e["files"])  # clean copies are not picked up again

    def test_no_exif_at_all(self):
        p = self.heic("plain.heic", exif=b"")
        self.assertFalse(api.inspect(p)["has_location"])
        self.assertTrue(api.clean_one(p)["verify"]["ok"])

    def test_broken_heic(self):
        good = heic_maker.heic_bytes(halves(), exif=iphone_exif())
        p = os.path.join(self.dir, "cut.heic")
        with open(p, "wb") as fh:
            fh.write(good[:len(good) // 2])
        out = api.Api().dispatch("clean_one", [p])
        self.assertIn(out.get("code"), ("heic_decode", "not_photo"), out)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "cut.clean.jpg")))

    def test_real_hevc_compressed_heic(self):
        ph = pillow_heif_writer()
        if ph is None:
            self.skipTest("pillow-heif with its x265 encoder is not available here; "
                          "the hand-made HEIC files above cover decoding")
        p = os.path.join(self.dir, "x265.heic")
        ph.from_pillow(halves((128, 64))).save(p, quality=90, exif=iphone_exif())
        self.assertTrue(api.inspect(p)["has_location"])
        c = api.clean_one(p)
        self.assertTrue(c["verify"]["ok"], c["verify"])
        with Image.open(c["out_path"]) as im:
            self.assertEqual(im.size, (128, 64))


class HeicMakerTests(unittest.TestCase):
    def test_container_layout(self):
        data = heic_maker.heic_bytes(halves(), exif=iphone_exif())
        self.assertEqual(data[4:12], b"ftypheic")
        self.assertIn(b"hvcC", data)
        self.assertIn(b"Exif\x00\x00", data)
        with self.assertRaises(ValueError):
            heic_maker.heic_bytes(Image.new("RGB", (8, 8)))


if __name__ == "__main__":
    unittest.main()

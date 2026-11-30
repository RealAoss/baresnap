"""The update check: no real network, every answer is mocked."""

import io
import json
import os
import socket
import sys
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from baresnap import __version__, api  # noqa: E402


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def answer(body):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    return mock.patch.object(api.urllib.request, "urlopen", return_value=FakeResponse(data))


def failing(exc):
    return mock.patch.object(api.urllib.request, "urlopen", side_effect=exc)


TAG_URL = "https://github.com/RealAoss/baresnap/releases/tag/v{}"
LATEST = "https://github.com/RealAoss/baresnap/releases/latest"


class CheckUpdateTests(unittest.TestCase):
    def test_newer_version(self):
        with answer({"tag_name": "v9.0.0", "html_url": TAG_URL.format("9.0.0")}) as m:
            r = api.check_update()
        self.assertEqual(r["status"], "newer")
        self.assertEqual(r["latest"], "9.0.0")
        self.assertEqual(r["current"], __version__)
        self.assertEqual(r["url"], TAG_URL.format("9.0.0"))
        req = m.call_args[0][0]
        self.assertEqual(req.full_url, "https://api.github.com/repos/RealAoss/baresnap/releases/latest")
        self.assertEqual(req.get_header("User-agent"), f"baresnap/{__version__}")
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(m.call_args[1]["timeout"], 10)
        self.assertIsNone(req.data)  # a plain GET: nothing is sent

    def test_numeric_not_text_comparison(self):
        with mock.patch.object(api, "__version__", "0.9.0"), answer({"tag_name": "v0.10.0"}):
            self.assertEqual(api.check_update()["status"], "newer")
        with mock.patch.object(api, "__version__", "0.10.0"), answer({"tag_name": "v0.9.0"}):
            self.assertEqual(api.check_update()["status"], "current")

    def test_same_version(self):
        with answer({"tag_name": "v" + __version__, "html_url": TAG_URL.format(__version__)}):
            r = api.check_update()
        self.assertEqual(r["status"], "current")
        self.assertEqual(r["latest"], __version__)

    def test_older_version(self):
        with answer({"tag_name": "0.0.9"}):
            r = api.check_update()
        self.assertEqual(r["status"], "current")
        self.assertEqual(r["url"], LATEST)

    def test_malformed_answers(self):
        for body in (b"not json", b"\xff\xfe", b"[]", {"name": "no tag"}, {"tag_name": "latest"}, {"tag_name": None}):
            with self.subTest(body=body), answer(body):
                r = api.check_update()
                self.assertEqual((r["status"], r["reason"]), ("error", "bad_response"))

    def test_foreign_release_url_is_not_passed_on(self):
        with answer({"tag_name": "v9.0.0", "html_url": "https://evil.example/releases/v9"}):
            r = api.check_update()
        self.assertEqual(r["url"], LATEST)

    def test_no_network_and_timeout(self):
        for exc in (urllib.error.URLError("no route"), socket.timeout("timed out"), TimeoutError(), OSError("down")):
            with self.subTest(exc=exc), failing(exc):
                r = api.check_update()
                self.assertEqual((r["status"], r["reason"]), ("error", "offline"))

    def test_rate_limited_and_no_release(self):
        for code, reason in ((403, "rate_limited"), (429, "rate_limited"), (404, "no_release"), (500, "bad_response")):
            err = urllib.error.HTTPError(api.RELEASES_API, code, "x", {}, io.BytesIO(b""))
            with self.subTest(code=code), failing(err):
                self.assertEqual(api.check_update()["reason"], reason)

    def test_through_dispatch(self):
        with failing(urllib.error.URLError("offline")):
            out = api.Api().dispatch("check_update", [])
        self.assertEqual(out["result"]["status"], "error")

    def test_nothing_at_import_or_start(self):
        with failing(AssertionError("no request expected")) as m:
            api.Api().dispatch("versions", [])
            api.Api().dispatch("formats", [])
        m.assert_not_called()


class OpenReleaseTests(unittest.TestCase):
    def test_only_the_release_page_opens(self):
        with mock.patch.object(api.webbrowser, "open") as op:
            api.open_release(TAG_URL.format("1.0.0"))
            api.open_release(LATEST)
            self.assertEqual(op.call_count, 2)
            for bad in ("https://evil.example/", "http://github.com/RealAoss/baresnap/releases/latest",
                        "https://github.com/RealAoss/other/releases/latest",
                        LATEST + "?x=1", LATEST + "\nhttps://evil.example/",
                        "https://github.com.evil.example/RealAoss/baresnap/releases/",
                        "file:///C:/Windows/notepad.exe", "", None):
                with self.subTest(url=bad):
                    with self.assertRaises(api.UserError) as cm:
                        api.open_release(bad)
                    self.assertEqual(cm.exception.code, "bad_url")
            out = api.Api().dispatch("open_release", ["https://evil.example/"])
            self.assertEqual(out["code"], "bad_url")
            self.assertEqual(op.call_count, 2)


if __name__ == "__main__":
    unittest.main()

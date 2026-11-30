"""Open baresnap in a desktop window, or in the browser as a fallback.

The window is pywebview: Edge WebView2 on Windows, WebKit on macOS. If it is
not available (or with ``--browser``), a small HTTP server on 127.0.0.1
serves the same page and the default browser opens it. That server accepts
calls only with a random per-run token and only for its own host name, so
other web pages cannot use it.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .api import HEIC, Api

TITLE = "baresnap"
TOKEN_SLOT = "__BARESNAP_TOKEN__"
MAX_REQUEST = 4 * 1024 * 1024  # only file paths and options travel over the bridge
PHOTO_TYPES = ("Photos (*.jpg;*.jpeg;*.jpe;*.jfif;*.png;*.webp;*.tif;*.tiff"
               + (";*.heic;*.heif;*.hif)" if HEIC else ")"), "All files (*.*)")


def page() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "ui", "index.html"), encoding="utf-8") as fh:
        return fh.read()


# -- desktop window ----------------------------------------------------------

def _dialog(name: str):
    import webview
    kind = getattr(webview, "FileDialog", None)
    if kind is not None:
        return getattr(kind, name)
    return getattr(webview, f"{name}_DIALOG")


class Bridge:
    """Exposed to the page as ``window.pywebview.api``."""

    def __init__(self) -> None:
        self._api = Api()
        self._window = None

    def call(self, name, args):
        return self._api.dispatch(name, args)

    def pick_files(self):
        result = self._window.create_file_dialog(_dialog("OPEN"), allow_multiple=True, file_types=PHOTO_TYPES)
        return {"result": list(result or [])}

    def pick_folder(self):
        result = self._window.create_file_dialog(_dialog("FOLDER"))
        if not result:
            return {"result": None}
        return {"result": result if isinstance(result, str) else result[0]}


def run_window() -> bool:
    """Show the window; False when pywebview cannot start here."""
    try:
        import webview
    except ImportError:
        return False
    bridge = Bridge()
    html = page().replace(TOKEN_SLOT, "")
    try:
        window = webview.create_window(TITLE, html=html, js_api=bridge,
                                       width=1120, height=800, min_size=(720, 560))
        bridge._window = window
        webview.start()
    except Exception as exc:  # no WebView2 runtime, no display, ...
        print(f"baresnap: the window could not open ({exc}); using the browser instead",
              file=sys.stderr)
        return False
    return True


# -- browser fallback --------------------------------------------------------

def make_server(port: int = 0, token: str | None = None) -> tuple[ThreadingHTTPServer, str]:
    token = token or secrets.token_urlsafe(24)
    api = Api()
    html = page().replace(TOKEN_SLOT, token).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        server_version = f"baresnap/{__version__}"

        def log_message(self, *args):  # keep the console quiet
            pass

        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").lower()
            port_ = self.server.server_address[1]
            return host in (f"127.0.0.1:{port_}", f"localhost:{port_}")

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            if self.path.split("?")[0] in ("/", "/index.html"):
                return self._send(200, html, "text/html; charset=utf-8")
            return self._send(404, b"not found", "text/plain")

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if not 0 <= length <= MAX_REQUEST:
                self.close_connection = True
                return self._send(413, b"too large", "text/plain")
            body = self.rfile.read(length)  # read first, so a refusal is not a reset
            if not self._host_ok() or self.path != "/api":
                return self._send(403, b"forbidden", "text/plain")
            if not secrets.compare_digest(self.headers.get("X-Baresnap-Token", ""), token):
                return self._send(403, b"forbidden", "text/plain")
            try:
                req = json.loads(body or b"{}")
                out = api.dispatch(req.get("name"), req.get("args", []))
            except (ValueError, AttributeError):
                out = {"error": "bad request"}
            body = json.dumps(out, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    return server, token


def run_browser(port: int = 0, token: str | None = None, open_browser: bool = True) -> None:
    server, token = make_server(port, token)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"baresnap is running at {url}  (press Ctrl+C to stop)", flush=True)
    if open_browser:
        threading.Timer(0.3, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main(argv=None) -> int:
    # A windowed build on Windows has no console: print() would fail.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog="baresnap",
                                description="Remove location and other hidden metadata from photos before sharing them.")
    p.add_argument("--browser", action="store_true", help="open in the default browser instead of a window")
    p.add_argument("--port", type=int, default=0, help="port for --browser (default: any free port)")
    p.add_argument("--token", help=argparse.SUPPRESS)
    p.add_argument("--no-open", action="store_true", help="with --browser: do not open the browser")
    p.add_argument("--version", action="version", version=f"baresnap {__version__}")
    args = p.parse_args(argv)
    if args.browser or not run_window():
        run_browser(args.port, args.token, not args.no_open)
    return 0

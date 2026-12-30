"""只读、带随机能力路径的本地静态资源服务。"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import mimetypes
from pathlib import Path
import secrets
import threading
from urllib.parse import unquote, urlsplit


class _AssetServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address, handler, *, root: Path, capability: str):
        super().__init__(address, handler)
        self.root = root.resolve()
        self.capability = capability


class _Handler(BaseHTTPRequestHandler):
    server: _AssetServer
    protocol_version = "HTTP/1.1"

    def log_message(self, _format, *_args):
        return

    def do_HEAD(self):  # noqa: N802
        self._serve(send_body=False)

    def do_GET(self):  # noqa: N802
        self._serve(send_body=True)

    def do_POST(self):  # noqa: N802
        self.send_error(405)

    def _serve(self, *, send_body: bool) -> None:
        expected_host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != expected_host:
            self.send_error(403)
            return
        parsed = urlsplit(self.path)
        prefix = f"/{self.server.capability}/"
        if not parsed.path.startswith(prefix) or parsed.query or parsed.fragment:
            self.send_error(404)
            return
        raw = unquote(parsed.path[len(prefix):])
        if not raw or raw.endswith("/"):
            raw = "index.html"
        if "\x00" in raw or "\\" in raw:
            self.send_error(400)
            return
        parts = Path(raw).parts
        if any(part in ("", ".", "..") or part.startswith(".") for part in parts):
            self.send_error(403)
            return
        target = (self.server.root / Path(*parts)).resolve()
        if not target.is_relative_to(self.server.root) or not target.is_file():
            self.send_error(404)
            return
        try:
            data = target.read_bytes()
        except OSError:
            self.send_error(404)
            return
        mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "font-src 'self'; img-src 'self' data:; connect-src 'none'; base-uri 'none'; "
                         "frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        if send_body:
            self.wfile.write(data)


class StaticAssetServer:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        if not (self.root / "index.html").is_file():
            raise FileNotFoundError(f"未找到网页构建结果: {self.root / 'index.html'}")
        self.capability = secrets.token_urlsafe(24)
        self._server = _AssetServer(("127.0.0.1", 0), _Handler,
                                    root=self.root, capability=self.capability)
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        name="shiliao-web-assets", daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_port}/{self.capability}/"

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        if self._thread.is_alive():
            self._thread.join(timeout=3)

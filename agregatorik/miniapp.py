"""Loopback HTTP server for the Mini App and the storefront design preview."""

import json
import base64
import hashlib
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Thread
from urllib.parse import urlsplit

from .miniapp_auth import APIError, MiniAppAuth
from .purchases import draft_screen, update_quantity
from .storage import DraftChanged

ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
DESIGN_ROOT = Path(__file__).resolve().parent.parent / "site" / "design"
DESIGN_ASSETS = {
    "/design/": ("index.html", "text/html; charset=utf-8"),
    "/design/index.html": ("index.html", "text/html; charset=utf-8"),
    "/design/preview.css": ("preview.css", "text/css; charset=utf-8"),
    "/design/assets/logo.jpg": ("assets/logo.jpg", "image/jpeg"),
}
DESIGN_CSP = (
    "default-src 'none'; style-src 'self'; img-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
RESOURCE = re.compile(r"/api/draft/([1-9][0-9]{0,17})(/quantity)?")


def public_url_file():
    return Path(os.getenv("AGREGATORIK_PUBLIC_URL_FILE") or ".local/miniapp-public-url.txt")


def https_origin(value):
    uri = urlsplit(value.strip())
    if (
        uri.scheme != "https" or not uri.hostname or not re.fullmatch(r"[a-z0-9.-]+", uri.hostname)
        or "." not in uri.hostname or uri.username is not None or uri.port not in (443, None)
        or uri.query or uri.fragment or uri.path not in ("", "/")
    ):
        raise ValueError("AGREGATORIK_PUBLIC_URL должен содержать только публичный HTTPS-адрес.")
    return "https://" + uri.hostname


class MiniAppServer(ThreadingHTTPServer):
    def __init__(self, port, public, token, allowed, lists):
        root = Path(__file__).with_name("web")
        self.assets = {
            path: (root.joinpath(name).read_bytes(), content_type)
            for path, (name, content_type) in ASSETS.items()
        }
        # Browsers normalize HTML line endings before checking inline CSP hashes.
        script = self.assets["/app.js"][0].replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        if b"</script" in script.lower():
            raise ValueError("Код приложения содержит недопустимое закрытие script.")
        html, mime = self.assets["/"]
        marker = b"/* AGREGATORIK_APP_SCRIPT */"
        if html.count(marker) != 1:
            raise ValueError("Не найдено место для скрипта приложения.")
        self.assets["/"] = (html.replace(marker, script), mime)
        self.script_hash = base64.b64encode(hashlib.sha256(script).digest()).decode("ascii")
        self.lists = lists
        self.auth = MiniAppAuth(token, allowed, lists)
        self.health = {"service": "agregatorik", "instance": secrets.token_hex(12)}
        self.slots = BoundedSemaphore(16)
        super().__init__(("127.0.0.1", port), Handler)
        self.local = f"http://127.0.0.1:{self.server_port}"
        self.public = public

    def process_request(self, connection, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(connection)
            return
        try:
            super().process_request(connection, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, connection, address):
        try:
            super().process_request_thread(connection, address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # A traceback from a protocol or network failure can include request data.
        return


class Handler(BaseHTTPRequestHandler):
    server_version = "Agregatorik"
    sys_version = ""

    def setup(self):
        self.request.settimeout(8)
        super().setup()

    def log_message(self, format, *args):
        return

    def output(self, status, content, mime, *, csp=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            csp if csp is not None else (
                "default-src 'none'; script-src 'self' https://telegram.org 'sha256-" + self.server.script_hash + "'; "
                "style-src 'self'; connect-src 'self'; img-src 'self' data:; "
                "base-uri 'none'; form-action 'none'; frame-ancestors https://web.telegram.org https://*.telegram.org"
            ),
        )
        self.end_headers()
        self.wfile.write(content)

    def json(self, status, value):
        self.output(status, json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def body(self):
        if self.headers.get("Transfer-Encoding") or self.headers.get_content_type() != "application/json":
            raise APIError(415, "Ожидается JSON.")
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,5}", lengths[0]) or not 1 <= int(lengths[0]) <= 16384:
            raise APIError(413, "Слишком большой запрос.")
        try:
            data = json.loads(self.rfile.read(int(lengths[0])))
            if not isinstance(data, dict):
                raise ValueError
            return data
        except (ValueError, UnicodeError):
            raise APIError(400, "Проверьте данные запроса.") from None

    def draft(self, owner, key):
        try:
            return self.server.lists.draft(owner, key)
        except ValueError:
            raise APIError(404, "Черновик не найден.") from None

    def dispatch(self):
        path = urlsplit(self.path).path
        server = self.server
        if self.command == "GET" and path in server.assets:
            return self.output(200, *server.assets[path])
        if self.command == "GET" and path == "/design":
            self.send_response(308)
            self.send_header("Location", "/design/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.command == "GET" and path in DESIGN_ASSETS:
            name, mime = DESIGN_ASSETS[path]
            try:
                content = (DESIGN_ROOT / name).read_bytes()
            except FileNotFoundError:
                raise APIError(404, "Файл макета не найден.") from None
            return self.output(200, content, mime, csp=DESIGN_CSP)
        if self.command == "GET" and path == "/healthz":
            return self.json(200, server.health)
        route = RESOURCE.fullmatch(path)
        if path not in ("/api/session", "/api/draft") and not route:
            raise APIError(404, "Страница не найдена.")
        origin = self.headers.get("Origin")
        if (origin is not None or self.command != "GET") and (
            not origin or origin not in (server.local, server.public)
        ):
            raise APIError(403, "Источник запроса не разрешён.")
        if self.command == "POST" and path == "/api/session":
            return self.json(200, {"token": server.auth.login(self.body().get("initData"))})
        owner = server.auth.owner(self.headers.get("Authorization", ""))
        if self.command == "GET" and path == "/api/draft":
            server.auth.rate_limit(("read", owner), 60)
            drafts = server.lists.drafts(owner)
            return self.json(200, {"draft": draft_screen(drafts[0] if drafts else None)})
        if self.command == "GET" and route and route[2] is None:
            server.auth.rate_limit(("read", owner), 60)
            return self.json(200, {"draft": draft_screen(self.draft(owner, int(route[1])))})
        if self.command == "PATCH" and route and route[2]:
            server.auth.rate_limit(("write", owner), 12)
            draft = self.draft(owner, int(route[1]))
            body = self.body()
            index, amount, revision = (body.get(k) for k in ("index", "amount", "revision"))
            if not all(type(v) is int for v in (index, amount, revision)):
                raise APIError(400, "Укажите позицию, версию черновика и количество.")
            changed = update_quantity(server.lists, owner, draft, index, amount, revision)
            return self.json(200, {"draft": draft_screen(changed)})
        raise APIError(405, "Метод не поддерживается.")

    def serve_api(self):
        try:
            self.dispatch()
        except APIError as exc:
            self.json(exc.status, {"error": str(exc)})
        except DraftChanged:
            self.json(409, {"error": "Покупка изменилась в другом окне. Откройте свежую версию."})
        except ValueError as exc:
            self.json(400, {"error": str(exc)})
        except sqlite3.Error:
            self.json(503, {"error": "Хранилище недоступно. Повторите запрос."})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return

    do_GET = serve_api
    do_POST = serve_api
    do_PATCH = serve_api


@contextmanager
def miniapp_server(port, public, token, allowed, lists):
    with MiniAppServer(port, public, token, allowed, lists) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()

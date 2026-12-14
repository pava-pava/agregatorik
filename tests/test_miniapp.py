import hashlib
import base64
import hmac
import json
import tempfile
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from agregatorik.__main__ import Telegram
from agregatorik.chat import Chat
from agregatorik.miniapp import https_origin, miniapp_server
from agregatorik.miniapp_auth import APIError
from agregatorik.miniapp_menu import MiniAppMenu
from agregatorik.storage import Lists
from agregatorik.tunnelhunt import write_origin


TOKEN = "1:testing-token"


def signed(owner, *, age=0):
    fields = {
        "auth_date": str(int(time.time()) - age), "user": json.dumps({"id": owner}),
        "query_id": f"test-{owner}", "signature": "telegram-example",
    }
    data = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    key = hmac.digest(b"WebAppData", TOKEN.encode(), "sha256")
    signature = hmac.new(key, data.encode(), hashlib.sha256).hexdigest()
    return urlencode(dict(fields, hash=signature))


class MiniAppTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.db = Lists(Path(scratch.name) / "pilot.sqlite")
        self.draft = self.db.save_draft(123, "молоко 3,2% 1 л", "", {"store": "", "review": [], "selected": {}})
        self.server = self.enterContext(miniapp_server(0, "https://pilot.example", TOKEN, {123, 124}, self.db))

    def api(self, method, path, body=None, token=None, origin=None):
        headers = {}
        if body is not None:
            headers.update({"Content-Type": "application/json", "Origin": origin or self.server.local})
        if token:
            headers["Authorization"] = "Bearer " + token
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            conn.request(method, path, json.dumps(body) if body is not None else None, headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read()), response.getheader("Cache-Control")
        finally:
            conn.close()

    def login(self, owner=123):
        code, result, cache = self.api("POST", "/api/session", {"initData": signed(owner)})
        self.assertEqual((code, cache), (200, "no-store"))
        return result["token"]

    def test_page_contains_executable_script_allowed_by_its_csp_hash(self):
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            conn.request("GET", "/")
            response = conn.getresponse()
            html = response.read()
            script = Path("agregatorik/web/app.js").read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
            digest = base64.b64encode(hashlib.sha256(script).digest()).decode("ascii")
            self.assertEqual(response.status, 200)
            self.assertIn(b"<script>" + script + b"</script>", html)
            self.assertIn("'sha256-" + digest + "'", response.getheader("Content-Security-Policy"))
        finally:
            conn.close()

    def test_design_preview_serves_only_its_public_assets(self):
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            conn.request("GET", "/design")
            response = conn.getresponse()
            self.assertEqual((response.status, response.getheader("Location")), (308, "/design/"))
            response.read()

            for url, name, mime in (
                ("/design/", "index.html", "text/html; charset=utf-8"),
                ("/design/index.html", "index.html", "text/html; charset=utf-8"),
                ("/design/preview.css", "preview.css", "text/css; charset=utf-8"),
                ("/design/assets/logo.jpg", "assets/logo.jpg", "image/jpeg"),
            ):
                with self.subTest(url=url):
                    conn.request("GET", url)
                    response = conn.getresponse()
                    self.assertEqual((response.status, response.getheader("Content-Type")), (200, mime))
                    self.assertEqual(response.read(), (Path("site") / "design" / name).read_bytes())
                    self.assertNotIn("telegram.org", response.getheader("Content-Security-Policy"))
        finally:
            conn.close()

        self.assertEqual(self.api("GET", "/design/../.local/telegram-token.txt")[0], 404)
        self.assertEqual(self.api("GET", "/design/assets/missing.jpg")[0], 404)
        self.assertEqual(self.api("GET", "/api/draft")[0], 401)

    def test_signed_login_rejects_replay_tampering_expiry_and_unlisted_users(self):
        self.assertEqual(self.api("POST", "/api/session", {"initData": signed(125)})[0], 403)
        self.assertEqual(self.api("POST", "/api/session", {"initData": signed(123, age=301)})[0], 401)
        init = signed(123)
        self.assertEqual(self.api("POST", "/api/session", {"initData": init + "&user=x"})[0], 401)
        self.assertEqual(self.api("POST", "/api/session", {"initData": init.replace("test-123", "test-124")})[0], 401)
        self.assertEqual(self.api("POST", "/api/session", {"initData": init}, origin="https://other.example")[0], 403)
        self.assertEqual(self.api("POST", "/api/session", {"initData": init})[0], 200)
        self.assertEqual(self.api("POST", "/api/session", {"initData": init})[0], 401)

    def test_private_data_is_not_available_without_a_session_or_to_another_owner(self):
        self.assertEqual(self.api("GET", "/api/draft")[0], 401)
        visitor = self.login(124)
        self.assertEqual(self.api("GET", f"/api/draft/{self.draft.id}", token=visitor)[0], 404)
        self.assertEqual(self.api("GET", "/api/draft", token=visitor)[1], {"draft": None})
        self.assertEqual(self.api("GET", "/.local/lists.sqlite")[0], 404)
        self.assertEqual(self.api("GET", "/healthz")[1], self.server.health)

    def test_quantity_update_is_visible_in_chat_and_retry_does_not_increment_twice(self):
        chat = Chat(123, self.db)
        chat.open_draft(self.draft.id)
        token = self.login()
        path = f"/api/draft/{self.draft.id}/quantity"
        body = {"index": 0, "amount": 1250, "revision": self.draft.revision}
        code, result, _ = self.api("PATCH", path, body, token)
        self.assertEqual(code, 200)
        self.assertEqual(result["draft"]["items"][0]["quantity"], "1,25 л")
        self.assertEqual(self.api("PATCH", path, body, token)[0], 409)
        self.assertIn("1,25 л", chat.newer_draft().text)
        self.assertEqual(chat.pending, "молоко 3,2% 1,25 л")

    def test_closed_pilot_requires_an_allowlist_and_login_survives_replay_check_after_restart(self):
        with miniapp_server(0, None, TOKEN, None, self.db) as closed:
            with self.assertRaises(APIError) as denied:
                closed.auth.login(signed(123))
            self.assertEqual(denied.exception.status, 403)
        init = signed(123)
        self.assertEqual(self.api("POST", "/api/session", {"initData": init})[0], 200)
        with miniapp_server(0, None, TOKEN, {123}, self.db) as restarted:
            with self.assertRaisesRegex(APIError, "Откройте Mini App заново"):
                restarted.auth.login(init)

    def test_menu_only_appears_while_both_endpoints_match(self):
        bot = Telegram(TOKEN, self.db, {123})
        bot.api = Mock(return_value={})
        menu = MiniAppMenu("https://pilot.example", self.server.local, self.server.health, {123}, bot.set_miniapp_menu)
        bot.miniapp_menu = menu
        with patch.object(menu, "check", side_effect=[True, True, True, False]):
            menu.reconcile()
            self.assertEqual(bot.api.call_args.kwargs["menu_button"]["type"], "web_app")
            bot.handle({"message": {"chat": {"type": "private", "id": 123}, "text": "/start"}})
            markup = bot.api.call_args.kwargs["reply_markup"]["inline_keyboard"]
            self.assertEqual(markup[0][0]["web_app"]["url"], "https://pilot.example")
            self.assertIn("Продолжить в чате", markup[1][0]["text"])
            menu.reconcile()
            self.assertEqual(bot.api.call_args.kwargs["menu_button"], {"type": "default"})

    def test_external_tunnel_can_be_replaced_without_restarting_the_server(self):
        publication = Path(self.db.path).with_name("public-url.txt")
        telegram = Mock()
        menu = MiniAppMenu(
            None, self.server.local, self.server.health, {123}, telegram,
            url_file=publication, set_origin=lambda origin: setattr(self.server, "public", origin),
        )
        first = "https://first.tunnelhunt.ru"
        second = "https://another-provider.example"
        with patch.object(menu, "check", side_effect=lambda url: url != second):
            write_origin(publication, first)
            menu.reconcile()
            telegram.assert_called_once_with(123, first)
            self.assertEqual(self.server.public, first)
            write_origin(publication, second)
            menu.reconcile()
            telegram.assert_called_with(123, "")
            self.assertIsNone(self.server.public)
        with patch.object(menu, "check", return_value=True):
            menu.reconcile()
            telegram.assert_called_with(123, second)
            self.assertEqual(self.api("POST", "/api/session", {"initData": signed(123)}, origin=first)[0], 403)
            self.assertEqual(self.api("POST", "/api/session", {"initData": signed(123)}, origin=second)[0], 200)
            publication.unlink()
            menu.reconcile()
            self.assertIsNone(self.server.public)
            telegram.assert_called_with(123, "")

    def test_temporary_tunnel_timeout_does_not_reject_an_open_app(self):
        telegram = Mock()
        origin = "https://pilot.example"
        menu = MiniAppMenu(
            origin, self.server.local, self.server.health, {123}, telegram,
            set_origin=lambda value: setattr(self.server, "public", value),
        )
        with patch.object(menu, "check", side_effect=[True, True, True, TimeoutError()]):
            menu.reconcile()
            menu.reconcile()
        self.assertEqual(menu.public, origin)
        self.assertEqual(self.server.public, origin)
        self.assertEqual(self.api("POST", "/api/session", {"initData": signed(123)}, origin=origin)[0], 200)
        self.assertEqual(self.api("POST", "/api/session", {"initData": signed(124)}, origin="https://other.example")[0], 403)
        with patch.object(menu, "check", side_effect=[True, False]):
            menu.reconcile()
        self.assertIsNone(self.server.public)

    def test_persistent_tunnel_timeouts_hide_menu_but_keep_verified_origin(self):
        telegram = Mock()
        origin = "https://pilot.example"
        menu = MiniAppMenu(origin, self.server.local, self.server.health, {123}, telegram,
                           set_origin=lambda value: setattr(self.server, "public", value))
        with patch.object(menu, "check", side_effect=[True, True, True, TimeoutError(),
                                                       True, TimeoutError(), True, TimeoutError()]):
            for _ in range(4):
                menu.reconcile()
        self.assertEqual(menu.public, "")
        telegram.assert_called_with(123, "")
        self.assertEqual(self.server.public, origin)

    def test_public_origin_rejects_path_credentials_and_http(self):
        self.assertEqual(https_origin("https://pilot.example/"), "https://pilot.example")
        for value in ("http://pilot.example", "https://login@pilot.example", "https://pilot.example/data"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                https_origin(value)

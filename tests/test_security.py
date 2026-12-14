from __future__ import annotations

import base64
import http.client
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from helpers import ConfigDirTestCase, free_port
from phonecodex import proxy, server
from phonecodex.config import SessionConfig, write_session
from phonecodex.passwords import verify_password


class FakeTtyd(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"<html>fake ttyd pcx-toolbar</html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


class AuthAndOriginTests(ConfigDirTestCase):
    def test_password_without_username_still_requires_auth(self) -> None:
        header = "Basic " + base64.b64encode(b"phonecodex:secret").decode("ascii")

        self.assertFalse(proxy.verify_basic_auth("", "", proxy.hash_password("secret")))
        self.assertTrue(proxy.verify_basic_auth(header, "", proxy.hash_password("secret")))

    def test_effective_auth_defaults_username_when_only_password_is_set(self) -> None:
        env_file = Path(self.temp.name) / "env"
        env_file.write_text("PHONECODEX_AUTH_PASSWORD=secret\n", encoding="utf-8")
        session = SessionConfig(name="demo", port=1, title="demo", tmux_session="demo", workdir=self.temp.name)

        username, password_hash = proxy.effective_auth(session)

        self.assertEqual(username, "phonecodex")
        self.assertTrue(verify_password("secret", password_hash))
        # The env password is hashed once per process, not on every request.
        self.assertEqual(proxy.effective_auth(session)[1], password_hash)

    def test_malformed_basic_header_is_rejected(self) -> None:
        self.assertFalse(proxy.verify_basic_auth("Basic !!!", "u", proxy.hash_password("p")))
        no_colon = "Basic " + base64.b64encode(b"nocolon").decode("ascii")
        self.assertFalse(proxy.verify_basic_auth(no_colon, "u", proxy.hash_password("p")))

    def test_proxy_origin_rules(self) -> None:
        allowed = proxy.origin_allowed
        self.assertTrue(allowed("", "pcx.example.com", "", ""))
        self.assertTrue(allowed("https://pcx.example.com", "pcx.example.com", "", ""))
        self.assertTrue(allowed("https://pcx.example.com", "127.0.0.1:8781", "", "https://pcx.example.com"))
        self.assertTrue(allowed("https://box.tail.ts.net", "127.0.0.1:8781", "box.tail.ts.net", ""))
        self.assertFalse(allowed("https://evil.example", "pcx.example.com", "", "https://pcx.example.com"))
        self.assertFalse(allowed("null", "pcx.example.com", "", ""))

    def test_api_origin_rules(self) -> None:
        sessions = [
            SessionConfig(name="a", port=7681, title="a", tmux_session="a", workdir="/"),
            SessionConfig(
                name="b",
                port=7682,
                title="b",
                tmux_session="b",
                workdir="/",
                proxy_enabled=True,
                proxy_port=8781,
                public_url="https://pcx.example.com",
            ),
        ]
        allowed = server.origin_allowed
        self.assertTrue(allowed("", "100.64.0.1:7680", sessions))
        self.assertTrue(allowed("http://100.64.0.1:7681", "100.64.0.1:7680", sessions))
        self.assertTrue(allowed("http://127.0.0.1:8781", "127.0.0.1:7680", sessions))
        self.assertTrue(allowed("https://pcx.example.com", "127.0.0.1:7680", sessions))
        self.assertFalse(allowed("http://evil.example:7681", "100.64.0.1:7680", sessions))
        self.assertFalse(allowed("http://100.64.0.1:9999", "100.64.0.1:7680", sessions))
        self.assertFalse(allowed("https://evil.example", "100.64.0.1:7680", sessions))

    def test_cloudflare_proxy_refuses_to_run_without_auth(self) -> None:
        write_session(
            SessionConfig(
                name="pub",
                port=free_port(),
                title="pub",
                tmux_session="pub",
                workdir=self.temp.name,
                mode="cloudflare",
                proxy_enabled=True,
                proxy_port=free_port(),
            )
        )

        with self.assertRaises(SystemExit) as raised:
            proxy.serve_proxy("pub")

        self.assertIn("without auth", str(raised.exception))


class ProxyIntegrationTests(ConfigDirTestCase):
    """Runs the real index API and proxy in-process against a fake ttyd backend."""

    def setUp(self) -> None:
        super().setUp()
        self.ttyd_port = free_port()
        self.index_port = free_port()
        self.proxy_port = free_port()
        self.session = SessionConfig(
            name="demo",
            port=self.ttyd_port,
            title="demo",
            tmux_session="phonecodex-test-missing-session",
            workdir=self.temp.name,
            index_port=self.index_port,
            mode="local",
            ttyd_bind_host="127.0.0.1",
            api_bind_host="127.0.0.1",
            proxy_enabled=True,
            proxy_port=self.proxy_port,
            api_base="origin",
            auth_username="phonecodex",
            auth_password_hash=proxy.hash_password("secret"),
        )
        write_session(self.session)

        class Proxy(proxy.ProxyHandler):
            session = self.session

        server.Handler.index_port = self.index_port
        self.servers = [
            server.ReusableThreadingTCPServer(("127.0.0.1", self.ttyd_port), FakeTtyd),
            server.ReusableThreadingTCPServer(("127.0.0.1", self.index_port), server.Handler),
            proxy.ReusableThreadingTCPServer(("127.0.0.1", self.proxy_port), Proxy),
        ]
        for httpd in self.servers:
            threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        for httpd in self.servers:
            httpd.shutdown()
            httpd.server_close()
        super().tearDown()

    def request(
        self,
        port: int,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        body: object | None = None,
        auth: bool = True,
    ) -> tuple[int, dict[str, str], str]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        all_headers = dict(headers or {})
        if auth:
            all_headers["Authorization"] = "Basic " + base64.b64encode(b"phonecodex:secret").decode("ascii")
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            all_headers.setdefault("Content-Type", "application/json")
        try:
            conn.request(method, path, body=data, headers=all_headers)
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read().decode("utf-8")
        finally:
            conn.close()

    def test_proxy_requires_auth_and_forwards_terminal_page(self) -> None:
        status, _, _ = self.request(self.proxy_port, "GET", "/", auth=False)
        self.assertEqual(status, 401)

        status, _, body = self.request(self.proxy_port, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("fake ttyd", body)

    def test_proxy_routes_api_and_maps_public_port(self) -> None:
        status, _, body = self.request(
            self.proxy_port,
            "GET",
            "/api/session?port=443",
            headers={"Origin": f"http://127.0.0.1:{self.proxy_port}"},
        )

        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["name"], "demo")

    def test_proxy_rejects_cross_site_requests_even_with_credentials(self) -> None:
        status, _, _ = self.request(
            self.proxy_port,
            "POST",
            "/api/paste",
            headers={"Origin": "https://evil.example", "Content-Type": "text/plain"},
            body={"session": "demo", "text": "echo pwned"},
        )

        self.assertEqual(status, 403)

    def test_api_rejects_foreign_origin_and_scopes_cors(self) -> None:
        status, headers, _ = self.request(
            self.index_port,
            "POST",
            "/api/key",
            headers={"Origin": "https://evil.example"},
            body={"session": "demo", "key": "enter"},
            auth=False,
        )
        self.assertEqual(status, 403)
        self.assertNotIn("Access-Control-Allow-Origin", headers)

        status, headers, _ = self.request(
            self.index_port,
            "OPTIONS",
            "/api/key",
            headers={"Origin": "https://evil.example"},
            auth=False,
        )
        self.assertEqual(status, 204)
        self.assertNotIn("Access-Control-Allow-Origin", headers)

        ttyd_origin = f"http://127.0.0.1:{self.ttyd_port}"
        status, headers, _ = self.request(
            self.index_port,
            "GET",
            f"/api/session?port={self.ttyd_port}",
            headers={"Origin": ttyd_origin},
            auth=False,
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), ttyd_origin)

    def test_api_rejects_non_object_json(self) -> None:
        status, _, body = self.request(self.index_port, "POST", "/api/key", body=["demo"], auth=False)

        self.assertEqual(status, 400)
        self.assertIn("JSON object", body)

    def test_proxy_returns_502_when_backend_is_down(self) -> None:
        self.servers[0].shutdown()
        self.servers[0].server_close()
        self.servers.pop(0)

        status, _, body = self.request(self.proxy_port, "GET", "/")

        self.assertEqual(status, 502)
        self.assertIn("not reachable", body)


if __name__ == "__main__":
    unittest.main()

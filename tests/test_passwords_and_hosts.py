from __future__ import annotations

import base64
import hashlib
import http.client
import threading
import unittest
from typing import ClassVar

from helpers import ConfigDirTestCase, free_port
from phonecodex import passwords, proxy, server
from phonecodex.config import SessionConfig, read_session, write_session


def legacy_hash(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode("ascii")


class PasswordHashTests(unittest.TestCase):
    def test_hash_is_salted_scrypt_and_verifies(self) -> None:
        first = passwords.hash_password("secret")
        second = passwords.hash_password("secret")

        self.assertTrue(first.startswith("scrypt$16384$8$1$"))
        self.assertNotEqual(first, second)
        self.assertTrue(passwords.verify_password("secret", first))
        self.assertTrue(passwords.verify_password("secret", second))
        self.assertFalse(passwords.verify_password("Secret", first))
        self.assertFalse(passwords.needs_rehash(first))

    def test_fixed_salt_is_deterministic(self) -> None:
        salt = b"0123456789abcdef"
        self.assertEqual(
            passwords.hash_password("pw", salt=salt),
            passwords.hash_password("pw", salt=salt),
        )

    def test_legacy_sha256_hash_still_verifies_and_needs_rehash(self) -> None:
        stored = legacy_hash("secret")

        self.assertTrue(passwords.is_legacy_hash(stored))
        self.assertTrue(passwords.verify_password("secret", stored))
        self.assertTrue(passwords.verify_password("secret", stored.upper()))
        self.assertFalse(passwords.verify_password("wrong", stored))
        self.assertTrue(passwords.needs_rehash(stored))

    def test_weaker_scrypt_parameters_need_rehash(self) -> None:
        salt = base64.b64encode(b"s" * 16).decode()
        digest = hashlib.scrypt(b"pw", salt=b"s" * 16, n=1024, r=8, p=1, dklen=32)
        stored = f"scrypt$1024$8$1${salt}${base64.b64encode(digest).decode()}"

        self.assertTrue(passwords.verify_password("pw", stored))
        self.assertTrue(passwords.needs_rehash(stored))

    def test_malformed_or_hostile_hashes_are_rejected(self) -> None:
        good = passwords.hash_password("pw")
        _, n, r, p, salt, digest = good.split("$")
        cases = [
            "",
            "not-a-hash",
            "md5$abc",
            "scrypt$16384$8$1$!!!$!!!",
            f"scrypt$1000$8$1${salt}${digest}",  # n is not a power of two
            f"scrypt$1048576$8$1${salt}${digest}",  # would need 1 GiB of memory
            f"scrypt$16384$8$99${salt}${digest}",
            f"scrypt${n}${r}${p}${salt}$",
            f"bcrypt${n}${r}${p}${salt}${digest}",
        ]
        for stored in cases:
            with self.subTest(stored=stored):
                self.assertFalse(passwords.verify_password("pw", stored))
        self.assertFalse(passwords.needs_rehash(""))


class ProxyHashUpgradeTests(ConfigDirTestCase):
    def test_upgrade_session_hash_rewrites_only_the_expected_old_hash(self) -> None:
        old = legacy_hash("secret")
        write_session(
            SessionConfig(name="demo", port=1, title="demo", tmux_session="demo", workdir="/", auth_password_hash=old)
        )

        self.assertIsNone(proxy.upgrade_session_hash("demo", "someone-elses-hash", "secret"))
        updated = proxy.upgrade_session_hash("demo", old, "secret")

        self.assertIsNotNone(updated)
        stored = read_session("demo").auth_password_hash
        self.assertTrue(stored.startswith("scrypt$"))
        self.assertTrue(passwords.verify_password("secret", stored))
        # A second call is a no-op: the file no longer holds the old hash.
        self.assertIsNone(proxy.upgrade_session_hash("demo", old, "secret"))

    def test_verified_credentials_are_cached_per_hash(self) -> None:
        stored = passwords.hash_password("secret")
        header = basic("phonecodex", "secret")

        self.assertTrue(proxy.verify_basic_auth(header, "phonecodex", stored))
        self.assertTrue(proxy.verify_basic_auth(header, "phonecodex", stored))
        # The cache is keyed by the stored hash, so a new password is checked afresh.
        self.assertFalse(proxy.verify_basic_auth(header, "phonecodex", passwords.hash_password("other")))
        self.assertFalse(proxy.verify_basic_auth(header, "someone", stored))

    def test_proxy_login_upgrades_a_legacy_session_hash(self) -> None:
        ttyd_port, proxy_port = free_port(), free_port()
        session = SessionConfig(
            name="legacy",
            port=ttyd_port,
            title="legacy",
            tmux_session="legacy",
            workdir="/",
            mode="local",
            ttyd_bind_host="127.0.0.1",
            proxy_enabled=True,
            proxy_port=proxy_port,
            auth_username="phonecodex",
            auth_password_hash=legacy_hash("secret"),
        )
        write_session(session)

        class Proxy(proxy.ProxyHandler):
            pass

        Proxy.session = session
        httpd = proxy.ReusableThreadingTCPServer(("127.0.0.1", proxy_port), Proxy)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            for credentials, expected in ((basic("phonecodex", "wrong"), 401), (basic("phonecodex", "secret"), 502)):
                conn = http.client.HTTPConnection("127.0.0.1", proxy_port, timeout=5)
                conn.request("GET", "/", headers={"Authorization": credentials})
                status = conn.getresponse().status
                conn.close()
                # 502: auth passed and the (absent) ttyd backend was tried.
                self.assertEqual(status, expected)
        finally:
            httpd.shutdown()
            httpd.server_close()

        stored = read_session("legacy").auth_password_hash
        self.assertTrue(stored.startswith("scrypt$"))
        self.assertTrue(passwords.verify_password("secret", stored))
        self.assertEqual(Proxy.session.auth_password_hash, stored)


class HostAllowlistTests(ConfigDirTestCase):
    sessions: ClassVar[list[SessionConfig]] = [
        SessionConfig(
            name="a", port=7681, title="a", tmux_session="a", workdir="/", public_url="https://pcx.example.com"
        ),
        SessionConfig(
            name="b", port=7682, title="b", tmux_session="b", workdir="/", cloudflare_hostname="b.example.org"
        ),
    ]
    names = frozenset({"localhost", "devbox", "devbox.tail1234.ts.net"})

    def allowed(self, host: str, extra: set[str] | None = None) -> bool:
        return server.host_allowed(host, self.sessions, machine_names=self.names, extra_hosts=extra or set())

    def test_ip_literals_and_local_names_are_allowed(self) -> None:
        for host in ("127.0.0.1:7680", "100.64.0.1:7680", "[::1]:7680", "localhost:7680", "app.localhost", ""):
            with self.subTest(host=host):
                self.assertTrue(self.allowed(host))

    def test_machine_session_and_extra_names_are_allowed(self) -> None:
        self.assertTrue(self.allowed("devbox:7680"))
        self.assertTrue(self.allowed("DEVBOX.tail1234.ts.net.:7680"))
        self.assertTrue(self.allowed("pcx.example.com"))
        self.assertTrue(self.allowed("b.example.org"))
        self.assertTrue(self.allowed("my-alias:7680", {"my-alias"}))

    def test_rebinding_names_are_refused(self) -> None:
        for host in (
            "evil.example:7680",
            "devbox.evil.example",
            "127.0.0.1.nip.io:7680",
            "pcx.example.com.evil.example",
        ):
            with self.subTest(host=host):
                self.assertFalse(self.allowed(host))

    def test_extra_hosts_come_from_env(self) -> None:
        import os

        os.environ["PHONECODEX_ALLOWED_HOSTS"] = " Alias.Lan , other "
        try:
            self.assertEqual(server.extra_allowed_hosts(), {"alias.lan", "other"})
        finally:
            os.environ.pop("PHONECODEX_ALLOWED_HOSTS", None)

    def test_api_refuses_rebound_host_without_cors(self) -> None:
        port = free_port()
        server.Handler.index_port = port
        httpd = server.ReusableThreadingTCPServer(("127.0.0.1", port), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(
                "GET",
                "/api/capture?session=demo",
                headers={"Host": f"evil.example:{port}", "Origin": f"http://evil.example:{port}"},
            )
            response = conn.getresponse()
            body = response.read().decode()
            conn.close()
            self.assertEqual(response.status, 403)
            self.assertIn("host not allowed", body)
            self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))

            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/api/session?port=1")
            self.assertEqual(conn.getresponse().status, 404)
            conn.close()
        finally:
            httpd.shutdown()
            httpd.server_close()


class SessionFileTests(ConfigDirTestCase):
    def test_unknown_keys_are_ignored_and_missing_required_keys_are_reported(self) -> None:
        from phonecodex.config import normalize_session

        session = normalize_session(
            {"name": "n", "port": 7681, "title": "t", "tmux_session": "n", "workdir": "/", "future_option": True}
        )
        self.assertEqual(session.name, "n")
        self.assertEqual(session.index_port, 7680)

        with self.assertRaises(SystemExit) as raised:
            normalize_session({"name": "n"})
        self.assertIn("port", str(raised.exception))

    def test_index_row_escapes_each_value_once(self) -> None:
        session = SessionConfig(
            name="demo",
            port=7681,
            title="demo",
            tmux_session="demo",
            workdir="/tmp/<b>&",
            public_url="https://pcx.example.com/?a=1&b=2",
        )

        row = server.session_row(session)

        self.assertIn('href="https://pcx.example.com/?a=1&amp;b=2"', row)
        self.assertIn("/tmp/&lt;b&gt;&amp;", row)
        self.assertNotIn("&amp;amp;", row)


if __name__ == "__main__":
    unittest.main()

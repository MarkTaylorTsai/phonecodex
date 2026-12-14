from __future__ import annotations

import base64
import dataclasses
import functools
import hashlib
import hmac
import http.client
import http.server
import os
import select
import socket
import socketserver
import sys
import threading
import urllib.parse
from collections import OrderedDict
from dataclasses import dataclass

from .config import SessionConfig, parse_env_file, read_session, write_session
from .passwords import hash_password, needs_rehash, verify_password

__all__ = [
    "DEFAULT_AUTH_USER",
    "ProxyHandler",
    "effective_auth",
    "hash_password",
    "origin_allowed",
    "serve_proxy",
    "upgrade_session_hash",
    "verify_basic_auth",
]

DEFAULT_AUTH_USER = "phonecodex"
HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


@dataclass(frozen=True)
class ProxyTarget:
    host: str
    port: int


class _VerifiedCredentials:
    """Remember recently verified Basic credentials.

    Browsers send the Authorization header with every request and WebSocket,
    and scrypt is deliberately slow, so a successful check is cached. Keys are
    an HMAC under a per-process random key, so the cache never holds the
    header or the password itself.
    """

    def __init__(self, max_entries: int = 128) -> None:
        self._key = os.urandom(32)
        self._entries: OrderedDict[bytes, None] = OrderedDict()
        self._max_entries = max_entries
        self._lock = threading.Lock()

    def _digest(self, header: str, username: str, password_hash: str) -> bytes:
        message = "\0".join((header, username, password_hash)).encode("utf-8")
        return hmac.new(self._key, message, hashlib.sha256).digest()

    def contains(self, header: str, username: str, password_hash: str) -> bool:
        key = self._digest(header, username, password_hash)
        with self._lock:
            if key in self._entries:
                self._entries.move_to_end(key)
                return True
        return False

    def add(self, header: str, username: str, password_hash: str) -> None:
        key = self._digest(header, username, password_hash)
        with self._lock:
            self._entries[key] = None
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


_verified = _VerifiedCredentials()


def decode_basic_auth(header: str) -> tuple[str, str] | None:
    """Return ``(user, password)`` from a Basic Authorization header, or None."""

    if not header.startswith("Basic "):
        return None
    try:
        decoded = base64.b64decode(header.split(" ", 1)[1], validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    supplied_user, sep, supplied_password = decoded.partition(":")
    if not sep:
        return None
    return supplied_user, supplied_password


def verify_basic_auth(header: str, username: str, password_hash: str) -> bool:
    """Check a Basic auth header. An empty password hash means auth is disabled."""

    if not password_hash:
        return True
    username = username or DEFAULT_AUTH_USER
    if _verified.contains(header, username, password_hash):
        return True
    credentials = decode_basic_auth(header)
    if credentials is None:
        return False
    supplied_user, supplied_password = credentials
    user_ok = hmac.compare_digest(supplied_user.encode("utf-8"), username.encode("utf-8"))
    password_ok = verify_password(supplied_password, password_hash)
    if user_ok and password_ok:
        _verified.add(header, username, password_hash)
        return True
    return False


def origin_allowed(origin: str, host: str, forwarded_host: str, public_url: str) -> bool:
    """Return True when a browser Origin is the proxy's own public origin.

    Browsers send cached Basic credentials with cross-site requests, so the
    proxy only accepts requests that carry no Origin (curl, scripts) or whose
    Origin matches the host the browser used to reach it.
    """

    if not origin:
        return True
    parsed = urllib.parse.urlsplit(origin)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    netloc = parsed.netloc.lower()
    candidates = {value.strip().lower() for value in (host, forwarded_host.split(",")[0]) if value}
    if public_url:
        public = urllib.parse.urlsplit(public_url)
        if public.scheme == parsed.scheme and public.netloc.lower() == netloc:
            return True
    return netloc in candidates


def effective_auth(session: SessionConfig) -> tuple[str, str]:
    env_values = parse_env_file()
    username = (
        os.environ.get("PHONECODEX_AUTH_USER") or session.auth_username or env_values.get("PHONECODEX_AUTH_USER", "")
    )
    password = os.environ.get("PHONECODEX_AUTH_PASSWORD") or env_values.get("PHONECODEX_AUTH_PASSWORD", "")
    password_hash = _hash_for_env_password(password) if password else session.auth_password_hash
    if password_hash and not username:
        username = DEFAULT_AUTH_USER
    return username, password_hash


@functools.lru_cache(maxsize=4)
def _hash_for_env_password(password: str) -> str:
    # Hash a password from the environment once per process, not per request.
    return hash_password(password)


def upgrade_session_hash(name: str, old_hash: str, password: str) -> SessionConfig | None:
    """Replace an outdated stored hash with a scrypt hash after a successful login.

    The session file is re-read first and only rewritten when it still holds
    ``old_hash``, so a password changed meanwhile by the CLI is never undone.
    Returns the updated session, or None when nothing was written.
    """

    try:
        current = read_session(name)
    except SystemExit:
        return None
    if current.auth_password_hash != old_hash or not needs_rehash(old_hash):
        return None
    updated = dataclasses.replace(current, auth_password_hash=hash_password(password))
    try:
        write_session(updated)
    except OSError:
        return None
    return updated


class ReusableThreadingTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    allow_reuse_port = True
    daemon_threads = True


class ProxyHandler(http.server.BaseHTTPRequestHandler):
    session: SessionConfig

    _upgrade_lock = threading.Lock()

    def _auth_ok(self) -> bool:
        username, password_hash = effective_auth(self.session)
        header = self.headers.get("Authorization", "")
        if not verify_basic_auth(header, username, password_hash):
            return False
        if password_hash and password_hash == self.session.auth_password_hash and needs_rehash(password_hash):
            self._upgrade_stored_hash(header, password_hash)
        return True

    def _upgrade_stored_hash(self, header: str, old_hash: str) -> None:
        credentials = decode_basic_auth(header)
        if credentials is None:
            return
        with self._upgrade_lock:
            if self.session.auth_password_hash != old_hash:
                return
            updated = upgrade_session_hash(self.session.name, old_hash, credentials[1])
            if updated is not None:
                type(self).session = updated
                print(f"upgraded the stored password hash for {updated.name} to scrypt", file=sys.stderr, flush=True)

    def _send_auth_required(self) -> None:
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="PhoneCodex"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"authentication required\n")

    def _origin_ok(self) -> bool:
        return origin_allowed(
            self.headers.get("Origin", ""),
            self.headers.get("Host", ""),
            self.headers.get("X-Forwarded-Host", ""),
            self.session.public_url,
        )

    def _send_plain(self, status: int, message: str) -> None:
        body = (message + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _is_api_path(self) -> bool:
        return self.path.startswith("/api/") or self.path.startswith("/mobile-toolbar.js")

    def _target_for_path(self) -> ProxyTarget:
        if self._is_api_path():
            return ProxyTarget(self.session.api_bind_host or "127.0.0.1", self.session.index_port)
        return ProxyTarget(self.session.ttyd_bind_host or "127.0.0.1", self.session.port)

    def _backend_path(self) -> str:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/api/session":
            return self.path
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        port = query.get("port", [""])[0]
        if port in {"", "80", "443"}:
            query["port"] = [str(self.session.proxy_port or self.session.port)]
        return urllib.parse.urlunparse(
            (
                "",
                "",
                parsed.path,
                parsed.params,
                urllib.parse.urlencode(query, doseq=True),
                parsed.fragment,
            )
        )

    def _forward_headers(self, target: ProxyTarget) -> dict[str, str]:
        headers: dict[str, str] = {}
        for key, value in self.headers.items():
            lower = key.lower()
            if lower in {"authorization", "proxy-authorization", "host"}:
                continue
            if lower == "origin" and self._is_api_path():
                # The proxy already checked the Origin; the API sees a same-host request.
                continue
            headers[key] = value
        headers["Host"] = f"{target.host}:{target.port}"
        if "Origin" in headers and target.port == self.session.port:
            headers["Origin"] = f"http://{target.host}:{target.port}"
        return headers

    def _proxy_http(self) -> None:
        target = self._target_for_path()
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            self._send_plain(400, "invalid Content-Length")
            return
        if length < 0:
            self._send_plain(400, "invalid Content-Length")
            return
        body = self.rfile.read(length) if length else None
        conn = http.client.HTTPConnection(target.host, target.port, timeout=20)
        try:
            try:
                conn.request(self.command, self._backend_path(), body=body, headers=self._forward_headers(target))
                response = conn.getresponse()
                data = response.read()
            except OSError:
                self._send_plain(502, f"PhoneCodex backend is not reachable on {target.host}:{target.port}")
                return
            self.send_response(response.status, response.reason)
            for key, value in response.getheaders():
                lower = key.lower()
                if lower in {"server", "date", "content-length"} or lower in HOP_BY_HOP_HEADERS:
                    continue
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
        finally:
            conn.close()

    def _proxy_upgrade(self) -> None:
        target = self._target_for_path()
        try:
            upstream = socket.create_connection((target.host, target.port), timeout=20)
        except OSError:
            self._send_plain(502, f"PhoneCodex backend is not reachable on {target.host}:{target.port}")
            return
        self.close_connection = True
        try:
            headers = self._forward_headers(target)
            header_lines = [f"{self.command} {self._backend_path()} {self.request_version}"]
            header_lines.extend(f"{key}: {value}" for key, value in headers.items())
            header_lines.append("")
            header_lines.append("")
            upstream.sendall("\r\n".join(header_lines).encode("utf-8"))

            sockets = [self.connection, upstream]
            while True:
                readable, _, exceptional = select.select(sockets, [], sockets, 60)
                if exceptional:
                    break
                if not readable:
                    continue
                for sock in readable:
                    try:
                        data = sock.recv(65536)
                        if not data:
                            return
                        (upstream if sock is self.connection else self.connection).sendall(data)
                    except OSError:
                        return
        finally:
            upstream.close()

    def _handle(self) -> None:
        if not self._auth_ok():
            self._send_auth_required()
            return
        if not self._origin_ok():
            self._send_plain(403, "cross-origin request rejected")
            return
        if self.headers.get("Upgrade", "").lower() == "websocket":
            self._proxy_upgrade()
            return
        self._proxy_http()

    def do_GET(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()

    def do_OPTIONS(self) -> None:
        self._handle()

    def do_HEAD(self) -> None:
        self._handle()

    def log_message(self, format: str, *args: object) -> None:
        return


def serve_proxy(name: str, bind_host: str | None = None, port: int | None = None) -> None:
    session = read_session(name)

    class Handler(ProxyHandler):
        pass

    Handler.session = session
    bind = bind_host or session.proxy_bind_host or "127.0.0.1"
    listen_port = port or session.proxy_port
    if not listen_port:
        raise SystemExit(f"session has no proxy_port: {name}")
    _, password_hash = effective_auth(session)
    if not password_hash:
        if session.mode == "cloudflare":
            raise SystemExit(
                f"refusing to run a public cloudflare proxy without auth for {name}; "
                "run `phonecodex auth init --generate` or pass --auth-password-env"
            )
        print(f"warning: proxy for {name} has no password; anyone who can reach it gets the terminal", file=sys.stderr)
    elif password_hash == session.auth_password_hash and needs_rehash(password_hash):
        print(
            f"note: {name} has an old unsalted password hash; it is upgraded to scrypt on the next successful login",
            file=sys.stderr,
        )
    with ReusableThreadingTCPServer((bind, listen_port), Handler) as httpd:
        print(f"PhoneCodex proxy listening on http://{bind}:{listen_port}/ for {name}", flush=True)
        httpd.serve_forever()

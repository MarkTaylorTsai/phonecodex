from __future__ import annotations

import html
import http.server
import ipaddress
import json
import os
import socket
import socketserver
import subprocess
import threading
import time
import urllib.parse

from .config import (
    DEFAULT_INDEX_PORT,
    MAX_PASTE_BYTES,
    SessionConfig,
    all_sessions,
    default_bind_host,
    display_host_for_session,
    find_session_by_port,
    parse_env_file,
    read_session,
    tailscale_dns_name,
)
from .toolbar import toolbar_js

KEY_MAP = {
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "home": "Home",
    "end": "End",
    "pgup": "PageUp",
    "pgdn": "PageDown",
    "enter": "Enter",
    "tab": "Tab",
    "esc": "Escape",
    "backspace": "BSpace",
    "delete": "Delete",
    "ctrl-c": "C-c",
    "ctrl-d": "C-d",
    "ctrl-a": "C-a",
    "ctrl-e": "C-e",
    "ctrl-u": "C-u",
    "ctrl-k": "C-k",
    "ctrl-l": "C-l",
}


def tmux_session_exists(name: str) -> bool:
    result = subprocess.run(
        ["tmux", "has-session", "-t", name],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return result.returncode == 0


def tmux_target(name: str) -> str:
    return f"{name}:0.0"


def tmux_send_key(name: str, key: str) -> None:
    mapped = KEY_MAP.get(key)
    if mapped is None:
        raise ValueError("unsupported key")
    subprocess.run(["tmux", "send-keys", "-t", tmux_target(name), mapped], check=True)


def tmux_paste_buffer(name: str, text: str, submit: bool = False) -> None:
    encoded = text.encode("utf-8")
    if len(encoded) > MAX_PASTE_BYTES:
        raise ValueError("paste is too large")
    subprocess.run(
        ["tmux", "load-buffer", "-b", "phonecodex-paste", "-"],
        input=encoded,
        check=True,
    )
    subprocess.run(
        ["tmux", "paste-buffer", "-d", "-p", "-r", "-b", "phonecodex-paste", "-t", tmux_target(name)],
        check=True,
    )
    if submit:
        subprocess.run(["tmux", "send-keys", "-t", tmux_target(name), "Enter"], check=True)


def tmux_paste_text(name: str, text: str, submit: bool = False) -> None:
    encoded = text.encode("utf-8")
    if len(encoded) > MAX_PASTE_BYTES:
        raise ValueError("paste is too large")
    target = tmux_target(name)
    try:
        for line in text.splitlines(keepends=True):
            body = line.rstrip("\r\n")
            for start in range(0, len(body), 500):
                chunk = body[start : start + 500]
                if chunk:
                    subprocess.run(["tmux", "send-keys", "-t", target, "-l", chunk], check=True)
            if line.endswith(("\n", "\r")):
                subprocess.run(["tmux", "send-keys", "-t", target, "Enter"], check=True)
        if submit:
            subprocess.run(["tmux", "send-keys", "-t", target, "Enter"], check=True)
    except subprocess.CalledProcessError:
        tmux_paste_buffer(name, text, submit)


def tmux_capture(name: str) -> str:
    result = subprocess.run(
        ["tmux", "capture-pane", "-p", "-S", "-200", "-t", name],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
    )
    return result.stdout


def active_state(session: SessionConfig) -> str:
    if tmux_session_exists(session.tmux_session):
        return "tmux"
    return "stopped"


class ReusableThreadingTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    allow_reuse_port = True
    daemon_threads = True


def _split_host(value: str) -> tuple[str, int | None]:
    parsed = urllib.parse.urlsplit("//" + value.strip())
    try:
        return (parsed.hostname or "").lower(), parsed.port
    except ValueError:
        return (parsed.hostname or "").lower(), None


_MACHINE_NAMES_TTL = 60.0
_machine_names_lock = threading.Lock()
_machine_names_cache: tuple[float, frozenset[str]] = (0.0, frozenset())


def _machine_host_names() -> frozenset[str]:
    """Names this machine answers to: its hostname and its Tailscale MagicDNS name.

    Looking up the MagicDNS name runs ``tailscale status``, so the result is
    cached for a minute.
    """

    global _machine_names_cache
    with _machine_names_lock:
        stamp, names = _machine_names_cache
        if names and time.monotonic() - stamp < _MACHINE_NAMES_TTL:
            return names
        found = {"localhost"}
        hostname = socket.gethostname().strip().lower()
        if hostname:
            found.update({hostname, f"{hostname}.local"})
        dns_name = tailscale_dns_name().strip().lower().rstrip(".")
        if dns_name:
            found.add(dns_name)
        names = frozenset(found)
        _machine_names_cache = (time.monotonic(), names)
        return names


def extra_allowed_hosts() -> set[str]:
    """Host names from ``PHONECODEX_ALLOWED_HOSTS`` (environment or env file), comma-separated."""

    raw = os.environ.get("PHONECODEX_ALLOWED_HOSTS") or parse_env_file().get("PHONECODEX_ALLOWED_HOSTS", "")
    return {item.strip().lower().rstrip(".") for item in raw.split(",") if item.strip()}


def host_allowed(
    host_header: str,
    sessions: list[SessionConfig] | None = None,
    *,
    machine_names: frozenset[str] | None = None,
    extra_hosts: set[str] | None = None,
) -> bool:
    """Decide whether the API should answer a request sent to ``host_header``.

    This blocks DNS rebinding: a page on an attacker's domain that re-points
    its DNS name at this machine still sends its own name as Host, so the
    request is refused. IP addresses, localhost, this machine's hostname and
    MagicDNS name, the hosts of session public URLs and Cloudflare hostnames,
    and anything in ``PHONECODEX_ALLOWED_HOSTS`` are accepted. A request with
    no Host header (HTTP/1.0 clients) is allowed; browsers always send one.
    """

    if not host_header.strip():
        return True
    host, _ = _split_host(host_header)
    host = host.rstrip(".")
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    if host == "localhost" or host.endswith(".localhost"):
        return True
    for session in all_sessions() if sessions is None else sessions:
        if session.public_url and (urllib.parse.urlsplit(session.public_url).hostname or "").lower() == host:
            return True
        if session.cloudflare_hostname and session.cloudflare_hostname.strip().lower().rstrip(".") == host:
            return True
    if host in (extra_allowed_hosts() if extra_hosts is None else extra_hosts):
        return True
    return host in (_machine_host_names() if machine_names is None else machine_names)


def origin_allowed(origin: str, host_header: str, sessions: list[SessionConfig] | None = None) -> bool:
    """Decide whether a browser Origin may call the toolbar API.

    The API can type into terminals, so it only answers pages that PhoneCodex
    itself serves: a session's ttyd or proxy port on the same host the request
    was sent to, or a session's configured public URL. Requests without an
    Origin header (curl, the CLI, the proxy after its own check) are allowed.
    """

    if not origin:
        return True
    parsed = urllib.parse.urlsplit(origin)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    try:
        origin_port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return False
    origin_host = parsed.hostname.lower()
    request_host, _ = _split_host(host_header)
    for session in all_sessions() if sessions is None else sessions:
        if session.public_url:
            public = urllib.parse.urlsplit(session.public_url)
            if public.scheme == parsed.scheme and public.netloc.lower() == parsed.netloc.lower():
                return True
        session_ports = {session.port, session.proxy_port} - {0}
        if origin_host == request_host and origin_port in session_ports:
            return True
    return False


def session_url(session: SessionConfig) -> str:
    """The URL a phone should open for a session."""

    if session.public_url:
        return session.public_url.rstrip("/")
    port = session.proxy_port if session.proxy_enabled else session.port
    return f"http://{display_host_for_session(session)}:{port}/"


def session_row(session: SessionConfig) -> str:
    """One HTML table row for the session index page; every value is escaped once."""

    return (
        "<tr>"
        f'<td><a href="{html.escape(session_url(session))}">{html.escape(session.name)}</a></td>'
        f"<td>{session.port}</td>"
        f"<td>{html.escape(active_state(session))}</td>"
        f"<td>{html.escape(session.workdir)}</td>"
        f"<td><code>phonecodex attach {html.escape(session.name)}</code></td>"
        "</tr>"
    )


class Handler(http.server.BaseHTTPRequestHandler):
    index_port = DEFAULT_INDEX_PORT

    def request_origin(self) -> str:
        return self.headers.get("Origin", "") if self.headers else ""

    def origin_ok(self) -> bool:
        return origin_allowed(self.request_origin(), self.headers.get("Host", ""))

    def host_ok(self) -> bool:
        if host_allowed(self.headers.get("Host", "")):
            return True
        self.send_json(403, {"error": "host not allowed; add it to PHONECODEX_ALLOWED_HOSTS"})
        return False

    def add_cors_headers(self) -> None:
        origin = self.request_origin()
        if not origin or not host_allowed(self.headers.get("Host", "")) or not self.origin_ok():
            return
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def send_text(self, status: int, text: str, content_type: str = "text/plain; charset=utf-8") -> None:
        encoded = text.encode("utf-8")
        self.send_response(status)
        self.add_cors_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def send_json(self, status: int, payload: dict[str, object]) -> None:
        self.send_text(status, json.dumps(payload), "application/json; charset=utf-8")

    def read_json(self) -> dict[str, object]:
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError as error:
            raise ValueError("invalid Content-Length") from error
        if length < 0:
            raise ValueError("invalid Content-Length")
        if length > MAX_PASTE_BYTES + 8192:
            raise ValueError("request is too large")
        raw = self.rfile.read(length)
        payload = json.loads(raw.decode("utf-8") or "{}")
        if not isinstance(payload, dict):
            raise ValueError("request body must be a JSON object")
        return payload

    def do_OPTIONS(self) -> None:
        if not self.host_ok():
            return
        self.send_response(204)
        self.add_cors_headers()
        self.end_headers()

    def do_GET(self) -> None:
        if not self.host_ok():
            return
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/api/") and not self.origin_ok():
            self.send_json(403, {"error": "origin not allowed"})
            return

        if parsed.path == "/mobile-toolbar.js":
            self.send_text(200, toolbar_js(self.index_port), "application/javascript; charset=utf-8")
            return

        if parsed.path == "/api/session":
            query = urllib.parse.parse_qs(parsed.query)
            port = query.get("port", [""])[0]
            session = find_session_by_port(port)
            if session is None:
                self.send_json(404, {"error": "session not found"})
                return
            self.send_json(
                200,
                {
                    "name": session.name,
                    "port": session.port,
                    "dir": session.workdir,
                    "tmux_session": session.tmux_session,
                },
            )
            return

        if parsed.path == "/api/capture":
            query = urllib.parse.parse_qs(parsed.query)
            name = query.get("session", [""])[0]
            try:
                session = read_session(name)
            except SystemExit:
                self.send_json(404, {"error": "session not found"})
                return
            if not tmux_session_exists(session.tmux_session):
                self.send_json(404, {"error": "tmux session not found"})
                return
            try:
                self.send_json(200, {"text": tmux_capture(session.tmux_session)})
            except subprocess.CalledProcessError:
                self.send_json(500, {"error": "capture failed"})
            return

        if parsed.path not in {"/", "/index.html"}:
            self.send_error(404)
            return

        rows = "\n".join(session_row(session) for session in all_sessions())
        body = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="refresh" content="15">
  <title>PhoneCodex Sessions</title>
  <style>
    body {{ font-family: system-ui, sans-serif; margin: 24px; background: #101114; color: #f4f4f5; }}
    h1 {{ font-size: 22px; margin: 0 0 16px; }}
    table {{ border-collapse: collapse; width: 100%; }}
    th, td {{ border-bottom: 1px solid #2a2d34; padding: 10px 8px; text-align: left; }}
    th {{ color: #a1a1aa; font-weight: 600; }}
    a {{ color: #7dd3fc; text-decoration: none; font-weight: 600; }}
    code {{ color: #d4d4d8; }}
  </style>
</head>
<body>
  <h1>PhoneCodex Sessions</h1>
  <table>
    <thead><tr><th>Name</th><th>Port</th><th>Status</th><th>Directory</th><th>Desktop</th></tr></thead>
    <tbody>{rows}</tbody>
  </table>
</body>
</html>"""
        self.send_text(200, body, "text/html; charset=utf-8")
        return

    def do_POST(self) -> None:
        if not self.host_ok():
            return
        parsed = urllib.parse.urlparse(self.path)
        if not self.origin_ok():
            self.send_json(403, {"error": "origin not allowed"})
            return
        try:
            payload = self.read_json()
        except (ValueError, UnicodeDecodeError) as error:
            self.send_json(400, {"error": str(error)})
            return

        try:
            session = read_session(str(payload.get("session", "")))
        except SystemExit:
            self.send_json(404, {"error": "session not found"})
            return
        if not tmux_session_exists(session.tmux_session):
            self.send_json(404, {"error": "tmux session not found"})
            return

        try:
            if parsed.path == "/api/key":
                tmux_send_key(session.tmux_session, str(payload.get("key", "")))
                self.send_json(200, {"ok": True})
                return
            if parsed.path == "/api/paste":
                tmux_paste_text(
                    session.tmux_session,
                    str(payload.get("text", "")),
                    bool(payload.get("submit", False)),
                )
                self.send_json(200, {"ok": True})
                return
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
            return
        except subprocess.CalledProcessError:
            self.send_json(500, {"error": "tmux command failed"})
            return

        self.send_json(404, {"error": "not found"})

    def log_message(self, format: str, *args: object) -> None:
        return


def serve_index(bind_host: str | None = None, index_port: int = DEFAULT_INDEX_PORT) -> None:
    bind = bind_host or default_bind_host()
    Handler.index_port = index_port
    with ReusableThreadingTCPServer((bind, index_port), Handler) as httpd:
        print(f"PhoneCodex index listening on http://{bind}:{index_port}/", flush=True)
        httpd.serve_forever()

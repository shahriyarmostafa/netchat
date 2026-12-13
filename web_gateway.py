"""Multi-device HTTPS Web Gateway bridging mobile/desktop browsers to ChatServer."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import os
import queue
import secrets
import ssl
import sys
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlparse

from client_gui import ClientBridge, WEB_CLIENT_PATH
from file_store import FileStore, MAX_CHUNK_BYTES, SAFE_INLINE_MIMES
from protocol import (
    DEFAULT_CERT_FILE,
    DEFAULT_KEY_FILE,
    DEFAULT_PORT,
    create_server_ssl_context,
    get_local_ip,
)

DEFAULT_WEB_PORT = 8443
SESSION_COOKIE_NAME = "netchat_sid"
MAX_POST_BYTES = 16384
RATE_WINDOW_SEC = 60.0
RATE_MAX_FAILURES = 12

ASSETS_DIR = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets"))
_ASSET_MIMES = {
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
}

_CSP = (
    "default-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "media-src 'self' blob:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'"
)


class _GatewayHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that suppresses benign client-abort and TLS-probe errors."""

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(
            exc,
            (
                ConnectionAbortedError,
                ConnectionResetError,
                BrokenPipeError,
                ssl.SSLError,
                TimeoutError,
            ),
        ):
            return
        super().handle_error(request, client_address)


class WebGateway:
    """Serves the responsive web UI over HTTPS and isolates each browser session."""

    @dataclass
    class _SessionRecord:
        bridge: ClientBridge
        last_activity: float = field(default_factory=time.monotonic)
        active_sse: int = 0

    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = DEFAULT_WEB_PORT,
        tcp_host: str = "127.0.0.1",
        tcp_port: int = DEFAULT_PORT,
        tcp_use_tls: bool = True,
        use_https: bool = True,
        certfile: str = DEFAULT_CERT_FILE,
        keyfile: str = DEFAULT_KEY_FILE,
        join_code: str = "",
        session_timeout_sec: float = 35.0,
        uploads_dir: Optional[str] = None,
        file_token: str = "",
        on_event: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        self.host = host
        self.port = port
        self.tcp_host = tcp_host
        self.tcp_port = tcp_port
        self.tcp_use_tls = tcp_use_tls
        self.use_https = use_https
        self.certfile = certfile
        self.keyfile = keyfile
        self.join_code = join_code.strip()
        self.session_timeout_sec = session_timeout_sec
        default_uploads = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uploads")
        self.file_store = FileStore(uploads_dir or default_uploads)
        self.file_token = file_token or secrets.token_urlsafe(24)
        self.on_event = on_event

        self._lock = threading.RLock()
        self._sessions: dict[str, WebGateway._SessionRecord] = {}
        self._failed_attempts: dict[str, list[float]] = {}
        self._httpd: Optional[_GatewayHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._reaper_thread: Optional[threading.Thread] = None
        self.shutdown_event = threading.Event()

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._httpd is not None

    @property
    def bound_port(self) -> int:
        with self._lock:
            if self._httpd is not None:
                return int(self._httpd.server_address[1])
            return self.port

    def set_join_code(self, join_code: str) -> None:
        with self._lock:
            self.join_code = join_code.strip()

    def get_join_code(self) -> str:
        with self._lock:
            return self.join_code

    def _emit(self, event_type: str, msg: str) -> None:
        if self.on_event is not None:
            try:
                self.on_event(event_type, msg)
            except Exception:
                pass

    def _is_rate_limited(self, ip: str) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = [t for t in self._failed_attempts.get(ip, []) if now - t < RATE_WINDOW_SEC]
            if hits:
                self._failed_attempts[ip] = hits
            else:
                self._failed_attempts.pop(ip, None)
            return len(hits) >= RATE_MAX_FAILURES

    def _record_failure(self, ip: str) -> None:
        now = time.monotonic()
        with self._lock:
            hits = [t for t in self._failed_attempts.get(ip, []) if now - t < RATE_WINDOW_SEC]
            hits.append(now)
            self._failed_attempts[ip] = hits

    def _clear_failures(self, ip: str) -> None:
        with self._lock:
            self._failed_attempts.pop(ip, None)

    def _create_session(self, bridge: ClientBridge) -> str:
        sid = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions[sid] = WebGateway._SessionRecord(bridge=bridge)
        return sid

    def _get_session(self, sid: Optional[str]) -> Optional[ClientBridge]:
        if not sid:
            return None
        with self._lock:
            rec = self._sessions.get(sid)
            if rec is None:
                return None
            if not rec.bridge.connected:
                self._sessions.pop(sid, None)
                return None
            rec.last_activity = time.monotonic()
            return rec.bridge

    def _mark_sse(self, sid: Optional[str], delta: int) -> None:
        if not sid:
            return
        with self._lock:
            rec = self._sessions.get(sid)
            if rec is not None:
                rec.active_sse = max(0, rec.active_sse + delta)
                rec.last_activity = time.monotonic()

    def _remove_session(self, sid: Optional[str]) -> None:
        if not sid:
            return
        with self._lock:
            rec = self._sessions.pop(sid, None)
        if rec is not None:
            rec.bridge.shutdown()

    def _reap_loop(self) -> None:
        interval = min(2.0, max(0.1, self.session_timeout_sec / 2.0))
        while not self.shutdown_event.wait(interval):
            now = time.monotonic()
            expired_bridges: list[ClientBridge] = []
            with self._lock:
                for sid in list(self._sessions):
                    rec = self._sessions[sid]
                    is_dead = not rec.bridge.connected
                    is_idle = rec.active_sse <= 0 and (now - rec.last_activity) >= self.session_timeout_sec
                    if is_dead or is_idle:
                        self._sessions.pop(sid, None)
                        expired_bridges.append(rec.bridge)
                for ip in list(self._failed_attempts):
                    hits = [t for t in self._failed_attempts[ip] if now - t < RATE_WINDOW_SEC]
                    if hits:
                        self._failed_attempts[ip] = hits
                    else:
                        del self._failed_attempts[ip]
            for bridge in expired_bridges:
                bridge.shutdown()

    def start(self, blocking: bool = False) -> None:
        """Start the HTTPS/HTTP Web Gateway server."""
        with self._lock:
            if self._httpd is not None:
                return
            self.shutdown_event.clear()
            httpd = _GatewayHTTPServer((self.host, self.port), _make_gateway_handler(self))
            httpd.daemon_threads = True
            if self.use_https:
                ctx = create_server_ssl_context(self.certfile, self.keyfile)
                httpd.socket = ctx.wrap_socket(
                    httpd.socket, server_side=True, do_handshake_on_connect=False
                )
            self._httpd = httpd
            self.port = int(httpd.server_address[1])

        scheme = "https" if self.use_https else "http"
        self._emit(
            "info",
            f"Web Gateway listening on {scheme}://{get_local_ip()}:{self.port} (Mobile & Browser access)",
        )
        self._reaper_thread = threading.Thread(
            target=self._reap_loop, name="WebGateway-Reaper", daemon=True
        )
        self._reaper_thread.start()
        if blocking:
            httpd.serve_forever()
        else:
            self._thread = threading.Thread(
                target=httpd.serve_forever, name="WebGateway-HTTP", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        """Stop the Web Gateway and close all browser-backed TCP sessions."""
        self.shutdown_event.set()
        with self._lock:
            httpd = self._httpd
            self._httpd = None
            records = list(self._sessions.values())
            self._sessions.clear()

        for rec in records:
            rec.bridge.shutdown()

        if httpd is not None:
            try:
                httpd.shutdown()
            except OSError:
                pass
            try:
                httpd.server_close()
            except OSError:
                pass
        self.file_store.cleanup_partials()
        self._emit("info", "Web Gateway stopped.")


def _extract_session_id(cookie_header: Optional[str]) -> Optional[str]:
    if not cookie_header:
        return None
    cookie = SimpleCookie()
    try:
        cookie.load(cookie_header)
    except Exception:
        return None
    morsel = cookie.get(SESSION_COOKIE_NAME)
    return morsel.value if morsel else None


def _extract_client_ip(handler: BaseHTTPRequestHandler) -> str:
    peer_ip = handler.client_address[0]
    if peer_ip in ("127.0.0.1", "::1"):
        cf_ip = handler.headers.get("CF-Connecting-IP", "").strip()
        if cf_ip:
            return cf_ip
        xff = handler.headers.get("X-Forwarded-For", "").strip()
        if xff:
            first = xff.split(",", 1)[0].strip()
            if first:
                return first
    return peer_ip


def _make_gateway_handler(gateway: WebGateway):
    class GatewayHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _write_chunk(self, raw: bytes) -> None:
            self.wfile.write(f"{len(raw):x}\r\n".encode("ascii") + raw + b"\r\n")
            self.wfile.flush()

        def setup(self) -> None:
            if isinstance(self.request, ssl.SSLSocket):
                self.request.settimeout(5.0)
                self.request.do_handshake()
                self.request.settimeout(None)
            super().setup()

        def _send_security_headers(self, no_store: bool = False) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", _CSP)
            if no_store:
                self.send_header("Cache-Control", "no-store")

        def _send_json(
            self,
            status: int,
            data: dict[str, Any],
            extra_headers: Optional[list[tuple[str, str]]] = None,
        ) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._send_security_headers(no_store=True)
            if extra_headers:
                for key, val in extra_headers:
                    self.send_header(key, val)
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> tuple[Optional[dict[str, Any]], Optional[int]]:
            raw_len = self.headers.get("Content-Length", "0")
            try:
                length = int(raw_len)
            except ValueError:
                return None, 400
            if length < 0 or length > MAX_POST_BYTES:
                return None, 413
            if length == 0:
                return {}, None
            raw = self.rfile.read(length)
            try:
                return json.loads(raw.decode("utf-8")), None
            except ValueError:
                return None, 400

        def _cookie_attrs(self, max_age: Optional[int] = None) -> str:
            parts = ["HttpOnly", "SameSite=Lax", "Path=/"]
            if gateway.use_https:
                parts.append("Secure")
            if max_age is not None:
                parts.append(f"Max-Age={max_age}")
            return "; ".join(parts)

        def _authorize_file_request(self) -> tuple[bool, Optional[ClientBridge]]:
            sid = _extract_session_id(self.headers.get("Cookie"))
            bridge = gateway._get_session(sid)
            if bridge is not None:
                return True, bridge
            tok = self.headers.get("X-NetChat-File-Token", "").strip()
            if tok and hmac.compare_digest(tok.encode("utf-8"), gateway.file_token.encode("utf-8")):
                return True, None
            return False, None

        def _parse_range(self, range_hdr: str, size: int) -> tuple[str, int, int]:
            """Return ('full', 0, size-1), ('partial', start, end), or ('invalid', 0, 0)."""
            if not range_hdr:
                return "full", 0, max(0, size - 1)
            raw = range_hdr.strip().lower()
            if not raw.startswith("bytes="):
                return "invalid", 0, 0
            spec = raw[6:].split(",", 1)[0].strip()
            if "-" not in spec:
                return "invalid", 0, 0
            start_s, end_s = spec.split("-", 1)
            try:
                if not start_s:
                    suffix = int(end_s)
                    if suffix <= 0:
                        return "invalid", 0, 0
                    start = max(0, size - suffix)
                    end = size - 1
                else:
                    start = int(start_s)
                    end = int(end_s) if end_s else size - 1
            except ValueError:
                return "invalid", 0, 0
            if start < 0 or end < start or start >= size:
                return "invalid", 0, 0
            return "partial", start, min(end, size - 1)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)

            if parsed.path == "/":
                with open(WEB_CLIENT_PATH, "rb") as fh:
                    html = fh.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self._send_security_headers(no_store=False)
                self.end_headers()
                self.wfile.write(html)
                return

            if parsed.path.startswith("/assets/"):
                rel = parsed.path[len("/assets/"):].lstrip("/\\")
                real = os.path.realpath(os.path.join(ASSETS_DIR, rel))
                ext = os.path.splitext(real)[1].lower()
                if (
                    not rel
                    or not real.startswith(ASSETS_DIR + os.sep)
                    or not os.path.isfile(real)
                    or ext not in _ASSET_MIMES
                ):
                    self._send_json(404, {"ok": False, "reason": "Asset not found."})
                    return
                with open(real, "rb") as fh:
                    blob = fh.read()
                self.send_response(200)
                self.send_header("Content-Type", _ASSET_MIMES[ext])
                self.send_header("Content-Length", str(len(blob)))
                self.send_header("Cache-Control", "public, max-age=3600")
                self._send_security_headers(no_store=False)
                self.end_headers()
                self.wfile.write(blob)
                return

            if parsed.path == "/api/config":
                self._send_json(
                    200,
                    {
                        "mode": "gateway",
                        "require_join_code": bool(gateway.get_join_code()),
                        "https": gateway.use_https,
                    },
                )
                return

            if parsed.path == "/api/poll":
                sid = _extract_session_id(self.headers.get("Cookie"))
                bridge = gateway._get_session(sid)
                if bridge is None:
                    self._send_json(401, {"ok": False, "reason": "Unauthorized session."})
                    return
                try:
                    since = max(0, int((qs.get("since") or ["0"])[0]))
                except ValueError:
                    since = 0
                try:
                    timeout = min(20.0, max(0.0, float((qs.get("timeout") or ["15"])[0])))
                except ValueError:
                    timeout = 15.0

                gateway._mark_sse(sid, 1)
                try:
                    events, last_id = bridge.poll_events(since=since, timeout=timeout)
                finally:
                    gateway._mark_sse(sid, -1)

                self._send_json(
                    200,
                    {
                        "ok": True,
                        "events": events,
                        "last_id": last_id,
                        "connected": bridge.connected,
                    },
                )
                return

            if parsed.path.startswith("/api/files/"):
                ok, _ = self._authorize_file_request()
                if not ok:
                    self._send_json(401, {"ok": False, "reason": "Unauthorized session."})
                    return
                file_id = parsed.path[len("/api/files/"):].split("/", 1)[0]
                rec = gateway.file_store.get_file(file_id)
                if rec is None:
                    self._send_json(404, {"ok": False, "reason": "File not found."})
                    return

                force_dl = (qs.get("download") or ["0"])[0] == "1"
                if not force_dl and rec.mime in SAFE_INLINE_MIMES:
                    ctype = rec.mime
                    disp = "inline"
                else:
                    ctype = "application/octet-stream"
                    disp = f'attachment; filename="{rec.filename}"'

                mode, start, end = self._parse_range(self.headers.get("Range", ""), rec.size)
                if mode == "invalid":
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{rec.size}")
                    self.send_header("Content-Length", "0")
                    self._send_security_headers(no_store=True)
                    self.end_headers()
                    return

                length = end - start + 1
                self.send_response(206 if mode == "partial" else 200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition", disp)
                self.send_header("Accept-Ranges", "bytes")
                if mode == "partial":
                    self.send_header("Content-Range", f"bytes {start}-{end}/{rec.size}")
                self.send_header("Content-Length", str(length))
                self._send_security_headers(no_store=False)
                self.end_headers()

                try:
                    with open(rec.path, "rb") as fh:
                        fh.seek(start)
                        remaining = length
                        while remaining > 0:
                            chunk = fh.read(min(65536, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                        self.wfile.flush()
                except (OSError, BrokenPipeError, ConnectionResetError):
                    pass
                return

            if parsed.path == "/events":
                sid = _extract_session_id(self.headers.get("Cookie"))
                bridge = gateway._get_session(sid)
                if bridge is None:
                    self._send_json(401, {"ok": False, "reason": "Unauthorized session."})
                    return

                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache, no-transform")
                self.send_header("Connection", "keep-alive")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("X-Accel-Buffering", "no")
                self._send_security_headers(no_store=False)
                self.end_headers()

                gateway._mark_sse(sid, 1)
                sub_q = bridge.subscribe()
                try:
                    self._write_chunk(b":" + b" " * 2048 + b"\n\n")
                    while not gateway.shutdown_event.is_set() and not bridge.shutdown_event.is_set() and bridge.connected:
                        try:
                            pkt = sub_q.get(timeout=0.5)
                            gateway._mark_sse(sid, 0)
                            eid = pkt.get("_eid", 0)
                            payload = f"id: {eid}\ndata: {json.dumps(pkt, ensure_ascii=False)}\n\n".encode("utf-8")
                            self._write_chunk(payload)
                        except queue.Empty:
                            self._write_chunk(b": ping\n\n")
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except (OSError, BrokenPipeError):
                    pass
                finally:
                    bridge.unsubscribe(sub_q)
                    gateway._mark_sse(sid, -1)
                return

            self.send_error(404)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            client_ip = _extract_client_ip(self)

            if parsed.path == "/api/files/chunk":
                ok, _ = self._authorize_file_request()
                if not ok:
                    self._send_json(401, {"ok": False, "reason": "Unauthorized session."})
                    return
                upload_id = (qs.get("upload_id") or [""])[0].strip()
                try:
                    offset = int((qs.get("offset") or ["0"])[0])
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(400, {"ok": False, "reason": "Invalid offset or Content-Length."})
                    return
                if length <= 0 or length > MAX_CHUNK_BYTES:
                    self._send_json(413 if length > MAX_CHUNK_BYTES else 400, {"ok": False, "reason": "Invalid chunk length."})
                    return
                ok, res = gateway.file_store.write_chunk_stream(upload_id, offset, self.rfile, length)
                status = 200 if ok else int(res.pop("status", 400))
                self._send_json(status, res)
                return

            body, err_status = self._read_json()
            if err_status is not None or body is None:
                msg = "Payload too large." if err_status == 413 else "Invalid JSON body."
                self._send_json(err_status or 400, {"ok": False, "reason": msg})
                return

            if parsed.path == "/api/connect":
                if gateway._is_rate_limited(client_ip):
                    self._send_json(
                        429,
                        {"ok": False, "reason": "Too many failed attempts. Please wait 60 seconds."},
                    )
                    return

                expected_code = gateway.get_join_code()
                if expected_code:
                    provided_code = str(body.get("join_code", "")).strip()
                    if not hmac.compare_digest(
                        provided_code.encode("utf-8"), expected_code.encode("utf-8")
                    ):
                        gateway._record_failure(client_ip)
                        gateway._emit("warn", f"Rejected web join from {client_ip}: invalid join code")
                        self._send_json(403, {"ok": False, "reason": "Invalid join access code."})
                        return

                nickname = str(body.get("nickname", "")).strip()
                is_admin = bool(body.get("is_admin", False))
                password = str(body.get("password", ""))

                old_sid = _extract_session_id(self.headers.get("Cookie"))
                if old_sid:
                    gateway._remove_session(old_sid)

                bridge = ClientBridge()
                res = bridge.connect(
                    gateway.tcp_host,
                    gateway.tcp_port,
                    nickname,
                    is_admin,
                    password,
                    use_tls=gateway.tcp_use_tls,
                    verify_cert=(gateway.tcp_host in ("127.0.0.1", "localhost")),
                )
                if not res.get("ok"):
                    reason = str(res.get("reason", ""))
                    if "invalid admin password" in reason.lower():
                        gateway._record_failure(client_ip)
                    bridge.shutdown()
                    self._send_json(200, res)
                    return

                gateway._clear_failures(client_ip)
                sid = gateway._create_session(bridge)
                cookie_val = f"{SESSION_COOKIE_NAME}={sid}; {self._cookie_attrs()}"
                self._send_json(200, res, extra_headers=[("Set-Cookie", cookie_val)])
                return

            if parsed.path == "/api/send":
                sid = _extract_session_id(self.headers.get("Cookie"))
                bridge = gateway._get_session(sid)
                if bridge is None:
                    self._send_json(401, {"ok": False, "reason": "Session expired. Please reconnect."})
                    return
                self._send_json(200, bridge.send(body))
                return

            if parsed.path == "/api/files/init":
                ok, _ = self._authorize_file_request()
                if not ok:
                    self._send_json(401, {"ok": False, "reason": "Session expired. Please reconnect."})
                    return
                filename = str(body.get("filename", "file"))
                size = body.get("size", 0)
                mime = str(body.get("mime", ""))
                sender = str(body.get("sender", ""))
                room = str(body.get("room", "general"))
                ok_init, res = gateway.file_store.init_upload(filename, size, mime, sender=sender, room=room)
                status = 200 if ok_init else int(res.pop("status", 400))
                self._send_json(status, res)
                return

            if parsed.path == "/api/files/complete":
                ok, bridge = self._authorize_file_request()
                if not ok:
                    self._send_json(401, {"ok": False, "reason": "Session expired. Please reconnect."})
                    return
                upload_id = str(body.get("upload_id", "")).strip()
                caption = str(body.get("caption", "")).strip()
                broadcast = bool(body.get("broadcast", True))
                ok_comp, res, rec = gateway.file_store.complete_upload(upload_id)
                if not ok_comp or rec is None:
                    status = int(res.pop("status", 400))
                    self._send_json(status, res)
                    return
                if broadcast and bridge is not None:
                    send_res = bridge.send(
                        {
                            "type": "file",
                            "file_id": rec.file_id,
                            "filename": rec.filename,
                            "size": rec.size,
                            "mime": rec.mime,
                            "caption": caption,
                        }
                    )
                    if not send_res.get("ok"):
                        self._send_json(200, send_res)
                        return
                self._send_json(200, res)
                return

            if parsed.path == "/api/files/abort":
                ok, _ = self._authorize_file_request()
                if not ok:
                    self._send_json(401, {"ok": False, "reason": "Unauthorized session."})
                    return
                upload_id = str(body.get("upload_id", "")).strip()
                gateway.file_store.abort_upload(upload_id)
                self._send_json(200, {"ok": True})
                return

            if parsed.path == "/api/disconnect":
                sid = _extract_session_id(self.headers.get("Cookie"))
                gateway._remove_session(sid)
                clear_cookie = f"{SESSION_COOKIE_NAME}=; {self._cookie_attrs(max_age=0)}"
                self._send_json(200, {"ok": True}, extra_headers=[("Set-Cookie", clear_cookie)])
                return

            self.send_error(404)

    return GatewayHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="NetChat Multi-Device HTTPS Web Gateway")
    parser.add_argument("--host", default="0.0.0.0", help="Bind host (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=DEFAULT_WEB_PORT, help=f"Web port (default: {DEFAULT_WEB_PORT})")
    parser.add_argument("--tcp-host", default="127.0.0.1", help="ChatServer host (default: 127.0.0.1)")
    parser.add_argument("--tcp-port", type=int, default=DEFAULT_PORT, help=f"ChatServer port (default: {DEFAULT_PORT})")
    parser.add_argument("--join-code", default="", help="Optional room join access code")
    parser.add_argument("--no-https", action="store_true", help="Disable HTTPS on gateway")
    parser.add_argument("--no-tcp-tls", action="store_true", help="Connect to ChatServer without TLS")
    args = parser.parse_args()

    gw = WebGateway(
        host=args.host,
        port=args.port,
        tcp_host=args.tcp_host,
        tcp_port=args.tcp_port,
        tcp_use_tls=not args.no_tcp_tls,
        use_https=not args.no_https,
        join_code=args.join_code,
        on_event=lambda et, m: print(f"[{et.upper()}] {m}", flush=True),
    )
    try:
        gw.start(blocking=True)
    except KeyboardInterrupt:
        print("\nShutting down Web Gateway...")
    finally:
        gw.stop()


if __name__ == "__main__":
    main()

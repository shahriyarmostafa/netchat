"""Local HTTP/SSE + TCP socket bridge for the NetChat Desktop Client UI."""

from __future__ import annotations

from collections import deque
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import queue
import socket
import ssl
import sys
import threading
import time
from typing import Any, Optional
from urllib.parse import urlparse

from file_store import MAX_CHUNK_BYTES

from protocol import (
    DEFAULT_CERT_FILE,
    PacketReader,
    create_client_ssl_context,
    get_tls_info,
    send_packet,
)
from ui_launcher import cleanup_profile, launch_app_window

WEB_CLIENT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "client.html")


class ClientBridge:
    """Bridges browser UI fetch/SSE calls to a real Python TCP client socket."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._send_lock = threading.Lock()
        self._sub_lock = threading.Lock()
        self._event_cond = threading.Condition(self._sub_lock)
        self._event_seq: int = 0
        self._event_log: deque[tuple[int, dict[str, Any]]] = deque(maxlen=500)
        self._subscribers: list[queue.Queue[dict[str, Any]]] = []
        self._pending: deque[dict[str, Any]] = deque(maxlen=64)
        self.sock: Optional[socket.socket] = None
        self.connected = False
        self.remote_host: str = ""
        self.file_port: int = 0
        self.file_token: str = ""
        self.file_verify_cert: bool = False
        self.shutdown_event = threading.Event()

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue()
        with self._sub_lock:
            while self._pending:
                q.put(self._pending.popleft())
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._sub_lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def _publish(self, pkt: dict[str, Any]) -> None:
        with self._sub_lock:
            self._event_seq += 1
            tagged = dict(pkt)
            tagged["_eid"] = self._event_seq
            self._event_log.append((self._event_seq, tagged))
            self._event_cond.notify_all()
            targets = list(self._subscribers)
            if not targets:
                self._pending.append(tagged)
                return
        for q in targets:
            q.put(tagged)

    def poll_events(self, since: int, timeout: float = 15.0) -> tuple[list[dict[str, Any]], int]:
        """Wait for or return buffered events whose sequence number exceeds since."""
        deadline = time.monotonic() + max(0.0, timeout)
        with self._event_cond:
            while True:
                events = [pkt for seq, pkt in self._event_log if seq > since]
                if events or not self.connected or self.shutdown_event.is_set():
                    return events, self._event_seq
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return [], self._event_seq
                self._event_cond.wait(timeout=remaining)

    def connect(
        self,
        host: str,
        port: int,
        nickname: str,
        is_admin: bool,
        password: str,
        use_tls: bool = True,
        verify_cert: Optional[bool] = None,
    ) -> dict[str, Any]:
        self.disconnect()
        with self._sub_lock:
            self._pending.clear()
            self._event_log.clear()
            self._event_seq = 0
        sock: Optional[socket.socket] = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(5.0)
            sock.connect((host, port))
            if use_tls:
                should_verify = (
                    verify_cert
                    if verify_cert is not None
                    else (host in ("127.0.0.1", "localhost") and os.path.exists(DEFAULT_CERT_FILE))
                )
                ctx = create_client_ssl_context(
                    verify=should_verify,
                    cafile=DEFAULT_CERT_FILE if should_verify else None,
                )
                sock = ctx.wrap_socket(sock, server_hostname=host)
            tls_info = get_tls_info(sock)
            with self._send_lock:
                send_packet(
                    sock,
                    {
                        "type": "login",
                        "nickname": nickname,
                        "is_admin": is_admin,
                        "password": password,
                    },
                )
            reader = PacketReader(sock)
            reply = reader.read_packet()
            if not reply:
                sock.close()
                return {"ok": False, "reason": "Server closed connection during login."}
            if reply.get("type") == "login_error":
                sock.close()
                return {"ok": False, "reason": str(reply.get("reason", "Login rejected."))}
            if reply.get("type") != "login_ok":
                sock.close()
                return {"ok": False, "reason": "Unexpected login response from server."}

            sock.settimeout(None)
            if tls_info and not reply.get("tls"):
                reply["tls"] = tls_info

            with self._lock:
                self.sock = sock
                self.connected = True
                self.remote_host = host
                self.file_port = int(reply.get("file_port") or 0)
                self.file_token = str(reply.get("file_token") or "")
                self.file_verify_cert = bool(
                    verify_cert
                    if verify_cert is not None
                    else (host in ("127.0.0.1", "localhost") and os.path.exists(DEFAULT_CERT_FILE))
                )

            worker = threading.Thread(
                target=self._recv_loop, args=(sock, reader), name="ClientBridge-Recv", daemon=True
            )
            worker.start()
            return {"ok": True, "data": reply}
        except (ssl.SSLError, OSError, ValueError) as exc:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            return {"ok": False, "reason": f"Connection failed: {exc}"}

    def _recv_loop(self, sock: socket.socket, reader: PacketReader) -> None:
        try:
            while True:
                with self._lock:
                    if not self.connected or self.sock is not sock:
                        break
                pkt = reader.read_packet()
                if pkt is None:
                    break
                self._publish(pkt)
        except (OSError, ValueError):
            pass
        finally:
            was_active = False
            with self._lock:
                if self.sock is sock:
                    self.connected = False
                    self.sock = None
                    was_active = True
            try:
                sock.close()
            except OSError:
                pass
            if was_active:
                self._publish({"type": "_disconnected"})

    def send(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            sock = self.sock
            connected = self.connected
        if not connected or sock is None:
            return {"ok": False, "reason": "Not connected to server."}
        try:
            with self._send_lock:
                send_packet(sock, payload)
            return {"ok": True}
        except OSError as exc:
            self.disconnect()
            self._publish({"type": "_disconnected"})
            return {"ok": False, "reason": str(exc)}

    def disconnect(self) -> None:
        with self._lock:
            self.connected = False
            sock = self.sock
            self.sock = None
            self.remote_host = ""
            self.file_port = 0
            self.file_token = ""
            self.file_verify_cert = False
        with self._sub_lock:
            self._event_cond.notify_all()
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def shutdown(self) -> None:
        self.disconnect()
        self.shutdown_event.set()
        with self._sub_lock:
            self._event_cond.notify_all()


def _make_handler(bridge: ClientBridge):
    class ClientHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, data: dict[str, Any]) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def _proxy_file_conn(self) -> tuple[Optional[http.client.HTTPSConnection], str]:
            with bridge._lock:
                host = bridge.remote_host
                fport = bridge.file_port
                tok = bridge.file_token
                verify = bridge.file_verify_cert
            if not host or fport <= 0 or not tok:
                return None, ""
            ctx = create_client_ssl_context(
                verify=verify,
                cafile=DEFAULT_CERT_FILE if verify else None,
            )
            return http.client.HTTPSConnection(host, fport, context=ctx, timeout=60.0), tok

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/":
                with open(WEB_CLIENT_PATH, "rb") as fh:
                    html = fh.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if parsed.path == "/api/config":
                self._send_json(
                    200,
                    {"mode": "desktop", "require_join_code": False, "https": False},
                )
                return

            if parsed.path.startswith("/api/files/"):
                conn, tok = self._proxy_file_conn()
                if conn is None:
                    self._send_json(503, {"ok": False, "reason": "File sharing service unavailable."})
                    return
                try:
                    headers = {"X-NetChat-File-Token": tok}
                    rng = self.headers.get("Range")
                    if rng:
                        headers["Range"] = rng
                    conn.request("GET", self.path, headers=headers)
                    resp = conn.getresponse()
                    self.send_response(resp.status)
                    for h in ("Content-Type", "Content-Disposition", "Accept-Ranges", "Content-Range", "Content-Length"):
                        val = resp.getheader(h)
                        if val is not None:
                            self.send_header(h, val)
                    self.end_headers()
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                    self.wfile.flush()
                except (OSError, BrokenPipeError, ConnectionResetError, http.client.HTTPException):
                    pass
                finally:
                    conn.close()
                return

            if parsed.path == "/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()

                sub_q = bridge.subscribe()
                try:
                    while not bridge.shutdown_event.is_set():
                        try:
                            pkt = sub_q.get(timeout=0.5)
                            payload = f"data: {json.dumps(pkt, ensure_ascii=False)}\n\n".encode("utf-8")
                            self.wfile.write(payload)
                            self.wfile.flush()
                        except queue.Empty:
                            self.wfile.write(b": ping\n\n")
                            self.wfile.flush()
                except (OSError, BrokenPipeError):
                    pass
                finally:
                    bridge.unsubscribe(sub_q)
                return

            self.send_error(404)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)

            if parsed.path == "/api/files/chunk":
                conn, tok = self._proxy_file_conn()
                if conn is None:
                    self._send_json(503, {"ok": False, "reason": "File sharing service unavailable."})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    conn.close()
                    self._send_json(400, {"ok": False, "reason": "Invalid Content-Length."})
                    return
                if length <= 0 or length > MAX_CHUNK_BYTES:
                    conn.close()
                    self._send_json(413 if length > MAX_CHUNK_BYTES else 400, {"ok": False, "reason": "Invalid chunk size."})
                    return
                try:
                    conn.putrequest("POST", self.path)
                    conn.putheader("Content-Type", "application/octet-stream")
                    conn.putheader("Content-Length", str(length))
                    conn.putheader("X-NetChat-File-Token", tok)
                    conn.endheaders()
                    remaining = length
                    while remaining > 0:
                        data = self.rfile.read(min(65536, remaining))
                        if not data:
                            break
                        conn.send(data)
                        remaining -= len(data)
                    resp = conn.getresponse()
                    raw = resp.read()
                    self.send_response(resp.status)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except (OSError, http.client.HTTPException) as exc:
                    self._send_json(502, {"ok": False, "reason": f"File proxy error: {exc}"})
                finally:
                    conn.close()
                return

            try:
                body = self._read_json()
            except ValueError:
                self._send_json(400, {"ok": False, "reason": "Invalid JSON body."})
                return

            if parsed.path in ("/api/files/init", "/api/files/complete", "/api/files/abort"):
                conn, tok = self._proxy_file_conn()
                if conn is None:
                    self._send_json(503, {"ok": False, "reason": "File sharing service unavailable."})
                    return
                fwd_body = dict(body)
                caption = str(fwd_body.get("caption", "")).strip()
                if parsed.path == "/api/files/complete":
                    fwd_body["broadcast"] = False
                try:
                    raw_req = json.dumps(fwd_body).encode("utf-8")
                    conn.request(
                        "POST",
                        self.path,
                        body=raw_req,
                        headers={"Content-Type": "application/json", "X-NetChat-File-Token": tok},
                    )
                    resp = conn.getresponse()
                    raw_resp = resp.read()
                    resp_data = json.loads(raw_resp.decode("utf-8"))
                    if parsed.path == "/api/files/complete" and resp.status == 200 and resp_data.get("ok") and resp_data.get("file"):
                        meta = resp_data["file"]
                        send_res = bridge.send(
                            {
                                "type": "file",
                                "file_id": meta["file_id"],
                                "filename": meta["filename"],
                                "size": meta["size"],
                                "mime": meta["mime"],
                                "caption": caption,
                            }
                        )
                        if not send_res.get("ok"):
                            self._send_json(200, send_res)
                            return
                    self._send_json(resp.status, resp_data)
                except (OSError, ValueError, http.client.HTTPException) as exc:
                    self._send_json(502, {"ok": False, "reason": f"File proxy error: {exc}"})
                finally:
                    conn.close()
                return

            if parsed.path == "/api/connect":
                host = str(body.get("host", "127.0.0.1")).strip()
                try:
                    port = int(body.get("port", 55555))
                    if not (1 <= port <= 65535):
                        raise ValueError
                except (ValueError, TypeError):
                    self._send_json(400, {"ok": False, "reason": "Port must be an integer between 1 and 65535."})
                    return
                nickname = str(body.get("nickname", "")).strip()
                is_admin = bool(body.get("is_admin", False))
                password = str(body.get("password", ""))
                use_tls = bool(body.get("use_tls", True))
                self._send_json(200, bridge.connect(host, port, nickname, is_admin, password, use_tls=use_tls))
                return

            if self.path == "/api/send":
                self._send_json(200, bridge.send(body))
                return

            if self.path == "/api/disconnect":
                bridge.disconnect()
                self._send_json(200, {"ok": True})
                return

            if self.path == "/api/shutdown":
                self._send_json(200, {"ok": True})
                bridge.shutdown()
                return

            self.send_error(404)

    return ClientHandler


class _QuietHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that suppresses benign client-abort errors on window close."""

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1] if "sys" in globals() else None
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def start_client_bridge() -> tuple[ThreadingHTTPServer, ClientBridge, threading.Thread]:
    """Start the local HTTP/SSE bridge for the client UI on an ephemeral localhost port."""
    bridge = ClientBridge()
    httpd = _QuietHTTPServer(("127.0.0.1", 0), _make_handler(bridge))
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, name="ClientBridge-HTTP", daemon=True)
    thread.start()
    return httpd, bridge, thread


def main() -> None:
    from qt_client_ui import run_client_qt

    sys.exit(run_client_qt())


if __name__ == "__main__":
    main()

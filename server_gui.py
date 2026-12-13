"""Local HTTP/SSE + ChatServer control bridge for the NetChat Server Dashboard."""

from __future__ import annotations

from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import queue
import subprocess
import sys
import threading
import time
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from protocol import BANS_FILE, DEFAULT_ADMIN_NICKNAME, DEFAULT_ADMIN_PASSWORD, DEFAULT_PORT, get_local_ip
from qr_svg import make_qr_svg
from server import ChatServer
from tunnel import PublicTunnel
from ui_launcher import cleanup_profile, launch_app_window
from web_gateway import DEFAULT_WEB_PORT, WebGateway

WEB_SERVER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "server.html")


class ServerBridge:
    """Wraps ChatServer and exposes JSON + SSE control endpoints for web/server.html."""

    def __init__(
        self,
        bans_file: str = BANS_FILE,
        enable_gateway: bool = True,
        web_port: int = DEFAULT_WEB_PORT,
        enable_public_tunnel: bool = False,
    ) -> None:
        self._lock = threading.RLock()
        self._sub_lock = threading.Lock()
        self._subscribers: list[queue.Queue[dict[str, Any]]] = []
        self.bans_file = bans_file
        self.enable_gateway = enable_gateway
        self.web_port = web_port
        self.enable_public_tunnel = enable_public_tunnel
        self.join_code = ""
        self.server: Optional[ChatServer] = None
        self.gateway: Optional[WebGateway] = None
        self.tunnel = PublicTunnel(on_event=self._on_event, on_change=self._on_tunnel_change)
        self.last_use_tls = True
        self.started_at: Optional[float] = None
        self.logs: list[dict[str, str]] = []
        self.shutdown_event = threading.Event()

    def _on_tunnel_change(self) -> None:
        self._publish({"kind": "status", "status": self.get_status(include_logs=False)})

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue()
        with self._sub_lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._sub_lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def _publish(self, payload: dict[str, Any]) -> None:
        with self._sub_lock:
            targets = list(self._subscribers)
        for q in targets:
            q.put(payload)

    def _on_event(self, event_type: str, msg: str) -> None:
        item = {
            "ts": datetime.now().strftime("%H:%M:%S"),
            "type": event_type,
            "msg": msg,
        }
        with self._lock:
            self.logs.append(item)
            if len(self.logs) > 400:
                self.logs.pop(0)
        self._publish({"kind": "log", "item": item, "status": self.get_status(include_logs=False)})

    def start_server(
        self,
        host: str = "0.0.0.0",
        port: int = DEFAULT_PORT,
        password: str = DEFAULT_ADMIN_PASSWORD,
        use_tls: bool = True,
        web_port: Optional[int] = None,
        join_code: Optional[str] = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self.server is not None and self.server.is_running:
                return {"ok": True, **self.get_status(include_logs=False)}
            self.last_use_tls = use_tls
            if web_port is not None:
                self.web_port = web_port
            if join_code is not None:
                self.join_code = join_code.strip()

            srv = ChatServer(
                host=host or "0.0.0.0",
                port=port,
                admin_password=password or DEFAULT_ADMIN_PASSWORD,
                bans_file=self.bans_file,
                on_event=self._on_event,
                use_tls=use_tls,
            )
            try:
                srv.start(blocking=False)
            except OSError as exc:
                return {"ok": False, "reason": str(exc)}
            self.server = srv
            self.started_at = time.time()

            tunnel_target: Optional[str] = None
            if self.enable_gateway:
                gw = WebGateway(
                    host="0.0.0.0",
                    port=self.web_port,
                    tcp_host="127.0.0.1",
                    tcp_port=srv.bound_port,
                    tcp_use_tls=use_tls,
                    use_https=True,
                    join_code=self.join_code,
                    on_event=self._on_event,
                )
                try:
                    gw.start(blocking=False)
                    self.gateway = gw
                    self.web_port = gw.bound_port
                    srv.set_file_service(gw.bound_port, gw.file_token)
                    if self.enable_public_tunnel:
                        tunnel_target = f"https://127.0.0.1:{gw.bound_port}"
                except OSError as exc:
                    self.gateway = None
                    self._on_event("warn", f"Web Gateway failed to bind port {self.web_port}: {exc}")

        if tunnel_target is not None:
            self.tunnel.start(tunnel_target)

        status = self.get_status(include_logs=False)
        self._publish({"kind": "status", "status": status})
        return {"ok": True, **status}

    def stop_server(self) -> dict[str, Any]:
        self.tunnel.stop()
        with self._lock:
            srv = self.server
            gw = self.gateway
            self.server = None
            self.gateway = None
            self.started_at = None
        if gw is not None:
            gw.stop()
        if srv is not None:
            srv.stop()
        status = self.get_status(include_logs=False)
        self._publish({"kind": "status", "status": status})
        return {"ok": True, **status}

    def start_public_tunnel(self) -> dict[str, Any]:
        with self._lock:
            gw = self.gateway
            web_running = bool(gw and gw.is_running)
            port = gw.bound_port if gw else 0
        if not web_running or port <= 0:
            return {
                "ok": False,
                "reason": "Start the server first so the Web Gateway is running.",
                **self.get_status(include_logs=False),
            }
        ok = self.tunnel.start(f"https://127.0.0.1:{port}")
        st = self.get_status(include_logs=False)
        return {"ok": ok, "reason": st.get("tunnel_error", ""), **st}

    def stop_public_tunnel(self) -> dict[str, Any]:
        self.tunnel.stop()
        return {"ok": True, **self.get_status(include_logs=False)}

    def update_gateway_config(self, join_code: str) -> dict[str, Any]:
        clean = join_code.strip()
        with self._lock:
            self.join_code = clean
            gw = self.gateway
        if gw is not None:
            gw.set_join_code(clean)
        msg = "Join access code enabled." if clean else "Join access code cleared (open LAN join)."
        self._on_event("info", msg)
        return {"ok": True, **self.get_status(include_logs=False)}

    def get_qr_payload(self, mode: str = "auto") -> dict[str, Any]:
        with self._lock:
            gw = self.gateway
            web_running = bool(gw and gw.is_running)
            w_port = gw.bound_port if gw else self.web_port
            join_code = self.join_code
        lan_url = f"https://{get_local_ip()}:{w_port}"
        tstate = self.tunnel.get_state()
        public_url = tstate["public_url"]
        if mode == "lan" or not public_url:
            url = lan_url
            active_mode = "lan"
        else:
            url = public_url
            active_mode = "public"
        svg = make_qr_svg(url, module_size=5)
        return {
            "ok": True,
            "web_running": web_running,
            "url": url,
            "mode": active_mode,
            "public_url": public_url,
            "lan_url": lan_url,
            "tunnel_status": tstate["status"],
            "tunnel_error": tstate["error"],
            "svg": svg,
            "join_code": join_code,
        }

    def get_status(self, include_logs: bool = True) -> dict[str, Any]:
        with self._lock:
            srv = self.server
            gw = self.gateway
            last_use_tls = self.last_use_tls
            started_at = self.started_at
            fallback_web_port = self.web_port
            join_code = self.join_code
            logs = list(self.logs) if include_logs else []

        running = bool(srv and srv.is_running)
        host = srv.host if srv else "0.0.0.0"
        port = srv.bound_port if srv else DEFAULT_PORT
        use_tls = bool(srv.use_tls) if srv else last_use_tls
        web_running = bool(gw and gw.is_running)
        web_port = gw.bound_port if gw else fallback_web_port
        lan_ip = get_local_ip()
        tstate = self.tunnel.get_state()
        snapshot = srv.get_snapshot() if running and srv else {"clients": [], "rooms": [], "bans": []}

        payload: dict[str, Any] = {
            "running": running,
            "host": host,
            "port": port,
            "use_tls": use_tls,
            "started_at": started_at if running else None,
            "lan_ip": lan_ip,
            "web_running": web_running,
            "web_port": web_port,
            "web_url": f"https://{lan_ip}:{web_port}",
            "public_url": tstate["public_url"],
            "tunnel_status": tstate["status"],
            "tunnel_error": tstate["error"],
            "admin_nickname": srv.admin_nickname if srv else DEFAULT_ADMIN_NICKNAME,
            "join_code": join_code,
            "snapshot": snapshot,
        }
        if include_logs:
            payload["logs"] = logs
        return payload

    def admin_action(self, action: str, target: str = "", detail: str = "") -> dict[str, Any]:
        with self._lock:
            srv = self.server
            running = bool(srv and srv.is_running)
        if not running or srv is None:
            return {"ok": False, "reason": "Server is offline."}

        act = action.strip().lower()
        if act == "kick":
            ok, msg = srv.kick_user(target, reason=detail or "Kicked from Server Dashboard", actor="ServerAdmin")
        elif act == "ban":
            ok, msg = srv.ban_user(target, reason=detail or "Banned from Server Dashboard", actor="ServerAdmin")
        elif act == "unban":
            ok, msg = srv.unban_user(target, actor="ServerAdmin")
        elif act == "mute":
            ok, msg = srv.mute_user(target, actor="ServerAdmin")
        elif act == "unmute":
            ok, msg = srv.unmute_user(target, actor="ServerAdmin")
        elif act == "promote":
            ok, msg = srv.set_user_admin(target, True, actor="ServerAdmin")
        elif act == "demote":
            ok, msg = srv.set_user_admin(target, False, actor="ServerAdmin")
        elif act == "announce":
            srv.broadcast_announcement(detail, sender="Server")
            ok, msg = True, "Announcement sent."
        else:
            ok, msg = False, f"Unknown admin action '{act}'."

        return {"ok": ok, "reason": msg, **self.get_status(include_logs=False)}

    def launch_client(self) -> dict[str, Any]:
        client_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "client_gui.py")
        subprocess.Popen([sys.executable, client_script])
        return {"ok": True}

    def shutdown(self) -> None:
        self.stop_server()
        self.shutdown_event.set()


def _make_handler(bridge: ServerBridge):
    class ServerHandler(BaseHTTPRequestHandler):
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

        def do_GET(self) -> None:
            if self.path == "/" or self.path.startswith("/?"):
                with open(WEB_SERVER_PATH, "rb") as fh:
                    html = fh.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if self.path == "/api/status":
                self._send_json(200, bridge.get_status(include_logs=True))
                return

            parsed = urlparse(self.path)
            if parsed.path == "/api/qr":
                mode = (parse_qs(parsed.query).get("mode") or ["auto"])[0]
                self._send_json(200, bridge.get_qr_payload(mode=mode))
                return

            if self.path == "/events":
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
            try:
                body = self._read_json()
            except ValueError:
                self._send_json(400, {"ok": False, "reason": "Invalid JSON body."})
                return

            if self.path == "/api/start":
                host = str(body.get("host", "0.0.0.0")).strip()
                try:
                    port = int(body.get("port", DEFAULT_PORT))
                    web_port = int(body.get("web_port", bridge.web_port))
                    if not (1 <= port <= 65535) or not (0 <= web_port <= 65535):
                        raise ValueError
                except (ValueError, TypeError):
                    self._send_json(400, {"ok": False, "reason": "Port must be an integer between 1 and 65535."})
                    return
                password = str(body.get("password", DEFAULT_ADMIN_PASSWORD))
                use_tls = bool(body.get("use_tls", True))
                join_code = body.get("join_code")
                self._send_json(
                    200,
                    bridge.start_server(
                        host,
                        port,
                        password,
                        use_tls=use_tls,
                        web_port=web_port,
                        join_code=str(join_code) if join_code is not None else None,
                    ),
                )
                return

            if self.path == "/api/gateway_config":
                join_code = str(body.get("join_code", ""))
                self._send_json(200, bridge.update_gateway_config(join_code))
                return

            if self.path == "/api/stop":
                self._send_json(200, bridge.stop_server())
                return

            if self.path == "/api/tunnel/start":
                self._send_json(200, bridge.start_public_tunnel())
                return

            if self.path == "/api/tunnel/stop":
                self._send_json(200, bridge.stop_public_tunnel())
                return

            if self.path == "/api/admin":
                action = str(body.get("action", ""))
                target = str(body.get("target", ""))
                detail = str(body.get("detail", ""))
                self._send_json(200, bridge.admin_action(action, target, detail))
                return

            if self.path == "/api/launch_client":
                self._send_json(200, bridge.launch_client())
                return

            if self.path == "/api/shutdown":
                self._send_json(200, {"ok": True})
                bridge.shutdown()
                return

            self.send_error(404)

    return ServerHandler


class _QuietHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that suppresses benign client-abort errors on window close."""

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def start_server_bridge(
    auto_start: bool = True,
    host: str = "0.0.0.0",
    port: int = DEFAULT_PORT,
    bans_file: str = BANS_FILE,
    use_tls: bool = True,
    enable_gateway: bool = True,
    web_port: int = DEFAULT_WEB_PORT,
    enable_public_tunnel: bool = True,
) -> tuple[ThreadingHTTPServer, ServerBridge, threading.Thread]:
    """Start the local HTTP/SSE bridge for the server dashboard."""
    bridge = ServerBridge(
        bans_file=bans_file,
        enable_gateway=enable_gateway,
        web_port=web_port,
        enable_public_tunnel=enable_public_tunnel,
    )
    if auto_start:
        bridge.start_server(host=host, port=port, password=DEFAULT_ADMIN_PASSWORD, use_tls=use_tls)
    httpd = _QuietHTTPServer(("127.0.0.1", 0), _make_handler(bridge))
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, name="ServerBridge-HTTP", daemon=True)
    thread.start()
    return httpd, bridge, thread


def main() -> None:
    from qt_server_ui import run_server_qt

    sys.exit(run_server_qt(auto_start=True, enable_public_tunnel=True))


if __name__ == "__main__":
    main()

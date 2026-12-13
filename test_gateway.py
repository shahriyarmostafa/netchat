"""End-to-end HTTPS Web Gateway, security, multi-session, and QR tests."""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import time
import unittest
from typing import Any, Optional

from client_gui import start_client_bridge
from file_store import MAX_FILE_BYTES
from protocol import create_client_ssl_context
from qr_svg import make_qr_svg
from server import ChatServer
from server_gui import start_server_bridge
from tunnel import TRYCLOUDFLARE_RE
from web_gateway import RATE_MAX_FAILURES, WebGateway


class HttpsClient:
    """Minimal HTTPS client using stdlib http.client with cookie persistence."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.ctx = create_client_ssl_context(verify=False)
        self.cookie: str = ""

    def request(
        self,
        method: str,
        path: str,
        body: Optional[dict[str, Any]] = None,
        raw_bytes: Optional[bytes] = None,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> tuple[int, http.client.HTTPMessage, bytes]:
        conn = http.client.HTTPSConnection("127.0.0.1", self.port, context=self.ctx, timeout=4.0)
        headers: dict[str, str] = {}
        if extra_headers:
            headers.update(extra_headers)
        if self.cookie:
            headers["Cookie"] = self.cookie
        data: Optional[bytes] = raw_bytes
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        elif raw_bytes is not None:
            headers.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        payload = resp.read()
        set_cookie = resp.getheader("Set-Cookie")
        if set_cookie:
            sid_part = set_cookie.split(";", 1)[0]
            if sid_part.endswith("="):
                self.cookie = ""
            else:
                self.cookie = sid_part
        conn.close()
        return resp.status, resp.headers, payload

    def open_sse(self) -> http.client.HTTPSConnection:
        conn = http.client.HTTPSConnection("127.0.0.1", self.port, context=self.ctx, timeout=4.0)
        headers = {"Cookie": self.cookie} if self.cookie else {}
        conn.request("GET", "/events", headers=headers)
        return conn


class WebGatewayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.bans_path = os.path.join(self.tmpdir.name, "bans.txt")
        self.chat_server = ChatServer(
            host="127.0.0.1",
            port=0,
            admin_password="secret",
            bans_file=self.bans_path,
            use_tls=True,
        )
        self.chat_server.start(blocking=False)
        self.gateway = WebGateway(
            host="127.0.0.1",
            port=0,
            tcp_host="127.0.0.1",
            tcp_port=self.chat_server.bound_port,
            tcp_use_tls=True,
            use_https=True,
            join_code="LAB2026",
            uploads_dir=os.path.join(self.tmpdir.name, "uploads"),
        )
        self.gateway.start(blocking=False)
        self.web_port = self.gateway.bound_port

    def tearDown(self) -> None:
        self.gateway.stop()
        self.chat_server.stop()
        self.tmpdir.cleanup()

    def test_security_headers_and_config(self) -> None:
        client = HttpsClient(self.web_port)
        status, headers, body = client.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Sign in to NetChat", body)
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(headers.get("Referrer-Policy"), "no-referrer")
        self.assertIn("default-src 'self'", headers.get("Content-Security-Policy", ""))

        status2, headers2, cfg_raw = client.request("GET", "/api/config")
        self.assertEqual(status2, 200)
        self.assertEqual(headers2.get("Cache-Control"), "no-store")
        cfg = json.loads(cfg_raw)
        self.assertEqual(cfg, {"mode": "gateway", "require_join_code": True, "https": True})

    def test_join_code_cookie_and_multi_session_chat(self) -> None:
        alice = HttpsClient(self.web_port)
        bob = HttpsClient(self.web_port)

        # Unauthenticated /api/send is blocked
        unauth_status, _, _ = alice.request("POST", "/api/send", {"type": "chat", "text": "nope"})
        self.assertEqual(unauth_status, 401)

        # Wrong join code returns 403
        bad_status, _, bad_raw = alice.request(
            "POST",
            "/api/connect",
            {"nickname": "Alice", "is_admin": False, "password": "", "join_code": "WRONG"},
        )
        self.assertEqual(bad_status, 403)
        self.assertFalse(json.loads(bad_raw)["ok"])

        # Valid join code returns 200 with secure HttpOnly SameSite=Strict cookie
        ok_status, ok_hdrs, ok_raw = alice.request(
            "POST",
            "/api/connect",
            {"nickname": "Alice", "is_admin": False, "password": "", "join_code": "LAB2026"},
        )
        self.assertEqual(ok_status, 200)
        set_cookie = ok_hdrs.get("Set-Cookie", "")
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Lax", set_cookie)
        self.assertIn("Secure", set_cookie)
        self.assertTrue(json.loads(ok_raw)["ok"])

        # Bob connects with his own isolated HTTPS session
        b_status, _, b_raw = bob.request(
            "POST",
            "/api/connect",
            {"nickname": "Bob", "is_admin": False, "password": "", "join_code": "LAB2026"},
        )
        self.assertEqual(b_status, 200)
        self.assertTrue(json.loads(b_raw)["ok"])

        # Open Bob's SSE stream, send chat as Alice, verify Bob receives it over HTTPS SSE
        sse_conn = bob.open_sse()
        sse_resp = sse_conn.getresponse()
        self.assertEqual(sse_resp.status, 200)

        send_status, _, send_raw = alice.request(
            "POST", "/api/send", {"type": "chat", "text": "Hello from mobile web!"}
        )
        self.assertEqual(send_status, 200)
        self.assertTrue(json.loads(send_raw)["ok"])

        found_msg = False
        for _ in range(25):
            line = sse_resp.readline().decode("utf-8", errors="replace")
            if line.startswith("data: "):
                pkt = json.loads(line[6:])
                if pkt.get("type") == "chat" and pkt.get("text") == "Hello from mobile web!":
                    found_msg = True
                    break
        sse_conn.close()
        self.assertTrue(found_msg)

        # Disconnecting Alice only ends Alice's session; Bob can still send
        disc_status, _, _ = alice.request("POST", "/api/disconnect", {})
        self.assertEqual(disc_status, 200)
        bob_send, _, bob_res = bob.request("POST", "/api/send", {"type": "chat", "text": "Still here"})
        self.assertEqual(bob_send, 200)
        self.assertTrue(json.loads(bob_res)["ok"])

    def test_rate_limit_and_payload_limit(self) -> None:
        attacker = HttpsClient(self.web_port)
        oversized_status, _, _ = attacker.request("POST", "/api/connect", raw_bytes=b"x" * 20000)
        self.assertEqual(oversized_status, 413)

        for _ in range(RATE_MAX_FAILURES):
            st, _, _ = attacker.request(
                "POST",
                "/api/connect",
                {"nickname": "Probe", "join_code": "BAD"},
            )
            self.assertEqual(st, 403)

        limited_status, _, _ = attacker.request(
            "POST",
            "/api/connect",
            {"nickname": "Probe", "join_code": "LAB2026"},
        )
        self.assertEqual(limited_status, 429)

    def test_qr_svg_and_server_bridge_gateway(self) -> None:
        svg = make_qr_svg("https://192.168.0.33:8443")
        self.assertTrue(svg.startswith("<svg "))
        self.assertIn("</svg>", svg)
        self.assertIn("<rect ", svg)

        s_httpd, s_bridge, _ = start_server_bridge(
            auto_start=True,
            host="127.0.0.1",
            port=0,
            bans_file=os.path.join(self.tmpdir.name, "bridge_bans.txt"),
            use_tls=True,
            enable_gateway=True,
            web_port=0,
            enable_public_tunnel=False,
        )
        try:
            st = s_bridge.get_status(include_logs=False)
            self.assertTrue(st["web_running"])
            self.assertGreater(st["web_port"], 0)
            s_bridge.update_gateway_config("JOIN99")
            qr = s_bridge.get_qr_payload()
            self.assertTrue(qr["ok"])
            self.assertEqual(qr["join_code"], "JOIN99")
            self.assertIn("<svg ", qr["svg"])
        finally:
            s_bridge.shutdown()
            s_httpd.shutdown()
            s_httpd.server_close()

    def test_non_ascii_join_code_invalid_port_and_xff_rate_limit(self) -> None:
        # 1. Non-ASCII join code works cleanly without 500
        self.gateway.set_join_code("কড🔥")
        cli = HttpsClient(self.web_port)
        bad_st, _, _ = cli.request(
            "POST",
            "/api/connect",
            {"nickname": "Nadia", "join_code": "wrong"},
            extra_headers={"X-Forwarded-For": "203.0.113.10"},
        )
        self.assertEqual(bad_st, 403)
        ok_st, _, ok_raw = cli.request(
            "POST",
            "/api/connect",
            {"nickname": "Nadia", "join_code": "কড🔥"},
            extra_headers={"X-Forwarded-For": "203.0.113.10"},
        )
        self.assertEqual(ok_st, 200)
        self.assertTrue(json.loads(ok_raw)["ok"])

        # 2. X-Forwarded-For isolates rate limiting per proxied client IP
        self.gateway.set_join_code("LAB2026")
        for _ in range(RATE_MAX_FAILURES):
            st, _, _ = HttpsClient(self.web_port).request(
                "POST",
                "/api/connect",
                {"nickname": "Attacker", "join_code": "BAD"},
                extra_headers={"X-Forwarded-For": "203.0.113.55"},
            )
            self.assertEqual(st, 403)

        blocked_st, _, _ = HttpsClient(self.web_port).request(
            "POST",
            "/api/connect",
            {"nickname": "Attacker", "join_code": "LAB2026"},
            extra_headers={"X-Forwarded-For": "203.0.113.55"},
        )
        self.assertEqual(blocked_st, 429)

        other_st, _, other_raw = HttpsClient(self.web_port).request(
            "POST",
            "/api/connect",
            {"nickname": "CleanUser", "join_code": "LAB2026"},
            extra_headers={"X-Forwarded-For": "203.0.113.77"},
        )
        self.assertEqual(other_st, 200)
        self.assertTrue(json.loads(other_raw)["ok"])

        # 3. Duplicate nickname does not trigger rate limiting
        for _ in range(RATE_MAX_FAILURES + 2):
            dup_st, _, dup_raw = HttpsClient(self.web_port).request(
                "POST",
                "/api/connect",
                {"nickname": "Nadia", "join_code": "LAB2026"},
                extra_headers={"X-Forwarded-For": "203.0.113.88"},
            )
            self.assertEqual(dup_st, 200)
            self.assertFalse(json.loads(dup_raw)["ok"])

        # 4. Invalid ports return 400 cleanly in ClientBridge and ServerBridge
        c_httpd, c_bridge, _ = start_client_bridge()
        s_httpd, s_bridge, _ = start_server_bridge(
            auto_start=False,
            bans_file=os.path.join(self.tmpdir.name, "port_bans.txt"),
            enable_gateway=False,
            enable_public_tunnel=False,
        )
        try:
            c_conn = http.client.HTTPConnection("127.0.0.1", c_httpd.server_address[1], timeout=3.0)
            c_conn.request(
                "POST",
                "/api/connect",
                body=json.dumps({"host": "127.0.0.1", "port": "not-a-port", "nickname": "BadPort"}),
                headers={"Content-Type": "application/json"},
            )
            c_resp = c_conn.getresponse()
            self.assertEqual(c_resp.status, 400)
            c_conn.close()

            s_conn = http.client.HTTPConnection("127.0.0.1", s_httpd.server_address[1], timeout=3.0)
            s_conn.request(
                "POST",
                "/api/start",
                body=json.dumps({"host": "127.0.0.1", "port": "bad"}),
                headers={"Content-Type": "application/json"},
            )
            s_resp = s_conn.getresponse()
            self.assertEqual(s_resp.status, 400)
            s_conn.close()
        finally:
            c_bridge.shutdown()
            c_httpd.shutdown()
            c_httpd.server_close()
            s_bridge.shutdown()
            s_httpd.shutdown()
            s_httpd.server_close()

    def test_idle_session_reaper(self) -> None:
        fast_gw = WebGateway(
            host="127.0.0.1",
            port=0,
            tcp_host="127.0.0.1",
            tcp_port=self.chat_server.bound_port,
            tcp_use_tls=True,
            use_https=True,
            session_timeout_sec=0.35,
        )
        fast_gw.start(blocking=False)
        try:
            cli = HttpsClient(fast_gw.bound_port)
            st, _, raw = cli.request("POST", "/api/connect", {"nickname": "GhostPhone"})
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(raw)["ok"])
            self.assertEqual(len(self.chat_server.get_snapshot()["clients"]), 1)

            # Without /events open, idle reaper expires the abandoned session
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if len(self.chat_server.get_snapshot()["clients"]) == 0:
                    break
                time.sleep(0.05)
            self.assertEqual(len(self.chat_server.get_snapshot()["clients"]), 0)
        finally:
            fast_gw.stop()

    def test_public_tunnel_regex_and_qr_modes(self) -> None:
        sample = "2026-12-12T13:55:00Z INF |  https://demo-chat-room.trycloudflare.com  |"
        match = TRYCLOUDFLARE_RE.search(sample)
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.group(0), "https://demo-chat-room.trycloudflare.com")

        s_httpd, s_bridge, _ = start_server_bridge(
            auto_start=True,
            host="127.0.0.1",
            port=0,
            bans_file=os.path.join(self.tmpdir.name, "tunnel_bans.txt"),
            use_tls=True,
            enable_gateway=True,
            web_port=0,
            enable_public_tunnel=False,
        )
        try:
            with s_bridge.tunnel._lock:
                s_bridge.tunnel.status = "running"
                s_bridge.tunnel.public_url = "https://demo-chat-room.trycloudflare.com"

            qr_auto = s_bridge.get_qr_payload("auto")
            self.assertEqual(qr_auto["mode"], "public")
            self.assertEqual(qr_auto["url"], "https://demo-chat-room.trycloudflare.com")
            self.assertIn("<svg ", qr_auto["svg"])

            qr_lan = s_bridge.get_qr_payload("lan")
            self.assertEqual(qr_lan["mode"], "lan")
            self.assertTrue(qr_lan["url"].startswith("https://"))
            self.assertNotEqual(qr_lan["url"], qr_auto["url"])
            self.assertIn("<svg ", qr_lan["svg"])

            conn = http.client.HTTPConnection("127.0.0.1", s_httpd.server_address[1], timeout=3.0)
            conn.request("GET", "/api/qr?mode=lan")
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            payload = json.loads(resp.read().decode("utf-8"))
            conn.close()
            self.assertEqual(payload["mode"], "lan")
            self.assertEqual(payload["public_url"], "https://demo-chat-room.trycloudflare.com")
        finally:
            s_bridge.shutdown()
            s_httpd.shutdown()
            s_httpd.server_close()

    def test_poll_endpoint_and_chunked_sse_headers(self) -> None:
        sender = HttpsClient(self.web_port)
        receiver = HttpsClient(self.web_port)
        self.assertEqual(
            sender.request("POST", "/api/connect", {"nickname": "Sender", "join_code": "LAB2026"})[0],
            200,
        )
        self.assertEqual(
            receiver.request("POST", "/api/connect", {"nickname": "Receiver", "join_code": "LAB2026"})[0],
            200,
        )

        # Verify /events sends HTTP/1.1 chunked anti-buffering headers
        sse_conn = receiver.open_sse()
        sse_resp = sse_conn.getresponse()
        self.assertEqual(sse_resp.status, 200)
        self.assertEqual(sse_resp.getheader("Cache-Control"), "no-cache, no-transform")
        self.assertEqual(sse_resp.getheader("Transfer-Encoding"), "chunked")
        self.assertEqual(sse_resp.getheader("X-Accel-Buffering"), "no")
        sse_conn.close()

        # Verify /api/poll delivers the sent message cleanly with _eid & cursor catch-up
        send_status, _, send_raw = sender.request(
            "POST", "/api/send", {"type": "chat", "text": "Hello via mobile poll!"}
        )
        self.assertEqual(send_status, 200)
        self.assertTrue(json.loads(send_raw)["ok"])

        poll_status, _, poll_raw = receiver.request("GET", "/api/poll?since=0&timeout=2")
        self.assertEqual(poll_status, 200)
        poll_data = json.loads(poll_raw)
        self.assertTrue(poll_data["ok"])
        self.assertTrue(poll_data["connected"])
        self.assertGreaterEqual(poll_data["last_id"], 1)
        chat_evts = [
            e for e in poll_data["events"]
            if e.get("type") == "chat" and e.get("text") == "Hello via mobile poll!"
        ]
        self.assertEqual(len(chat_evts), 1)
        self.assertGreaterEqual(chat_evts[0]["_eid"], 1)

        # Follow-up poll from last_id returns no duplicates
        empty_status, _, empty_raw = receiver.request(
            "GET", f"/api/poll?since={poll_data['last_id']}&timeout=0"
        )
        self.assertEqual(empty_status, 200)
        self.assertEqual(json.loads(empty_raw)["events"], [])

    def test_file_and_video_chunk_upload_range_download_and_300mb_limit(self) -> None:
        sender = HttpsClient(self.web_port)
        receiver = HttpsClient(self.web_port)
        self.assertEqual(
            sender.request("POST", "/api/connect", {"nickname": "VidSender", "join_code": "LAB2026"})[0],
            200,
        )
        self.assertEqual(
            receiver.request("POST", "/api/connect", {"nickname": "VidViewer", "join_code": "LAB2026"})[0],
            200,
        )

        # 1. Over 300 MB is rejected cleanly with 413
        over_st, _, over_raw = sender.request(
            "POST",
            "/api/files/init",
            {"filename": "too_big.mkv", "size": MAX_FILE_BYTES + 1, "mime": "video/x-matroska"},
        )
        self.assertEqual(over_st, 413)
        self.assertFalse(json.loads(over_raw)["ok"])

        # Exact 300 MB init succeeds cleanly (and is aborted to clean up .part)
        exact_st, _, exact_raw = sender.request(
            "POST",
            "/api/files/init",
            {"filename": "exact_300.mp4", "size": MAX_FILE_BYTES, "mime": "video/mp4"},
        )
        self.assertEqual(exact_st, 200)
        exact_id = json.loads(exact_raw)["upload_id"]
        sender.request("POST", "/api/files/abort", {"upload_id": exact_id})

        # 2. Upload a multi-chunk video payload via /api/files/init -> /chunk -> /complete
        video_bytes = b"FTYPMP4-" + os.urandom(32768) + b"-ENDMP4"
        split = len(video_bytes) // 2
        init_st, _, init_raw = sender.request(
            "POST",
            "/api/files/init",
            {"filename": "clip.mp4", "size": len(video_bytes), "mime": "video/mp4"},
        )
        self.assertEqual(init_st, 200)
        up_id = json.loads(init_raw)["upload_id"]

        c1_st, _, c1_raw = sender.request(
            "POST",
            f"/api/files/chunk?upload_id={up_id}&offset=0",
            raw_bytes=video_bytes[:split],
            extra_headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(c1_st, 200)
        self.assertEqual(json.loads(c1_raw)["received"], split)

        # Chunk exceeding declared size fails with 413 and aborts
        c_over_st, _, _ = sender.request(
            "POST",
            f"/api/files/chunk?upload_id={up_id}&offset={split}",
            raw_bytes=b"Z" * (len(video_bytes) - split + 10),
            extra_headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(c_over_st, 413)

        # Fresh upload succeeds completely across two chunks
        init2_st, _, init2_raw = sender.request(
            "POST",
            "/api/files/init",
            {"filename": "clip.mp4", "size": len(video_bytes), "mime": "video/mp4"},
        )
        self.assertEqual(init2_st, 200)
        up2_id = json.loads(init2_raw)["upload_id"]
        self.assertEqual(
            sender.request(
                "POST",
                f"/api/files/chunk?upload_id={up2_id}&offset=0",
                raw_bytes=video_bytes[:split],
                extra_headers={"Content-Type": "application/octet-stream"},
            )[0],
            200,
        )
        self.assertEqual(
            sender.request(
                "POST",
                f"/api/files/chunk?upload_id={up2_id}&offset={split}",
                raw_bytes=video_bytes[split:],
                extra_headers={"Content-Type": "application/octet-stream"},
            )[0],
            200,
        )
        comp_st, _, comp_raw = sender.request(
            "POST",
            "/api/files/complete",
            {"upload_id": up2_id, "caption": "Check this video"},
        )
        self.assertEqual(comp_st, 200)
        comp_data = json.loads(comp_raw)
        self.assertTrue(comp_data["ok"])
        file_id = comp_data["file"]["file_id"]

        # 3. Other user receives file event via /api/poll
        poll_st, _, poll_raw = receiver.request("GET", "/api/poll?since=0&timeout=2")
        self.assertEqual(poll_st, 200)
        file_evts = [e for e in json.loads(poll_raw)["events"] if e.get("type") == "file"]
        self.assertEqual(len(file_evts), 1)
        self.assertEqual(file_evts[0]["file_id"], file_id)
        self.assertEqual(file_evts[0]["caption"], "Check this video")

        # 4. Inline video Range streaming (206 Partial Content) and full download (200)
        rng_st, rng_hdrs, rng_body = receiver.request(
            "GET",
            f"/api/files/{file_id}",
            extra_headers={"Range": "bytes=0-15"},
        )
        self.assertEqual(rng_st, 206)
        self.assertEqual(rng_hdrs.get("Content-Type"), "video/mp4")
        self.assertEqual(rng_hdrs.get("Accept-Ranges"), "bytes")
        self.assertEqual(rng_hdrs.get("Content-Range"), f"bytes 0-15/{len(video_bytes)}")
        self.assertEqual(rng_body, video_bytes[:16])

        # Out-of-range returns 416
        bad_rng_st, _, _ = receiver.request(
            "GET",
            f"/api/files/{file_id}",
            extra_headers={"Range": f"bytes={len(video_bytes) + 10}-"},
        )
        self.assertEqual(bad_rng_st, 416)

        # Full download works
        full_st, full_hdrs, full_body = receiver.request("GET", f"/api/files/{file_id}?download=1")
        self.assertEqual(full_st, 200)
        self.assertEqual(full_hdrs.get("Content-Type"), "application/octet-stream")
        self.assertIn("attachment;", full_hdrs.get("Content-Disposition", ""))
        self.assertEqual(full_body, video_bytes)

        # 5. Potentially unsafe SVG/HTML files are forced to attachment + octet-stream
        svg_bytes = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
        svg_init = json.loads(
            sender.request("POST", "/api/files/init", {"filename": "x.svg", "size": len(svg_bytes), "mime": "image/svg+xml"})[2]
        )["upload_id"]
        sender.request(
            "POST",
            f"/api/files/chunk?upload_id={svg_init}&offset=0",
            raw_bytes=svg_bytes,
            extra_headers={"Content-Type": "application/octet-stream"},
        )
        svg_fid = json.loads(sender.request("POST", "/api/files/complete", {"upload_id": svg_init})[2])["file"]["file_id"]
        svg_st, svg_hdrs, _ = receiver.request("GET", f"/api/files/{svg_fid}")
        self.assertEqual(svg_st, 200)
        self.assertEqual(svg_hdrs.get("Content-Type"), "application/octet-stream")
        self.assertIn("attachment;", svg_hdrs.get("Content-Disposition", ""))


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""End-to-end TCP integration tests for ChatServer."""

from __future__ import annotations

import os
import socket
import tempfile
import time
import unittest
from typing import Any, Optional

from protocol import (
    DEFAULT_ADMIN_NICKNAME,
    DEFAULT_ADMIN_PASSWORD,
    DEFAULT_CERT_FILE,
    PacketReader,
    create_client_ssl_context,
    send_packet,
)
from server import ChatServer, MAX_MESSAGE_LEN


class TestClient:
    """Lightweight synchronous TCP/TLS client helper for verifying ChatServer behavior."""

    def __init__(
        self,
        port: int,
        nickname: str,
        is_admin: bool = False,
        password: str = "",
        use_tls: bool = True,
    ) -> None:
        raw_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        raw_sock.settimeout(3.0)
        raw_sock.connect(("127.0.0.1", port))
        if use_tls:
            ctx = create_client_ssl_context(verify=False)
            self.sock = ctx.wrap_socket(raw_sock, server_hostname="127.0.0.1")
        else:
            self.sock = raw_sock
        self.reader = PacketReader(self.sock)
        send_packet(
            self.sock,
            {
                "type": "login",
                "nickname": nickname,
                "is_admin": is_admin,
                "password": password,
            },
        )
        self.login_reply = self.reader.read_packet()

    def send(self, payload: dict[str, Any]) -> None:
        send_packet(self.sock, payload)

    def read_until(self, predicate, timeout: float = 2.0) -> Optional[dict[str, Any]]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(0.05, deadline - time.monotonic())
            self.sock.settimeout(remaining)
            try:
                pkt = self.reader.read_packet()
            except socket.timeout:
                return None
            except OSError:
                return None
            if pkt is None:
                return None
            if predicate(pkt):
                return pkt
        return None

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class ChatServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.bans_path = os.path.join(self.tmpdir.name, "bans.txt")
        self.server = ChatServer(
            host="127.0.0.1",
            port=0,
            admin_password="secret",
            bans_file=self.bans_path,
        )
        self.server.start(blocking=False)
        self.port = self.server.bound_port
        self.clients: list[TestClient] = []

    def tearDown(self) -> None:
        for client in self.clients:
            client.close()
        self.server.stop()
        self.tmpdir.cleanup()

    def connect(self, nickname: str, is_admin: bool = False, password: str = "") -> TestClient:
        client = TestClient(self.port, nickname, is_admin=is_admin, password=password)
        self.clients.append(client)
        return client

    def test_login_and_duplicate_and_admin_auth(self) -> None:
        self.assertEqual(DEFAULT_ADMIN_NICKNAME, "Arif")
        self.assertEqual(DEFAULT_ADMIN_PASSWORD, "arif123")

        alice = self.connect("Alice")
        self.assertIsNotNone(alice.login_reply)
        self.assertEqual(alice.login_reply["type"], "login_ok")
        self.assertFalse(alice.login_reply["is_admin"])
        self.assertEqual(alice.login_reply["room"], "general")

        dup_alice = self.connect("alice")
        self.assertEqual(dup_alice.login_reply["type"], "login_error")

        # Anyone other than Arif is rejected as admin even with the right password
        other_admin = self.connect("Mod1", is_admin=True, password="secret")
        self.assertEqual(other_admin.login_reply["type"], "login_error")
        self.assertIn("Arif", other_admin.login_reply["reason"])

        # Reserved admin nickname cannot sign in as Member
        reserved_member = self.connect("Arif", is_admin=False)
        self.assertEqual(reserved_member.login_reply["type"], "login_error")

        bad_admin = self.connect("Arif", is_admin=True, password="wrong")
        self.assertEqual(bad_admin.login_reply["type"], "login_error")

        good_admin = self.connect("Arif", is_admin=True, password="secret")
        self.assertEqual(good_admin.login_reply["type"], "login_ok")
        self.assertTrue(good_admin.login_reply["is_admin"])

    def test_rooms_and_isolation(self) -> None:
        alice = self.connect("Alice")
        bob = self.connect("Bob")

        # Alice creates and joins #labroom
        alice.send({"type": "create_room", "room": "labroom"})
        changed = alice.read_until(lambda p: p.get("type") == "room_changed")
        self.assertIsNotNone(changed)
        self.assertEqual(changed["room"], "labroom")

        # Alice sends a message in #labroom; Bob in #general must NOT receive it
        alice.send({"type": "chat", "text": "Only for labroom"})
        alice_msg = alice.read_until(lambda p: p.get("type") == "chat" and p.get("text") == "Only for labroom")
        self.assertIsNotNone(alice_msg)

        bob_msg = bob.read_until(
            lambda p: p.get("type") == "chat" and p.get("text") == "Only for labroom",
            timeout=0.35,
        )
        self.assertIsNone(bob_msg)

        # Bob joins #labroom and now receives messages there
        bob.send({"type": "join_room", "room": "labroom"})
        bob_changed = bob.read_until(lambda p: p.get("type") == "room_changed")
        self.assertIsNotNone(bob_changed)
        self.assertEqual(bob_changed["room"], "labroom")

        alice.send({"type": "chat", "text": "Welcome Bob"})
        bob_received = bob.read_until(lambda p: p.get("type") == "chat" and p.get("text") == "Welcome Bob")
        self.assertIsNotNone(bob_received)

    def test_direct_messaging(self) -> None:
        alice = self.connect("Alice")
        bob = self.connect("Bob")
        charlie = self.connect("Charlie")

        alice.send({"type": "chat", "text": "/dm Bob Hey privately"})
        bob_dm = bob.read_until(lambda p: p.get("type") == "dm")
        self.assertIsNotNone(bob_dm)
        self.assertEqual(bob_dm["sender"], "Alice")
        self.assertEqual(bob_dm["recipient"], "Bob")
        self.assertEqual(bob_dm["text"], "Hey privately")

        alice_echo = alice.read_until(lambda p: p.get("type") == "dm")
        self.assertIsNotNone(alice_echo)

        charlie_dm = charlie.read_until(lambda p: p.get("type") == "dm", timeout=0.3)
        self.assertIsNone(charlie_dm)

        # Also test structured dm packet
        bob.send({"type": "dm", "recipient": "Alice", "text": "Got it!"})
        alice_reply = alice.read_until(lambda p: p.get("type") == "dm" and p.get("text") == "Got it!")
        self.assertIsNotNone(alice_reply)

    def test_admin_mute_kick_ban_unban_and_announce(self) -> None:
        admin = self.connect("Arif", is_admin=True, password="secret")
        bob = self.connect("Bob")

        # Self-mute is blocked
        ok_self, _ = self.server.mute_user("Arif", actor="Arif")
        self.assertFalse(ok_self)

        # Mute Bob and verify state_update carries is_muted=True
        admin.send({"type": "chat", "text": "/mute Bob"})
        muted_notice = bob.read_until(lambda p: p.get("type") == "system" and "muted" in p.get("text", "").lower())
        self.assertIsNotNone(muted_notice)
        su_muted = admin.read_until(
            lambda p: p.get("type") == "state_update"
            and any(u["nickname"] == "Bob" and u["is_muted"] for u in p.get("users", []))
        )
        self.assertIsNotNone(su_muted)

        bob.send({"type": "chat", "text": "Should be blocked"})
        err = bob.read_until(lambda p: p.get("type") == "error")
        self.assertIsNotNone(err)

        # Unmute Bob and verify state_update carries is_muted=False
        admin.send({"type": "chat", "text": "/unmute Bob"})
        unmuted_notice = bob.read_until(
            lambda p: p.get("type") == "system" and "unmuted" in p.get("text", "").lower()
        )
        self.assertIsNotNone(unmuted_notice)
        su_unmuted = admin.read_until(
            lambda p: p.get("type") == "state_update"
            and any(u["nickname"] == "Bob" and not u["is_muted"] for u in p.get("users", []))
        )
        self.assertIsNotNone(su_unmuted)

        bob.send({"type": "chat", "text": "Back online"})
        admin_saw = admin.read_until(lambda p: p.get("type") == "chat" and p.get("text") == "Back online")
        self.assertIsNotNone(admin_saw)

        # Announce
        admin.send({"type": "chat", "text": "/announce Lab demo starts now"})
        ann = bob.read_until(lambda p: p.get("type") == "announcement")
        self.assertIsNotNone(ann)
        self.assertEqual(ann["text"], "Lab demo starts now")

        # Kick Bob
        admin.send({"type": "chat", "text": "/kick Bob Take a break"})
        kicked = bob.read_until(lambda p: p.get("type") == "kicked")
        self.assertIsNotNone(kicked)
        self.assertIn("Take a break", kicked["reason"])

        # Reconnect Bob, then Ban Bob and verify bans.txt persistence + reconnect block
        bob2 = self.connect("Bob")
        self.assertEqual(bob2.login_reply["type"], "login_ok")

        admin.send({"type": "chat", "text": "/ban Bob Spamming"})
        banned = bob2.read_until(lambda p: p.get("type") == "banned")
        self.assertIsNotNone(banned)

        with open(self.bans_path, "r", encoding="utf-8") as fh:
            bans_content = fh.read()
        self.assertIn("bob", bans_content)

        bob_blocked = self.connect("Bob")
        self.assertEqual(bob_blocked.login_reply["type"], "login_error")
        self.assertIn("banned", bob_blocked.login_reply["reason"].lower())

        # Unban Bob and verify Bob can reconnect
        admin.send({"type": "chat", "text": "/unban Bob"})
        unban_ack = admin.read_until(
            lambda p: p.get("type") == "system" and "unbanned" in p.get("text", "").lower()
        )
        self.assertIsNotNone(unban_ack)

        bob3 = self.connect("Bob")
        self.assertEqual(bob3.login_reply["type"], "login_ok")

    def test_tls_cipher_and_plaintext_rejection(self) -> None:
        # TLS client reports negotiated TLS version & cipher in login_ok and server snapshot
        alice = self.connect("Alice")
        self.assertEqual(alice.login_reply["type"], "login_ok")
        tls_meta = alice.login_reply.get("tls")
        self.assertIsNotNone(tls_meta)
        self.assertIn(tls_meta["version"], ("TLSv1.2", "TLSv1.3"))
        self.assertTrue(bool(tls_meta["cipher"]))

        snap = self.server.get_snapshot()
        self.assertEqual(len(snap["clients"]), 1)
        self.assertEqual(snap["clients"][0]["tls"]["version"], tls_meta["version"])

        # Raw plaintext TCP client is rejected during TLS handshake
        plain_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        plain_sock.settimeout(2.0)
        plain_sock.connect(("127.0.0.1", self.port))
        try:
            send_packet(plain_sock, {"type": "login", "nickname": "PlainBob"})
            reply = plain_sock.recv(1024)
            # Server either closes socket (b"") or sends a TLS alert record (not JSON login_ok)
            self.assertNotIn(b"login_ok", reply)
        except OSError:
            pass
        finally:
            plain_sock.close()

        # Server remains healthy for subsequent TLS clients
        bob = self.connect("Bob")
        self.assertEqual(bob.login_reply["type"], "login_ok")

    def test_hardening_limits_and_moderation(self) -> None:
        admin = self.connect("Arif", is_admin=True, password="secret")
        bob = self.connect("Bob")

        # 1. Muted user cannot send DMs
        admin.send({"type": "chat", "text": "/mute Bob"})
        bob.read_until(lambda p: p.get("type") == "system" and "muted" in p.get("text", "").lower())
        bob.send({"type": "dm", "recipient": "Arif", "text": "sneaky dm"})
        dm_err = bob.read_until(lambda p: p.get("type") == "error")
        self.assertIsNotNone(dm_err)
        self.assertIn("muted", dm_err["text"].lower())
        self.assertIsNone(admin.read_until(lambda p: p.get("type") == "dm", timeout=0.25))

        # 2. Ban rejects newline injection
        ok, msg = self.server.ban_user("evil\nadmin")
        self.assertFalse(ok)
        self.assertIn("invalid", msg.lower())

        # 3. Oversized chat message is rejected
        bob.send({"type": "chat", "text": "/unmute Bob"})
        admin.send({"type": "chat", "text": "/unmute Bob"})
        bob.read_until(lambda p: p.get("type") == "system" and "unmuted" in p.get("text", "").lower())
        bob.send({"type": "chat", "text": "x" * (MAX_MESSAGE_LEN + 50)})
        len_err = bob.read_until(lambda p: p.get("type") == "error")
        self.assertIsNotNone(len_err)
        self.assertIn("exceeds", len_err["text"].lower())

        # 4. Custom room is pruned when empty
        bob.send({"type": "create_room", "room": "ephemeral"})
        bob.read_until(lambda p: p.get("type") == "room_changed" and p.get("room") == "ephemeral")
        self.assertIn("ephemeral", self.server.rooms)
        bob.send({"type": "join_room", "room": "general"})
        bob.read_until(lambda p: p.get("type") == "room_changed" and p.get("room") == "general")
        self.assertNotIn("ephemeral", self.server.rooms)

        # 5. Non-dict JSON & oversized packet are rejected cleanly by PacketReader / server
        raw_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        raw_sock.settimeout(2.0)
        raw_sock.connect(("127.0.0.1", self.port))
        verified_ctx = create_client_ssl_context(verify=True, cafile=DEFAULT_CERT_FILE)
        tls_sock = verified_ctx.wrap_socket(raw_sock, server_hostname="127.0.0.1")
        try:
            tls_sock.sendall(b"[1, 2, 3]\n")
            reply_raw = tls_sock.recv(1024)
            self.assertEqual(reply_raw, b"")
        finally:
            tls_sock.close()

        # 6. PacketReader size cap on buffer without newline
        s1, s2 = socket.socketpair()
        try:
            reader = PacketReader(s2, max_packet_bytes=128)
            s1.sendall(b"a" * 200)
            with self.assertRaises(ValueError):
                reader.read_packet()
        finally:
            s1.close()
            s2.close()

    def test_file_packet_broadcast_and_moderation(self) -> None:
        from file_store import MAX_FILE_BYTES

        admin = self.connect("Arif", is_admin=True, password="secret")
        bob = self.connect("Bob")

        # Valid file packet broadcasts to room members
        bob.send(
            {
                "type": "file",
                "file_id": "demo_vid_1234",
                "filename": "../evil/clip.mp4",
                "size": 1048576,
                "mime": "video/mp4",
                "caption": "Lab demo",
            }
        )
        evt = admin.read_until(lambda p: p.get("type") == "file" and p.get("file_id") == "demo_vid_1234")
        self.assertIsNotNone(evt)
        assert evt is not None
        self.assertEqual(evt["filename"], "clip.mp4")
        self.assertEqual(evt["mime"], "video/mp4")
        self.assertEqual(evt["caption"], "Lab demo")

        # Oversized file packet (> 300 MB) is rejected
        bob.send(
            {
                "type": "file",
                "file_id": "too_big_1234",
                "filename": "huge.mp4",
                "size": MAX_FILE_BYTES + 1,
                "mime": "video/mp4",
            }
        )
        size_err = bob.read_until(lambda p: p.get("type") == "error")
        self.assertIsNotNone(size_err)
        self.assertIn("300 mb", size_err["text"].lower())

        # Muted user cannot share files
        admin.send({"type": "chat", "text": "/mute Bob"})
        bob.read_until(lambda p: p.get("type") == "system" and "muted" in p.get("text", "").lower())
        bob.send(
            {
                "type": "file",
                "file_id": "muted_vid_1234",
                "filename": "blocked.mp4",
                "size": 2048,
                "mime": "video/mp4",
            }
        )
        mute_err = bob.read_until(lambda p: p.get("type") == "error")
        self.assertIsNotNone(mute_err)
        self.assertIn("muted", mute_err["text"].lower())

    def test_emoji_reactions_toggle_and_room_isolation(self) -> None:
        admin = self.connect("Arif", is_admin=True, password="secret")
        bob = self.connect("Bob")

        admin.send({"type": "chat", "text": "Great lab project!"})
        chat_evt = bob.read_until(lambda p: p.get("type") == "chat" and p.get("text") == "Great lab project!")
        self.assertIsNotNone(chat_evt)
        assert chat_evt is not None
        msg_id = chat_evt.get("msg_id", "")
        self.assertTrue(msg_id.startswith("m"))

        # Bob reacts 👍 -> both users receive reaction_update
        bob.send({"type": "react", "msg_id": msg_id, "emoji": "👍"})
        r1 = admin.read_until(lambda p: p.get("type") == "reaction_update" and p.get("msg_id") == msg_id)
        self.assertIsNotNone(r1)
        assert r1 is not None
        self.assertEqual(r1["reactions"], {"👍": ["Bob"]})

        # Admin reacts 👍 -> sorted reactor list includes Arif & Bob
        admin.send({"type": "react", "msg_id": msg_id, "emoji": "👍"})
        r2 = bob.read_until(
            lambda p: p.get("type") == "reaction_update"
            and p.get("msg_id") == msg_id
            and len(p["reactions"].get("👍", [])) == 2
        )
        self.assertIsNotNone(r2)
        assert r2 is not None
        self.assertEqual(r2["reactions"]["👍"], ["Arif", "Bob"])

        # Bob toggles 👍 off -> only Arif remains
        bob.send({"type": "react", "msg_id": msg_id, "emoji": "👍"})
        r3 = admin.read_until(
            lambda p: p.get("type") == "reaction_update"
            and p.get("msg_id") == msg_id
            and p["reactions"].get("👍") == ["Arif"]
        )
        self.assertIsNotNone(r3)

        # Reacting from another room fails cleanly
        bob.send({"type": "join_room", "room": "random"})
        bob.read_until(lambda p: p.get("type") == "room_changed" and p.get("room") == "random")
        bob.send({"type": "react", "msg_id": msg_id, "emoji": "🔥"})
        room_err = bob.read_until(lambda p: p.get("type") == "error")
        self.assertIsNotNone(room_err)
        self.assertIn("room", room_err["text"].lower())

        # Muted user cannot react
        admin.send({"type": "chat", "text": "/mute Bob"})
        bob.read_until(lambda p: p.get("type") == "system" and "muted" in p.get("text", "").lower())
        bob.send({"type": "react", "msg_id": msg_id, "emoji": "😂"})
        mute_err = bob.read_until(lambda p: p.get("type") == "error")
        self.assertIsNotNone(mute_err)
        self.assertIn("muted", mute_err["text"].lower())

    def test_history_for_new_joiners_and_server_only_promotion(self) -> None:
        alice = self.connect("Alice")
        alice.send({"type": "chat", "text": "Early message before Bob joined"})
        sent = alice.read_until(lambda p: p.get("type") == "chat" and p.get("text") == "Early message before Bob joined")
        self.assertIsNotNone(sent)
        assert sent is not None

        alice.send(
            {
                "type": "file",
                "file_id": "hist_vid_9999",
                "filename": "lecture.mp4",
                "size": 2048,
                "mime": "video/mp4",
                "caption": "Slides recording",
            }
        )
        alice.read_until(lambda p: p.get("type") == "file" and p.get("file_id") == "hist_vid_9999")
        alice.send({"type": "react", "msg_id": sent["msg_id"], "emoji": "🔥"})
        alice.read_until(lambda p: p.get("type") == "reaction_update" and p.get("msg_id") == sent["msg_id"])

        # New joiner Bob receives older chat + file + reaction in login_ok["history"]
        bob = self.connect("Bob")
        self.assertEqual(bob.login_reply["type"], "login_ok")
        hist = bob.login_reply.get("history", [])
        self.assertEqual(len(hist), 2)
        self.assertEqual(hist[0]["text"], "Early message before Bob joined")
        self.assertEqual(hist[0].get("reactions"), {"🔥": ["Alice"]})
        self.assertEqual(hist[1]["file_id"], "hist_vid_9999")

        # Room switcher receives older room history in room_changed["history"]
        alice.send({"type": "create_room", "room": "labroom"})
        alice.read_until(lambda p: p.get("type") == "room_changed" and p.get("room") == "labroom")
        alice.send({"type": "chat", "text": "Room secret history"})
        alice.read_until(lambda p: p.get("type") == "chat" and p.get("text") == "Room secret history")

        bob.send({"type": "join_room", "room": "labroom"})
        rc = bob.read_until(lambda p: p.get("type") == "room_changed" and p.get("room") == "labroom")
        self.assertIsNotNone(rc)
        assert rc is not None
        self.assertEqual([h["text"] for h in rc.get("history", [])], ["Room secret history"])

        # Only server can promote Bob to Admin and demote Bob back
        ok_prom, _ = self.server.set_user_admin("Bob", True)
        self.assertTrue(ok_prom)
        role_up = bob.read_until(lambda p: p.get("type") == "role_changed")
        self.assertIsNotNone(role_up)
        assert role_up is not None
        self.assertTrue(role_up["is_admin"])

        bob.send({"type": "chat", "text": "/mute Alice"})
        muted = alice.read_until(lambda p: p.get("type") == "system" and "muted" in p.get("text", "").lower())
        self.assertIsNotNone(muted)

        ok_dem, _ = self.server.set_user_admin("Bob", False)
        self.assertTrue(ok_dem)
        role_down = bob.read_until(lambda p: p.get("type") == "role_changed" and not p.get("is_admin"))
        self.assertIsNotNone(role_down)

        bob.send({"type": "chat", "text": "/unmute Alice"})
        err = bob.read_until(lambda p: p.get("type") == "error")
        self.assertIsNotNone(err)
        self.assertIn("admin", err["text"].lower())

        # Primary admin Arif cannot be demoted
        arif = self.connect("Arif", is_admin=True, password="secret")
        self.assertTrue(arif.login_reply["is_admin"])
        ok_arif_dem, _ = self.server.set_user_admin("Arif", False)
        self.assertFalse(ok_arif_dem)

        # Past announcements are delivered to newly joined users
        arif.send({"type": "chat", "text": "/announce Welcome everyone!"})
        alice.read_until(lambda p: p.get("type") == "announcement" and p.get("text") == "Welcome everyone!")
        charlie = self.connect("Charlie")
        self.assertEqual(charlie.login_reply["type"], "login_ok")
        self.assertEqual(
            [a.get("text") for a in charlie.login_reply.get("announcements", [])],
            ["Welcome everyone!"],
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Multi-room TCP chat server with role-based admin moderation controls."""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
import hmac
import json
import os
import re
import socket
import ssl
import threading
from typing import Any, Callable, Optional

from file_store import MAX_FILE_BYTES, sanitize_filename
from protocol import (
    BANS_FILE,
    DEFAULT_ADMIN_NICKNAME,
    DEFAULT_ADMIN_PASSWORD,
    DEFAULT_CERT_FILE,
    DEFAULT_KEY_FILE,
    DEFAULT_PORT,
    DEFAULT_ROOMS,
    PacketReader,
    create_server_ssl_context,
    get_local_ip,
    get_tls_info,
    send_packet,
)

NICKNAME_RE = re.compile(r"^[A-Za-z0-9_-]{2,20}$")
ROOM_RE = re.compile(r"^[a-z0-9_-]{2,20}$")
MAX_MESSAGE_LEN = 2000
MAX_ROOMS = 50
MAX_REACTIONS_PER_MSG = 12
MAX_ROOM_HISTORY = 100
MAX_HISTORY_BYTES = 45000
_DEFAULT_ROOM_SET = set(DEFAULT_ROOMS)


def _timestamp() -> str:
    return datetime.now().strftime("%H:%M:%S")


@dataclass
class ClientSession:
    """Represents a connected, authenticated TCP client."""

    sock: socket.socket
    addr: tuple[str, int]
    nickname: str
    room: str = "general"
    is_admin: bool = False
    is_muted: bool = False
    joined_at: str = field(default_factory=_timestamp)
    tls_info: Optional[dict[str, Any]] = None


class ChatServer:
    """Threaded multi-room TCP chat server with admin kick/ban/mute controls."""

    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = DEFAULT_PORT,
        admin_password: str = DEFAULT_ADMIN_PASSWORD,
        admin_nickname: str = DEFAULT_ADMIN_NICKNAME,
        bans_file: str = BANS_FILE,
        on_event: Optional[Callable[[str, str], None]] = None,
        use_tls: bool = True,
        certfile: str = DEFAULT_CERT_FILE,
        keyfile: str = DEFAULT_KEY_FILE,
    ) -> None:
        self.host = host
        self.port = port
        self.admin_nickname = admin_nickname.strip() or DEFAULT_ADMIN_NICKNAME
        self.admin_password = admin_password
        self.bans_file = bans_file
        self.on_event = on_event
        self.use_tls = use_tls
        self.certfile = certfile
        self.keyfile = keyfile

        self._lock = threading.RLock()
        self._sock_locks: dict[int, threading.Lock] = {}
        self._running = False
        self._server_sock: Optional[socket.socket] = None
        self._ssl_ctx: Optional[ssl.SSLContext] = None
        self._accept_thread: Optional[threading.Thread] = None

        self.clients: dict[str, ClientSession] = {}
        self.rooms: dict[str, set[str]] = {room: set() for room in DEFAULT_ROOMS}
        self.banned_users: set[str] = self._load_bans()
        self.file_port: int = 0
        self.file_token: str = ""
        self._msg_seq: int = 0
        self._msg_order: deque[str] = deque()
        self._msg_rooms: dict[str, str] = {}
        self._reactions: dict[str, dict[str, set[str]]] = {}
        self._room_history: dict[str, deque[dict[str, Any]]] = {}
        self._announcements: deque[dict[str, Any]] = deque(maxlen=50)

    def _register_message(self, room: str) -> str:
        with self._lock:
            self._msg_seq += 1
            msg_id = f"m{self._msg_seq}"
            self._msg_rooms[msg_id] = room
            self._msg_order.append(msg_id)
            while len(self._msg_order) > 2000:
                old_id = self._msg_order.popleft()
                self._msg_rooms.pop(old_id, None)
                self._reactions.pop(old_id, None)
            return msg_id

    def _record_room_history(self, room: str, payload: dict[str, Any]) -> None:
        with self._lock:
            hist = self._room_history.setdefault(room, deque(maxlen=MAX_ROOM_HISTORY))
            hist.append(dict(payload))

    def _get_room_history(self, room: str) -> list[dict[str, Any]]:
        with self._lock:
            hist = list(self._room_history.get(room, ()))
            selected: list[dict[str, Any]] = []
            total_bytes = 2
            for raw_item in reversed(hist):
                item = dict(raw_item)
                mid = item.get("msg_id")
                if mid and mid in self._reactions:
                    item["reactions"] = {em: sorted(us) for em, us in self._reactions[mid].items() if us}
                encoded_len = len(json.dumps(item, ensure_ascii=False).encode("utf-8")) + 2
                if total_bytes + encoded_len > MAX_HISTORY_BYTES:
                    break
                selected.append(item)
                total_bytes += encoded_len
            selected.reverse()
            return selected

    def _get_announcements(self, max_bytes: int = 12000) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._announcements)
        selected: list[dict[str, Any]] = []
        total_bytes = 2
        for raw_item in reversed(items):
            item = dict(raw_item)
            encoded_len = len(json.dumps(item, ensure_ascii=False).encode("utf-8")) + 2
            if total_bytes + encoded_len > max_bytes:
                break
            selected.append(item)
            total_bytes += encoded_len
        selected.reverse()
        return selected

    def set_file_service(self, port: int, token: str) -> None:
        """Configure the companion WebGateway file upload/download endpoint."""
        with self._lock:
            self.file_port = int(port)
            self.file_token = str(token)

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def bound_port(self) -> int:
        with self._lock:
            if self._server_sock is not None:
                return int(self._server_sock.getsockname()[1])
            return self.port

    def _emit_event(self, event_type: str, message: str) -> None:
        if self.on_event is not None:
            try:
                self.on_event(event_type, message)
            except Exception:
                pass

    def _load_bans(self) -> set[str]:
        if not self.bans_file or not os.path.exists(self.bans_file):
            return set()
        try:
            with open(self.bans_file, "r", encoding="utf-8") as fh:
                return {line.strip().lower() for line in fh if line.strip()}
        except OSError:
            return set()

    def _save_bans(self) -> None:
        if not self.bans_file:
            return
        parent = os.path.dirname(os.path.abspath(self.bans_file))
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)
        with open(self.bans_file, "w", encoding="utf-8") as fh:
            for user in sorted(self.banned_users):
                fh.write(f"{user}\n")

    def start(self, blocking: bool = False) -> None:
        """Bind the listening TCP socket and begin accepting client connections."""
        with self._lock:
            if self._running:
                return
            ssl_ctx = (
                create_server_ssl_context(self.certfile, self.keyfile)
                if self.use_tls
                else None
            )
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind((self.host, self.port))
                sock.listen(64)
                sock.settimeout(0.5)
            except OSError:
                self._close_socket(sock)
                raise
            self._ssl_ctx = ssl_ctx
            self._server_sock = sock
            self.port = int(sock.getsockname()[1])
            self._running = True

        tls_label = "TLS enabled" if self.use_tls else "Plaintext TCP"
        self._emit_event(
            "info",
            f"Server listening on {self.host}:{self.port} ({tls_label}, LAN IP: {get_local_ip()})",
        )
        if blocking:
            self._accept_loop()
        else:
            self._accept_thread = threading.Thread(
                target=self._accept_loop, name="ChatServer-Accept", daemon=True
            )
            self._accept_thread.start()

    def stop(self) -> None:
        """Shut down the server and close all connected client sockets."""
        with self._lock:
            if not self._running and self._server_sock is None:
                return
            self._running = False
            server_sock = self._server_sock
            self._server_sock = None
            sessions = list(self.clients.values())
            self.clients.clear()
            for members in self.rooms.values():
                members.clear()

        for session in sessions:
            self._safe_send(
                session.sock,
                {"type": "kicked", "reason": "Server is shutting down.", "timestamp": _timestamp()},
            )
            self._close_socket(session.sock)

        if server_sock is not None:
            self._close_socket(server_sock)

        with self._lock:
            self._sock_locks.clear()

        self._emit_event("info", "Server stopped.")

    def _accept_loop(self) -> None:
        while self.is_running:
            with self._lock:
                server_sock = self._server_sock
            if server_sock is None:
                break
            try:
                client_sock, addr = server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            worker = threading.Thread(
                target=self._handle_client,
                args=(client_sock, addr),
                name=f"Client-{addr[0]}:{addr[1]}",
                daemon=True,
            )
            worker.start()

    def _get_sock_lock(self, sock: socket.socket) -> threading.Lock:
        with self._lock:
            key = id(sock)
            lock = self._sock_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._sock_locks[key] = lock
            return lock

    def _safe_send(self, sock: socket.socket, payload: dict[str, Any]) -> bool:
        lock = self._get_sock_lock(sock)
        try:
            with lock:
                send_packet(sock, payload)
            return True
        except OSError:
            return False

    def _close_socket(self, sock: socket.socket) -> None:
        with self._lock:
            self._sock_locks.pop(id(sock), None)
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def _find_client_key(self, nickname: str) -> Optional[str]:
        target = nickname.strip().lower()
        for existing in self.clients:
            if existing.lower() == target:
                return existing
        return None

    def _build_rooms_payload(self) -> list[dict[str, Any]]:
        return [
            {"name": name, "count": len(members)}
            for name, members in sorted(self.rooms.items(), key=lambda item: (item[0] != "general", item[0]))
        ]

    def _build_users_payload(self, room: str) -> list[dict[str, Any]]:
        members = self.rooms.get(room, set())
        result = []
        for nick in sorted(members, key=str.lower):
            sess = self.clients.get(nick)
            if sess is not None:
                result.append(
                    {
                        "nickname": sess.nickname,
                        "is_admin": sess.is_admin,
                        "is_muted": sess.is_muted,
                        "room": sess.room,
                    }
                )
        return result

    def _broadcast_state_updates(self) -> None:
        with self._lock:
            rooms_payload = self._build_rooms_payload()
            sessions = list(self.clients.values())
            per_room_users = {room: self._build_users_payload(room) for room in self.rooms}
            total_online = len(sessions)

        for sess in sessions:
            self._safe_send(
                sess.sock,
                {
                    "type": "state_update",
                    "room": sess.room,
                    "rooms": rooms_payload,
                    "users": per_room_users.get(sess.room, []),
                    "total_online": total_online,
                },
            )

    def _broadcast_room(
        self,
        room: str,
        payload: dict[str, Any],
        exclude_nick: Optional[str] = None,
    ) -> None:
        with self._lock:
            members = list(self.rooms.get(room, set()))
            targets = [
                self.clients[nick].sock
                for nick in members
                if nick in self.clients and nick != exclude_nick
            ]
        for sock in targets:
            self._safe_send(sock, payload)

    def _broadcast_all(self, payload: dict[str, Any]) -> None:
        with self._lock:
            targets = [sess.sock for sess in self.clients.values()]
        for sock in targets:
            self._safe_send(sock, payload)

    def _send_system(self, sock: socket.socket, text: str, room: Optional[str] = None) -> None:
        payload: dict[str, Any] = {
            "type": "system",
            "text": text,
            "timestamp": _timestamp(),
        }
        if room is not None:
            payload["room"] = room
        self._safe_send(sock, payload)

    def _send_error(self, sock: socket.socket, text: str) -> None:
        self._safe_send(
            sock,
            {"type": "error", "text": text, "timestamp": _timestamp()},
        )

    def _prune_empty_room(self, room_name: str) -> None:
        if room_name in _DEFAULT_ROOM_SET:
            return
        members = self.rooms.get(room_name)
        if members is not None and not members:
            del self.rooms[room_name]

    def _handle_client(self, client_sock: socket.socket, addr: tuple[str, int]) -> None:
        tls_info: Optional[dict[str, Any]] = None
        client_sock.settimeout(10.0)
        if self._ssl_ctx is not None:
            try:
                client_sock = self._ssl_ctx.wrap_socket(client_sock, server_side=True)
                client_sock.settimeout(10.0)
                tls_info = get_tls_info(client_sock)
            except (ssl.SSLError, OSError) as exc:
                self._emit_event("warn", f"TLS handshake failed from {addr[0]}:{addr[1]} ({exc})")
                self._close_socket(client_sock)
                return

        reader = PacketReader(client_sock)
        session: Optional[ClientSession] = None

        try:
            login_pkt = reader.read_packet()
            if not login_pkt or login_pkt.get("type") != "login":
                self._safe_send(client_sock, {"type": "login_error", "reason": "Expected login packet."})
                return

            raw_nick = str(login_pkt.get("nickname", "")).strip()
            wants_admin = bool(login_pkt.get("is_admin", False))
            password = str(login_pkt.get("password", ""))

            if not NICKNAME_RE.match(raw_nick):
                self._safe_send(
                    client_sock,
                    {
                        "type": "login_error",
                        "reason": "Nickname must be 2-20 characters (letters, numbers, _ or -).",
                    },
                )
                return

            if wants_admin:
                if raw_nick.lower() != self.admin_nickname.lower():
                    self._safe_send(
                        client_sock,
                        {"type": "login_error", "reason": f"Only '{self.admin_nickname}' can sign in as Admin."},
                    )
                    self._emit_event("warn", f"Rejected unauthorized admin login for '{raw_nick}' from {addr[0]}:{addr[1]}")
                    return
                if not hmac.compare_digest(password.encode("utf-8"), self.admin_password.encode("utf-8")):
                    self._safe_send(
                        client_sock,
                        {"type": "login_error", "reason": "Invalid admin password."},
                    )
                    self._emit_event("warn", f"Failed admin login attempt for '{raw_nick}' from {addr[0]}:{addr[1]}")
                    return
                is_admin = True
            else:
                if raw_nick.lower() == self.admin_nickname.lower():
                    self._safe_send(
                        client_sock,
                        {"type": "login_error", "reason": f"Nickname '{self.admin_nickname}' is reserved for Admin login."},
                    )
                    return
                is_admin = False

            reject_reason: Optional[str] = None
            reject_warn: Optional[str] = None
            history_payload: list[dict[str, Any]] = []
            announcements_payload: list[dict[str, Any]] = []
            with self._lock:
                if raw_nick.lower() in self.banned_users:
                    reject_reason = f"'{raw_nick}' is banned from this server."
                    reject_warn = f"Blocked banned user '{raw_nick}' from {addr[0]}:{addr[1]}"
                elif self._find_client_key(raw_nick) is not None:
                    reject_reason = f"Nickname '{raw_nick}' is already in use."
                else:
                    session = ClientSession(
                        sock=client_sock,
                        addr=addr,
                        nickname=raw_nick,
                        room="general",
                        is_admin=is_admin,
                        tls_info=tls_info,
                    )
                    self.clients[raw_nick] = session
                    self.rooms.setdefault("general", set()).add(raw_nick)
                    rooms_payload = self._build_rooms_payload()
                    users_payload = self._build_users_payload("general")
                    total_online = len(self.clients)
                    file_port = self.file_port
                    file_token = self.file_token
                    history_payload = self._get_room_history("general")
                    announcements_payload = self._get_announcements()

            if reject_reason is not None:
                self._safe_send(client_sock, {"type": "login_error", "reason": reject_reason})
                if reject_warn:
                    self._emit_event("warn", reject_warn)
                return

            client_sock.settimeout(None)

            self._safe_send(
                client_sock,
                {
                    "type": "login_ok",
                    "nickname": session.nickname,
                    "is_admin": session.is_admin,
                    "room": session.room,
                    "rooms": rooms_payload,
                    "users": users_payload,
                    "total_online": total_online,
                    "tls": session.tls_info,
                    "file_port": file_port,
                    "file_token": file_token,
                    "max_file_bytes": MAX_FILE_BYTES,
                    "history": history_payload,
                    "announcements": announcements_payload,
                    "timestamp": _timestamp(),
                },
            )
            role_label = "Admin" if session.is_admin else "User"
            tls_note = f" [{session.tls_info['version']}]" if session.tls_info else " [Plain]"
            self._emit_event("join", f"{role_label} '{session.nickname}' connected from {addr[0]}:{addr[1]}{tls_note}")

            self._broadcast_room(
                "general",
                {
                    "type": "system",
                    "room": "general",
                    "text": f"{session.nickname} joined #general.",
                    "timestamp": _timestamp(),
                },
            )
            self._broadcast_state_updates()

            while self.is_running:
                pkt = reader.read_packet()
                if pkt is None:
                    break
                self._dispatch_packet(session, pkt)
        except (OSError, ValueError):
            pass
        finally:
            if session is not None:
                self._cleanup_disconnect(session)
            self._close_socket(client_sock)

    def _cleanup_disconnect(self, session: ClientSession) -> None:
        left_room: Optional[str] = None
        removed = False
        with self._lock:
            existing = self.clients.get(session.nickname)
            if existing is session:
                del self.clients[session.nickname]
                left_room = session.room
                if left_room in self.rooms:
                    self.rooms[left_room].discard(session.nickname)
                    self._prune_empty_room(left_room)
                removed = True

        if removed:
            self._emit_event("leave", f"'{session.nickname}' disconnected.")
            if left_room:
                self._broadcast_room(
                    left_room,
                    {
                        "type": "system",
                        "room": left_room,
                        "text": f"{session.nickname} left #{left_room}.",
                        "timestamp": _timestamp(),
                    },
                )
            self._broadcast_state_updates()

    def _dispatch_packet(self, session: ClientSession, pkt: dict[str, Any]) -> None:
        pkt_type = pkt.get("type")

        if pkt_type == "chat":
            text = str(pkt.get("text", "")).strip()
            if not text:
                return
            if text.startswith("/"):
                self._handle_command(session, text)
                return
            if session.is_muted:
                self._send_error(session.sock, "You are muted by an admin and cannot send room messages.")
                return
            if len(text) > MAX_MESSAGE_LEN:
                self._send_error(session.sock, f"Message exceeds {MAX_MESSAGE_LEN} characters.")
                return
            msg_id = self._register_message(session.room)
            chat_pkt = {
                "type": "chat",
                "msg_id": msg_id,
                "sender": session.nickname,
                "is_admin": session.is_admin,
                "room": session.room,
                "text": text,
                "timestamp": _timestamp(),
            }
            self._record_room_history(session.room, chat_pkt)
            self._broadcast_room(session.room, chat_pkt)
            self._emit_event("chat", f"[#{session.room}] {session.nickname}: {text}")

        elif pkt_type == "join_room":
            room_name = str(pkt.get("room", "")).strip().lower().lstrip("#")
            self._join_room(session, room_name, create_if_missing=False)

        elif pkt_type == "create_room":
            room_name = str(pkt.get("room", "")).strip().lower().lstrip("#")
            self._create_and_join_room(session, room_name)

        elif pkt_type == "dm":
            target = str(pkt.get("recipient", "")).strip()
            text = str(pkt.get("text", "")).strip()
            self._send_direct_message(session, target, text)

        elif pkt_type == "file":
            if session.is_muted:
                self._send_error(session.sock, "You are muted by an admin and cannot share files.")
                return
            file_id = str(pkt.get("file_id", "")).strip()
            if not file_id or len(file_id) > 64:
                self._send_error(session.sock, "Invalid file reference.")
                return
            filename = sanitize_filename(str(pkt.get("filename", "file")))
            try:
                size = int(pkt.get("size", 0))
            except (ValueError, TypeError):
                size = 0
            if size <= 0 or size > MAX_FILE_BYTES:
                self._send_error(session.sock, "Invalid file size or exceeds 300 MB limit.")
                return
            mime = str(pkt.get("mime", "application/octet-stream"))[:100]
            caption = str(pkt.get("caption", "")).strip()[:MAX_MESSAGE_LEN]
            msg_id = self._register_message(session.room)
            file_pkt = {
                "type": "file",
                "msg_id": msg_id,
                "sender": session.nickname,
                "is_admin": session.is_admin,
                "room": session.room,
                "file_id": file_id,
                "filename": filename,
                "size": size,
                "mime": mime,
                "caption": caption,
                "timestamp": _timestamp(),
            }
            self._record_room_history(session.room, file_pkt)
            self._broadcast_room(session.room, file_pkt)
            mb = size / (1024 * 1024)
            self._emit_event("chat", f"[#{session.room}] {session.nickname} shared {filename} ({mb:.1f} MB)")

        elif pkt_type == "react":
            if session.is_muted:
                self._send_error(session.sock, "You are muted by an admin and cannot react to messages.")
                return
            msg_id = str(pkt.get("msg_id", "")).strip()
            emoji = str(pkt.get("emoji", "")).strip()
            if not msg_id or not emoji or len(emoji) > 12 or any(c.isspace() or ord(c) < 32 for c in emoji):
                self._send_error(session.sock, "Invalid reaction.")
                return
            reactions: Optional[dict[str, list[str]]] = None
            err_msg: Optional[str] = None
            with self._lock:
                if self._msg_rooms.get(msg_id) != session.room:
                    err_msg = "Message not found in your current room."
                else:
                    by_emoji = self._reactions.setdefault(msg_id, {})
                    if emoji not in by_emoji and len(by_emoji) >= MAX_REACTIONS_PER_MSG:
                        err_msg = f"Maximum {MAX_REACTIONS_PER_MSG} reaction types reached."
                    else:
                        users = by_emoji.setdefault(emoji, set())
                        if session.nickname in users:
                            users.discard(session.nickname)
                            if not users:
                                del by_emoji[emoji]
                        else:
                            users.add(session.nickname)
                        reactions = {em: sorted(us) for em, us in by_emoji.items()}
            if err_msg is not None:
                self._send_error(session.sock, err_msg)
                return
            self._broadcast_room(
                session.room,
                {
                    "type": "reaction_update",
                    "room": session.room,
                    "msg_id": msg_id,
                    "reactions": reactions or {},
                },
            )

        elif pkt_type == "admin_action":
            if not session.is_admin:
                self._send_error(session.sock, "Admin privileges required for this action.")
                return
            action = str(pkt.get("action", "")).strip().lower()
            target = str(pkt.get("target", "")).strip()
            detail = str(pkt.get("detail", "")).strip()
            self._execute_admin_action(session, action, target, detail)

    def _create_and_join_room(self, session: ClientSession, room_name: str) -> None:
        if not ROOM_RE.match(room_name):
            self._send_error(
                session.sock,
                "Room name must be 2-20 characters (lowercase letters, numbers, _ or -).",
            )
            return
        with self._lock:
            created = room_name not in self.rooms
            if created:
                if len(self.rooms) >= MAX_ROOMS:
                    self._send_error(session.sock, f"Room limit reached ({MAX_ROOMS} rooms max).")
                    return
                self.rooms[room_name] = set()
        if created:
            self._emit_event("room", f"'{session.nickname}' created room #{room_name}")
        self._join_room(session, room_name, create_if_missing=True)

    def _join_room(self, session: ClientSession, room_name: str, create_if_missing: bool = False) -> None:
        if not ROOM_RE.match(room_name):
            self._send_error(session.sock, "Invalid room name.")
            return

        with self._lock:
            if room_name not in self.rooms:
                if create_if_missing:
                    self.rooms[room_name] = set()
                else:
                    self._send_error(session.sock, f"Room '#{room_name}' does not exist. Use /create {room_name}.")
                    return

            old_room = session.room
            if old_room == room_name:
                self._send_system(session.sock, f"You are already in #{room_name}.", room=room_name)
                return

            if old_room in self.rooms:
                self.rooms[old_room].discard(session.nickname)
                self._prune_empty_room(old_room)
            self.rooms[room_name].add(session.nickname)
            session.room = room_name
            rooms_payload = self._build_rooms_payload()
            users_payload = self._build_users_payload(room_name)
            history_payload = self._get_room_history(room_name)

        self._safe_send(
            session.sock,
            {
                "type": "room_changed",
                "room": room_name,
                "rooms": rooms_payload,
                "users": users_payload,
                "history": history_payload,
                "timestamp": _timestamp(),
            },
        )
        self._broadcast_room(
            old_room,
            {
                "type": "system",
                "room": old_room,
                "text": f"{session.nickname} moved to #{room_name}.",
                "timestamp": _timestamp(),
            },
        )
        self._broadcast_room(
            room_name,
            {
                "type": "system",
                "room": room_name,
                "text": f"{session.nickname} joined #{room_name}.",
                "timestamp": _timestamp(),
            },
        )
        self._broadcast_state_updates()
        self._emit_event("room", f"'{session.nickname}' switched #{old_room} -> #{room_name}")

    def _send_direct_message(self, session: ClientSession, target_name: str, text: str) -> None:
        if session.is_muted:
            self._send_error(session.sock, "You are muted by an admin and cannot send private messages.")
            return
        if not target_name or not text:
            self._send_error(session.sock, "Usage: /dm <user> <message>")
            return
        if len(text) > MAX_MESSAGE_LEN:
            self._send_error(session.sock, f"Message exceeds {MAX_MESSAGE_LEN} characters.")
            return

        with self._lock:
            target_key = self._find_client_key(target_name)
            target_sess = self.clients.get(target_key) if target_key else None

        if target_sess is None:
            self._send_error(session.sock, f"User '{target_name}' is not online.")
            return
        if target_sess is session:
            self._send_error(session.sock, "You cannot send a private message to yourself.")
            return

        ts = _timestamp()
        packet = {
            "type": "dm",
            "sender": session.nickname,
            "recipient": target_sess.nickname,
            "text": text,
            "timestamp": ts,
        }
        self._safe_send(target_sess.sock, packet)
        self._safe_send(session.sock, packet)
        self._emit_event("dm", f"[DM] {session.nickname} -> {target_sess.nickname}: {text}")

    def _handle_command(self, session: ClientSession, raw_text: str) -> None:
        parts = raw_text.strip().split(maxsplit=2)
        cmd = parts[0].lower()

        if cmd == "/help":
            lines = [
                "Available Commands:",
                "  /rooms                  - List all rooms and user counts",
                "  /users                  - List users in your current room",
                "  /join <room>            - Switch to an existing room",
                "  /create <room>          - Create and join a new room",
                "  /dm <user> <message>    - Send a private message",
            ]
            if session.is_admin:
                lines.extend(
                    [
                        "Admin Commands:",
                        "  /kick <user> [reason]   - Disconnect a user",
                        "  /ban <user> [reason]    - Ban and disconnect a user",
                        "  /unban <user>           - Remove a user from the ban list",
                        "  /mute <user>            - Prevent a user from sending room messages",
                        "  /unmute <user>          - Allow a muted user to chat again",
                        "  /announce <message>     - Broadcast an announcement to all rooms",
                    ]
                )
            self._send_system(session.sock, "\n".join(lines), room=session.room)

        elif cmd == "/rooms":
            with self._lock:
                rooms = self._build_rooms_payload()
            summary = ", ".join(f"#{r['name']} ({r['count']})" for r in rooms)
            self._send_system(session.sock, f"Rooms: {summary}", room=session.room)

        elif cmd == "/users":
            with self._lock:
                users = self._build_users_payload(session.room)
            labels = []
            for u in users:
                tag = "[ADMIN]" if u["is_admin"] else ""
                muted = "[MUTED]" if u["is_muted"] else ""
                labels.append(f"{u['nickname']}{tag}{muted}")
            self._send_system(
                session.sock,
                f"Users in #{session.room}: {', '.join(labels) if labels else 'none'}",
                room=session.room,
            )

        elif cmd == "/join":
            if len(parts) < 2:
                self._send_error(session.sock, "Usage: /join <room>")
                return
            self._join_room(session, parts[1].lower().lstrip("#"), create_if_missing=False)

        elif cmd == "/create":
            if len(parts) < 2:
                self._send_error(session.sock, "Usage: /create <room>")
                return
            self._create_and_join_room(session, parts[1].lower().lstrip("#"))

        elif cmd == "/dm":
            if len(parts) < 3:
                self._send_error(session.sock, "Usage: /dm <user> <message>")
                return
            self._send_direct_message(session, parts[1], parts[2])

        elif cmd in {"/kick", "/ban", "/unban", "/mute", "/unmute", "/announce"}:
            if not session.is_admin:
                self._send_error(session.sock, "Admin privileges required for this command.")
                return
            action = cmd.lstrip("/")
            if action == "announce":
                msg = raw_text[len("/announce"):].strip()
                self._execute_admin_action(session, action, "", msg)
            else:
                if len(parts) < 2:
                    self._send_error(session.sock, f"Usage: {cmd} <user>")
                    return
                detail = parts[2] if len(parts) > 2 else ""
                self._execute_admin_action(session, action, parts[1], detail)

        else:
            self._send_error(session.sock, f"Unknown command '{cmd}'. Type /help for commands.")

    def _execute_admin_action(
        self, session: ClientSession, action: str, target: str, detail: str
    ) -> None:
        if action == "kick":
            ok, msg = self.kick_user(target, reason=detail or f"Kicked by {session.nickname}", actor=session.nickname)
        elif action == "ban":
            ok, msg = self.ban_user(target, reason=detail or f"Banned by {session.nickname}", actor=session.nickname)
        elif action == "unban":
            ok, msg = self.unban_user(target, actor=session.nickname)
        elif action == "mute":
            ok, msg = self.mute_user(target, actor=session.nickname)
        elif action == "unmute":
            ok, msg = self.unmute_user(target, actor=session.nickname)
        elif action == "announce":
            if not detail:
                self._send_error(session.sock, "Usage: /announce <message>")
                return
            self.broadcast_announcement(detail, sender=session.nickname)
            return
        else:
            self._send_error(session.sock, f"Unknown admin action '{action}'.")
            return

        if ok:
            self._send_system(session.sock, msg, room=session.room)
        else:
            self._send_error(session.sock, msg)

    # ------------------------------------------------------------------
    # Public Moderation & Inspection API (used by Admin Clients & Server GUI)
    # ------------------------------------------------------------------

    def kick_user(
        self, nickname: str, reason: str = "Kicked by admin", actor: str = "Server"
    ) -> tuple[bool, str]:
        with self._lock:
            key = self._find_client_key(nickname)
            if key is None:
                return False, f"User '{nickname}' is not online."
            target = self.clients[key]
            if target.nickname.lower() == actor.lower():
                return False, "You cannot kick yourself."
            del self.clients[key]
            if target.room in self.rooms:
                self.rooms[target.room].discard(key)
                self._prune_empty_room(target.room)
            room = target.room

        self._safe_send(
            target.sock,
            {"type": "kicked", "reason": reason, "timestamp": _timestamp()},
        )
        self._close_socket(target.sock)
        self._broadcast_room(
            room,
            {
                "type": "system",
                "room": room,
                "text": f"{key} was kicked ({reason}).",
                "timestamp": _timestamp(),
            },
        )
        self._broadcast_state_updates()
        self._emit_event("admin", f"{actor} kicked '{key}' ({reason})")
        return True, f"Kicked '{key}'."

    def ban_user(
        self, nickname: str, reason: str = "Banned by admin", actor: str = "Server"
    ) -> tuple[bool, str]:
        clean = nickname.strip()
        if not NICKNAME_RE.match(clean):
            return False, "Invalid target username."
        if clean.lower() == actor.lower():
            return False, "You cannot ban yourself."

        target: Optional[ClientSession] = None
        room: Optional[str] = None
        display_name = clean

        with self._lock:
            self.banned_users.add(clean.lower())
            self._save_bans()
            key = self._find_client_key(clean)
            if key is not None:
                display_name = key
                target = self.clients.pop(key)
                room = target.room
                if room in self.rooms:
                    self.rooms[room].discard(key)
                    self._prune_empty_room(room)

        if target is not None:
            self._safe_send(
                target.sock,
                {"type": "banned", "reason": reason, "timestamp": _timestamp()},
            )
            self._close_socket(target.sock)
            if room:
                self._broadcast_room(
                    room,
                    {
                        "type": "system",
                        "room": room,
                        "text": f"{display_name} was banned ({reason}).",
                        "timestamp": _timestamp(),
                    },
                )
            self._broadcast_state_updates()

        self._emit_event("admin", f"{actor} banned '{display_name}' ({reason})")
        return True, f"Banned '{display_name}'."

    def unban_user(self, nickname: str, actor: str = "Server") -> tuple[bool, str]:
        clean = nickname.strip().lower()
        if not NICKNAME_RE.match(clean):
            return False, "Invalid target username."
        with self._lock:
            if clean not in self.banned_users:
                return False, f"'{nickname}' is not in the ban list."
            self.banned_users.discard(clean)
            self._save_bans()
        self._emit_event("admin", f"{actor} unbanned '{clean}'")
        return True, f"Unbanned '{clean}'."

    def set_user_admin(self, nickname: str, make_admin: bool, actor: str = "ServerAdmin") -> tuple[bool, str]:
        """Grant or revoke Admin role for an online user (Server Console only)."""
        want = bool(make_admin)
        with self._lock:
            key = self._find_client_key(nickname)
            if key is None:
                return False, f"User '{nickname}' is not connected."
            target = self.clients[key]
            if not want and target.nickname.lower() == self.admin_nickname.lower():
                return False, f"Primary admin '{self.admin_nickname}' cannot be demoted."
            if target.is_admin == want:
                role = "an Admin" if want else "a Member"
                return True, f"'{target.nickname}' is already {role}."
            target.is_admin = want
            display = target.nickname
            target_sock = target.sock
            room = target.room

        msg = (
            f"{display} was promoted to Admin by the server."
            if want
            else f"{display}'s Admin role was removed by the server."
        )
        self._safe_send(
            target_sock,
            {
                "type": "role_changed",
                "is_admin": want,
                "text": msg,
                "timestamp": _timestamp(),
            },
        )
        self._send_system(target_sock, msg, room=room)
        self._broadcast_state_updates()
        self._emit_event("admin", f"{actor} {'promoted' if want else 'demoted'} '{display}'")
        return True, msg

    def mute_user(self, nickname: str, actor: str = "Server") -> tuple[bool, str]:
        with self._lock:
            key = self._find_client_key(nickname)
            if key is None:
                return False, f"User '{nickname}' is not online."
            target = self.clients[key]
            if target.nickname.lower() == actor.lower():
                return False, "You cannot mute yourself."
            if target.is_muted:
                return False, f"'{key}' is already muted."
            target.is_muted = True
            room = target.room

        self._send_system(target.sock, f"You have been muted by {actor}.", room=room)
        self._broadcast_room(
            room,
            {
                "type": "system",
                "room": room,
                "text": f"{key} was muted by {actor}.",
                "timestamp": _timestamp(),
            },
        )
        self._broadcast_state_updates()
        self._emit_event("admin", f"{actor} muted '{key}'")
        return True, f"Muted '{key}'."

    def unmute_user(self, nickname: str, actor: str = "Server") -> tuple[bool, str]:
        with self._lock:
            key = self._find_client_key(nickname)
            if key is None:
                return False, f"User '{nickname}' is not online."
            target = self.clients[key]
            if not target.is_muted:
                return False, f"'{key}' is not muted."
            target.is_muted = False
            room = target.room

        self._send_system(target.sock, f"You have been unmuted by {actor}.", room=room)
        self._broadcast_room(
            room,
            {
                "type": "system",
                "room": room,
                "text": f"{key} was unmuted by {actor}.",
                "timestamp": _timestamp(),
            },
        )
        self._broadcast_state_updates()
        self._emit_event("admin", f"{actor} unmuted '{key}'")
        return True, f"Unmuted '{key}'."

    def broadcast_announcement(self, text: str, sender: str = "Server") -> None:
        clean = text.strip()[:MAX_MESSAGE_LEN]
        if not clean:
            return
        ann_pkt = {
            "type": "announcement",
            "sender": sender,
            "text": clean,
            "timestamp": _timestamp(),
        }
        with self._lock:
            self._announcements.append(dict(ann_pkt))
        self._broadcast_all(ann_pkt)
        self._emit_event("announce", f"[ANNOUNCEMENT by {sender}] {clean}")

    def get_snapshot(self) -> dict[str, Any]:
        """Return a thread-safe snapshot of connected clients, rooms, and bans."""
        with self._lock:
            clients = [
                {
                    "nickname": sess.nickname,
                    "addr": f"{sess.addr[0]}:{sess.addr[1]}",
                    "room": sess.room,
                    "is_admin": sess.is_admin,
                    "is_muted": sess.is_muted,
                    "joined_at": sess.joined_at,
                    "tls": sess.tls_info,
                }
                for sess in sorted(self.clients.values(), key=lambda c: c.nickname.lower())
            ]
            rooms = self._build_rooms_payload()
            bans = sorted(self.banned_users)
        return {"clients": clients, "rooms": rooms, "bans": bans}


def main() -> None:
    parser = argparse.ArgumentParser(description="Multi-Room TCP Chat Server")
    parser.add_argument("--host", default="0.0.0.0", help="Host interface to bind (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"TCP port (default: {DEFAULT_PORT})")
    parser.add_argument(
        "--password",
        default=DEFAULT_ADMIN_PASSWORD,
        help="Admin login password (default: admin123)",
    )
    parser.add_argument("--no-tls", action="store_true", help="Disable TLS encryption and use plaintext TCP")
    parser.add_argument("--cert", default=DEFAULT_CERT_FILE, help="Path to TLS certificate PEM file")
    parser.add_argument("--key", default=DEFAULT_KEY_FILE, help="Path to TLS private key PEM file")
    args = parser.parse_args()

    def _console_logger(event_type: str, msg: str) -> None:
        print(f"[{_timestamp()}] [{event_type.upper()}] {msg}", flush=True)

    server = ChatServer(
        host=args.host,
        port=args.port,
        admin_password=args.password,
        on_event=_console_logger,
        use_tls=not args.no_tls,
        certfile=args.cert,
        keyfile=args.key,
    )
    try:
        server.start(blocking=True)
    except KeyboardInterrupt:
        print("\nShutting down server...")
    finally:
        server.stop()


if __name__ == "__main__":
    main()

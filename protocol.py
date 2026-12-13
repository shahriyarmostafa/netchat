"""Shared TCP framing protocol, constants, and network helpers for NetChat."""

from __future__ import annotations

import json
import os
import socket
import ssl
from typing import Any, Optional

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 55555
DEFAULT_ROOMS = ["general", "study", "random"]
DEFAULT_ADMIN_NICKNAME = "Arif"
DEFAULT_ADMIN_PASSWORD = "arif123"
BANS_FILE = "bans.txt"

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CERT_FILE = os.path.join(_BASE_DIR, "certs", "server.crt")
DEFAULT_KEY_FILE = os.path.join(_BASE_DIR, "certs", "server.key")


def send_packet(sock: socket.socket, payload: dict[str, Any]) -> None:
    """Serialize a dictionary as newline-delimited UTF-8 JSON and send over TCP."""
    data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    sock.sendall(data)


class PacketReader:
    """Buffered reader for newline-delimited JSON packets over a TCP byte stream."""

    def __init__(
        self,
        sock: socket.socket,
        buffer_size: int = 4096,
        max_packet_bytes: int = 65536,
    ) -> None:
        self._sock = sock
        self._buffer_size = buffer_size
        self._max_packet_bytes = max_packet_bytes
        self._buffer = bytearray()

    @staticmethod
    def _decode_packet(raw_text: str) -> dict[str, Any]:
        obj = json.loads(raw_text)
        if not isinstance(obj, dict):
            raise ValueError("Expected JSON object packet.")
        return obj

    def read_packet(self) -> Optional[dict[str, Any]]:
        """Block until one complete JSON object packet is received, or return None on EOF."""
        while True:
            newline_idx = self._buffer.find(b"\n")
            if newline_idx != -1:
                if newline_idx > self._max_packet_bytes:
                    self._buffer.clear()
                    raise ValueError("Packet exceeds maximum allowed size.")
                raw_line = bytes(self._buffer[:newline_idx])
                del self._buffer[: newline_idx + 1]
                text = raw_line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                return self._decode_packet(text)

            if len(self._buffer) >= self._max_packet_bytes:
                self._buffer.clear()
                raise ValueError("Packet exceeds maximum allowed size.")

            chunk = self._sock.recv(self._buffer_size)
            if not chunk:
                if self._buffer:
                    if len(self._buffer) > self._max_packet_bytes:
                        self._buffer.clear()
                        raise ValueError("Packet exceeds maximum allowed size.")
                    trailing = bytes(self._buffer).decode("utf-8", errors="replace").strip()
                    self._buffer.clear()
                    if trailing:
                        return self._decode_packet(trailing)
                return None
            self._buffer.extend(chunk)
            if len(self._buffer) > self._max_packet_bytes and b"\n" not in self._buffer:
                self._buffer.clear()
                raise ValueError("Packet exceeds maximum allowed size.")


def get_local_ip() -> str:
    """Return the host's primary LAN IPv4 address, falling back to 127.0.0.1."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def create_server_ssl_context(
    certfile: str = DEFAULT_CERT_FILE,
    keyfile: str = DEFAULT_KEY_FILE,
) -> ssl.SSLContext:
    """Create a TLS 1.2+ server SSLContext loaded with the server cert and private key."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=certfile, keyfile=keyfile)
    return ctx


def create_client_ssl_context(
    verify: bool = False,
    cafile: Optional[str] = None,
) -> ssl.SSLContext:
    """Create a TLS 1.2+ client SSLContext (unverified by default for LAN self-signed certs)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if verify and cafile:
        ctx.load_verify_locations(cafile=cafile)
    elif not verify:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def get_tls_info(sock: socket.socket) -> Optional[dict[str, Any]]:
    """Return negotiated TLS protocol version and cipher metadata for an SSLSocket."""
    if not isinstance(sock, ssl.SSLSocket):
        return None
    cipher = sock.cipher()
    return {
        "version": sock.version() or "TLS",
        "cipher": cipher[0] if cipher else "",
        "bits": cipher[2] if cipher and len(cipher) > 2 else 0,
    }

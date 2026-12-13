"""Disk-backed chunked file upload & HTTP Range streaming store (300 MB max)."""

from __future__ import annotations

from dataclasses import dataclass
import mimetypes
import os
import re
import secrets
import threading
import time
from typing import Any, BinaryIO, Optional

MAX_FILE_BYTES = 300 * 1024 * 1024  # 300 MB exact cap
UPLOAD_CHUNK_BYTES = 4 * 1024 * 1024  # 4 MB per chunk
MAX_CHUNK_BYTES = 8 * 1024 * 1024
FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_MIME_RE = re.compile(r"^[a-z0-9.+-]+/[a-z0-9.+-]+$")

SAFE_INLINE_MIMES = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "video/mp4",
        "video/webm",
        "video/quicktime",
        "video/ogg",
        "audio/mpeg",
        "audio/mp4",
        "audio/ogg",
        "audio/wav",
        "audio/webm",
        "application/pdf",
    }
)


def sanitize_filename(name: str) -> str:
    """Return a clean single-component filename safe for display and headers."""
    base = os.path.basename(str(name or "").replace("\\", "/")).strip()
    cleaned = re.sub(r'[\x00-\x1f\x7f"\\/;:]', "_", base).strip(". ")
    if not cleaned:
        return "file"
    if len(cleaned) > 120:
        stem, ext = os.path.splitext(cleaned)
        cleaned = stem[: max(1, 120 - len(ext))] + ext[:20]
    return cleaned


def normalize_mime(filename: str, provided_mime: str = "") -> str:
    """Normalize MIME type while keeping HTML/SVG non-inline."""
    candidate = str(provided_mime or "").split(";", 1)[0].strip().lower()
    if candidate and _MIME_RE.match(candidate) and candidate != "application/octet-stream":
        chosen = candidate
    else:
        guessed, _ = mimetypes.guess_type(filename)
        chosen = (guessed or "application/octet-stream").lower()
    if chosen in ("image/svg+xml", "text/html", "application/xhtml+xml"):
        return "application/octet-stream"
    return chosen


@dataclass
class UploadSession:
    """In-progress chunked upload written incrementally to disk."""

    upload_id: str
    filename: str
    mime: str
    expected_size: int
    sender: str
    room: str
    part_path: str
    received: int = 0
    created_at: float = 0.0


@dataclass
class FileRecord:
    """Completed uploaded file available for download & Range streaming."""

    file_id: str
    filename: str
    mime: str
    size: int
    sender: str
    room: str
    path: str
    created_at: float

    def to_meta(self) -> dict[str, Any]:
        return {
            "file_id": self.file_id,
            "filename": self.filename,
            "mime": self.mime,
            "size": self.size,
            "sender": self.sender,
            "room": self.room,
        }


class FileStore:
    """Thread-safe disk store for chunked uploads up to 300 MB and Range downloads."""

    def __init__(self, base_dir: str) -> None:
        self._lock = threading.RLock()
        self.base_dir = os.path.abspath(base_dir)
        os.makedirs(self.base_dir, exist_ok=True)
        self._uploads: dict[str, UploadSession] = {}
        self._files: dict[str, FileRecord] = {}

    def init_upload(
        self,
        filename: str,
        size: int,
        mime: str = "",
        sender: str = "",
        room: str = "general",
    ) -> tuple[bool, dict[str, Any]]:
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            return False, {"ok": False, "reason": "File size must be a positive integer.", "status": 400}
        if size > MAX_FILE_BYTES:
            return False, {"ok": False, "reason": "File exceeds 300 MB limit.", "status": 413}

        clean_name = sanitize_filename(filename)
        norm_mime = normalize_mime(clean_name, mime)
        upload_id = secrets.token_urlsafe(16)
        part_path = os.path.join(self.base_dir, f"{upload_id}.part")

        with open(part_path, "wb"):
            pass

        sess = UploadSession(
            upload_id=upload_id,
            filename=clean_name,
            mime=norm_mime,
            expected_size=size,
            sender=str(sender or ""),
            room=str(room or "general"),
            part_path=part_path,
            received=0,
            created_at=time.time(),
        )
        with self._lock:
            self._uploads[upload_id] = sess

        return True, {
            "ok": True,
            "upload_id": upload_id,
            "chunk_size": UPLOAD_CHUNK_BYTES,
            "max_bytes": MAX_FILE_BYTES,
        }

    def write_chunk_stream(
        self,
        upload_id: str,
        offset: int,
        stream: BinaryIO,
        length: int,
    ) -> tuple[bool, dict[str, Any]]:
        if not FILE_ID_RE.match(upload_id):
            return False, {"ok": False, "reason": "Invalid upload_id.", "status": 400}
        if length <= 0 or length > MAX_CHUNK_BYTES:
            return False, {"ok": False, "reason": "Invalid chunk length.", "status": 413 if length > MAX_CHUNK_BYTES else 400}

        with self._lock:
            sess = self._uploads.get(upload_id)
            if sess is None:
                return False, {"ok": False, "reason": "Upload session not found.", "status": 404}
            if offset != sess.received:
                return False, {
                    "ok": False,
                    "reason": f"Offset mismatch: expected {sess.received}, got {offset}.",
                    "status": 409,
                }
            if sess.received + length > sess.expected_size or sess.received + length > MAX_FILE_BYTES:
                self.abort_upload(upload_id)
                return False, {"ok": False, "reason": "File exceeds 300 MB limit or declared size.", "status": 413}
            part_path = sess.part_path

        written = 0
        try:
            with open(part_path, "r+b") as fh:
                fh.seek(offset)
                remaining = length
                while remaining > 0:
                    buf = stream.read(min(65536, remaining))
                    if not buf:
                        break
                    fh.write(buf)
                    written += len(buf)
                    remaining -= len(buf)
        except OSError as exc:
            self.abort_upload(upload_id)
            return False, {"ok": False, "reason": f"Disk write failed: {exc}", "status": 500}

        if written != length:
            self.abort_upload(upload_id)
            return False, {"ok": False, "reason": "Incomplete chunk stream.", "status": 400}

        with self._lock:
            sess = self._uploads.get(upload_id)
            if sess is None:
                return False, {"ok": False, "reason": "Upload cancelled.", "status": 404}
            sess.received += written
            return True, {
                "ok": True,
                "received": sess.received,
                "expected": sess.expected_size,
            }

    def complete_upload(self, upload_id: str) -> tuple[bool, dict[str, Any], Optional[FileRecord]]:
        if not FILE_ID_RE.match(upload_id):
            return False, {"ok": False, "reason": "Invalid upload_id.", "status": 400}, None

        with self._lock:
            sess = self._uploads.get(upload_id)
            if sess is None:
                return False, {"ok": False, "reason": "Upload session not found.", "status": 404}, None
            if sess.received != sess.expected_size or sess.received > MAX_FILE_BYTES:
                self.abort_upload(upload_id)
                return False, {
                    "ok": False,
                    "reason": "Uploaded bytes do not match declared file size.",
                    "status": 400,
                }, None

            file_id = secrets.token_urlsafe(16)
            final_path = os.path.join(self.base_dir, f"{file_id}.bin")
            try:
                os.replace(sess.part_path, final_path)
            except OSError as exc:
                self.abort_upload(upload_id)
                return False, {"ok": False, "reason": f"Finalize failed: {exc}", "status": 500}, None

            self._uploads.pop(upload_id, None)
            rec = FileRecord(
                file_id=file_id,
                filename=sess.filename,
                mime=sess.mime,
                size=sess.received,
                sender=sess.sender,
                room=sess.room,
                path=final_path,
                created_at=time.time(),
            )
            self._files[file_id] = rec

        return True, {"ok": True, "file": rec.to_meta()}, rec

    def abort_upload(self, upload_id: str) -> None:
        with self._lock:
            sess = self._uploads.pop(upload_id, None)
        if sess is not None and os.path.exists(sess.part_path):
            try:
                os.remove(sess.part_path)
            except OSError:
                pass

    def get_file(self, file_id: str) -> Optional[FileRecord]:
        if not FILE_ID_RE.match(str(file_id or "")):
            return None
        with self._lock:
            rec = self._files.get(file_id)
        if rec is None or not os.path.isfile(rec.path):
            return None
        return rec

    def cleanup_partials(self) -> None:
        with self._lock:
            sessions = list(self._uploads.values())
            self._uploads.clear()
        for sess in sessions:
            if os.path.exists(sess.part_path):
                try:
                    os.remove(sess.part_path)
                except OSError:
                    pass

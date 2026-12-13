"""Built-in Cloudflare Quick Tunnel manager for public QR & browser access."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
from typing import Any, Callable, Optional

TRYCLOUDFLARE_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def find_cloudflared() -> Optional[str]:
    """Locate the cloudflared executable in PATH or the bundled tools/ folder."""
    which = shutil.which("cloudflared")
    if which:
        return which
    local = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools", "cloudflared.exe")
    if os.path.isfile(local):
        return local
    return None


class PublicTunnel:
    """Manages an optional `cloudflared tunnel --url ...` Quick Tunnel subprocess."""

    def __init__(
        self,
        on_event: Optional[Callable[[str, str], None]] = None,
        on_change: Optional[Callable[[], None]] = None,
    ) -> None:
        self._lock = threading.RLock()
        self.on_event = on_event
        self.on_change = on_change
        self.status: str = "off"  # off | starting | running | error
        self.public_url: Optional[str] = None
        self.error: str = ""
        self._proc: Optional[subprocess.Popen[str]] = None
        self._thread: Optional[threading.Thread] = None
        self._target_url: str = ""
        self._stopping: bool = False

    def _emit(self, event_type: str, msg: str) -> None:
        if self.on_event is not None:
            try:
                self.on_event(event_type, msg)
            except Exception:
                pass

    def _notify_change(self) -> None:
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:
                pass

    def start(self, target_url: str) -> bool:
        """Start a Cloudflare Quick Tunnel pointing at target_url."""
        self.stop()
        exe = find_cloudflared()
        if not exe:
            with self._lock:
                self.status = "error"
                self.public_url = None
                self.error = "cloudflared.exe not found in tools/ or PATH"
                self._target_url = target_url
            self._emit("warn", "Public tunnel unavailable: cloudflared.exe not found in tools/ or PATH.")
            self._notify_change()
            return False

        cmd = [exe, "tunnel", "--no-autoupdate", "--url", target_url, "--no-tls-verify"]
        kwargs: dict[str, Any] = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

        try:
            proc = subprocess.Popen(cmd, **kwargs)
        except OSError as exc:
            with self._lock:
                self.status = "error"
                self.public_url = None
                self.error = str(exc)
                self._target_url = target_url
            self._emit("warn", f"Failed to start public tunnel: {exc}")
            self._notify_change()
            return False

        with self._lock:
            self._stopping = False
            self._proc = proc
            self._target_url = target_url
            self.status = "starting"
            self.public_url = None
            self.error = ""
            thread = threading.Thread(
                target=self._reader,
                args=(proc,),
                name="PublicTunnel-Reader",
                daemon=True,
            )
            self._thread = thread

        self._emit("info", "Starting public internet tunnel...")
        self._notify_change()
        thread.start()
        return True

    def _reader(self, proc: subprocess.Popen[str]) -> None:
        last_err = ""
        try:
            if proc.stdout is not None:
                for raw_line in proc.stdout:
                    line = raw_line.strip()
                    if not line:
                        continue
                    match = TRYCLOUDFLARE_RE.search(line)
                    if match:
                        url = match.group(0)
                        changed = False
                        with self._lock:
                            if self._proc is proc and self.public_url is None and not self._stopping:
                                self.public_url = url
                                self.status = "running"
                                self.error = ""
                                changed = True
                        if changed:
                            self._emit("info", f"Public QR link ready: {url}")
                            self._notify_change()
                    elif "ERR" in line or "failed" in line.lower():
                        last_err = line[:240]
        finally:
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except OSError:
                pass
            rc = proc.poll()
            if rc is None:
                try:
                    rc = proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    rc = None

            emit_msg: Optional[str] = None
            notify = False
            with self._lock:
                if self._proc is proc:
                    was_active = self.status in ("starting", "running")
                    if not self._stopping and was_active:
                        self.status = "error"
                        self.public_url = None
                        self.error = last_err or f"Tunnel exited (code {rc})"
                        emit_msg = f"Public tunnel stopped unexpectedly: {self.error}"
                        notify = True
                    self._proc = None
            if emit_msg:
                self._emit("warn", emit_msg)
            if notify:
                self._notify_change()

    def stop(self) -> None:
        """Stop any running Quick Tunnel subprocess and reset state."""
        with self._lock:
            self._stopping = True
            proc = self._proc
            self._proc = None

        if proc is not None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1.0)
            except OSError:
                pass

        with self._lock:
            self.status = "off"
            self.public_url = None
            self.error = ""
            self._stopping = False
        self._notify_change()

    def get_state(self) -> dict[str, Any]:
        """Return a thread-safe snapshot of the tunnel status and public URL."""
        with self._lock:
            return {
                "status": self.status,
                "public_url": self.public_url or "",
                "error": self.error,
            }

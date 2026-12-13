"""Frameless browser App Mode window launcher (Microsoft Edge / Chrome / fallback)."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
import webbrowser
from typing import Optional

_BROWSER_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def find_app_browser() -> Optional[str]:
    """Return the path to Edge or Chrome if installed, else None."""
    for candidate in _BROWSER_CANDIDATES:
        if os.path.exists(candidate):
            return candidate
    for name in ("msedge", "chrome", "google-chrome", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    return None


def launch_app_window(
    url: str, width: int = 1220, height: int = 780
) -> tuple[Optional[subprocess.Popen], Optional[str]]:
    """Open URL in frameless desktop App Mode; return (process, temp_profile_dir)."""
    exe = find_app_browser()
    if exe:
        profile_dir = tempfile.mkdtemp(prefix="netchat_ui_")
        cmd = [
            exe,
            f"--app={url}",
            f"--window-size={width},{height}",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        try:
            proc = subprocess.Popen(cmd)
            return proc, profile_dir
        except OSError:
            cleanup_profile(profile_dir)

    webbrowser.open(url)
    return None, None


def cleanup_profile(profile_dir: Optional[str]) -> None:
    """Remove the temporary browser profile directory safely with brief retries."""
    if not profile_dir:
        return
    for _ in range(4):
        if not os.path.isdir(profile_dir):
            return
        shutil.rmtree(profile_dir, ignore_errors=True)
        if not os.path.isdir(profile_dir):
            return
        time.sleep(0.25)

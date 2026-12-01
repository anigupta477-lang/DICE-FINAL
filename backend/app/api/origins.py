"""Origins allowed to call the local backend from a browser or Tauri webview."""

from __future__ import annotations

ALLOWED_ORIGINS: list[str] = [
    "http://localhost:1420",
    "http://127.0.0.1:1420",
    "tauri://localhost",
    "http://tauri.localhost",
]

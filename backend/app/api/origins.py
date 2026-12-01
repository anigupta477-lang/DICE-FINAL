"""Origins allowed to call the backend from a browser or Tauri webview."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.config import Settings

ALLOWED_ORIGINS: list[str] = [
    "http://localhost:1420",
    "http://127.0.0.1:1420",
    "tauri://localhost",
    "http://tauri.localhost",
    "https://tauri.localhost",
]


def get_allowed_origins(settings: Settings | None = None) -> list[str]:
    """Merge default ALLOWED_ORIGINS with comma-separated DICE_ALLOWED_ORIGINS."""
    raw_extra = (
        settings.dice_allowed_origins
        if settings is not None
        else os.environ.get("DICE_ALLOWED_ORIGINS", "")
    )
    merged: list[str] = list(ALLOWED_ORIGINS)
    seen = set(merged)
    for item in raw_extra.split(","):
        origin = item.strip().rstrip("/")
        if origin and origin not in seen:
            seen.add(origin)
            merged.append(origin)
    return merged

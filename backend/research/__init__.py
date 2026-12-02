"""DICE Research Engine package."""

from __future__ import annotations

from typing import Any

__all__ = ["run_research"]


def __getattr__(name: str) -> Any:
    if name == "run_research":
        from research.engine import run_research

        return run_research
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

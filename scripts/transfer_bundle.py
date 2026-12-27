"""Compatibility entry point for the original transfer verifier."""
from pathlib import Path

from delivery_bundle import DEMOS, SOURCES, write_bundle as _write_bundle

PORT = DEMOS["transfer"].port
__all__ = ["PORT", "SOURCES", "write_bundle"]


def write_bundle(root: Path, delivery: bytes) -> str:
    return _write_bundle(root, delivery, "transfer")

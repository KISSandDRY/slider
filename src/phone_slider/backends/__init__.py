"""Cross-platform input backend implementations."""

from __future__ import annotations

from .base import BackendError, InputBackend
from .factory import AVAILABLE_BACKENDS, create_backend, detect_backend_name

__all__ = [
    "AVAILABLE_BACKENDS",
    "BackendError",
    "InputBackend",
    "create_backend",
    "detect_backend_name",
]

"""Kotak Neo Trade API exceptions."""

from __future__ import annotations


class KotakNeoError(Exception):
    """Base Kotak Neo error."""


class KotakNeoAuthError(KotakNeoError):
    """Login / session failure."""


class KotakNeoAPIError(KotakNeoError):
    """Order or REST API failure."""

    def __init__(self, message: str, status_code: int | None = None, payload: dict | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload or {}

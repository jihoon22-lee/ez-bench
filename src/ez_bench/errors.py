"""Domain exception hierarchy (subclasses ValueError for CLI/caller compatibility)."""

from __future__ import annotations


class BenchError(ValueError):
    """Base domain error with an associated HTTP status code."""

    status_code: int = 400


class BadRequestError(BenchError):
    """Invalid input or unfulfilled precondition."""

    status_code: int = 400


class NotFoundError(BenchError):
    """Requested resource does not exist."""

    status_code: int = 404


class ConflictError(BenchError):
    """State conflict (e.g., mutating an active run or retrying a non-finished run)."""

    status_code: int = 409

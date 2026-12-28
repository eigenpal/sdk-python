"""Typed exceptions raised by the EigenPal SDK.

Every non-2xx HTTP response is mapped to one of these subclasses based on
the status code. Read ``code``, ``hint``, ``request_id``, ``docs_url`` (and ``issues`` on a
400); the API's error JSON is on ``envelope`` exactly as sent (camelCase keys).
"""

from __future__ import annotations

from typing import Any, List, Optional


class EigenPalError(Exception):
    """Base class for every error the SDK raises."""

    def __init__(
        self,
        message: str,
        *,
        status: int,
        envelope: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.envelope = envelope
        #: The server's stable error word (``not_live``, ``not_found``, ...): branch on it.
        self.code: Optional[str] = (envelope or {}).get("code")
        #: What to do next, from the server.
        self.hint: Optional[str] = (envelope or {}).get("hint")
        self.request_id: Optional[str] = (envelope or {}).get("requestId")
        #: A page of the docs about this error, when the server names one.
        self.docs_url: Optional[str] = (envelope or {}).get("docsUrl")


class EigenPalAuthError(EigenPalError):
    def __init__(self, envelope: Optional[dict[str, Any]] = None) -> None:
        msg = _first_issue_message(envelope) or (
            "Invalid or missing API key. Generate one at studio.eigenpal.com → "
            "Developer → API Keys; pass it as EigenPalClient(api_key=...) or "
            "set EIGENPAL_API_KEY."
        )
        super().__init__(msg, status=401, envelope=envelope)


class EigenPalForbiddenError(EigenPalError):
    def __init__(self, envelope: Optional[dict[str, Any]] = None) -> None:
        msg = _first_issue_message(envelope) or "forbidden"
        super().__init__(msg, status=403, envelope=envelope)


class EigenPalNotFoundError(EigenPalError):
    def __init__(self, envelope: Optional[dict[str, Any]] = None) -> None:
        msg = _first_issue_message(envelope) or "not found"
        super().__init__(msg, status=404, envelope=envelope)


class EigenPalValidationError(EigenPalError):
    def __init__(self, envelope: dict[str, Any]) -> None:
        issues: List[dict[str, Any]] = list(envelope.get("issues") or [])
        if isinstance(envelope.get("message"), str):
            msg = envelope["message"]
        elif issues:
            first = issues[0]
            msg = f"{first.get('field', '<root>')}: {first.get('message', 'invalid')}"
        else:
            msg = "validation error"
        super().__init__(msg, status=400, envelope=envelope)
        self.issues = issues


class EigenPalConflictError(EigenPalError):
    """409: the resource changed or already exists (e.g. a stale ``expectedUpdatedAt``)."""

    def __init__(self, envelope: Optional[dict[str, Any]] = None) -> None:
        msg = _first_issue_message(envelope) or "conflict"
        super().__init__(msg, status=409, envelope=envelope)


class EigenPalPayloadTooLargeError(EigenPalError):
    """413: the request body or uploaded file is larger than the server accepts."""

    def __init__(self, envelope: Optional[dict[str, Any]] = None) -> None:
        msg = _first_issue_message(envelope) or "payload too large"
        super().__init__(msg, status=413, envelope=envelope)


class EigenPalRateLimitError(EigenPalError):
    def __init__(
        self,
        envelope: Optional[dict[str, Any]] = None,
        retry_after: Optional[int] = None,
    ) -> None:
        super().__init__(
            _first_issue_message(envelope) or "rate limit exceeded", status=429, envelope=envelope
        )
        self.retry_after = retry_after


class EigenPalServerError(EigenPalError):
    def __init__(self, status: int, envelope: Optional[dict[str, Any]] = None) -> None:
        # Without the API's own answer, a gateway in front of it spoke.
        msg = _first_issue_message(envelope) or (
            f"the server is not answering (HTTP {status}): it is restarting or overloaded, "
            "or a proxy cannot reach it; try again shortly"
            if status in (502, 503, 504)
            else "internal server error"
        )
        super().__init__(msg, status=status, envelope=envelope)


class EigenPalTimeoutError(EigenPalError):
    """A request or a wait ran out. A wait carries the last record it saw in ``record``."""

    def __init__(self, message: str = "operation timed out", *, record: Any = None) -> None:
        super().__init__(message, status=0)
        self.record = record


def _first_issue_message(envelope: Optional[dict[str, Any]]) -> Optional[str]:
    if not envelope:
        return None
    if isinstance(envelope.get("message"), str):
        return envelope["message"]
    issues = envelope.get("issues")
    if isinstance(issues, list) and issues:
        first = issues[0]
        if isinstance(first, dict):
            return first.get("message")
    return None


def error_from_response(
    status: int,
    envelope: Optional[dict[str, Any]],
    retry_after: Optional[int] = None,
) -> EigenPalError:
    """Map an HTTP status code into the appropriate typed exception."""
    if status == 400:
        return EigenPalValidationError(envelope or {"issues": [], "requestId": ""})
    if status == 401:
        return EigenPalAuthError(envelope)
    if status == 403:
        return EigenPalForbiddenError(envelope)
    if status == 404:
        return EigenPalNotFoundError(envelope)
    if status == 409:
        return EigenPalConflictError(envelope)
    if status == 413:
        return EigenPalPayloadTooLargeError(envelope)
    if status == 429:
        return EigenPalRateLimitError(envelope, retry_after)
    if status >= 500:
        return EigenPalServerError(status, envelope)
    message = _first_issue_message(envelope) or f"unexpected status {status}"
    return EigenPalError(message, status=status, envelope=envelope)

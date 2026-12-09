"""The transport: API key, base URL, telemetry headers, retries, error mapping and waiting.

Hand-written. Every request goes through an operation id of
``eigenpal._generated.operations``, which also gives the wire shapes: bodies go
out camelCase, answers come back as ``Model``s with snake_case attributes
(``eigenpal._model``). ``api()`` is the one escape hatch and speaks the wire as is.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any, Callable, Dict, Optional
from urllib.parse import quote

import httpx

from eigenpal._generated.operations import OPERATIONS
from eigenpal._model import from_wire, to_wire
from eigenpal._page import Page
from eigenpal._telemetry import build_telemetry_headers
from eigenpal._wait import Wait, wait_until
from eigenpal.errors import EigenPalError, EigenPalTimeoutError, error_from_response

DEFAULT_BASE_URL = "https://api.eigenpal.com"
DEFAULT_TIMEOUT_SECONDS = 60.0


def fill_path(template: str, params: Optional[Dict[str, Any]]) -> str:
    params = params or {}

    def one(match: "re.Match[str]") -> str:
        name = match.group(1)
        value = params.get(name)
        if value is None:
            raise EigenPalError(f"Missing path parameter {name} for {template}.", status=0)
        # Catch-all params (``{path}``, ``{filename}``) keep their slashes.
        safe = "/" if name in ("path", "filename") else ""
        return quote(str(value), safe=safe)

    return re.sub(r"\{([^}]+)\}", one, template)


def _clean(values: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not values:
        return None
    out: Dict[str, Any] = {}
    for key, value in values.items():
        if value is None:
            continue
        if isinstance(value, bool):
            out[key] = "true" if value else "false"
        elif isinstance(value, (list, tuple)):
            # A list filter repeats its key (``?state=failed&state=cancelled``).
            out[key] = [
                ("true" if v else "false") if isinstance(v, bool) else v for v in value
            ]
        else:
            out[key] = value
    return out or None


def _body(values: Any) -> Any:
    if isinstance(values, dict):
        return {key: value for key, value in values.items() if value is not None}
    return values


def _backoff(attempt: int) -> float:
    return 0.25 * (2**attempt)


def _retry_after(response: httpx.Response) -> Optional[float]:
    try:
        seconds = float(response.headers.get("retry-after", ""))
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


class Core:
    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        project: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = 3,
        default_headers: Optional[Dict[str, str]] = None,
        httpx_args: Optional[Dict[str, Any]] = None,
    ) -> None:
        key = api_key or os.getenv("EIGENPAL_API_KEY")
        if not key:
            raise EigenPalError(
                "Missing API key. Pass `EigenPalClient(api_key=...)` or set EIGENPAL_API_KEY.",
                status=0,
            )
        self.base_url = (base_url or os.getenv("EIGENPAL_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.project = project or os.getenv("EIGENPAL_PROJECT") or None
        self.timeout = timeout
        self.max_retries = max_retries
        self.sleep: Callable[[float], None] = time.sleep
        self.monotonic: Callable[[], float] = time.monotonic
        self.http = httpx.Client(
            timeout=timeout,
            headers={
                "Authorization": f"Bearer {key}",
                **build_telemetry_headers(),
                **(default_headers or {}),
            },
            **(httpx_args or {}),
        )

    def close(self) -> None:
        self.http.close()

    def url(self, path: str) -> str:
        """``base_url`` + ``/v1/...``, without a doubled ``/api/v1`` or ``/v1``."""
        if re.match(r"^https?://", path, re.I):
            return path
        base = self.base_url
        if path.startswith("/v1/") and (base.endswith("/api/v1") or base.endswith("/v1")):
            return base + path[3:]
        if path.startswith("/api/v1/"):
            path = path[4:]
            if base.endswith("/api/v1") or base.endswith("/v1"):
                return base + path[3:]
        return base + path

    def send(
        self,
        method: str,
        url: str,
        *,
        idempotent: bool = True,
        **kwargs: Any,
    ) -> httpx.Response:
        """Send with retries; raise the typed error of a 4xx/5xx answer.

        Idempotent calls retry on 5xx, 429 and network errors. A call that is
        not (a run start, a release) retries only when the server refused it
        (429, or 503 with ``Retry-After``): a lost answer may mean it was done.
        """
        for attempt in range(self.max_retries + 1):
            can_retry = attempt < self.max_retries
            try:
                response = self.http.request(method, url, **kwargs)
            except httpx.TimeoutException as exc:
                if idempotent and can_retry:
                    self.sleep(_backoff(attempt))
                    continue
                raise EigenPalTimeoutError() from exc
            except httpx.TransportError:
                if idempotent and can_retry:
                    self.sleep(_backoff(attempt))
                    continue
                raise
            status = response.status_code
            retriable = (
                status >= 500 or status == 429
                if idempotent
                else status == 429 or (status == 503 and "retry-after" in response.headers)
            )
            if retriable and can_retry:
                delay = _retry_after(response)
                self.sleep(delay if delay is not None else _backoff(attempt))
                continue
            content_type = (response.headers.get("content-type") or "").lower()
            if "html" in content_type:
                raise EigenPalError(
                    f'Expected an API response but got Content-Type "{content_type}". '
                    "Set `base_url` to your EigenPal instance, e.g. \"https://api.eigenpal.com\".",
                    status=status,
                )
            if status >= 400:
                try:
                    envelope = response.json()
                except Exception:
                    envelope = None
                raise error_from_response(
                    status,
                    envelope if isinstance(envelope, dict) else None,
                    int(_retry_after(response) or 0) or None,
                )
            return response
        raise AssertionError("unreachable")

    def raw(
        self,
        op: str,
        *,
        path: Optional[Dict[str, Any]] = None,
        query: Optional[Dict[str, Any]] = None,
        body: Any = None,
        files: Any = None,
        data: Any = None,
        content: Any = None,
        headers: Optional[Dict[str, str]] = None,
        follow_redirects: bool = False,
    ) -> httpx.Response:
        spec = OPERATIONS[op]
        # Downloads may redirect to signed storage (httpx drops the API key on another host).
        kwargs: Dict[str, Any] = {"params": _clean(query), "follow_redirects": follow_redirects}
        if files is not None:
            kwargs["files"] = files
            if data is not None:
                kwargs["data"] = data
        elif content is not None:
            kwargs["content"] = content
        elif body is not None:
            kwargs["json"] = self.encode(op, body)
        if headers:
            kwargs["headers"] = headers
        return self.send(
            spec["method"],
            self.url(fill_path(spec["path"], path)),
            idempotent=bool(spec["idempotent"]),
            **kwargs,
        )

    def encode(self, op: str, body: Any) -> Any:
        """A request body in Python names (``dry_run``) as the route's JSON (``dryRun``)."""
        return to_wire(OPERATIONS[op]["body"], _body(body))

    def decode(self, op: str, response: httpx.Response) -> Any:
        """The route's JSON answer as Python: ``Model``s with snake_case attributes."""
        return from_wire(OPERATIONS[op]["response"], _json(response))

    def _with_project(
        self,
        op: str,
        project: Optional[str],
        project_in: Optional[str],
        path: Optional[Dict[str, Any]],
        query: Optional[Dict[str, Any]],
        body: Any,
    ) -> tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Any]:
        value = project or self.project
        if project_in == "path":
            if not value:
                raise EigenPalError(
                    f"{op} needs a project: pass project=..., EigenPalClient(project=...) "
                    "or set EIGENPAL_PROJECT.",
                    status=0,
                )
            return {**(path or {}), "id": value}, query, body
        if project_in == "query" and value:
            return path, {"project": value, **(query or {})}, body
        if project_in == "body" and value:
            return path, query, {"project": value, **(body or {})}
        return path, query, body

    def request(
        self,
        op: str,
        *,
        path: Optional[Dict[str, Any]] = None,
        query: Optional[Dict[str, Any]] = None,
        body: Any = None,
        project: Optional[str] = None,
        project_in: Optional[str] = None,
        binary: bool = False,
        wait: Optional[Wait] = None,
        **kwargs: Any,
    ) -> Any:
        """Call one operation of the table and answer its body (``bytes`` when binary)."""
        path, query, body = self._with_project(op, project, project_in, path, query, body)

        response = self.raw(
            op, path=path, query=query, body=body, follow_redirects=binary, **kwargs
        )
        if binary:
            return response.content
        record = self.decode(op, response)
        if not wait or not wait.enabled:
            return record
        poll = wait.poll

        def read() -> Any:
            ident = getattr(record, "id", None) or (path or {}).get("id")
            return self.request(poll, path={**(path or {}), "id": ident})

        return wait_until(self, read, wait.is_final, timeout=wait.timeout, first=record)

    def page(
        self,
        op: str,
        *,
        query: Optional[Dict[str, Any]] = None,
        list_key: str,
        paging: str,
        **kwargs: Any,
    ) -> Page[Any]:
        """Call a list operation and answer its first page; iterating walks every page.

        ``list_key`` is the attribute of the answer that holds the items.
        """
        query = dict(query or {})
        cursor = query.pop("cursor", None)

        def fetch(cursor: Optional[str]) -> Any:
            q = dict(query)
            if cursor is not None:
                q["cursor"] = cursor
            return self.request(op, query=q, **kwargs)

        return Page.load(fetch, cursor, list_key=list_key, paging=paging)

    def api(
        self,
        method: str,
        path: str,
        *,
        query: Optional[Dict[str, Any]] = None,
        body: Any = None,
    ) -> Any:
        kwargs: Dict[str, Any] = {"params": _clean(query)}
        if body is not None:
            kwargs["json"] = body
        response = self.send(
            method.upper(), self.url(path), idempotent=method.upper() != "POST", **kwargs
        )
        return _json(response)


def _json(response: httpx.Response) -> Any:
    if response.status_code == 204 or not response.content:
        return None
    return response.json()

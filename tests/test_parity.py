"""Parity (SDK_GEN_DECISION section 8, row 6): every manifest row is a Python method that
calls its route, and the client has no public method outside the manifest.

``packages/app/openapi/sdk-manifest.json`` is written by ``bun sdk:generate``.
"""

from __future__ import annotations

import inspect
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

import httpx
import pytest

from eigenpal import EigenPalClient

MANIFEST = json.loads(
    (Path(__file__).parents[3] / "packages/app/openapi/sdk-manifest.json").read_text()
)
ALWAYS_ALLOWED = {"auth.check", "projects.list", "projects.get"}
ROWS = [r for r in MANIFEST["commands"] + MANIFEST["sdkOnly"] if r.get("py")]
OPERATIONS = MANIFEST["operations"]

ANSWER = {
    "id": "p1",
    "name": "p1",
    "filename": "x.docx",
    "automationId": "a1",
    "state": "succeeded",
    "status": "closed",
    "data": [
        {
            "id": "p1",
            "automationId": "a1",
            "name": "p1",
            "path": "p1",
            "timestamp": "2026-01-01T00:00:00.000Z",
            "transport": "resend",
        }
    ],
    "items": [{"id": "p1", "exampleName": "p1", "updatedAt": "2026-01-01T00:00:00.000Z"}],
    "runs": [],
    "tasks": [],
    "releases": [],
    "nextCursor": None,
    "transport": "multipart",
    "url": "/v1/files",
}


def _regex(path: str) -> "re.Pattern[str]":
    parts = re.split(r"(\{[^}]+\})", path)
    body = "".join(
        (".+" if p in ("{path}", "{filename}") else "[^/]+") if p.startswith("{") else re.escape(p)
        for p in parts
    )
    return re.compile(f"^{body}$")


def operation_of(method: str, path: str) -> str | None:
    matches = [
        op
        for op in OPERATIONS
        if op["method"] == method and _regex(op["path"]).match(path)
    ]
    matches.sort(key=lambda op: -len(re.sub(r"\{[^}]+\}", "", op["path"])))
    return matches[0]["id"] if matches else None


def recording_client() -> Tuple[EigenPalClient, List[Tuple[str, str]]]:
    calls: List[Tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json=ANSWER)

    client = EigenPalClient(
        api_key="test-key",
        base_url="http://sdk.test",
        project="p1",
        max_retries=0,
        httpx_args={"transport": httpx.MockTransport(handler)},
    )
    return client, calls


def resolve(client: Any, path: str) -> Any:
    target = client
    for word in path.split("."):
        target = getattr(target, word)
    return target


@pytest.mark.parametrize("row", ROWS, ids=[r["py"] for r in ROWS])
def test_method_exists_and_calls_its_route(row: Dict[str, Any]) -> None:
    client, calls = recording_client()
    method = resolve(client, row["py"])
    args: List[Any] = ["p1" for _ in row.get("positionals") or []]
    kwargs: Dict[str, Any] = {}
    if row["py"] == "files.upload":
        args = [{"content": b"x", "filename": "x.docx"}]
    if row["py"] in ("anonymize", "anonymize_batches.add"):
        args = [*args, {"content": b"x", "filename": "x.pdf"}]
    if row["py"] == "api":
        args = ["GET", "/v1/runs"]
    if row["py"] == "datasets.reviews.comment":
        kwargs["text"] = "ok"
    if row["py"] == "email_servers.set":
        kwargs["transport"] = "smtp"
    # Fill whatever else the signature requires with placeholders.
    params = list(inspect.signature(method).parameters.values())
    positional = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    for p in positional[len(args) :]:
        if p.default is p.empty:
            args.append("p1")
    for p in params:
        if p.kind is p.KEYWORD_ONLY and p.default is p.empty and p.name not in kwargs:
            kwargs[p.name] = "p1"
    out = method(*args, **kwargs)
    if inspect.isgenerator(out):
        list(out)
    assert calls, f"client.{row['py']} made no request"
    if row["kind"] == "escape":
        return
    ops = [operation_of(m, p) for m, p in calls]
    if row["kind"] == "generated":
        assert calls[0][0] == row["method"]
        assert ops[0] == row["op"]
    allowed = {row["op"], *row["also"], *ALWAYS_ALLOWED}
    for (m, p), op in zip(calls, ops):
        assert op in allowed, f"{m} {p} is not declared for {row['py']}"


def test_no_public_method_outside_the_manifest() -> None:
    client, _ = recording_client()
    found: List[str] = []

    def walk(obj: Any, prefix: List[str]) -> None:
        for name in dir(type(obj)):
            if name.startswith("_"):
                continue
            value = getattr(type(obj), name)
            if callable(value):
                found.append(".".join([*prefix, name]))
        for key, value in vars(obj).items():
            if key.startswith("_") or not type(value).__module__.startswith("eigenpal"):
                continue
            walk(value, [*prefix, key])

    walk(client, [])
    assert sorted(f for f in found if f != "close") == sorted(r["py"] for r in ROWS)

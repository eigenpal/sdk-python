"""``EigenPalClient``: the generated surface plus the project verbs.

The generated base (``eigenpal._generated.resources``) has one method per CLI
command with the same name. This file fills the hand-written ones: ``run``,
``eval``, ``release``, ``promote``, ``rollback`` and the ``api`` escape hatch.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence, Union, overload

from eigenpal._core import DEFAULT_TIMEOUT_SECONDS, Core
from eigenpal._files import (
    has_file_input,
    inspect_upload_source,
    is_file_input,
    is_unnamed_file,
    to_upload_tuple,
    unnamed_file_error,
)
from eigenpal._generated import types as t
from eigenpal._generated.resources import EigenPalClientBase
from eigenpal._upload_file import (
    DEFAULT_MULTIPART_MAX_BYTES,
    MULTIPART_ENVELOPE_HEADROOM_BYTES,
    upload_file,
)
from eigenpal._wait import wait_until
from eigenpal.errors import EigenPalError
from eigenpal.resources import (
    RESOURCE_IMPLS,
    add_anonymizer_files,
    batch_settled,
    check_anonymizer_files,
    run_settled,
)


def _resolve_multipart_max_bytes(explicit: Union[int, None, Literal["env"]]) -> Optional[int]:
    if explicit != "env":
        if explicit is None:
            return None
        if isinstance(explicit, int) and not isinstance(explicit, bool) and explicit >= 0:
            return explicit
        raise EigenPalError("multipart_max_bytes must be a non-negative integer or None.", status=0)
    raw = os.getenv("EIGENPAL_MULTIPART_MAX_BYTES")
    if raw is None or not raw.strip():
        return DEFAULT_MULTIPART_MAX_BYTES
    normalized = raw.strip().lower()
    if normalized in {"none", "null", "unlimited"}:
        return None
    try:
        parsed = int(normalized)
    except ValueError as exc:
        raise EigenPalError(
            "EIGENPAL_MULTIPART_MAX_BYTES must be a non-negative integer "
            "or one of: none, null, unlimited.",
            status=0,
        ) from exc
    if parsed < 0:
        raise EigenPalError("EIGENPAL_MULTIPART_MAX_BYTES must be non-negative.", status=0)
    return parsed


def _keys_requiring_pre_upload(
    files: List[tuple[str, int]],
    multipart_max_bytes: Optional[int] = DEFAULT_MULTIPART_MAX_BYTES,
) -> set[str]:
    """Keys to upload first so the multipart run body stays under the limit."""
    if multipart_max_bytes is None:
        return set()
    budget = max(0, multipart_max_bytes - MULTIPART_ENVELOPE_HEADROOM_BYTES)
    out = {key for key, size in files if size > budget}
    total = sum(size for key, size in files if key not in out)
    for key, size in sorted(
        ((k, s) for k, s in files if k not in out), key=lambda item: (-item[1], item[0])
    ):
        if total <= budget:
            break
        out.add(key)
        total -= size
    return out


#: Most seconds the server is asked to hold a run start before it answers ``202``.
SERVER_HOLD_SECONDS = 30


def _hold_seconds(request_timeout: Optional[float], wait_timeout: Optional[float]) -> Optional[int]:
    """How long the server may hold a run start: well within the request's own timeout, or the
    answer with the run's id is lost, and no longer than the caller waits. ``None``: not at all."""
    limits = [float(SERVER_HOLD_SECONDS)]
    if request_timeout is not None:
        limits.append(request_timeout / 2)
    if wait_timeout is not None:
        limits.append(wait_timeout)
    return max(0, int(min(limits))) or None


def _parse_address(text: str) -> tuple[Optional[str], str, Optional[str]]:
    """``[<project>/]<automation>[@<version>]``, as the CLI writes it. The server checks the parts."""
    path, at, version = text.partition("@")
    project, slash, name = path.partition("/")
    if not slash:
        project, name = "", path
    return project or None, name, version if at else None


#: Final states of a release or promotion operation (``waiting``: a person must act).
OPERATION_FINAL = frozenset({"succeeded", "failed", "waiting"})
OPERATION_TYPES = (t.ReleaseOperation, t.PromotionOperation)


class EigenPalClient(EigenPalClientBase):
    """The EigenPal API client. Methods mirror the CLI: ``eigenpal runs get <run>``
    is ``client.runs.get(run)``.

    ::

        client = EigenPalClient(project="finance-ops")  # EIGENPAL_API_KEY from env
        run = client.run("invoice-extract", {"document": Path("invoice.pdf")})
        for r in client.runs.list(state=["failed"]):
            print(r.id)
    """

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        project: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = 3,
        multipart_max_bytes: Union[int, None, Literal["env"]] = "env",
        default_headers: Optional[Dict[str, str]] = None,
        httpx_args: Optional[Dict[str, Any]] = None,
    ) -> None:
        core = Core(
            api_key=api_key,
            base_url=base_url,
            project=project,
            timeout=timeout,
            max_retries=max_retries,
            default_headers=default_headers,
            httpx_args=httpx_args,
        )
        super().__init__(core, RESOURCE_IMPLS)
        self.multipart_max_bytes = _resolve_multipart_max_bytes(multipart_max_bytes)

    @property
    def base_url(self) -> str:
        return self._core.base_url

    @property
    def project(self) -> Optional[str]:
        return self._core.project

    def close(self) -> None:
        self._core.close()

    def __enter__(self) -> "EigenPalClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @overload
    def run(
        self,
        automation: str,
        input: Optional[Dict[str, Any]] = None,
        *,
        version: Optional[str] = None,
        tags: Optional[Sequence[str]] = None,
        project: Optional[str] = None,
        overrides: Optional[Dict[str, Any]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        wait: Literal[True] = True,
        timeout: Optional[float] = None,
    ) -> t.Run: ...

    @overload
    def run(
        self,
        automation: str,
        input: Optional[Dict[str, Any]] = None,
        *,
        version: Optional[str] = None,
        tags: Optional[Sequence[str]] = None,
        project: Optional[str] = None,
        overrides: Optional[Dict[str, Any]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        wait: Literal[False],
        timeout: Optional[float] = None,
    ) -> t.RunAccepted: ...

    def run(
        self,
        automation: str,
        input: Optional[Dict[str, Any]] = None,
        *,
        version: Optional[str] = None,
        tags: Optional[Sequence[str]] = None,
        project: Optional[str] = None,
        overrides: Optional[Dict[str, Any]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> Any:
        """Run an automation and wait for the outcome: the answer is the ``Run``.

        With ``wait=False`` the answer is ``RunAccepted``, as soon as it is queued.
        ``automation`` is ``[<project>/]<name>[@<version>]``. Inputs are values or
        files (``Path``, an open binary file, or
        ``{"content", "filename", "mime_type"}``); large files are uploaded first.
        ``input``, ``overrides`` and ``metadata`` are sent as written (their keys are yours).
        A failed run is data (``run.state == "failed"``), not an exception.

        CLI: ``eigenpal run [<project>/]<automation>[@<version>]`` · Route: ``POST /v1/runs``
        """
        at_project, name, at_version = _parse_address(automation)
        start: Dict[str, Any] = {
            "project": project or at_project or self._core.project,
            "automation": name,
            "version": version or at_version,
            # The server holds a short run's answer, so it often returns in one call.
            "wait": _hold_seconds(self._core.http.timeout.read, timeout) if wait else None,
        }
        extra: Dict[str, Any] = {
            "tags": list(tags) if tags is not None else None,
            "overrides": overrides,
            "metadata": metadata,
        }
        prepared = self._prepare_run_file_inputs(input or {})
        started = self._core.monotonic()
        if has_file_input(prepared):
            fields: Dict[str, Any] = {
                key: (None, str(value)) for key, value in start.items() if value is not None
            }
            scalars: Dict[str, Any] = {}
            for key, value in prepared.items():
                if is_file_input(value):
                    fields[f"files.{key}"] = to_upload_tuple(value)
                else:
                    scalars[key] = value
            fields["input"] = (None, json.dumps(scalars), "application/json")
            for key, value in self._core.encode("runs.start", extra).items():
                fields[key] = (None, json.dumps(value), "application/json")
            record = self._core.decode("runs.start", self._core.raw("runs.start", files=fields))
        else:
            record = self._core.request("runs.start", body={**start, "input": prepared, **extra})
        if not wait or run_settled(record):
            return record
        if timeout is not None:
            timeout -= self._core.monotonic() - started
        return wait_until(
            self._core,
            lambda: self._core.request("runs.get", path={"id": record.id}),
            run_settled,
            timeout=timeout,
        )

    def eval(
        self,
        automation: str,
        *,
        examples: Optional[Sequence[str]] = None,
        version: Optional[str] = None,
        concurrency: Optional[int] = None,
        tags: Optional[Sequence[str]] = None,
        project: Optional[str] = None,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> Any:
        """Evaluate an automation on its dataset (what is live, or ``version``); wait for scores.

        ``automation`` is ``[<project>/]<name>[@<version>]``, the bare name the CLI takes.

        CLI: ``eigenpal eval <automation>[@<version>]`` ·
        Route: ``POST /v1/automations/{id}/experiments``
        """
        at_project, name, at_version = _parse_address(automation)
        created = self._core.request(
            "automations.experiments.create",
            path={"id": name},
            query={"project": project or at_project or self._core.project},
            body={
                "examples": list(examples) if examples else None,
                "version": version or at_version or None,
                "concurrency": concurrency,
                "tags": list(tags) if tags else None,
            },
        )
        return self.experiments.get(created.id, wait=wait, timeout=timeout)

    def _operation(
        self,
        op: str,
        body: Dict[str, Any],
        *,
        project: Optional[str],
        wait: bool,
        timeout: Optional[float],
    ) -> Any:
        """POST once; the server works on it as an operation, polled until it ends."""
        answer = self._core.request(op, body=body, project=project, project_in="path")
        if body.get("dry_run") or not wait or not isinstance(answer, OPERATION_TYPES):
            return answer
        path = {"id": answer.project.id, "operationId": answer.id}
        return wait_until(
            self._core,
            lambda: self._core.request("projects.operations.get", path=path),
            lambda o: o.state in OPERATION_FINAL,
            timeout=timeout,
            first=answer,
        )

    @overload
    def release(
        self,
        size: str,
        *,
        notes: Optional[str] = None,
        ref: Optional[str] = None,
        branch: Optional[str] = None,
        dry_run: Literal[True],
        project: Optional[str] = None,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> t.CreatedProjectRelease: ...

    @overload
    def release(
        self,
        size: str,
        *,
        notes: Optional[str] = None,
        ref: Optional[str] = None,
        branch: Optional[str] = None,
        dry_run: Optional[Literal[False]] = None,
        project: Optional[str] = None,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> t.ReleaseOperation: ...

    def release(
        self,
        size: str,
        *,
        notes: Optional[str] = None,
        ref: Optional[str] = None,
        branch: Optional[str] = None,
        dry_run: Optional[bool] = None,
        project: Optional[str] = None,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> Any:
        """Release the project: ``patch``, ``minor``, ``major`` or ``X.Y.Z``.

        The server works on it as an operation; this polls it until it ends (``state``:
        ``succeeded`` with the release in ``result``, ``failed`` with ``error``, or
        ``waiting`` for a person to merge the request). ``wait=False`` answers the
        operation at once; ``dry_run=True`` answers the plan.

        CLI: ``eigenpal release <patch|minor|major|X.Y.Z>`` ·
        Route: ``POST /v1/projects/{id}/releases``
        """
        return self._operation(
            "projects.releases.create",
            {
                "version": size,
                "notes": notes,
                "ref": ref,
                "branch": branch,
                "dry_run": dry_run,
            },
            project=project,
            wait=wait,
            timeout=timeout,
        )

    @overload
    def promote(
        self,
        version: Optional[str] = None,
        *,
        environment: Optional[str] = None,
        ref: Optional[str] = None,
        dry_run: Literal[True],
        project: Optional[str] = None,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> t.ProjectPromotion: ...

    @overload
    def promote(
        self,
        version: Optional[str] = None,
        *,
        environment: Optional[str] = None,
        ref: Optional[str] = None,
        dry_run: Optional[Literal[False]] = None,
        project: Optional[str] = None,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> t.PromotionOperation: ...

    def promote(
        self,
        version: Optional[str] = None,
        *,
        environment: Optional[str] = None,
        ref: Optional[str] = None,
        dry_run: Optional[bool] = None,
        project: Optional[str] = None,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> Any:
        """Move a release or a checked commit to the next environment (or ``environment``).

        The server works on it as an operation (building the source first when needed);
        this polls it until the request is open (``result``) or it failed.
        ``wait=False`` answers the operation at once; ``dry_run=True`` answers the plan.

        CLI: ``eigenpal promote [version]`` · Route: ``POST /v1/projects/{id}/promote``
        """
        return self._operation(
            "projects.promote",
            {"environment": environment, "ref": version or ref, "dry_run": dry_run},
            project=project,
            wait=wait,
            timeout=timeout,
        )

    def rollback(
        self,
        version: Optional[str] = None,
        *,
        keep_release: Optional[bool] = None,
        environment: Optional[str] = None,
        dry_run: Optional[bool] = None,
        project: Optional[str] = None,
    ) -> t.ProjectRollback:
        """Make the build of an earlier release live again (default the one before), in
        ``environment`` (default production). Answers when it is done.

        CLI: ``eigenpal rollback [version]`` · Route: ``POST /v1/projects/{id}/rollback``
        """
        return self._core.request(
            "projects.rollback",
            body={
                "to": version,
                "keep_release": keep_release,
                "environment": environment,
                "dry_run": dry_run,
            },
            project=project,
            project_in="path",
        )

    def anonymize(
        self,
        files: Any,
        *,
        name: Optional[str] = None,
        keep_original_names: Optional[bool] = None,
        wait: bool = False,
        timeout: Optional[float] = None,
    ) -> t.AnonymizerBatch:
        """Replace personal data in documents with realistic fake values: a new private batch
        with these files, for a person to review in Studio before the copies are downloaded
        (``anonymize_batches.download``). Answers the batch with its documents; with ``wait``,
        once nothing is queued or anonymizing.

        ``files`` is one file or a list: ``Path``, an open binary file,
        ``{"content": bytes, "filename": str}``, or ``{"file": ..., "relative_path": "a/b"}``.

        CLI: ``eigenpal anonymize <path>...`` · Route: ``POST /v1/tools/anonymize/batches``
        """
        check_anonymizer_files(files)
        created = self._core.request(
            "tools.anonymize.batches.create",
            body={"name": name, "keep_original_names": keep_original_names},
        )
        add_anonymizer_files(self._core, created.id, files)

        def read() -> Any:
            return self._core.request("tools.anonymize.batches.get", path={"batchId": created.id})

        if not wait:
            return read()
        return wait_until(self._core, read, batch_settled, timeout=timeout)

    def api(
        self,
        method: str,
        path: str,
        *,
        query: Optional[Dict[str, Any]] = None,
        body: Any = None,
    ) -> Any:
        """Any route of the API reference by method and path (``/v1/...``), as ``eigenpal api``.

        The escape hatch speaks the wire as is: ``body`` and the answer are camelCase JSON. A route
        that answers a file that is not JSON gives its ``bytes``.
        """
        return self._core.api(method, path, query=query, body=body)

    def _prepare_run_file_inputs(self, input_dict: Dict[str, Any]) -> Dict[str, Any]:
        """Upload files that would push the multipart run body over the limit."""
        for key, value in input_dict.items():
            if is_unnamed_file(value):
                raise unnamed_file_error(f'The file for input "{key}"')
        if not has_file_input(input_dict):
            return input_dict
        resolved = [
            (key, value, inspect_upload_source(value))
            for key, value in input_dict.items()
            if is_file_input(value)
        ]
        upload = _keys_requiring_pre_upload(
            [(key, source.size) for key, _v, source in resolved], self.multipart_max_bytes
        )
        out = dict(input_dict)
        for key, original, source in resolved:
            if key in upload:
                uploaded = upload_file(self._core, original, purpose="run_input")
                out[key] = {"$fileId": uploaded.id}
            elif source.path is not None:
                out[key] = Path(source.path)
            elif source.content is not None:
                out[key] = {
                    "content": source.content,
                    "filename": source.filename,
                    "mime_type": source.mime_type,
                }
            else:
                out[key] = original
        return out

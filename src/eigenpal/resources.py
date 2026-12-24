"""The custom methods: the generated classes declare them, these subclasses fill them.

Every request is an operation of the table (``core.request(op_id, ...)``),
never a path string.
"""

from __future__ import annotations

from functools import partial
from typing import Any, Dict, Iterator, List, Optional, Sequence

from eigenpal._files import is_file_input, to_upload_tuple
from eigenpal._generated.resources import (
    AnonymizeBatchesResource,
    DatasetsReviewsResource,
    EmailServersResource,
    ExperimentsResource,
    FilesResource,
    RunsResource,
)
from eigenpal._upload_file import send_form_with_file, upload_file
from eigenpal._wait import wait_until
from eigenpal.errors import EigenPalError, EigenPalNotFoundError

RUN_FINAL = frozenset({"succeeded", "failed", "cancelled", "waiting"})
EXPERIMENT_FINAL = frozenset({"succeeded", "failed", "cancelled"})
REVIEW_FINAL = frozenset({"closed", "cancelled"})


def run_settled(run: Any) -> bool:
    return getattr(run, "state", None) in RUN_FINAL


class Runs(RunsResource):
    def logs(
        self,
        run: str,
        *,
        cursor: Optional[str] = None,
        follow: bool = False,
        poll_seconds: float = 2.0,
    ) -> Iterator[Any]:
        """The run's events, oldest first, every page. With ``follow``, until the run is final."""
        while True:
            page = self._core.request(
                "runs.events.list", path={"id": run}, query={"cursor": cursor}
            )
            yield from page.data
            more = page.next_cursor
            cursor = more or cursor
            if more and page.data:
                continue
            if not follow:
                return
            current = self._core.request("runs.get", path={"id": run})
            if run_settled(current):
                rest = self._core.request(
                    "runs.events.list", path={"id": run}, query={"cursor": cursor}
                )
                yield from rest.data
                return
            self._core.sleep(poll_seconds)

    def download(self, run: str, *, paths: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
        """The files of a run (all, or these artifact paths) as ``{"path", "content"}``."""
        listed = self._core.request("runs.artifacts.list", path={"id": run})
        artifacts = listed.data
        if paths:
            artifacts = [
                a
                for a in artifacts
                if any(a.path == p or a.path.startswith(f"{p}/") for p in paths)
            ]
        return [
            {
                "path": a.path,
                "content": self._core.request(
                    "runs.artifacts.get", path={"id": run, "path": a.path}, binary=True
                ),
            }
            for a in artifacts
        ]


class Experiments(ExperimentsResource):
    def _automation(self, experiment: str) -> str:
        ref = self._core.request("experiments.resolve", path={"experimentId": experiment})
        return str(ref.automation_id)

    def get(self, experiment: str, *, wait: bool = False, timeout: Optional[float] = None) -> Any:
        """An experiment with its runs and scores. With ``wait=True``, polls until final."""
        automation = self._automation(experiment)

        def read() -> Any:
            return self._core.request(
                "automations.experiments.get",
                path={"id": automation, "experimentId": experiment},
            )

        if not wait:
            return read()
        return wait_until(
            self._core, read, lambda e: e.state in EXPERIMENT_FINAL, timeout=timeout
        )

    def cancel(self, experiment: str) -> Any:
        """Stop an experiment's runs that have not finished."""
        automation = self._automation(experiment)
        return self._core.request(
            "automations.experiments.cancel",
            path={"id": automation, "experimentId": experiment},
        )


class DatasetsReviews(DatasetsReviewsResource):
    def _automation(self, review: str) -> str:
        cursor: Optional[str] = None
        while True:
            page = self._core.request(
                "datasetReviewRequests.list",
                query={"limit": 100, "cursor": cursor, "project": self._core.project},
            )
            for row in page.data:
                if row.id == review:
                    return str(row.automation_id)
            cursor = page.next_cursor
            if not cursor:
                raise EigenPalNotFoundError(
                    {"code": "not_found", "message": f"No dataset review {review}.", "issues": []}
                )

    def _read(self, automation: str, review: str) -> Any:
        return self._core.request(
            "automations.datasetReviewRequests.get",
            path={"id": automation, "reviewId": review},
        )

    def get(self, review: str, *, wait: bool = False, timeout: Optional[float] = None) -> Any:
        """A dataset review: progress, decisions, notes. With ``wait=True``, until closed."""
        automation = self._automation(review)
        if not wait:
            return self._read(automation, review)
        return wait_until(
            self._core,
            lambda: self._read(automation, review),
            lambda r: r.status in REVIEW_FINAL,
            timeout=timeout,
        )

    def comment(self, review: str, example: str, *, text: str, field: Optional[str] = None) -> Any:
        """Comment on one example of a review (optionally on one field)."""
        automation = self._automation(review)
        detail = self._read(automation, review)
        item = next(
            (i for i in detail.items if example in (i.example_name, i.id)),
            None,
        )
        if item is None:
            raise EigenPalError(f"Example {example} is not in review {review}.", status=0)
        return self._core.request(
            "automations.datasetReviewRequests.updateItem",
            path={"id": automation, "reviewId": review, "itemId": item.id},
            body={"action": "comment", "comment": text, "field_path": field},
        )

    def close(self, review: str) -> Any:
        """Close a review; open decisions stay as they are."""
        automation = self._automation(review)
        return self._core.request(
            "automations.datasetReviewRequests.update",
            path={"id": automation, "reviewId": review},
            body={"status": "closed"},
        )


class EmailServers(EmailServersResource):
    def set(self, name: str, **config: Any) -> Any:
        """Create the server of this name, or update it (secrets are write-only).

        ``config`` takes the fields of the server in Python names (``from_email=...``).
        """
        cursor: Optional[str] = None
        while True:
            page = self._core.request("emailServers.list", query={"limit": 100, "cursor": cursor})
            for server in page.data:
                if server.name == name:
                    return self._core.request(
                        "emailServers.update", path={"id": server.id}, body=config
                    )
            cursor = page.next_cursor
            if not cursor:
                break
        return self._core.request("emailServers.create", body={**config, "name": name})


class Files(FilesResource):
    def upload(
        self,
        file: Any,
        *,
        idempotency_key: Optional[str] = None,
        purpose: Optional[str] = None,
    ) -> Any:
        """Upload a file once; pass ``{"$fileId": file.id}`` as a run input to many runs."""
        return upload_file(self._core, file, idempotency_key=idempotency_key, purpose=purpose)


#: Largest document the anonymizer takes.
ANONYMIZER_MAX_BYTES = 25 * 1024 * 1024

#: Document states that end an anonymizer wait.
ANONYMIZER_SETTLED = frozenset({"ready", "reviewed", "failed"})


def batch_settled(batch: Any) -> bool:
    """Nothing in the batch is queued or anonymizing any more."""
    return all(d.status in ANONYMIZER_SETTLED for d in batch.documents)


def add_anonymizer_files(core: Any, batch: str, files: Any) -> List[Any]:
    """Upload files into a batch, one request each, in order (the order is their position).

    Each file is a ``Path``, an open binary file, ``{"content": bytes, "filename": str}``, or
    ``{"file": <one of those>, "filename": str?, "relative_path": str?}`` to set its name and
    folder in the batch.
    """
    entries = files if isinstance(files, (list, tuple)) else [files]
    added: List[Any] = []
    for entry in entries:
        wrapped = isinstance(entry, dict) and "file" in entry and not is_file_input(entry)
        source = entry["file"] if wrapped else entry
        filename = entry.get("filename") if wrapped else None
        relative_path = entry.get("relative_path") if wrapped else None
        inferred, content, mime_type = to_upload_tuple(source)
        data: Dict[str, str] = {}
        if filename:
            data["filename"] = filename
        if relative_path:
            data["relativePath"] = relative_path
        response = send_form_with_file(
            (filename or inferred, content, mime_type),
            data,
            partial(core.raw, "tools.anonymize.documents.create", path={"batchId": batch}),
            core=core,
            max_bytes=ANONYMIZER_MAX_BYTES,
        )
        added.append(core.decode("tools.anonymize.documents.create", response))
    return added


class AnonymizeBatches(AnonymizeBatchesResource):
    def get(
        self, batch: str, *, wait: bool = False, timeout: Optional[float] = None
    ) -> Any:
        """A batch and its documents. With ``wait``, polls until no document is queued or
        anonymizing (each is then ready, reviewed or failed)."""

        def read() -> Any:
            return self._core.request("tools.anonymize.batches.get", path={"batchId": batch})

        if not wait:
            return read()
        return wait_until(self._core, read, batch_settled, timeout=timeout)

    def add(self, batch: str, files: Any) -> List[Any]:
        """Add files to one of your batches. A refused file (413 ``file_too_large``, 415
        ``unsupported_type``, 409 ``batch_full``) raises; the files before it stay."""
        return add_anonymizer_files(self._core, batch, files)

    def download(
        self,
        batch: str,
        *,
        document: Optional[str] = None,
        include_unreviewed: bool = False,
    ) -> bytes:
        """The anonymized copies of a batch as zip bytes, reviewed ones only unless
        ``include_unreviewed``; or one document's copy with ``document``. Nothing reviewed yet
        raises ``EigenPalConflictError`` (409 ``nothing_to_download``)."""
        if document:
            return self._core.request(
                "tools.anonymize.documents.download",
                path={"batchId": batch, "documentId": document},
                query={"unreviewed": "true"} if include_unreviewed else None,
                binary=True,
            )
        return self._core.request(
            "tools.anonymize.batches.download",
            path={"batchId": batch},
            query={"include": "unreviewed"} if include_unreviewed else None,
            binary=True,
        )


RESOURCE_IMPLS: Dict[str, Any] = {
    "AnonymizeBatchesResource": AnonymizeBatches,
    "RunsResource": Runs,
    "ExperimentsResource": Experiments,
    "DatasetsReviewsResource": DatasetsReviews,
    "EmailServersResource": EmailServers,
    "FilesResource": Files,
}

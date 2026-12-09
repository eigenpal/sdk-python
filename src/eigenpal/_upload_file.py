"""``files.upload``: the upload protocol, every step an operation of the table.

Hand-written; moved from the 0.x ``FilesResource``. Storage PUTs go to the
presigned URLs the server hands out, not to the API.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any, Dict, Optional

import httpx

from eigenpal._files import inspect_upload_source, read_part
from eigenpal._upload import (
    PartUploadHttpError,
    annotate_multipart_complete_failure,
    annotate_presigned_put_complete_failure,
    should_abort_multipart_upload_session,
    storage_upload_timeout,
    upload_presigned_multipart_parts,
)
from eigenpal._upload_chunked import (
    annotate_http_chunked_complete_failure,
    should_abort_http_chunked_upload_session,
    upload_http_chunks,
)
from eigenpal.errors import EigenPalError

if TYPE_CHECKING:
    from eigenpal._core import Core


def upload_file(
    core: "Core",
    file: Any,
    *,
    idempotency_key: Optional[str] = None,
    purpose: Optional[str] = None,
) -> Any:
    """Upload one file (a ``Path``, an open binary file, or ``{content, filename, mime_type}``)."""
    source = inspect_upload_source(file)
    if not source.replayable:
        raise EigenPalError(
            "Cannot resume an upload from a non-seekable stream; pass a path or a seekable file.",
            status=0,
        )
    negotiation = core.request(
        "files.uploads.create",
        body={
            "filename": source.filename,
            "content_type": source.mime_type,
            "size": source.size,
            "idempotency_key": idempotency_key or str(uuid.uuid4()),
            "purpose": purpose,
        },
    )
    upload_id = getattr(negotiation, "upload_id", None)

    def abort() -> None:
        try:
            core.request("files.uploads.abort", path={"uploadId": upload_id})
        except Exception:
            pass

    def complete() -> Any:
        return core.request("files.uploads.complete", path={"uploadId": upload_id}, body={})

    transport = negotiation.transport
    if transport == "multipart":
        content = read_part(source, 0, source.size) if source.content is None else source.content
        data: Dict[str, Any] = {"purpose": purpose} if purpose else {}
        response = core.raw(
            "files.create",
            files={"file": (source.filename, content, source.mime_type)},
            data=data or None,
        )
        return core.decode("files.create", response)

    if transport == "presigned_multipart":
        parts_ready = False

        def list_parts() -> list[dict[str, Any]]:
            listed = core.request("files.uploads.parts.list", path={"uploadId": upload_id})
            return [part.to_dict() for part in listed.parts or []]

        def presign_part(part_number: int) -> dict[str, Any]:
            return core.request(
                "files.uploads.parts.presign",
                path={"uploadId": upload_id},
                body={"part_number": part_number},
            ).to_dict()

        def put_part(url: str, headers: dict[str, str], start: int, length: int) -> None:
            response = httpx.put(
                url,
                content=read_part(source, start, length),
                headers=headers,
                timeout=storage_upload_timeout(core.timeout),
            )
            if response.status_code >= 400:
                raise PartUploadHttpError(response.status_code)

        try:
            upload_presigned_multipart_parts(
                part_count=int(negotiation.part_count),
                part_size_bytes=int(negotiation.part_size_bytes),
                total_size=source.size,
                list_parts=list_parts,
                presign_part=presign_part,
                put_part=put_part,
            )
            parts_ready = True
            return complete()
        except BaseException as error:
            if should_abort_multipart_upload_session(parts_ready=parts_ready):
                abort()
                raise
            if isinstance(error, Exception):
                annotate_multipart_complete_failure(upload_id, error)
            raise

    if transport == "http_chunked":
        chunks_ready = False

        def put_chunk(chunk_index: int, start: int, length: int) -> None:
            core.raw(
                "files.uploads.chunks.put",
                path={"uploadId": upload_id, "chunkIndex": str(chunk_index)},
                content=read_part(source, start, length),
                headers={"Content-Type": "application/octet-stream"},
            )

        try:
            upload_http_chunks(
                chunk_count=int(negotiation.chunk_count),
                chunk_size_bytes=int(negotiation.chunk_size_bytes),
                total_size=source.size,
                put_chunk=put_chunk,
            )
            chunks_ready = True
            return complete()
        except BaseException as error:
            if should_abort_http_chunked_upload_session(chunks_ready=chunks_ready):
                abort()
                raise
            if isinstance(error, Exception):
                annotate_http_chunked_complete_failure(upload_id, error)
            raise

    # presigned_put: one PUT to storage, then complete.
    headers = {
        name: value
        for name, value in (negotiation.headers or {}).items()
        if source.path is not None or name.lower() != "content-length"
    }
    try:
        if source.path is not None:
            with open(source.path, "rb") as handle:
                response = httpx.put(
                    negotiation.url,
                    content=handle,
                    headers=headers,
                    timeout=storage_upload_timeout(core.timeout),
                )
        else:
            response = httpx.put(
                negotiation.url,
                content=source.content
                if source.content is not None
                else read_part(source, 0, source.size),
                headers=headers,
                timeout=storage_upload_timeout(core.timeout),
            )
        response.raise_for_status()
    except (httpx.HTTPError, httpx.TransportError):
        abort()
        raise
    try:
        return complete()
    except Exception as error:
        annotate_presigned_put_complete_failure(upload_id, error)
        raise

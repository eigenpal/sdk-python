"""``files.upload``: the upload protocol, every step an operation of the table.

Hand-written; moved from the 0.x ``FilesResource``. Storage PUTs go to the
presigned URLs the server hands out, not to the API.
"""

from __future__ import annotations

import re
import uuid
from typing import TYPE_CHECKING, Any, Callable, Dict, Optional, Tuple

import httpx

from eigenpal._core import STORAGE_REQUEST
from eigenpal._files import (
    UploadSource,
    inspect_upload_source,
    is_unnamed_file,
    read_part,
    unnamed_file_error,
)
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

# Default to Vercel's ~4.5 MiB function body limit.
DEFAULT_MULTIPART_MAX_BYTES = int(4.5 * 1024 * 1024)
MULTIPART_ENVELOPE_HEADROOM_BYTES = 256 * 1024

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
    if is_unnamed_file(file):
        raise unnamed_file_error("The file")
    source = inspect_upload_source(file)
    if not source.replayable:
        raise EigenPalError(
            "Cannot resume an upload from a non-seekable stream; pass a path or a seekable file.",
            status=0,
        )

    def complete(upload_id: str) -> Any:
        return core.request("files.uploads.complete", path={"uploadId": upload_id}, body={})

    def send_in_request() -> Any:
        content = read_part(source, 0, source.size) if source.content is None else source.content
        data: Dict[str, Any] = {"purpose": purpose} if purpose else {}
        response = core.raw(
            "files.create",
            files={"file": (source.filename, content, source.mime_type)},
            data=data or None,
        )
        return core.decode("files.create", response)

    return _send_source(
        core,
        source,
        idempotency_key=idempotency_key,
        purpose=purpose,
        stored=complete,
        fits=send_in_request,
    )


def send_form_with_file(
    file: Tuple[str, bytes, str],
    fields: Dict[str, str],
    send: Callable[..., Any],
    *,
    core: "Core",
    max_bytes: int,
) -> Any:
    """Send a form with one file to a route that takes it as ``file`` or as ``uploadId``.

    The second is for a file that does not fit in one request to this server (EigenPal Cloud takes
    4.5 MB): an upload session that is sent but not completed. The server says which: a server
    without a request limit, and one that does not know ``uploadId`` here, get the file in the
    request. ``send`` takes ``files`` and ``data`` as :meth:`Core.raw` does.
    """
    filename, content, _mime_type = file

    def in_request() -> Any:
        return send(files={"file": file}, data=fields or None)

    budget = DEFAULT_MULTIPART_MAX_BYTES - MULTIPART_ENVELOPE_HEADROOM_BYTES
    # Over the route's own limit there is nothing to gain from an upload.
    if len(content) <= budget or len(content) > max_bytes:
        return in_request()
    upload_id = _upload_temporary_file(core, file)
    if upload_id is None:
        return in_request()
    # Parts without a filename: a multipart form without a file.
    form = {**fields, "uploadId": upload_id, "filename": filename}
    try:
        return send(files={name: (None, value) for name, value in form.items()})
    except BaseException as error:
        _abort_upload(core, upload_id)
        # What servers up to 1.2 answer: they do not know ``uploadId`` on this route.
        if not (
            isinstance(error, EigenPalError)
            and error.status == 400
            and "Missing file" in str(error)
        ):
            raise
    return in_request()


#: Document types the upload route knows by their extension.
_KNOWN_EXTENSIONS = frozenset(
    "pdf docx pptx xlsx txt csv tsv md markdown json html htm xml yaml yml eml".split()
)
#: Text files it does not know: they are uploaded as ``text/plain``.
_PLAIN_TEXT_EXTENSIONS = frozenset({"text", "log", "jsonl", "ndjson"})
_TEXT_TYPE = re.compile(r"(text/|application/(xml|yaml|x-ndjson)\b)", re.IGNORECASE)


def _upload_temporary_file(core: "Core", file: Tuple[str, bytes, str]) -> Optional[str]:
    """Send a file to storage without completing the session, so it never becomes a file of the
    organization, and answer its ``uploadId``; None when the server takes the file in one request.
    The session does not get the file's name, only its type."""
    filename, content, mime_type = file
    match = re.search(r"\.([a-z0-9]+)$", filename, re.IGNORECASE)
    extension = match.group(1).lower() if match else ""
    session_name = "document"
    if extension in _KNOWN_EXTENSIONS:
        session_name = f"document.{extension}"
    elif extension in _PLAIN_TEXT_EXTENSIONS or _TEXT_TYPE.match(mime_type):
        session_name, mime_type = "document.txt", "text/plain"
    source = UploadSource(
        filename=session_name,
        mime_type=mime_type,
        size=len(content),
        replayable=True,
        content=content,
    )
    return _send_source(
        core, source, stored=lambda upload_id: upload_id, fits=lambda: None
    )


def _abort_upload(core: "Core", upload_id: Optional[str]) -> None:
    try:
        core.request("files.uploads.abort", path={"uploadId": upload_id})
    except Exception:
        pass


def _put_to_storage(
    core: "Core", url: str, headers: Dict[str, str], content: Any
) -> httpx.Response:
    """PUT to a presigned URL over the client's own connection (proxy, certificates, transport),
    but not as an API request: the client's API key, default headers, cookies, auth and event hooks
    stay out."""
    timeout = storage_upload_timeout(core.timeout)
    extensions = {"timeout": timeout.as_dict(), STORAGE_REQUEST: True}
    request = httpx.Request("PUT", url, headers=headers, content=content, extensions=extensions)
    return core.http.send(request, auth=None, follow_redirects=False)


def _send_source(
    core: "Core",
    source: UploadSource,
    *,
    stored: Callable[[str], Any],
    fits: Callable[[], Any],
    idempotency_key: Optional[str] = None,
    purpose: Optional[str] = None,
) -> Any:
    """Send the bytes the way the server says. ``stored`` ends a session whose bytes are in
    storage; ``fits`` sends a file the server takes in one request."""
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
        _abort_upload(core, upload_id)

    def complete() -> Any:
        return stored(upload_id)

    transport = negotiation.transport
    if transport == "multipart":
        return fits()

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
            response = _put_to_storage(core, url, headers, read_part(source, start, length))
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
                response = _put_to_storage(core, negotiation.url, headers, handle)
        else:
            content = (
                source.content
                if source.content is not None
                else read_part(source, 0, source.size)
            )
            response = _put_to_storage(core, negotiation.url, headers, content)
        response.raise_for_status()
    except (httpx.HTTPError, httpx.TransportError):
        abort()
        raise
    try:
        return complete()
    except Exception as error:
        annotate_presigned_put_complete_failure(upload_id, error)
        raise

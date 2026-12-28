"""Tests for multipart file uploads — exercises the ``-F``-style path the
SDK takes whenever ``client.run``'s input contains a Path / file-like /
explicit dict descriptor."""

from __future__ import annotations

import io
import json
import tempfile
from io import BytesIO
from pathlib import Path
from typing import Iterator

import httpx
import pytest
import respx

from eigenpal import EigenPalClient
from eigenpal._upload import (
    expected_part_byte_length,
    part_is_authoritatively_complete,
    should_abort_multipart_upload_session,
    storage_upload_timeout,
)
from eigenpal.errors import (
    EigenPalError,
    EigenPalPayloadTooLargeError,
    EigenPalRateLimitError,
    EigenPalServerError,
)



def run_accepted(**overrides: object) -> dict[str, object]:
    # A settled run, so client.run (which waits by default) answers in one call.
    return {"id": "run_123", "type": "workflow", "finished": True, "state": "succeeded", **overrides}

FIVE_GIB = 5 * 1024 * 1024 * 1024
FIVE_MIB = 5 * 1024 * 1024


def test_five_gib_part_math_does_not_need_a_buffer() -> None:
    assert expected_part_byte_length(FIVE_GIB, FIVE_MIB, 1, 1024) == FIVE_MIB
    assert expected_part_byte_length(FIVE_GIB, FIVE_MIB, 1024, 1024) == FIVE_MIB
    assert should_abort_multipart_upload_session(parts_ready=False) is True
    assert should_abort_multipart_upload_session(parts_ready=True) is False


def test_missing_list_parts_size_is_incomplete() -> None:
    assert (
        part_is_authoritatively_complete([{"part_number": 1, "etag": '"e1"'}], 1, 4)
        is False
    )
    assert (
        part_is_authoritatively_complete(
            [{"part_number": 1, "size": 4, "etag": '"e1"'}], 1, 4
        )
        is True
    )


def test_storage_and_api_timeout_policies_differ(client: EigenPalClient) -> None:
    api = client._core.http.timeout
    storage = storage_upload_timeout(client._core.timeout)
    assert api.read == client._core.timeout
    assert api.write == client._core.timeout
    assert storage.connect == client._core.timeout
    assert storage.read is None
    assert storage.write is None
    assert storage.write != api.write
    assert storage.read != api.read


@pytest.fixture
def client() -> EigenPalClient:
    return EigenPalClient(api_key="eg_test_key", base_url="http://localhost:3000")


@respx.mock
def test_file_download_follows_signed_storage_redirect(client: EigenPalClient) -> None:
    respx.get("http://localhost:3000/v1/files/file_123/content").mock(
        return_value=httpx.Response(
            302,
            headers={"Location": "https://storage.example/files/file_123?sig=secret"},
        )
    )
    storage = respx.get("https://storage.example/files/file_123?sig=secret").mock(
        return_value=httpx.Response(200, content=b"large-file-bytes")
    )

    assert client.files.download("file_123") == b"large-file-bytes"
    assert storage.called
    assert "authorization" not in storage.calls.last.request.headers


def test_a_download_redirected_to_storage_carries_nothing_of_the_client() -> None:
    """The caller's headers may hold a token of a gateway; storage is not behind it."""
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        locations = {
            "/v1/files/file_1/content": "/v1/moved",
            # Another port of the same host is another server.
            "/v1/moved": "http://localhost:9000/file_1?signature=s",
            "/file_1": "https://region.storage.example/file_1?signature=s",
        }
        if request.url.host == "region.storage.example":
            return httpx.Response(200, content=b"bytes")
        cookie = {"Set-Cookie": "session=s"}
        location = {"Location": locations[request.url.path]}
        return httpx.Response(302, headers={**location, **cookie})

    def add_token(request: httpx.Request) -> None:
        request.headers["X-Gateway-Token"] = "of-a-hook"

    client = EigenPalClient(
        api_key="test-key",
        base_url="http://localhost:3000",
        default_headers={"X-Team": "finance"},
        httpx_args={
            "transport": httpx.MockTransport(handler),
            "cookies": {"gateway": "s"},
            "event_hooks": {"request": [add_token]},
        },
    )

    assert client.files.download("file_1") == b"bytes"
    api, storage = sent[:2], sent[2:]
    for request in api:
        assert request.headers["authorization"] == "Bearer test-key"
        assert request.headers["x-team"] == "finance"
        assert request.headers["x-gateway-token"] == "of-a-hook"
    assert [str(request.url) for request in storage] == [
        "http://localhost:9000/file_1?signature=s",
        "https://region.storage.example/file_1?signature=s",
    ]
    for request in storage:
        assert set(request.headers) <= {"host", "user-agent"}


class GatewayAuth(httpx.Auth):
    """Swaps the API key for a header of its own, as some gateways want it."""

    def auth_flow(self, request: httpx.Request) -> Iterator[httpx.Request]:
        request.headers.pop("authorization", None)
        request.headers["X-Gateway"] = "s"
        yield request


@pytest.mark.parametrize("redirects, follows", [(0, True), (2, True), (3, False)])
def test_a_download_follows_as_many_redirects_as_the_client_allows(
    redirects: int, follows: bool
) -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if len(sent) > redirects:
            return httpx.Response(200, content=b"bytes")
        return httpx.Response(302, headers={"Location": f"/v1/moved/{len(sent)}"})

    client = EigenPalClient(
        api_key="test-key",
        base_url="http://localhost:3000",
        max_retries=0,
        httpx_args={
            "transport": httpx.MockTransport(handler),
            "auth": GatewayAuth(),
            "max_redirects": 2,
        },
    )
    if follows:
        assert client.files.download("file_1") == b"bytes"
    else:
        with pytest.raises(httpx.TooManyRedirects):
            client.files.download("file_1")
    # The same host is the API, whatever the requests authenticate with.
    assert all(request.headers["x-gateway"] == "s" for request in sent)


@respx.mock
def test_an_html_file_downloads_and_a_page_of_another_host_does_not(client: EigenPalClient) -> None:
    route = respx.get("http://localhost:3000/v1/files/file_page/content")
    page = {"content-type": "text/html", "content-disposition": 'attachment; filename="page.html"'}
    route.mock(return_value=httpx.Response(200, headers=page, content=b"<html>stored</html>"))
    assert client.files.download("file_page") == b"<html>stored</html>"

    route.mock(return_value=httpx.Response(200, html="<html>wrong host</html>"))
    with pytest.raises(EigenPalError, match="Set `base_url`"):
        client.files.download("file_page")


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (413, EigenPalPayloadTooLargeError),
        (429, EigenPalRateLimitError),
        (502, EigenPalServerError),
    ],
)
@respx.mock
def test_an_html_error_page_of_a_gateway_keeps_its_error_class(
    status: int, expected: type[EigenPalError]
) -> None:
    client = EigenPalClient(api_key="eg_test_key", base_url="http://localhost:3000", max_retries=0)
    respx.get("http://localhost:3000/v1/runs/exec_1").mock(
        return_value=httpx.Response(status, headers={"retry-after": "7"}, html="<html>gateway</html>")
    )
    with pytest.raises(expected) as caught:
        client.runs.get("exec_1")
    assert caught.value.status == status
    if isinstance(caught.value, EigenPalRateLimitError):
        assert caught.value.retry_after == 7


@respx.mock
def test_path_input_uploads_as_multipart(
    tmp_path: Path, client: EigenPalClient
) -> None:
    pdf = tmp_path / "contract.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake content")

    route = respx.post("http://localhost:3000/v1/runs").mock(
        return_value=httpx.Response(202, json=run_accepted(id="exec_abc"))
    )

    result = client.run(
        "invoice",
        input={"contract_document": pdf, "language": "en"},
    )

    assert result.id == "exec_abc"
    request = route.calls.last.request
    content_type = request.headers["content-type"]
    assert content_type.startswith("multipart/form-data; boundary=")

    body = request.content.decode("utf-8", errors="replace")
    assert 'name="files.contract_document"' in body
    assert 'filename="contract.pdf"' in body
    # Scalar input rides in the canonical input JSON part; target is a top-level form field
    assert 'name="input"' in body
    assert 'name="automation"' in body
    assert 'name="target"' not in body
    assert "invoice" in body
    assert '"language": "en"' in body or '"language":"en"' in body


@respx.mock
def test_explicit_descriptor_with_raw_bytes(client: EigenPalClient) -> None:
    route = respx.post("http://localhost:3000/v1/runs").mock(
        return_value=httpx.Response(202, json=run_accepted(id="exec_abc"))
    )

    client.run(
        "invoice",
        input={
            "contract": {
                "content": b"%PDF",
                "filename": "contract.pdf",
                "mime_type": "application/pdf",
            },
        },
    )

    body = route.calls.last.request.content.decode("utf-8", errors="replace")
    assert 'filename="contract.pdf"' in body
    assert "application/pdf" in body


@respx.mock
def test_file_like_object_uploads(tmp_path: Path, client: EigenPalClient) -> None:
    fpath = tmp_path / "policy.txt"
    fpath.write_bytes(b"hello world")

    route = respx.post("http://localhost:3000/v1/runs").mock(
        return_value=httpx.Response(202, json=run_accepted(id="exec_abc"))
    )

    with fpath.open("rb") as f:
        client.run("invoice", input={"policy": f})

    body = route.calls.last.request.content.decode("utf-8", errors="replace")
    assert 'name="files.policy"' in body
    assert 'filename="policy.txt"' in body


@respx.mock
def test_no_files_uses_json(client: EigenPalClient) -> None:
    route = respx.post("http://localhost:3000/v1/runs").mock(
        return_value=httpx.Response(202, json=run_accepted(id="exec_abc"))
    )

    client.run("invoice", input={"language": "en"})

    request = route.calls.last.request
    assert request.headers["content-type"] == "application/json"
    assert json.loads(request.content) == {
        "automation": "invoice",
        "wait": 30,
        "input": {"language": "en"},
    }


@respx.mock
def test_run_address_goes_in_the_body(client: EigenPalClient) -> None:
    route = respx.post("http://localhost:3000/v1/runs").mock(
        return_value=httpx.Response(201, json=run_accepted(id="exec_abc"))
    )

    client.run("finance/invoice@^1.4", wait=False)

    request = route.calls.last.request
    assert request.url.query == b""
    assert json.loads(request.content) == {
        "project": "finance",
        "automation": "invoice",
        "version": "^1.4",
        "input": {},
    }


@respx.mock
def test_files_upload_uses_required_file_part(client: EigenPalClient) -> None:
    respx.post("http://localhost:3000/v1/files/uploads").mock(
        return_value=httpx.Response(
            200,
            json={
                "transport": "multipart",
                "url": "/api/v1/files",
                "maxFileSizeBytes": 100 * 1024 * 1024,
            },
        )
    )
    route = respx.post("http://localhost:3000/v1/files").mock(
        return_value=httpx.Response(
            201, json={"id": "file_123", "filename": "input.txt"}
        )
    )

    result = client.files.upload(
        {"content": b"hello", "filename": "input.txt", "mime_type": "text/plain"}
    )

    assert route.called
    assert result.id == "file_123"
    request = route.calls.last.request
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    body = request.content.decode("utf-8", errors="replace")
    assert 'name="file"' in body
    assert 'filename="input.txt"' in body
    assert "text/plain" in body


@respx.mock
def test_files_upload_uses_storage_direct_transport_without_api_auth(
    client: EigenPalClient,
) -> None:
    respx.post("http://localhost:3000/v1/files/uploads").mock(
        return_value=httpx.Response(
            200,
            json={
                "transport": "presigned_put",
                "uploadId": "fup_1",
                "fileId": "file_1",
                "url": "https://storage.example/pending",
                "headers": {
                    "Content-Type": "text/plain",
                    "Content-Length": "5",
                    "x-amz-meta-upload-id": "fup_1",
                },
                "expiresAt": "2026-08-04T10:00:00.000Z",
                "maxFileSizeBytes": 100 * 1024 * 1024,
            },
        )
    )
    storage = respx.put("https://storage.example/pending").mock(
        return_value=httpx.Response(200)
    )
    respx.post("http://localhost:3000/v1/files/uploads/fup_1/complete").mock(
        return_value=httpx.Response(
            200,
            json={"id": "file_1", "filename": "input.txt"},
        )
    )

    result = client.files.upload(
        {"content": b"hello", "filename": "input.txt", "mime_type": "text/plain"}
    )

    assert result.id == "file_1"
    assert storage.calls.last.request.headers.get("authorization") is None
    assert storage.calls.last.request.headers["content-type"] == "text/plain"


@pytest.mark.parametrize("transport", ["presigned_put", "presigned_multipart"])
@pytest.mark.parametrize("from_path", [True, False])
def test_large_uploads_use_the_connection_settings_of_the_client(
    transport: str, from_path: bool, tmp_path: Path
) -> None:
    """A proxy, own certificates or a transport in ``httpx_args`` hold for storage too, and
    nothing that belongs to the API goes there."""
    to_storage: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        request.read()
        if request.url.host == "storage.example":
            to_storage.append(request)
            return httpx.Response(200)
        path = request.url.path
        if path == "/v1/files/uploads":
            session = {
                "transport": transport,
                "uploadId": "fup_1",
                "fileId": "file_1",
                "url": "https://storage.example/pending?signature=s",
                "headers": {"Content-Type": "text/plain"},
                "partSizeBytes": 5,
                "partCount": 1,
            }
            return httpx.Response(200, json=session)
        if path.endswith("/parts") and request.method == "GET":
            parts = [{"partNumber": 1, "etag": "e", "size": 5}] if to_storage else []
            return httpx.Response(200, json={"parts": parts})
        if path.endswith("/parts"):
            part = {"url": "https://storage.example/pending?signature=s", "headers": {}}
            return httpx.Response(200, json={**part, "partSizeBytes": 5})
        return httpx.Response(200, json={"id": "file_1", "filename": "input.txt"})

    hooked: list[str] = []

    def add_token(request: httpx.Request) -> None:
        request.headers["Authorization"] = "Bearer of-a-gateway"
        hooked.append(f"request {request.url.host}")

    client = EigenPalClient(
        api_key="test-key",
        base_url="http://localhost:3000",
        default_headers={"X-Team": "finance"},
        httpx_args={
            "transport": httpx.MockTransport(handler),
            "params": {"team": "finance"},
            "cookies": {"session": "s"},
            "auth": ("user", "word"),
            "event_hooks": {
                "request": [add_token],
                "response": [lambda response: hooked.append(f"response {response.url.host}")],
            },
        },
    )
    path = tmp_path / "input.txt"
    path.write_bytes(b"hello")
    file = path if from_path else {"content": b"hello", "filename": "input.txt"}

    assert client.files.upload(file).id == "file_1"
    (put,) = to_storage
    assert (put.method, put.content) == ("PUT", b"hello")
    assert str(put.url) == "https://storage.example/pending?signature=s"
    assert put.headers["content-length"] == "5"
    assert not {"authorization", "cookie", "x-team", "x-eigenpal-sdk"} & set(put.headers)
    # The caller's hooks run for the API only.
    assert set(hooked) == {"request localhost", "response localhost"}


@respx.mock
def test_files_delete_accepts_empty_204(client: EigenPalClient) -> None:
    route = respx.delete("http://localhost:3000/v1/files/file_123").mock(
        return_value=httpx.Response(204)
    )

    result = client.files.delete("file_123")

    assert route.called
    assert result is None


@respx.mock
def test_files_upload_sends_idempotency_key(client: EigenPalClient) -> None:
    create = respx.post("http://localhost:3000/v1/files/uploads").mock(
        return_value=httpx.Response(
            200,
            json={
                "transport": "multipart",
                "url": "/api/v1/files",
                "maxFileSizeBytes": 100 * 1024 * 1024,
            },
        )
    )
    respx.post("http://localhost:3000/v1/files").mock(
        return_value=httpx.Response(
            201, json={"id": "file_123", "filename": "input.txt"}
        )
    )

    client.files.upload(
        {"content": b"hello", "filename": "input.txt", "mime_type": "text/plain"},
        idempotency_key="idem_fixed_py",
    )

    body = json.loads(create.calls.last.request.content)
    assert body == {
        "filename": "input.txt",
        "contentType": "text/plain",
        "size": 5,
        "idempotencyKey": "idem_fixed_py",
    }


@respx.mock
def test_large_run_file_inputs_preupload_via_files(client: EigenPalClient) -> None:
    large = b"x" * (5 * 1024 * 1024)
    respx.post("http://localhost:3000/v1/files/uploads").mock(
        return_value=httpx.Response(
            200,
            json={
                "transport": "multipart",
                "url": "/api/v1/files",
                "maxFileSizeBytes": 100 * 1024 * 1024,
            },
        )
    )
    respx.post("http://localhost:3000/v1/files").mock(
        return_value=httpx.Response(
            201, json={"id": "file_large", "filename": "big.bin"}
        )
    )
    run_route = respx.post("http://localhost:3000/v1/runs").mock(
        return_value=httpx.Response(202, json=run_accepted(id="exec_abc"))
    )

    client.run(
        "invoice",
        input={
            "document": {
                "content": large,
                "filename": "big.bin",
                "mime_type": "application/octet-stream",
            },
            "language": "en",
        },
    )

    request = run_route.calls.last.request
    assert request.headers["content-type"] == "application/json"
    assert json.loads(request.content) == {
        "automation": "invoice",
        "wait": 30,
        "input": {
            "document": {"$fileId": "file_large"},
            "language": "en",
        },
    }
    create_call = next(
        call
        for call in respx.calls
        if str(call.request.url).endswith("/v1/files/uploads")
    )
    assert json.loads(create_call.request.content)["purpose"] == "run_input"


@respx.mock
def test_null_multipart_max_keeps_large_run_file_on_multipart() -> None:
    client = EigenPalClient(
        api_key="eg_test_key",
        base_url="http://localhost:3000",
        multipart_max_bytes=None,
    )
    run_route = respx.post("http://localhost:3000/v1/runs").mock(
        return_value=httpx.Response(202, json=run_accepted(id="exec_multipart"))
    )
    try:
        client.run(
            "invoice",
            input={
                "document": {
                    "content": b"x" * (5 * 1024 * 1024),
                    "filename": "big.bin",
                    "mime_type": "application/octet-stream",
                }
            },
        )
    finally:
        client.close()

    assert run_route.called
    assert run_route.calls.last.request.headers["content-type"].startswith("multipart/form-data")
    assert not any(str(call.request.url).endswith("/v1/files/uploads") for call in respx.calls)


@respx.mock
def test_explicit_files_upload_omits_purpose(client: EigenPalClient) -> None:
    create_route = respx.post("http://localhost:3000/v1/files/uploads").mock(
        return_value=httpx.Response(
            200,
            json={
                "transport": "multipart",
                "url": "/api/v1/files",
                "maxFileSizeBytes": 100 * 1024 * 1024,
            },
        )
    )
    respx.post("http://localhost:3000/v1/files").mock(
        return_value=httpx.Response(
            201, json={"id": "file_keep", "filename": "input.txt", "purpose": None}
        )
    )

    client.files.upload({"content": b"hello", "filename": "input.txt", "mime_type": "text/plain"})
    body = json.loads(create_route.calls.last.request.content)
    assert "purpose" not in body


@respx.mock
def test_two_mid_size_files_preupload_enough_for_aggregate_budget(
    client: EigenPalClient,
) -> None:
    three_mib = b"x" * (3 * 1024 * 1024)
    respx.post("http://localhost:3000/v1/files/uploads").mock(
        return_value=httpx.Response(
            200,
            json={
                "transport": "multipart",
                "url": "/api/v1/files",
                "maxFileSizeBytes": 100 * 1024 * 1024,
            },
        )
    )
    file_ids = iter(["file_1", "file_2"])

    def files_response(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            201, json={"id": next(file_ids), "filename": "part.bin"}
        )

    files_route = respx.post("http://localhost:3000/v1/files").mock(
        side_effect=files_response
    )
    run_route = respx.post("http://localhost:3000/v1/runs").mock(
        return_value=httpx.Response(202, json=run_accepted(id="exec_abc"))
    )

    client.run(
        "invoice",
        input={
            "primary": {
                "content": three_mib,
                "filename": "primary.bin",
                "mime_type": "application/octet-stream",
            },
            "secondary": {
                "content": three_mib,
                "filename": "secondary.bin",
                "mime_type": "application/octet-stream",
            },
            "language": "en",
        },
    )

    assert files_route.call_count >= 1
    request = run_route.calls.last.request
    content_type = request.headers["content-type"]
    body = request.content.decode("utf-8", errors="replace")
    assert "$fileId" in body or '"$fileId"' in body
    if content_type.startswith("multipart/form-data"):
        assert 'filename="primary.bin"' in body or 'filename="secondary.bin"' in body
    else:
        assert content_type == "application/json"
        parsed = json.loads(request.content)
        assert parsed["input"]["primary"]["$fileId"].startswith("file_")
        assert parsed["input"]["secondary"]["$fileId"].startswith("file_")


@respx.mock
def test_multiple_files_all_present(tmp_path: Path, client: EigenPalClient) -> None:
    a = tmp_path / "a.pdf"
    a.write_bytes(b"a")
    b = tmp_path / "b.pdf"
    b.write_bytes(b"b")

    route = respx.post("http://localhost:3000/v1/runs").mock(
        return_value=httpx.Response(202, json=run_accepted(id="exec_abc"))
    )

    client.run(
        "invoice", input={"primary": a, "secondary": b}
    )

    body = route.calls.last.request.content.decode("utf-8", errors="replace")
    assert 'filename="a.pdf"' in body
    assert 'filename="b.pdf"' in body


class _Stdin(io.BytesIO):
    """``python run.py < invoice.pdf``: seekable, with a name that is not one."""

    name = "<stdin>"


@pytest.mark.parametrize(
    "file",
    [
        b"data",
        bytearray(b"data"),
        BytesIO(b"data"),
        {"content": b"data"},
        {"content": b"data", "filename": ""},
        tempfile.TemporaryFile(),
        _Stdin(b"data"),
    ],
    ids=["bytes", "bytearray", "BytesIO", "no filename", "empty filename", "TemporaryFile", "stdin"],
)
@respx.mock(assert_all_called=False)
def test_a_file_without_a_name_is_refused_before_anything_is_sent(
    respx_mock: respx.MockRouter, client: EigenPalClient, file: object
) -> None:
    anything = respx_mock.route().mock(return_value=httpx.Response(500))
    named = {"content": b"data", "filename": "a.pdf"}
    for call, start in (
        (lambda: client.run("invoice", input={"contract": file}), 'The file for input "contract"'),
        (lambda: client.files.upload(file), "The file"),
        (lambda: client.anonymize([named, file]), "File 2"),
    ):
        with pytest.raises(EigenPalError) as refused:
            call()
        assert str(refused.value) == (
            f"{start} has no name. "
            'Pass {"content": data, "filename": "invoice.pdf"} instead: '
            "the file type is read from the name."
        )
    with pytest.raises(EigenPalError, match="File 1 has no name"):
        client.anonymize({"file": b"data", "filename": "a.pdf"})
    assert not anything.called


@respx.mock
def test_bytes_with_a_filename_upload_under_it(client: EigenPalClient) -> None:
    route = respx.post("http://localhost:3000/v1/runs").mock(
        return_value=httpx.Response(202, json=run_accepted(id="exec_abc"))
    )

    buf = BytesIO(b"data")
    client.run(
        "invoice",
        input={"contract": {"content": buf.getvalue(), "filename": "named.bin"}},
    )

    body = route.calls.last.request.content.decode("utf-8", errors="replace")
    assert 'filename="named.bin"' in body


@respx.mock
def test_files_upload_multipart_from_path_does_not_use_read_bytes(
    tmp_path: Path, client: EigenPalClient
) -> None:
    blob = tmp_path / "doc.bin"
    blob.write_bytes(b"abcdefghijkl")
    uploaded: set[int] = set()

    respx.post("http://localhost:3000/v1/files/uploads").mock(
        return_value=httpx.Response(
            200,
            json={
                "transport": "presigned_multipart",
                "uploadId": "fup_mpu",
                "fileId": "file_mpu",
                "partSizeBytes": 5,
                "partCount": 3,
                "partsUrl": "/v1/files/uploads/fup_mpu/parts",
                "completeUrl": "/v1/files/uploads/fup_mpu/complete",
                "expiresAt": "2026-08-04T10:00:00.000Z",
                "maxFileSizeBytes": 100 * 1024 * 1024,
            },
        )
    )

    def list_parts(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "parts": [
                    {
                        "partNumber": number,
                        "size": 2 if number == 3 else 5,
                        "etag": f'"e{number}"',
                    }
                    for number in sorted(uploaded)
                ]
            },
        )

    def presign(request: httpx.Request) -> httpx.Response:
        part_number = request.read() if False else json.loads(request.content)["partNumber"]
        return httpx.Response(
            200,
            json={
                "url": f"https://storage.example/part-{part_number}",
                "headers": {},
                "partSizeBytes": 2 if part_number == 3 else 5,
            },
        )

    respx.get("http://localhost:3000/v1/files/uploads/fup_mpu/parts").mock(
        side_effect=list_parts
    )
    respx.post("http://localhost:3000/v1/files/uploads/fup_mpu/parts").mock(
        side_effect=presign
    )
    respx.post("http://localhost:3000/v1/files/uploads/fup_mpu/complete").mock(
        return_value=httpx.Response(
            200, json={"id": "file_mpu", "filename": "doc.bin", "size": 12}
        )
    )

    def storage_put(request: httpx.Request) -> httpx.Response:
        part_number = int(str(request.url).rsplit("-", 1)[-1])
        uploaded.add(part_number)
        return httpx.Response(200)

    respx.put(url__startswith="https://storage.example/part-").mock(side_effect=storage_put)

    original = Path.read_bytes

    def banned(self: Path) -> bytes:
        raise AssertionError("Path.read_bytes should not load the whole file")

    Path.read_bytes = banned  # type: ignore[method-assign]
    try:
        result = client.files.upload(blob)
    finally:
        Path.read_bytes = original  # type: ignore[method-assign]

    assert result.id == "file_mpu"
    assert uploaded == {1, 2, 3}


@respx.mock
def test_files_upload_retries_part_with_fresh_url(client: EigenPalClient) -> None:
    uploaded: set[int] = set()
    presigns = {"count": 0}
    respx.post("http://localhost:3000/v1/files/uploads").mock(
        return_value=httpx.Response(
            200,
            json={
                "transport": "presigned_multipart",
                "uploadId": "fup_retry",
                "fileId": "file_retry",
                "partSizeBytes": 4,
                "partCount": 1,
                "partsUrl": "/v1/files/uploads/fup_retry/parts",
                "completeUrl": "/v1/files/uploads/fup_retry/complete",
                "maxFileSizeBytes": 100 * 1024 * 1024,
            },
        )
    )
    respx.get("http://localhost:3000/v1/files/uploads/fup_retry/parts").mock(
        side_effect=lambda request: httpx.Response(
            200,
            json={
                "parts": (
                    [{"part_number": 1, "size": 4, "etag": '"e1"'}] if uploaded else []
                )
            },
        )
    )

    def presign(request: httpx.Request) -> httpx.Response:
        presigns["count"] += 1
        return httpx.Response(
            200,
            json={
                "url": f"https://storage.example/retry-{presigns['count']}",
                "headers": {},
                "partSizeBytes": 4,
            },
        )

    respx.post("http://localhost:3000/v1/files/uploads/fup_retry/parts").mock(
        side_effect=presign
    )
    respx.put("https://storage.example/retry-1").mock(return_value=httpx.Response(503))
    respx.put("https://storage.example/retry-2").mock(
        side_effect=lambda request: (uploaded.add(1) or httpx.Response(200))
    )
    respx.post("http://localhost:3000/v1/files/uploads/fup_retry/complete").mock(
        return_value=httpx.Response(
            200, json={"id": "file_retry", "filename": "note.txt", "size": 4}
        )
    )

    result = client.files.upload(
        {"content": b"note", "filename": "note.txt", "mime_type": "text/plain"}
    )
    assert result.id == "file_retry"
    assert presigns["count"] == 2


@respx.mock
def test_files_upload_aborts_after_unrecoverable_part_failure(
    client: EigenPalClient,
) -> None:
    respx.post("http://localhost:3000/v1/files/uploads").mock(
        return_value=httpx.Response(
            200,
            json={
                "transport": "presigned_multipart",
                "uploadId": "fup_abort",
                "fileId": "file_abort",
                "partSizeBytes": 4,
                "partCount": 1,
                "partsUrl": "/v1/files/uploads/fup_abort/parts",
                "completeUrl": "/v1/files/uploads/fup_abort/complete",
                "maxFileSizeBytes": 100 * 1024 * 1024,
            },
        )
    )
    respx.get("http://localhost:3000/v1/files/uploads/fup_abort/parts").mock(
        return_value=httpx.Response(200, json={"parts": []})
    )
    respx.post("http://localhost:3000/v1/files/uploads/fup_abort/parts").mock(
        return_value=httpx.Response(
            200,
            json={
                "url": "https://storage.example/forbidden",
                "headers": {},
                "partSizeBytes": 4,
            },
        )
    )
    respx.put("https://storage.example/forbidden").mock(return_value=httpx.Response(403))
    abort = respx.delete("http://localhost:3000/v1/files/uploads/fup_abort").mock(
        return_value=httpx.Response(200, json={"aborted": True})
    )

    with pytest.raises(Exception):
        client.files.upload({"content": b"note", "filename": "note.txt"})
    assert abort.called


@respx.mock
def test_files_upload_complete_failure_preserves_session_and_parts(
    client: EigenPalClient,
) -> None:
    uploaded: set[int] = set()
    respx.post("http://localhost:3000/v1/files/uploads").mock(
        return_value=httpx.Response(
            200,
            json={
                "transport": "presigned_multipart",
                "uploadId": "fup_complete_fail",
                "fileId": "file_complete_fail",
                "partSizeBytes": 4,
                "partCount": 1,
                "partsUrl": "/v1/files/uploads/fup_complete_fail/parts",
                "completeUrl": "/v1/files/uploads/fup_complete_fail/complete",
                "maxFileSizeBytes": 100 * 1024 * 1024,
            },
        )
    )
    respx.get("http://localhost:3000/v1/files/uploads/fup_complete_fail/parts").mock(
        side_effect=lambda request: httpx.Response(
            200,
            json={
                "parts": (
                    [{"part_number": 1, "size": 4, "etag": '"e1"'}] if uploaded else []
                )
            },
        )
    )
    respx.post("http://localhost:3000/v1/files/uploads/fup_complete_fail/parts").mock(
        return_value=httpx.Response(
            200,
            json={
                "url": "https://storage.example/part-1",
                "headers": {},
                "partSizeBytes": 4,
            },
        )
    )
    respx.put("https://storage.example/part-1").mock(
        side_effect=lambda request: (uploaded.add(1) or httpx.Response(200))
    )
    respx.post("http://localhost:3000/v1/files/uploads/fup_complete_fail/complete").mock(
        return_value=httpx.Response(
            409,
            json={
                "issues": [
                    {"field": "uploadId", "message": "Upload cannot complete: promoting"}
                ],
                "requestId": "req_complete_fail",
            },
        )
    )
    abort = respx.delete(
        "http://localhost:3000/v1/files/uploads/fup_complete_fail"
    ).mock(return_value=httpx.Response(200, json={"aborted": True}))

    with pytest.raises(
        EigenPalError, match="remain stored for fup_complete_fail.*retry complete"
    ):
        client.files.upload({"content": b"note", "filename": "note.txt"})
    assert not abort.called
    assert uploaded == {1}


@respx.mock
def test_files_upload_reuploads_listed_part_without_size(client: EigenPalClient) -> None:
    uploaded: set[int] = set()
    respx.post("http://localhost:3000/v1/files/uploads").mock(
        return_value=httpx.Response(
            200,
            json={
                "transport": "presigned_multipart",
                "uploadId": "fup_nosize",
                "fileId": "file_nosize",
                "partSizeBytes": 4,
                "partCount": 1,
                "partsUrl": "/v1/files/uploads/fup_nosize/parts",
                "completeUrl": "/v1/files/uploads/fup_nosize/complete",
                "maxFileSizeBytes": 100 * 1024 * 1024,
            },
        )
    )
    respx.get("http://localhost:3000/v1/files/uploads/fup_nosize/parts").mock(
        side_effect=lambda request: httpx.Response(
            200,
            json={
                "parts": (
                    [{"part_number": 1, "size": 4, "etag": '"e1"'}]
                    if uploaded
                    else [{"partNumber": 1, "etag": '"e1"'}]
                )
            },
        )
    )
    respx.post("http://localhost:3000/v1/files/uploads/fup_nosize/parts").mock(
        return_value=httpx.Response(
            200,
            json={
                "url": "https://storage.example/part-1",
                "headers": {},
                "partSizeBytes": 4,
            },
        )
    )
    storage = respx.put("https://storage.example/part-1").mock(
        side_effect=lambda request: (uploaded.add(1) or httpx.Response(200))
    )
    respx.post("http://localhost:3000/v1/files/uploads/fup_nosize/complete").mock(
        return_value=httpx.Response(
            200, json={"id": "file_nosize", "filename": "note.txt", "size": 4}
        )
    )

    result = client.files.upload({"content": b"note", "filename": "note.txt"})
    assert result.id == "file_nosize"
    assert storage.call_count == 1


@respx.mock
def test_files_upload_uses_storage_timeout_not_api_timeout(client: EigenPalClient) -> None:
    captured: list[dict[str, object]] = []
    uploaded: set[int] = set()
    respx.post("http://localhost:3000/v1/files/uploads").mock(
        return_value=httpx.Response(
            200,
            json={
                "transport": "presigned_multipart",
                "uploadId": "fup_timeout",
                "fileId": "file_timeout",
                "partSizeBytes": 4,
                "partCount": 1,
                "partsUrl": "/v1/files/uploads/fup_timeout/parts",
                "completeUrl": "/v1/files/uploads/fup_timeout/complete",
                "maxFileSizeBytes": 100 * 1024 * 1024,
            },
        )
    )
    respx.get("http://localhost:3000/v1/files/uploads/fup_timeout/parts").mock(
        side_effect=lambda request: httpx.Response(
            200,
            json={
                "parts": (
                    [{"part_number": 1, "size": 4, "etag": '"e1"'}] if uploaded else []
                )
            },
        )
    )
    respx.post("http://localhost:3000/v1/files/uploads/fup_timeout/parts").mock(
        return_value=httpx.Response(
            200,
            json={
                "url": "https://storage.example/part-1",
                "headers": {},
                "partSizeBytes": 4,
            },
        )
    )
    respx.put("https://storage.example/part-1").mock(
        side_effect=lambda request: (
            captured.append(request.extensions["timeout"])
            or uploaded.add(1)
            or httpx.Response(200)
        )
    )
    respx.post("http://localhost:3000/v1/files/uploads/fup_timeout/complete").mock(
        return_value=httpx.Response(
            200, json={"id": "file_timeout", "filename": "note.txt", "size": 4}
        )
    )

    client.files.upload({"content": b"note", "filename": "note.txt"})
    assert captured
    for timeout in captured:
        assert timeout["write"] is None
        assert timeout["read"] is None
        assert timeout["connect"] == client._core.timeout
    assert client._core.http.timeout.write == client._core.timeout
    assert client._core.http.timeout.read == client._core.timeout


def test_non_seekable_stream_is_rejected(client: EigenPalClient) -> None:
    class NonSeekable:
        name = "pipe.bin"

        def read(self, n: int = -1) -> bytes:
            return b"x"

        def seekable(self) -> bool:
            return False

    with pytest.raises(EigenPalError, match="non-seekable"):
        client.files.upload(NonSeekable())  # type: ignore[arg-type]


@respx.mock
def test_files_upload_http_chunked_from_path(
    tmp_path: Path, client: EigenPalClient
) -> None:
    blob = tmp_path / "notes.txt"
    blob.write_bytes(b"abcdefghijkl")
    chunk_puts: list[int] = []

    respx.post("http://localhost:3000/v1/files/uploads").mock(
        return_value=httpx.Response(
            200,
            json={
                "transport": "http_chunked",
                "uploadId": "fup_chunk",
                "fileId": "file_chunk",
                "chunkSizeBytes": 5,
                "chunkCount": 3,
                "chunksUrl": "/v1/files/uploads/fup_chunk/chunks",
                "completeUrl": "/v1/files/uploads/fup_chunk/complete",
                "expiresAt": "2026-08-04T10:00:00.000Z",
                "maxFileSizeBytes": 100 * 1024 * 1024,
            },
        )
    )

    def chunk_put(request: httpx.Request) -> httpx.Response:
        chunk_index = int(str(request.url).rsplit("/", 1)[-1])
        chunk_puts.append(chunk_index)
        return httpx.Response(
            200, json={"accepted": True, "chunkIndex": chunk_index, "size": 5}
        )

    respx.put(url__regex=r".*/v1/files/uploads/fup_chunk/chunks/\d+$").mock(
        side_effect=chunk_put
    )
    respx.post("http://localhost:3000/v1/files/uploads/fup_chunk/complete").mock(
        return_value=httpx.Response(
            200, json={"id": "file_chunk", "filename": "notes.txt", "size": 12}
        )
    )

    result = client.files.upload(blob)
    assert result.id == "file_chunk"
    assert chunk_puts == [0, 1, 2]


MIB = 1024 * 1024
DOCUMENTS = "http://localhost:3000/v1/tools/anonymize/batches/anb_1/documents"


def _mock_uploads(transport: str) -> dict[str, respx.Route]:
    """The upload routes of a server that answers ``transport`` for the document."""
    session = {
        "transport": "http_chunked",
        "uploadId": "fup_1",
        "fileId": "file_1",
        "chunkSizeBytes": 4 * MIB,
        "chunkCount": 2,
        "chunksUrl": "/v1/files/uploads/fup_1/chunks",
        "completeUrl": "/v1/files/uploads/fup_1/complete",
        "expiresAt": "2026-08-04T10:00:00.000Z",
        "maxFileSizeBytes": 100 * MIB,
    }
    signed = {
        "transport": "presigned_put",
        "uploadId": "fup_1",
        "fileId": "file_1",
        "method": "PUT",
        "url": "https://storage.example/pending",
        "headers": {"content-type": "application/pdf"},
        "completeUrl": "/v1/files/uploads/fup_1/complete",
        "expiresAt": "2026-08-04T10:00:00.000Z",
        "maxFileSizeBytes": 100 * MIB,
    }
    in_request = {"transport": "multipart", "url": "/v1/files", "maxFileSizeBytes": 100 * MIB}
    base = "http://localhost:3000/v1/files/uploads"
    return {
        "create": respx.post(base).mock(
            return_value=httpx.Response(
                200,
                json={"multipart": in_request, "presigned_put": signed}.get(transport, session),
            )
        ),
        "chunks": respx.put(url__regex=r".*/v1/files/uploads/fup_1/chunks/\d+$").mock(
            side_effect=lambda request: httpx.Response(
                200,
                json={
                    "accepted": True,
                    "chunkIndex": int(str(request.url).rsplit("/", 1)[-1]),
                    "size": 4 * MIB,
                },
            )
        ),
        "delete": respx.delete(f"{base}/fup_1").mock(return_value=httpx.Response(200, json={})),
    }


def _add_document(
    client: EigenPalClient,
    size: int = 8 * MIB,
    filename: str = "Žiadosť.pdf",
    mime_type: str = "application/pdf",
) -> object:
    source = {"content": b"x" * size, "filename": filename, "mime_type": mime_type}
    return client.anonymize_batches.add("anb_1", [{"file": source, "relative_path": "a/b"}])


@respx.mock
def test_anonymizer_large_document_goes_to_storage_first(client: EigenPalClient) -> None:
    uploads = _mock_uploads("http_chunked")
    documents = respx.post(DOCUMENTS).mock(
        return_value=httpx.Response(201, json={"id": "and_1"})
    )
    _add_document(client)
    assert documents.call_count == 1
    body = documents.calls[0].request.content.decode()
    assert "fup_1" in body and "Žiadosť.pdf" in body and "a/b" in body
    assert 'name="file"' not in body
    assert uploads["chunks"].call_count == 2
    # The upload does not get the document's name; it is not completed (no route for it here).
    assert json.loads(uploads["create"].calls[0].request.content)["filename"] == "document.pdf"


@respx.mock
def test_anonymizer_large_document_over_a_signed_url(client: EigenPalClient) -> None:
    _mock_uploads("presigned_put")
    storage = respx.put("https://storage.example/pending").mock(return_value=httpx.Response(200))
    documents = respx.post(DOCUMENTS).mock(
        return_value=httpx.Response(201, json={"id": "and_1"})
    )
    _add_document(client)
    assert storage.call_count == 1
    assert "fup_1" in documents.calls[0].request.content.decode()


@respx.mock
@pytest.mark.parametrize(
    ("filename", "mime_type", "session"),
    [
        ("calendar.ics", "text/calendar", ("document.txt", "text/plain")),
        ("server.log", "application/octet-stream", ("document.txt", "text/plain")),
        ("export", "application/x-ndjson", ("document.txt", "text/plain")),
        ("page.html", "text/html", ("document.html", "text/html")),
        (".pdf", "application/octet-stream", ("document.pdf", "application/octet-stream")),
        ("Zmluva.Jan Novak", "application/pdf", ("document", "application/pdf")),
    ],
)
def test_anonymizer_upload_gets_a_type_the_route_takes(
    client: EigenPalClient, filename: str, mime_type: str, session: tuple[str, str]
) -> None:
    uploads = _mock_uploads("http_chunked")
    documents = respx.post(DOCUMENTS).mock(
        return_value=httpx.Response(201, json={"id": "and_1"})
    )
    _add_document(client, filename=filename, mime_type=mime_type)
    asked = json.loads(uploads["create"].calls[0].request.content)
    assert (asked["filename"], asked["contentType"]) == session
    assert filename in documents.calls[0].request.content.decode()


@respx.mock
@pytest.mark.parametrize(
    ("transport", "size"),
    [("multipart", 8 * MIB), ("http_chunked", MIB), ("http_chunked", 26 * MIB)],
)
def test_anonymizer_document_goes_in_the_request(
    client: EigenPalClient, transport: str, size: int
) -> None:
    uploads = _mock_uploads(transport)
    documents = respx.post(DOCUMENTS).mock(
        return_value=httpx.Response(201, json={"id": "and_1"})
    )
    _add_document(client, size)
    assert documents.call_count == 1
    assert b'name="file"' in documents.calls[0].request.content
    assert uploads["chunks"].call_count == 0


@respx.mock
def test_anonymizer_server_without_upload_id_gets_the_file(client: EigenPalClient) -> None:
    uploads = _mock_uploads("http_chunked")

    def respond(request: httpx.Request) -> httpx.Response:
        if b'name="file"' in request.content:
            return httpx.Response(201, json={"id": "and_1"})
        return httpx.Response(400, json={"code": "bad_request", "message": "Missing file"})

    documents = respx.post(DOCUMENTS).mock(side_effect=respond)
    _add_document(client)
    assert documents.call_count == 2
    assert uploads["delete"].call_count == 1


@respx.mock
def test_anonymizer_refused_document_deletes_the_upload(client: EigenPalClient) -> None:
    uploads = _mock_uploads("http_chunked")
    documents = respx.post(DOCUMENTS).mock(
        return_value=httpx.Response(
            400, json={"code": "bad_request", "message": "The batch is full."}
        )
    )
    with pytest.raises(EigenPalError, match="The batch is full"):
        _add_document(client)
    assert documents.call_count == 1
    assert uploads["delete"].call_count == 1


def test_api_answers_a_file_as_bytes_also_from_storage() -> None:
    answers = {
        "/v1/runs/exec_1/artifacts/output/a.xlsx": httpx.Response(
            302, headers={"location": "https://storage.test/a?signature=s"}
        ),
        "/a": httpx.Response(
            200, content=b"PK\xf7", headers={"content-type": "application/octet-stream"}
        ),
        "/v1/text": httpx.Response(
            200, text="hello", headers={"content-disposition": 'attachment; filename="a.txt"'}
        ),
        "/v1/plain": httpx.Response(200, text="hello"),
        "/v1/json": httpx.Response(200, json={"someKey": 1}),
        "/v1/none": httpx.Response(204),
    }
    client = EigenPalClient(
        api_key="test",
        base_url="https://api.test",
        httpx_args={"transport": httpx.MockTransport(lambda request: answers[request.url.path])},
    )
    assert client.api("GET", "/v1/runs/exec_1/artifacts/output/a.xlsx") == b"PK\xf7"
    assert client.api("GET", "/v1/text") == b"hello"
    assert client.api("GET", "/v1/json") == {"someKey": 1}
    assert client.api("GET", "/v1/plain") == b"hello"
    assert client.api("GET", "/v1/none") is None
    assert client.api("HEAD", "/v1/text") is None


def test_runs_download_takes_a_folder_with_and_without_a_slash() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/artifacts"):
            files = [
                {"path": path, "name": path, "role": path.split("/")[0]}
                for path in ("output/a.txt", "input/b.txt")
            ]
            return httpx.Response(200, json={"data": files})
        return httpx.Response(200, content=b"bytes")

    client = EigenPalClient(
        api_key="test",
        base_url="https://api.test",
        httpx_args={"transport": httpx.MockTransport(answer)},
    )
    for folder in ("output", "output/"):
        files = client.runs.download("exec_1", paths=[folder])
        assert [file["path"] for file in files] == ["output/a.txt"]

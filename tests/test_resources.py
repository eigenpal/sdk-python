"""The custom methods that read before they write, or read more than once."""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
import pytest

from eigenpal import EigenPalClient
from eigenpal.errors import EigenPalConflictError, EigenPalError


def client_answering(
    answer: Callable[[httpx.Request], Any], max_retries: int = 0
) -> Tuple[EigenPalClient, List[httpx.Request]]:
    sent: List[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        result = answer(request)
        return result if isinstance(result, httpx.Response) else httpx.Response(200, json=result)

    client = EigenPalClient(
        api_key="test-key",
        base_url="http://sdk.test",
        max_retries=max_retries,
        httpx_args={"transport": httpx.MockTransport(handler)},
    )
    return client, sent


def at(seconds: int) -> str:
    return f"2026-01-01T00:{seconds // 60:02}:{seconds % 60:02}.000Z"


def step(event_id: str, seconds: int) -> Dict[str, Any]:
    return {"id": event_id, "type": "step.output", "timestamp": at(seconds)}


def lifecycle(event_type: str, seconds: int, status: str) -> Dict[str, Any]:
    return {"type": event_type, "timestamp": at(seconds), "status": status}


def run_server(
    reads: List[Tuple[str, List[Dict[str, Any]]]], page_size: int = 1000
) -> Tuple[EigenPalClient, List[httpx.Request]]:
    """The events route: newer than ``cursor``, in time order, never splitting a timestamp.

    ``reads[i]`` is what is stored when the run's state is read for the i-th time.
    """
    now = 0

    def answer(request: httpx.Request) -> Any:
        nonlocal now
        if not request.url.path.endswith("/events"):
            now = min(now + 1, len(reads) - 1)
            return {"id": "exec_1", "state": reads[now][0]}
        cursor = request.url.params.get("cursor", "")
        newer = sorted(
            (e for e in reads[now][1] if e["timestamp"] > cursor), key=lambda e: e["timestamp"]
        )
        data = newer[:page_size]
        if len(newer) > page_size:
            data = [e for e in data if e["timestamp"] < data[-1]["timestamp"]]
        more = len(newer) > len(data)
        return {"data": data, "nextCursor": data[-1]["timestamp"] if more else None}

    return client_answering(answer)


def follow(client: EigenPalClient, cursor: Optional[str] = None) -> List[str]:
    events = client.runs.logs("exec_1", follow=True, poll_seconds=0, cursor=cursor)
    return [e.id or e.type for e in events]


def test_following_a_finished_run_gives_each_event_once() -> None:
    client, _ = run_server(
        [
            (
                "succeeded",
                [
                    lifecycle("created", 0, "succeeded"),
                    step("a", 1),
                    lifecycle("succeeded", 2, "succeeded"),
                ],
            )
        ]
    )
    assert follow(client) == ["created", "a", "succeeded"]


def test_following_a_running_run_gives_each_event_once() -> None:
    def review(task: str) -> Dict[str, Any]:
        return {
            "type": "human_review.created",
            "timestamp": at(3),
            "metadata": {"taskId": task},
        }

    shared = [step("a", 3), step("b", 3), review("r1"), review("r2")]
    client, _ = run_server(
        [
            ("queued", [lifecycle("created", 0, "queued")]),
            ("running", [lifecycle("created", 0, "running"), step("a", 3)]),
            ("running", [lifecycle("created", 0, "running"), *shared]),
            # It ended between two polls, with output that never showed while it ran.
            (
                "succeeded",
                [
                    lifecycle("created", 0, "succeeded"),
                    *shared,
                    step("c", 40),
                    lifecycle("succeeded", 41, "succeeded"),
                ],
            ),
        ]
    )
    assert follow(client) == [
        "created",
        "a",
        "b",
        "human_review.created",
        "human_review.created",
        "c",
        "succeeded",
    ]


def test_following_loses_no_late_output_and_reads_every_last_page() -> None:
    late, very_late = step("late", 5), step("very-late", 1)
    tail = [step(f"t{i}", 50 + i) for i in range(7)]
    client, _ = run_server(
        [
            ("running", [step("a", 0), step("b", 12)]),
            ("running", [step("a", 0), late, step("b", 12)]),
            ("succeeded", [step("a", 0), late, very_late, step("b", 12), *tail]),
        ],
        page_size=3,
    )
    assert follow(client) == ["a", "b", "late", "very-late", *(e["id"] for e in tail)]


def test_following_a_step_that_runs_again_gives_each_of_its_events() -> None:
    client, _ = run_server(
        [
            ("running", [step("step:1:started", 0)]),
            ("running", [step("step:1:started", 4), step("step:1:waiting", 5)]),
            ("succeeded", [step("step:1:started", 30), step("step:1:success", 31)]),
        ]
    )
    assert follow(client) == [
        "step:1:started",
        "step:1:started",
        "step:1:waiting",
        "step:1:started",
        "step:1:success",
    ]


def test_output_of_a_failed_try_is_not_given_again_when_the_run_is_tried_again() -> None:
    client, _ = run_server(
        [
            ("running", [step("out:step_1:1:0", 1)]),
            ("running", [step("out:step_1~0:1:0", 1), step("out:step_1:1:0", 40)]),
            ("succeeded", [step("out:step_1~0:1:0", 1), step("out:step_1:1:0", 40)]),
        ]
    )
    assert follow(client) == ["out:step_1:1:0", "out:step_1:1:0"]


def test_steps_named_with_a_tilde_and_a_number_are_different_steps() -> None:
    ids = [
        f"{kind}:exec_1:item~{n}:root{end}"
        for kind, end in (("step", ":started"), ("out", ":1:0"), ("out", "~0:1:0"))
        for n in (1, 2)
    ]
    # What the earlier try printed, before it moved to "~0", at another time than the new output.
    before = [step(f"out:exec_1:item~{n}:root:1:0", 1) for n in (1, 2)]
    after = [step(i, 1 if "~0:" in i else 5) for i in ids]
    client, _ = run_server([("running", before), ("running", after), ("succeeded", after)])
    assert follow(client) == [e["id"] for e in before] + ids[:4]


def test_polls_read_from_near_the_newest_event_within_the_callers_cursor() -> None:
    events = [step("old", 0), step("a", 30), step("b", 60)]
    client, sent = run_server([("running", events), ("running", events), ("succeeded", events)])
    assert follow(client, cursor=at(20)) == ["a", "b"]
    cursors = [r.url.params["cursor"] for r in sent if r.url.path.endswith("/events")]
    assert cursors == [at(20), at(50), at(20)]


def review_server(versions: List[str], stored: str) -> Tuple[EigenPalClient, List[httpx.Request]]:
    """A review whose example was last changed at ``versions[n]`` on the n-th read."""
    left = list(versions)

    def answer(request: httpx.Request) -> Any:
        if request.url.path == "/v1/dataset-review-requests":
            return {"data": [{"id": "drr_1", "automationId": "auto_1"}], "nextCursor": None}
        if request.method == "GET":
            updated_at = left.pop(0) if len(left) > 1 else left[0]
            item = {"id": "item_1", "exampleName": "eur", "updatedAt": updated_at}
            return {"id": "drr_1", "items": [item]}
        expected = json.loads(request.content).get("expectedUpdatedAt")
        if not expected:
            return httpx.Response(400, json={"issues": []})
        if expected != stored:
            return httpx.Response(409, json={"code": "item_stale", "issues": []})
        return {"id": "item_1"}

    return client_answering(answer)


def patches(sent: List[httpx.Request]) -> List[Any]:
    return [json.loads(r.content) for r in sent if r.method == "PATCH"]


def test_a_review_comment_names_the_version_it_read() -> None:
    client, sent = review_server([at(1)], at(1))
    client.datasets.reviews.comment("drr_1", "eur", text="VAT?", field="total")
    assert patches(sent) == [
        {
            "action": "comment",
            "comment": "VAT?",
            "fieldPath": "total",
            "expectedUpdatedAt": at(1),
        }
    ]


def test_a_review_comment_reads_a_changed_example_again_once() -> None:
    client, sent = review_server([at(1), at(2)], at(2))
    client.datasets.reviews.comment("drr_1", "eur", text="VAT?")
    assert [p["expectedUpdatedAt"] for p in patches(sent)] == [at(1), at(2)]

    client, sent = review_server([at(1), at(2)], at(3))
    with pytest.raises(EigenPalConflictError):
        client.datasets.reviews.comment("drr_1", "eur", text="VAT?")
    assert len(patches(sent)) == 2


def test_a_review_comment_whose_answer_was_lost_is_not_sent_again() -> None:
    def answer(request: httpx.Request) -> Any:
        if request.url.path == "/v1/dataset-review-requests":
            return {"data": [{"id": "drr_1", "automationId": "auto_1"}], "nextCursor": None}
        if request.method == "GET":
            item = {"id": "item_1", "exampleName": "eur", "updatedAt": at(1)}
            return {"id": "drr_1", "items": [item]}
        return httpx.Response(502, json={"issues": []})

    client, sent = client_answering(answer, max_retries=2)
    with pytest.raises(EigenPalError) as raised:
        client.datasets.reviews.comment("drr_1", "eur", text="VAT?")
    assert raised.value.status == 502
    assert len(patches(sent)) == 1


@pytest.mark.parametrize(
    "call, path",
    [
        (
            lambda c: c.datasets.reviews.create(
                "invoice-extract", title="Totals", example_names=["eur"]
            ),
            "/dataset-review-requests",
        ),
        (lambda c: c.webhooks.test("invoice-extract", body={"id": 1}), "/webhook/test"),
        (lambda c: c.email_servers.test("ems_1", to="ap@example.com"), "/email-servers/ems_1/test"),
        (
            lambda c: c.files.upload(
                {"content": b"a", "filename": "a.txt", "mime_type": "text/plain"}
            ),
            "/v1/files",
        ),
    ],
)
def test_a_call_whose_answer_was_lost_is_not_sent_again(
    call: Callable[[EigenPalClient], Any], path: str
) -> None:
    def answer(request: httpx.Request) -> Any:
        if request.url.path == "/v1/files/uploads":
            return {"transport": "multipart"}
        return httpx.Response(502, json={"issues": []})

    client, sent = client_answering(answer, max_retries=2)
    with pytest.raises(EigenPalError) as raised:
        call(client)
    assert raised.value.status == 502
    assert len([r for r in sent if r.url.path.endswith(path)]) == 1


def test_an_upload_session_whose_answer_was_lost_is_asked_for_again_by_its_key() -> None:
    keys: List[str] = []

    def answer(request: httpx.Request) -> Any:
        if request.url.path == "/v1/files/uploads":
            keys.append(json.loads(request.content)["idempotencyKey"])
            return httpx.Response(502) if len(keys) == 1 else {"transport": "multipart"}
        return {"id": "file_1"}

    client, _ = client_answering(answer, max_retries=1)
    file = {"content": b"a", "filename": "a.txt", "mime_type": "text/plain"}
    assert client.files.upload(file).id == "file_1"
    assert len(keys) == 2 and keys[0] == keys[1]


def set_billing(fields: Dict[str, Any]) -> List[httpx.Request]:
    """``set`` on a stored SMTP server on port 2525 with ``tls``; the requests it sent."""
    stored = {
        "id": "ems_1",
        "name": "billing",
        "enabled": True,
        "transport": "smtp",
        "host": "smtp.acme.test",
        "port": 2525,
        "security": "tls",
        "username": None,
        "passwordConfigured": False,
        "caPemConfigured": False,
        "fromEmail": "ops@acme.test",
        "fromName": "Billing",
        "createdAt": at(0),
        "updatedAt": at(0),
    }
    client, sent = client_answering(
        lambda r: {"data": [stored], "nextCursor": None} if r.method == "GET" else stored
    )
    config = {
        "transport": "smtp",
        "host": "smtp.acme.test",
        "from_email": "ops@acme.test",
        "from_name": "Billing",
    }
    client.email_servers.set("billing", **{**config, **fields})
    return sent


@pytest.mark.parametrize(
    ("fields", "sent_connection"),
    [
        ({}, (2525, "tls")),
        ({"port": None, "security": None}, (2525, "tls")),
        ({"port": 465}, (465, "tls")),
        # Another host, or a port under another security: nothing is guessed, the API asks.
        ({"host": "smtp.other.test"}, (None, None)),
        ({"security": "starttls"}, (None, "starttls")),
    ],
)
def test_an_email_server_update_keeps_port_and_security(
    fields: Dict[str, Any], sent_connection: Tuple[Optional[int], Optional[str]]
) -> None:
    body = patches(set_billing(fields))[0]
    assert (body.get("port"), body.get("security")) == sent_connection
    # Whatever is missing, the rest goes out under its own name.
    assert (body["fromEmail"], body["fromName"]) == ("ops@acme.test", "Billing")


def test_an_email_server_port_that_rarely_goes_with_the_stored_security_asks_for_it() -> None:
    with pytest.raises(EigenPalError, match='security "starttls"'):
        set_billing({"port": 587})
    assert patches(set_billing({"port": 587, "security": "tls"}))[0]["port"] == 587

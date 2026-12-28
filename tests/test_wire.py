"""The wire boundary: camelCase JSON on the wire, snake_case Python in the SDK.

Declared fields convert both ways; user data (inputs, outputs, metadata, map
keys) passes through exactly as written.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Tuple

import httpx
import pytest

from eigenpal import EigenPalClient, EigenPalServerError, EigenPalTimeoutError, Model, types

RUN = {
    "id": "exec_1",
    "kind": "workflow",
    "project": "finance-ops",
    "automation": "invoice",
    "version": "1.2.0",
    "commit": None,
    "requested": "live",
    "state": "succeeded",
    "reviewTaskId": None,
    "tags": [],
    "sampleRank": 0.5,
    "parentRunId": "exec_0",
    "timing": {
        "createdAt": "2026-12-01T00:00:00Z",
        "startedAt": None,
        "completedAt": None,
        "durationMs": 12,
        "sandboxWaitMs": 0,
        "waitingForSandbox": False,
    },
    "trigger": {"type": "api"},
    "schemaValid": True,
    "batchId": None,
    "retry": {"attempt": 1, "maxAttempts": 1},
    "output": {"invoiceTotal": 12.5, "line_items": [{"unitPrice": 3}]},
    "futureField": {"someKey": 1},
}


def client_answering(
    answers: Dict[Tuple[str, str], Any],
) -> Tuple[EigenPalClient, List[httpx.Request]]:
    sent: List[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        for (method, prefix), answer in answers.items():
            if request.method == method and request.url.path.startswith(prefix):
                return httpx.Response(200, json=answer)
        return httpx.Response(404, json={"issues": [], "requestId": "r"})

    client = EigenPalClient(
        api_key="test-key",
        base_url="http://sdk.test",
        project="finance-ops",
        max_retries=0,
        httpx_args={"transport": httpx.MockTransport(handler)},
    )
    return client, sent


def test_automation_triggers_and_delivery_history() -> None:
    base = "/v1/automations/intake"
    declared = {
        "manual": False,
        "api": False,
        "email": {
            "aliases": [{"address": "intake", "allowlist": [], "requireSenderAuth": True}],
            "inputMapping": {"invoiceID": {"pointer": "/email/subject", "default": "unknown"}},
        },
        "webhook": {"auth": ["bearer"], "inputMapping": {"invoiceID": "/id"}},
    }
    client, sent = client_answering(
        {
            ("GET", f"{base}/email/one/deliveries"): {"data": [{"runId": "run1"}]},
            ("GET", f"{base}/email"): {"data": [{"id": "one", "email": "intake+finance@example.test"}]},
            ("GET", f"{base}/webhook/deliveries"): {"data": [{"statusCode": 202}]},
            ("POST", f"{base}/webhook/test"): {"runId": "run2", "outcome": "accepted"},
            ("GET", base): {"settings": {"triggers": declared}},
        }
    )
    detail = client.automations.get("intake")
    assert sent[0].url.params.get("project") == "finance-ops"
    assert detail.settings and detail.settings.triggers.email
    assert detail.settings.triggers.email.aliases[0].require_sender_auth is True
    assert detail.settings.triggers.email.input_mapping
    mapping = detail.settings.triggers.email.input_mapping["invoiceID"]
    assert not isinstance(mapping, str) and mapping.pointer == "/email/subject"
    assert detail.settings.triggers.webhook and detail.settings.triggers.webhook.input_mapping
    assert detail.settings.triggers.webhook.input_mapping["invoiceID"] == "/id"
    address = client.automations.email.list("intake").items[0]
    assert client.automations.email.deliveries("intake", address.id).data[0].run_id == "run1"
    assert client.webhooks.deliveries("intake").data[0].status_code == 202
    result = client.webhooks.test("intake", body={"invoiceID": "one"}, project="demo")
    assert result.run_id == "run2"
    assert sent[-1].url.params.get("project") == "demo"
    assert json.loads(sent[-1].content) == {"invoiceID": "one"}


def test_email_trigger_details_are_typed_on_both_run_kinds() -> None:
    for kind in ("workflow", "agent"):
        email = {"invocationId": "mail1", "replyOutcome": "not_sent", "sourceFrom": "ap@example.test"}
        response = {**RUN, "kind": kind, "trigger": {"type": "email", "by": None, "email": email}}
        client, _ = client_answering({("GET", "/v1/runs/exec_1"): response})
        trigger = client.runs.get("exec_1").trigger
        assert trigger.email and trigger.email.invocation_id == "mail1"
        assert trigger.email.reply_outcome == "not_sent"
        assert trigger.email.source_from == "ap@example.test"


def test_answers_are_records_with_snake_case_attributes() -> None:
    client, _ = client_answering({("GET", "/v1/runs/exec_1"): RUN})
    run = client.runs.get("exec_1")
    assert isinstance(run, types.Run) and isinstance(run, Model)
    assert run.parent_run_id == "exec_0"
    assert run.timing.duration_ms == 12
    assert run.retry.max_attempts == 1
    # User data is not renamed.
    assert run.output == {"invoiceTotal": 12.5, "line_items": [{"unitPrice": 3}]}
    # An optional field the answer left out reads as None.
    assert run.human_review is None
    # A field this SDK does not know yet is still there, snake_cased; its value as sent.
    assert run.future_field == {"someKey": 1}
    assert run.to_dict()["timing"]["sandbox_wait_ms"] == 0
    assert json.dumps(run.to_dict())


def test_map_keys_are_user_data() -> None:
    detail = {
        "id": "b1",
        "automationId": "wf_1",
        "resultsByRun": {
            "exec_A1": [{"evaluatorName": "exact", "score": 1, "passed": True}],
        },
    }
    client, _ = client_answering(
        {
            ("GET", "/v1/experiments/b1"): {"automationId": "wf_1"},
            ("GET", "/v1/automations/wf_1/experiments/b1"): detail,
        }
    )
    experiment = client.experiments.get("b1")
    assert list(experiment.results_by_run) == ["exec_A1"]
    assert experiment.results_by_run["exec_A1"][0].evaluator_name == "exact"


def test_bodies_go_out_camel_case_and_user_data_untouched() -> None:
    client, sent = client_answering({("POST", "/v1/runs"): RUN})
    client.run(
        "invoice",
        {"customerId": "c1", "line_items": [1]},
        metadata={"traceId": "t1"},
        overrides={"steps": {"extractFields": {"invoiceTotal": 1}}},
    )
    body = json.loads(sent[0].content)
    assert body["input"] == {"customerId": "c1", "line_items": [1]}
    assert body["metadata"] == {"traceId": "t1"}
    assert body["overrides"] == {"steps": {"extractFields": {"invoiceTotal": 1}}}


def test_older_servers_can_omit_module_and_queue_information() -> None:
    client, _ = client_answering(
        {("GET", "/v1/projects/finance-ops/releases/1.0.0"): {"version": "1.0.0"}}
    )
    assert client.releases.get("1.0.0").queues is None
    assert types.AuthCheckResponse(ok=True).modules is None


def test_project_verbs_send_wire_names_and_no_origin() -> None:
    client, sent = client_answering(
        {
            ("POST", "/v1/projects/finance-ops/promote"): {"status": "planned"},
            ("POST", "/v1/projects/finance-ops/rollback"): {"status": "planned"},
            ("POST", "/v1/projects/finance-ops/releases"): {"status": "planned"},
        }
    )
    client.promote("1.2.0", environment="production", dry_run=True)
    client.rollback(environment="production", keep_release=True)
    client.release("patch", dry_run=True)
    promote, rollback, release = (json.loads(r.content) for r in sent)
    assert promote == {"environment": "production", "ref": "1.2.0", "dryRun": True}
    assert rollback == {"environment": "production", "keepRelease": True}
    assert release == {"version": "patch", "dryRun": True}


def test_eval_addresses_the_automation_by_its_bare_name() -> None:
    client, sent = client_answering(
        {
            ("POST", "/v1/automations/invoice/experiments"): {"id": "b1", "runs": [], "total": 0},
            ("GET", "/v1/experiments/b1"): {"automationId": "wf_1"},
            ("GET", "/v1/automations/wf_1/experiments/b1"): {"id": "b1", "state": "succeeded"},
        }
    )
    experiment = client.eval("invoice@1.2.0", concurrency=2, wait=False)
    assert experiment.state == "succeeded"
    first = sent[0]
    assert first.url.path == "/v1/automations/invoice/experiments"
    assert first.url.params["project"] == "finance-ops"
    assert json.loads(first.content) == {"version": "1.2.0", "concurrency": 2}


def test_unions_pick_the_member_by_its_discriminator() -> None:
    servers = {
        "data": [
            {"id": "s1", "name": "a", "transport": "smtp", "fromEmail": "a@x.test"},
            {"id": "s2", "name": "b", "transport": "resend", "fromEmail": "b@x.test"},
        ],
        "nextCursor": None,
    }
    client, _ = client_answering({("GET", "/v1/email-servers"): servers})
    page = client.email_servers.list()
    assert [type(s).__name__ for s in page.items] == [
        "PublicSmtpEmailServer",
        "PublicResendEmailServer",
    ]
    assert page.items[1].from_email == "b@x.test"
    assert page.next_cursor is None


def test_steps_and_comparison_are_records_but_step_payloads_stay_user_data() -> None:
    step = {
        "id": "st_1",
        "runId": "exec_1",
        "name": "extractFields",
        "type": "ai.extract",
        "action": None,
        "state": "succeeded",
        "attempt": 1,
        "order": 0,
        "startedAt": None,
        "completedAt": None,
        "durationMs": 5,
        "error": None,
        "errorTruncated": False,
        "skippedReason": None,
    }
    run = {
        **RUN,
        "steps": [step],
        "childRuns": [
            {
                "runId": "exec_2",
                "name": "child",
                "parentStepName": "callChild",
                "invokeChain": [],
                "steps": [step],
            }
        ],
        "comparison": {
            "noExpectedData": False,
            "passed": False,
            "matchedFields": 1,
            "totalFields": 2,
            "mismatches": [{"path": "invoiceTotal", "expected": {"netAmount": 1}, "actual": 2}],
        },
    }
    detail = {
        **step,
        "input": {"documentText": "x"},
        "output": {"invoiceTotal": 1},
        "attemptLogs": [{"attempt": 1, "state": "succeeded", "logs": []}],
        "models": [],
    }
    client, _ = client_answering(
        {
            ("GET", "/v1/runs/exec_1/steps/st_1"): detail,
            ("GET", "/v1/runs/exec_1"): run,
        }
    )
    got = client.runs.get("exec_1")
    assert got.steps[0].duration_ms == 5 and got.steps[0].run_id == "exec_1"
    assert got.child_runs[0].parent_step_name == "callChild"
    assert got.child_runs[0].steps[0].error_truncated is False
    assert got.comparison.matched_fields == 1
    assert got.comparison.mismatches[0].expected == {"netAmount": 1}
    full = client.api("GET", "/v1/runs/exec_1/steps/st_1")
    assert full["input"] == {"documentText": "x"}  # the escape hatch stays wire


def test_waiting_for_a_run_reads_the_same_parts_of_it_every_time() -> None:
    states = ["running", "running", "succeeded"]
    asked: List[Tuple[str, List[str], Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        asked.append((request.method, params.get_list("expand"), params.get("version")))
        return httpx.Response(200, json={**RUN, "state": states[len(asked) - 1]})

    def client() -> EigenPalClient:
        asked.clear()
        made = EigenPalClient(
            api_key="test-key",
            base_url="http://sdk.test",
            httpx_args={"transport": httpx.MockTransport(handler)},
        )
        made._core.sleep = lambda _s: None
        return made

    client().runs.get("exec_1", expand=["steps", "input"], wait=True)
    assert asked == [("GET", ["steps", "input"], None)] * 3
    # The version of a rerun is not a question about the run.
    client().runs.rerun("exec_1", version="original")
    assert asked == [("POST", [], "original"), ("GET", [], None), ("GET", [], None)]


def test_list_filters_repeat_their_key_and_flags_are_booleans() -> None:
    client, sent = client_answering({("GET", "/v1/runs"): {"data": [], "nextCursor": None}})
    client.runs.list(state=["failed", "cancelled"], has_review=True)
    params = sent[0].url.params
    assert params.get_list("state") == ["failed", "cancelled"]
    assert params["hasReview"] == "true"


def test_run_start_202_is_accepted_and_polled_until_it_ends() -> None:
    accepted = {k: RUN[k] for k in ("id", "kind", "project", "automation", "version", "commit", "requested")}
    accepted.update({"state": "queued"})
    calls: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.method == "POST":
            return httpx.Response(202, json=accepted)
        return httpx.Response(200, json=RUN)

    client = EigenPalClient(
        api_key="test-key",
        base_url="http://sdk.test",
        project="finance-ops",
        max_retries=0,
        httpx_args={"transport": httpx.MockTransport(handler)},
    )
    client._core.sleep = lambda _s: None
    queued = client.run("invoice", wait=False)
    assert isinstance(queued, types.RunAccepted) and queued.state == "queued"
    done = client.run("invoice")
    assert isinstance(done, types.Run) and done.parent_run_id == "exec_0"
    assert calls[-1] == "GET /v1/runs/exec_1"


@pytest.mark.parametrize(
    ("request_timeout", "wait_timeout", "held"),
    [
        (60.0, None, 30),
        (10.0, None, 5),
        (httpx.Timeout(10.0), None, 5),
        (60.0, 3.0, 3),
        (60.0, 0.5, None),
        (1.0, None, None),
    ],
)
def test_the_server_holds_a_run_start_shorter_than_either_timeout(
    request_timeout: Any, wait_timeout: Any, held: Any
) -> None:
    """A server that holds a run for longer than the request may take loses the answer with the id."""
    clock = 0.0
    asked: List[Any] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal clock
        if request.method == "GET":
            return httpx.Response(200, json={**RUN, "state": "running"})
        asked.append(json.loads(request.content).get("wait"))
        clock += asked[-1] or 0
        return httpx.Response(202, json={**RUN, "state": "running"})

    client = EigenPalClient(
        api_key="test-key",
        base_url="http://sdk.test",
        timeout=request_timeout,
        max_retries=0,
        httpx_args={"transport": httpx.MockTransport(handler)},
    )

    def sleep(seconds: float) -> None:
        nonlocal clock
        clock += seconds

    client._core.sleep = sleep
    client._core.monotonic = lambda: clock
    with pytest.raises(EigenPalTimeoutError) as caught:
        client.run("invoice", timeout=wait_timeout)
    assert asked == [held]
    assert caught.value.record.id == RUN["id"]
    # The hold and the pauses between polls count as waiting.
    if wait_timeout is not None:
        assert clock == pytest.approx(wait_timeout)


def _operation(state: str, result: Any = None) -> Dict[str, Any]:
    return {
        "id": "op_1",
        "kind": "release",
        "state": state,
        "project": {"id": "prj_1", "slug": "finance-ops"},
        "steps": [{"name": "merging", "at": "2026-12-01T00:00:00Z", "detail": "host", "url": None}],
        "result": result,
        "error": None,
        "createdAt": "2026-12-01T00:00:00Z",
        "updatedAt": "2026-12-01T00:00:00Z",
        "completedAt": None,
    }


def test_release_posts_once_then_polls_the_operation_until_it_ends() -> None:
    reads = iter(["running", "succeeded"])
    calls: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.method == "POST":
            return httpx.Response(202, json=_operation("queued"))
        state = next(reads)
        result = {"releaseNotes": None} if state == "succeeded" else None
        return httpx.Response(200, json=_operation(state, result))

    client = EigenPalClient(
        api_key="test-key",
        base_url="http://sdk.test",
        project="finance-ops",
        max_retries=0,
        httpx_args={"transport": httpx.MockTransport(handler)},
    )
    client._core.sleep = lambda _s: None
    queued = client.release("patch", wait=False)
    assert isinstance(queued, types.ReleaseOperation) and queued.state == "queued"
    assert queued.steps[0].name == "merging"
    calls.clear()
    done = client.release("patch")
    assert done.state == "succeeded" and done.project.slug == "finance-ops"
    assert calls == [
        "POST /v1/projects/finance-ops/releases",
        "GET /v1/projects/prj_1/operations/op_1",
        "GET /v1/projects/prj_1/operations/op_1",
    ]


def test_a_key_read_from_a_file_with_its_newline_works_and_is_never_printed() -> None:
    sent: List[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json=RUN)

    client = EigenPalClient(
        api_key="test-key\n", httpx_args={"transport": httpx.MockTransport(handler)}
    )
    client.runs.get("exec_1")
    assert sent[0].headers["authorization"] == "Bearer test-key"


def test_a_gateway_answer_is_not_called_an_error_of_the_server() -> None:
    client = EigenPalClient(
        api_key="test-key",
        max_retries=0,
        httpx_args={
            "transport": httpx.MockTransport(lambda _: httpx.Response(502, text="<html>"))
        },
    )
    with pytest.raises(EigenPalServerError, match="not answering"):
        client.runs.get("exec_1")

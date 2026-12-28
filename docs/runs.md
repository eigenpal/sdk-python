# Runs

The name of a workflow or agent belongs to a project. Set `project` on the client (or `EIGENPAL_PROJECT`), pass `project=` for one call, or write `project/name`. Only a project API key implies its project.

```python
from pathlib import Path

from eigenpal import EigenPalClient

client = EigenPalClient(project="finance-ops")

inputs = {"language": "en"}
run = client.run("invoice-extract", {"language": "en", "document": Path("a.pdf")})  # a Run
# `tags` find the run again: in `runs.list(tag=...)` and in webhook events.
client.run("invoice-extract", inputs, tags=["order:1042"])
accepted = client.run("invoice-extract", inputs, wait=False)  # RunAccepted, once queued
# A released version: name@1.4.0, or version="^1.4". Name the project too: project/name.
client.run("finance-ops/invoice-extract@1.4.0", inputs)

again = client.runs.get(run.id, expand=["steps"])
done = client.runs.get(run.id, wait=True)
for event in client.runs.logs(run.id, follow=True):
    print(event.type)
files = client.runs.download(run.id, paths=["output"])  # [{"path", "content": bytes}]
print(run.timing.duration_ms, run.parent_run_id)  # snake_case attributes
print(run.output)  # your workflow's output, keys as it returned them
for step in again.steps:  # RunStep records: step.name, step.state, step.duration_ms
    print(step.name, step.state, step.duration_ms)

for r in client.runs.list(state=["failed", "cancelled"], limit=50):
    print(r.id)
client.runs.rerun(run.id)
client.runs.cancel(run.id)
```

A filter that takes several values takes one (`state="failed"`) or a list (`state=["failed", "cancelled"]`, any of them); a flag is a boolean (`has_review=True`).

`run.state` is one of `queued`, `running`, `waiting` (a person must act), `succeeded`, `failed`, `cancelled`. A wait ends on a final state or `waiting`; out of time it raises `EigenPalTimeoutError` with the last record in `.record`.

To be told when a run ends and not wait for it, add a webhook in Studio: see [Receive run events with webhooks](https://docs.eigenpal.com/guides/outbound-webhooks). `client.webhooks` is something else: the webhooks that start a workflow.

## Failed runs

A failed run is an answer, not an exception. `error.code` says what went wrong; `reason` and `status_code` are there when the workflow itself rejected the input. `client.runs.rerun` starts the same input again. The codes are in [Errors and recovery](https://docs.eigenpal.com/guides/errors).

```python
if run.state == "failed" and run.error:
    print(run.id, run.error.code, run.error.reason, run.error.message)
```

## Output files

A file that a workflow step made is `{"fileId", "filename"}` in the output of the run. Download the files with `runs.download`:

```python
from pathlib import Path

for file in client.runs.download(run.id, paths=["output"]):
    target = Path("runs", run.id, file["path"])
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(file["content"])
```

`paths` takes files or folders. In a workflow, `output/report` holds the files of the step `report`, and the last part of a path is the `fileId`, a dash and the filename. The files of an agent keep the paths the agent gave them, under `output/`. Without `paths` you also get the files the run was started with (`input/`), the files of its review (`expected/`) and, for an agent, the records of its work, such as `trace.jsonl`. The `fileId` belongs to the run, so `client.files.download` does not find it. A file made by another workflow that this one runs belongs to that other run: download it from there; `client.runs.get(run.id, expand=["steps"])` names it under `child_runs`.

## Page through runs

A `for` loop reads every page. To read one page at a time, for example to go on later, keep `next_cursor`:

```python
cursor = None
while True:
    page = client.runs.list(created_after="2026-12-01", limit=100, cursor=cursor)
    for r in page.items:
        print(r.id, r.state)
    cursor = page.next_cursor
    if not cursor:
        break
```

`limit` is the size of a page, at most 100. A date is an ISO 8601 date or time, or relative to now, such as `now-7d`. A run in a list has no `output`: read it with `client.runs.get`.

## Human reviews

```python
import uuid

for waiting in client.reviews.list():
    print(waiting.id)

# Correct one field of the first review that waits, then approve it.
waiting = next(iter(client.reviews.list()), None)
if waiting:
    task = client.reviews.get(waiting.id)
    edited = client.reviews.set(
        task.id, "/total", 1250.0, expected_version=task.version, idempotency_key=str(uuid.uuid4())
    )
    client.reviews.approve(task.id, expected_version=edited.version)
```

A field is named by its JSON pointer: `/total`, `/lines/0/amount`. Pass the value in the field's own type. `set` also confirms the field, and `approve` answers 409 until every field the review requires is confirmed. Every change raises the version of the task, so pass the one from the last answer; an older one answers 409.

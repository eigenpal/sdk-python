# Runs

The name of a workflow or agent belongs to a project. Set `project` on the client (or `EIGENPAL_PROJECT`), pass `project=` for one call, or write `project/name`. Only a project API key implies its project.

```python
run = client.run("invoice-extract", {"language": "en", "document": Path("a.pdf")})  # a Run
accepted = client.run("invoice-extract", inputs, wait=False)  # RunAccepted, once queued
# A released version: name@1.4.0, or version="^1.4". Name the project too: project/name.
client.run("finance-ops/invoice-extract@1.4.0", inputs)

again = client.runs.get(run.id, expand=["steps"])
done = client.runs.get(run.id, wait=True)
for event in client.runs.logs(run.id, follow=True):
    print(event.type)
files = client.runs.download(run.id)  # [{"path", "content": bytes}]
print(run.timing.duration_ms, run.parent_run_id)  # snake_case attributes
print(run.output)  # your workflow's output, keys as it returned them
for step in again.steps:  # RunStep records: step.name, step.state, step.duration_ms
    print(step.name, step.state, step.duration_ms)

for r in client.runs.list(state=["failed", "cancelled"], limit=50):
    print(r.id)
client.runs.rerun(run.id)
client.runs.cancel(run.id)
```

A filter that takes several values takes a list (`state=["failed", "cancelled"]`, any of them); a flag is a boolean (`has_review=True`).

`run.state` is one of `queued`, `running`, `waiting` (a person must act), `succeeded`, `failed`, `cancelled`. A wait ends on a final state or `waiting`; out of time it raises `EigenPalTimeoutError` with the last record in `.record`.

## Human reviews

```python
for task in client.reviews.list():
    print(task.id)
client.reviews.set(task.id, "total", "1250.00", expected_version=3, idempotency_key="k1")
client.reviews.approve(task.id, expected_version=4)
```

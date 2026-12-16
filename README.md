# eigenpal

Run, evaluate and release EigenPal automations from Python. The SDK shares routes with the CLI. For example, `client.runs.get(run)` corresponds to `eigenpal runs get <run>`. [Inspect triggers and deliveries](./docs/automations.md#inspect-triggers-and-deliveries) for both workflows and agents.

[![PyPI](https://img.shields.io/pypi/v/eigenpal?color=3B5BDB&labelColor=555)](https://pypi.org/project/eigenpal/)
[![license](https://img.shields.io/badge/license-Apache--2.0-3B5BDB?labelColor=555)](https://github.com/eigenpal/sdk-python/blob/main/LICENSE)

## Install

```bash
pip install eigenpal
```

Python 3.10 or newer. Get an API key in Studio under **Settings > API Keys**.

## Quick start

```python
from pathlib import Path
from eigenpal import EigenPalClient

# EIGENPAL_API_KEY and EIGENPAL_PROJECT come from the environment.
client = EigenPalClient(project="finance-ops")

# Waits for the outcome, as `eigenpal run` does.
run = client.run("invoice-extract", {"document": Path("invoice.pdf")})
print(run.state, run.output)

# Lists return a page; iterating it walks every page.
for r in client.runs.list(state=["failed"]):
    print(r.id)

# Release what is live as the next minor version.
client.release("minor", notes="Higher limit")
```

Everything is Python-style: snake_case methods, keyword arguments and answers. Answers are typed records from `eigenpal.types` with snake_case attributes (`run.parent_run_id`, `run.timing.duration_ms`); `run.to_dict()` gives plain JSON. What is yours stays as you wrote it: run inputs, outputs, metadata and other open JSON keep their keys, so `run.output["invoiceTotal"]` reads what your workflow returned. A failed run is data (`run.state == "failed"`), not an exception. Exceptions are API errors (`EigenPalError`, with the server's `code` and `hint`) and a wait that ran out (`EigenPalTimeoutError`, with the last record in `.record`).

## Time units

Every time in this SDK is in seconds and is named `timeout`: per request on the client, per wait on a method.

## Guides

- [Configuration](./docs/configuration.md): API key, base URL, project, timeouts, retries.
- [Automations](./docs/automations.md): automations, status, release, promote, rollback.
- [Runs](./docs/runs.md): run, wait, logs, download, rerun, cancel.
- [Evaluation](./docs/evaluation.md): eval, experiments, dataset reviews.
- [Files](./docs/files.md): file inputs and uploads.
- [Errors](./docs/errors.md): the error classes.
- [Reference](./docs/reference.md): every method, generated from the API and the CLI.
- [Migrating from 0.x](./docs/migration.md).

Anything in the [API reference](https://docs.eigenpal.com/api-reference) without a method is one call away: `client.api("GET", "/v1/runs/exec_123/scores")`. The escape hatch speaks the wire as is: camelCase JSON in and out.

## License

Apache-2.0

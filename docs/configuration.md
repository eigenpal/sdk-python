# Configuration

```python
import os

import httpx
from eigenpal import EigenPalClient

client = EigenPalClient(
    api_key=os.environ["EIGENPAL_API_KEY"],  # the default
    base_url="https://api.eigenpal.com",  # or EIGENPAL_BASE_URL
    project="finance-ops",  # or EIGENPAL_PROJECT
    timeout=60.0,  # per request, in seconds
    max_retries=3,  # 429, 5xx and network errors
    multipart_max_bytes=4_718_592,  # larger run files are uploaded first; None keeps them inline
    default_headers={"X-Trace-Id": "..."},
    httpx_args={"transport": httpx.HTTPTransport(retries=1)},  # options of httpx: tests, proxies
)
```

Use it as a context manager (`with EigenPalClient() as client:`) or call `client.close()`.

## API key

`api_key` wins; without it the SDK reads `EIGENPAL_API_KEY`; with neither the constructor raises.

## Project

`project` is the CLI's `--project`: the project (slug or id) of `status()`, `release()`, `promote()`, `rollback()`, `releases.*`, and the project names are looked up in. Every method that takes a project also accepts `project=` for one call.

## Base URL

`base_url` is the instance root: `https://api.eigenpal.com` (default), a self-hosted origin, or one ending in `/api` or `/api/v1`. Methods call `/v1/...` under it.

## Retries

Reads retry on 429, 5xx and network errors with backoff (`Retry-After` when sent). Calls a lost answer may already have done (start a run, release, rollback, promote, upload, ask for a dataset review, send a test event or a test email) retry only when the server refused them: 429, or 503 with `Retry-After`.

## Waiting

These methods wait by default, and `wait=False` makes them answer at once:

- `run`, `eval` and `runs.rerun` wait until the run or the evaluation ends, or a run stops for a person.
- `release` waits until the release is made. From a branch, that includes going live. It also ends when it fails, or when a person must merge the request.
- `promote` waits until the request into the next environment is open. It also ends when it fails, or when there is nothing to promote. The version is not live there yet: a person merges the request first. To follow it until it is live, use the CLI: `eigenpal promote --wait`.

`runs.get`, `experiments.get`, `datasets.reviews.get`, `verification.get`, `anonymize` and `anonymize_batches.get` wait with `wait=True`. `rollback` has no `wait`: the earlier build is live when it answers.

`timeout` bounds a wait in seconds (default 30 minutes).

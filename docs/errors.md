# Errors

Every API error is an `EigenPalError` with `status`, `code` (the server's stable word: `not_live`, `approval_required`, `not_found`, ...), its message, `hint` (what to do next), `request_id`, `docs_url` and the API's error JSON as sent in `envelope`.

| Class                          | Status                                                             |
| ------------------------------ | ------------------------------------------------------------------ |
| `EigenPalValidationError`      | 400 (`issues`)                                                     |
| `EigenPalAuthError`            | 401                                                                |
| `EigenPalForbiddenError`       | 403                                                                |
| `EigenPalNotFoundError`        | 404                                                                |
| `EigenPalConflictError`        | 409                                                                |
| `EigenPalPayloadTooLargeError` | 413                                                                |
| `EigenPalRateLimitError`       | 429 (`retry_after` seconds)                                        |
| `EigenPalServerError`          | 5xx                                                                |
| `EigenPalError`                | any other, such as 402 (no credits) or 415 (file type)             |
| `EigenPalTimeoutError`         | a request or a wait ran out (`record`: the last record a wait saw) |

```python
from eigenpal import EigenPalClient, EigenPalError, EigenPalTimeoutError

client = EigenPalClient(project="finance-ops")

try:
    client.release("patch")
except EigenPalTimeoutError as err:
    print("still going", err.record)
except EigenPalError as err:
    if err.code == "approval_required":
        print(err.hint)
    else:
        raise
```

A run that failed is not an error: it returns with `state == "failed"` and `error`.

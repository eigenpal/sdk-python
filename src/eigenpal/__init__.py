"""Official Python SDK for the EigenPal API.

Every method mirrors a CLI command and calls the same route (``docs/reference.md``)::

    from pathlib import Path
    from eigenpal import EigenPalClient

    client = EigenPalClient(project="finance-ops")  # EIGENPAL_API_KEY from env
    run = client.run("invoice-extract", {"document": Path("invoice.pdf")})
    print(run.state, run.output)

Answers are ``eigenpal.types`` records with snake_case attributes (``run.parent_run_id``);
``record.to_dict()`` gives plain JSON. Inputs, outputs and metadata stay as you wrote them.
"""

from eigenpal._generated import types
from eigenpal._model import Model
from eigenpal._page import Page
from eigenpal.client import EigenPalClient
from eigenpal.errors import (
    EigenPalAuthError,
    EigenPalConflictError,
    EigenPalError,
    EigenPalForbiddenError,
    EigenPalNotFoundError,
    EigenPalPayloadTooLargeError,
    EigenPalRateLimitError,
    EigenPalServerError,
    EigenPalTimeoutError,
    EigenPalValidationError,
)

__all__ = [
    "EigenPalAuthError",
    "EigenPalClient",
    "EigenPalConflictError",
    "EigenPalError",
    "EigenPalForbiddenError",
    "EigenPalNotFoundError",
    "EigenPalPayloadTooLargeError",
    "EigenPalRateLimitError",
    "EigenPalServerError",
    "EigenPalTimeoutError",
    "EigenPalValidationError",
    "Model",
    "Page",
    "types",
]

"""A module switched off for the whole deployment keeps its error code."""

from __future__ import annotations

import httpx
import pytest

from eigenpal import EigenPalClient
from eigenpal.errors import EigenPalNotFoundError

MESSAGE = "Anonymizing is not available on this EigenPal deployment."
MODULE_OFF = {
    "code": "anonymizer_disabled",
    "message": MESSAGE,
    "issues": [{"field": "<root>", "message": MESSAGE, "code": "anonymizer_disabled"}],
    "error": {"code": "anonymizer_disabled", "message": MESSAGE},
}


def test_module_off_keeps_its_code() -> None:
    client = EigenPalClient(
        api_key="test-key",
        base_url="http://sdk.test",
        max_retries=0,
        httpx_args={
            "transport": httpx.MockTransport(lambda request: httpx.Response(404, json=MODULE_OFF))
        },
    )
    with pytest.raises(EigenPalNotFoundError) as raised:
        client.anonymize_batches.get("anb_1")
    assert raised.value.code == "anonymizer_disabled"
    assert MESSAGE in str(raised.value)

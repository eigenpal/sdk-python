"""End-to-end smoke of the ``eigenpal`` SDK against a live EigenPal.

    EIGENPAL_BASE_URL=http://localhost:3000 EIGENPAL_API_KEY=... [EIGENPAL_PROJECT=...] \
    [EIGENPAL_SMOKE_AUTOMATION=invoice-extract] python scripts/local_smoke.py
"""

from __future__ import annotations

import os
import sys
from typing import Callable, List, Tuple

from eigenpal import EigenPalAuthError, EigenPalClient, EigenPalError, EigenPalNotFoundError

results: List[Tuple[str, bool]] = []


def check(name: str, fn: Callable[[], str]) -> None:
    try:
        detail = fn()
        results.append((name, True))
        print(f"ok   {name}: {detail}")
    except Exception as err:  # noqa: BLE001 - a smoke reports every failure
        results.append((name, False))
        print(f"FAIL {name}: {err}")


def expect_error(kind: type, fn: Callable[[], object]) -> str:
    try:
        fn()
    except kind as err:
        return getattr(err, "code", None) or type(err).__name__
    raise AssertionError("no error")


client = EigenPalClient()
check("models.list", lambda: f"{len(client.models.list())} models")
check("automations.list", lambda: f"{len(client.automations.list())} automations")
check("runs.list", lambda: f"{len(client.runs.list(limit=5))} runs")
check("reviews.list", lambda: f"{len(client.reviews.list(limit=5))} tasks")
check("email_servers.list", lambda: f"{len(client.email_servers.list())} servers")
check("projects.list", lambda: f"{len(client.projects.list())} projects")
if os.getenv("EIGENPAL_PROJECT"):
    check("status", lambda: f"{len(client.status().environments)} environments")
    check("releases.list", lambda: f"{len(client.releases.list())} releases")
check(
    "runs.get of a missing run is EigenPalNotFoundError",
    lambda: expect_error(EigenPalNotFoundError, lambda: client.runs.get("run_does_not_exist")),
)
check(
    "a bad key is EigenPalAuthError",
    lambda: expect_error(EigenPalAuthError, lambda: EigenPalClient(api_key="eg_invalid").models.list()),
)
check(
    "a non-API base URL is refused clearly",
    lambda: expect_error(
        EigenPalError, lambda: EigenPalClient(base_url="https://eigenpal.com").models.list()
    ),
)
automation = os.getenv("EIGENPAL_SMOKE_AUTOMATION")
if automation:
    check(f"run {automation}", lambda: client.run(automation, {}, timeout=300).state)

failed = [name for name, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)

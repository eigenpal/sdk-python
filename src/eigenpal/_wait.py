"""Waiting: a method waits exactly when its CLI command waits (SDK_GEN_DECISION section 6)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional, Sequence

from eigenpal.errors import EigenPalTimeoutError

if TYPE_CHECKING:
    from eigenpal._core import Core

DEFAULT_WAIT_TIMEOUT_SECONDS = 30 * 60.0


@dataclass
class Wait:
    enabled: bool
    #: Operation to poll with the answer's ``id``.
    poll: str
    #: The attribute of the record that says it is final (``state``).
    field: str
    final: Sequence[str]
    timeout: Optional[float] = None

    def is_final(self, record: Any) -> bool:
        return str(getattr(record, self.field, None)) in self.final


def wait_until(
    core: "Core",
    read: Callable[[], Any],
    done: Callable[[Any], bool],
    *,
    timeout: Optional[float] = None,
    first: Any = None,
) -> Any:
    """Poll ``read`` until ``done``, 2 s backing off to 5 s; out of time raises with the record."""
    deadline = core.monotonic() + (timeout if timeout is not None else DEFAULT_WAIT_TIMEOUT_SECONDS)
    record = first if first is not None else read()
    interval = 2.0
    while not done(record):
        left = deadline - core.monotonic()
        if left <= 0:
            raise EigenPalTimeoutError("The wait ran out; the record is in `.record`.", record=record)
        core.sleep(min(interval, left))
        interval = min(5.0, interval * 1.5)
        record = read()
    return record

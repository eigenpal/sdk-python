"""Lists answer one page, ``items`` and ``next_cursor``, paged by cursor or complete.

Iterating a page walks every item of every page (the CLI's ``--all``).
"""

from __future__ import annotations

from typing import Any, Callable, Generic, Iterator, List, Optional, TypeVar

T = TypeVar("T")


class Page(Generic[T]):
    def __init__(
        self,
        items: List[T],
        next_cursor: Optional[str],
        raw: Any,
        fetch: Callable[[Optional[str]], Any],
        list_key: str,
        paging: str,
    ) -> None:
        self.items = items
        #: Pass as ``cursor`` for the next page; ``None`` on the last one.
        self.next_cursor = next_cursor
        #: The route's whole answer (a record).
        self.raw = raw
        self._fetch = fetch
        self._list_key = list_key
        self._paging = paging

    @classmethod
    def load(
        cls,
        fetch: Callable[[Optional[str]], Any],
        cursor: Optional[str],
        *,
        list_key: str,
        paging: str,
    ) -> "Page[Any]":
        body = fetch(cursor)
        items = list(getattr(body, list_key, None) or [])
        next_cursor: Optional[str] = (
            getattr(body, "next_cursor", None) if paging == "cursor" else None
        )
        return cls(items, next_cursor, body, fetch, list_key, paging)

    def __iter__(self) -> Iterator[T]:
        page: Page[Any] = self
        while True:
            yield from page.items
            if not page.next_cursor:
                return
            page = Page.load(
                self._fetch, page.next_cursor, list_key=self._list_key, paging=self._paging
            )

    def __len__(self) -> int:
        return len(self.items)

    def __repr__(self) -> str:
        return f"Page(items={len(self.items)}, next_cursor={self.next_cursor!r})"

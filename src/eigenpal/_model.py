"""Records and the wire boundary: camelCase JSON in and out, snake_case Python inside.

The API speaks camelCase JSON; the SDK speaks Python. Every answer is converted
once, by the shape of its route (``_generated/shapes.py``): a declared field of a
record becomes a snake_case attribute (``parentRunId`` -> ``run.parent_run_id``),
and every request body goes back the same way. What the API leaves open is user
data and passes through untouched in both directions: map keys (step names,
header names, evaluator names) and open JSON (workflow inputs and outputs,
metadata, dataset values, overrides).

Pure functions of data, with no transport in them, so an async client can share them.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, Optional, Tuple

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CAMEL = re.compile(r"([a-z0-9])([A-Z])")


class Model:
    """A record of the API: its fields are snake_case attributes (``run.state``).

    An optional field the answer left out reads as ``None``. Fields a newer server
    sends that this SDK does not declare are attributes too, snake_cased.
    ``to_dict()`` gives plain JSON with the same snake_case keys.
    """

    def __init__(self, **fields: Any) -> None:
        self.__dict__.update(fields)

    def to_dict(self) -> Dict[str, Any]:
        """The record as plain JSON: snake_case keys, open values as they came."""
        return {key: _plain(value) for key, value in self.__dict__.items()}

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and other.__dict__ == self.__dict__

    __hash__ = None  # type: ignore[assignment]

    def __repr__(self) -> str:
        fields = ", ".join(f"{key}={value!r}" for key, value in self.__dict__.items())
        return f"{type(self).__name__}({fields})"


def _plain(value: Any) -> Any:
    if isinstance(value, Model):
        return value.to_dict()
    if isinstance(value, list):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    return value


def snake(key: str) -> str:
    """``parentRunId`` -> ``parent_run_id``; a key that is no identifier stays as it is."""
    if not _IDENT.match(key):
        return key
    return _CAMEL.sub(r"\1_\2", key).lower()


# --- shapes ---------------------------------------------------------------------------
#
# A shape is ``None`` (pass through), a type name, ``("list", s)``, ``("map", s)`` or
# ``("union", (s, ...))``. A type name is a record (``MODELS``) or an alias (``ALIASES``).


def _tables() -> Tuple[Dict[str, Any], Dict[str, Any], Any]:
    from eigenpal._generated import shapes, types

    return shapes.MODELS, shapes.ALIASES, types


def _resolve(shape: Any) -> Any:
    """Follow aliases to a record name, a tuple shape or ``None``."""
    models, aliases, _ = _tables()
    for _ in range(20):
        if isinstance(shape, str) and shape not in models:
            shape = aliases.get(shape)
            continue
        return shape
    return None


_ATTRS: Dict[str, Dict[str, Tuple[str, Any]]] = {}


def _by_attr(name: str) -> Dict[str, Tuple[str, Any]]:
    """attribute -> (wire key, shape) of a record."""
    found = _ATTRS.get(name)
    if found is None:
        fields = _tables()[0][name][0]
        found = {attr: (wire, shape) for wire, (attr, shape) in fields.items()}
        _ATTRS[name] = found
    return found


def _score(name: str, keys: Iterable[str], get: Any, wire: bool) -> Optional[int]:
    """How well a dict fits a record: ``None`` when a discriminator differs, best when one matches."""
    fields, required, literals, _extra = _tables()[0][name]
    to_wire_key = {attr: w for w, (attr, _s) in fields.items()}
    present = {k if wire else to_wire_key.get(k, k) for k in keys}
    named = 0
    for key, value in literals.items():
        if key in present:
            if get(key if wire else fields[key][0]) != value:
                return None
            named = 1
    known = sum(1 for k in present if k in fields)
    missing = sum(1 for k in required if k not in present)
    return known - 100 * missing + 10_000 * named


def _pick(members: Tuple[Any, ...], value: Any, wire: bool) -> Any:
    """The member shape of a union that fits this value best."""
    if isinstance(value, list):
        for member in members:
            resolved = _resolve(member)
            if isinstance(resolved, tuple) and resolved[0] == "list":
                return resolved
        return None
    if not isinstance(value, dict):
        return None
    best: Any = None
    best_score: Optional[int] = None
    fallback: Any = None
    models = _tables()[0]
    for member in members:
        resolved = _resolve(member)
        if isinstance(resolved, str) and resolved in models:
            score = _score(resolved, value.keys(), value.get, wire)
            if score is not None and (best_score is None or score > best_score):
                best, best_score = resolved, score
        elif isinstance(resolved, tuple) and resolved[0] == "map" and fallback is None:
            fallback = resolved
    return best if best is not None else fallback


def from_wire(shape: Any, value: Any) -> Any:
    """Convert a JSON answer to Python: records become ``Model``s with snake_case attributes."""
    shape = _resolve(shape)
    if shape is None or value is None:
        return value
    if isinstance(shape, tuple):
        kind, inner = shape
        if kind == "list":
            return [from_wire(inner, item) for item in value] if isinstance(value, list) else value
        if kind == "map":
            if not isinstance(value, dict):
                return value
            return {key: from_wire(inner, item) for key, item in value.items()}
        return from_wire(_pick(inner, value, wire=True), value)
    if not isinstance(value, dict):
        return value
    models, _aliases, types = _tables()
    fields, _required, _literals, extra = models[shape]
    record = getattr(types, shape).__new__(getattr(types, shape))
    attrs: Dict[str, Any] = {}
    for key, item in value.items():
        if key in fields:
            attr, inner = fields[key]
            attrs[attr] = from_wire(inner, item)
        else:
            attrs[snake(key)] = from_wire(extra, item)
    record.__dict__.update(attrs)
    return record


def to_wire(shape: Any, value: Any) -> Any:
    """Convert Python to a JSON body: snake_case fields of records go back to camelCase.

    Takes dicts with snake_case keys or ``Model``s. A key the record does not
    declare is sent as written.
    """
    if isinstance(value, Model):
        shape = type(value).__name__
        value = value.__dict__
    shape = _resolve(shape)
    if value is None:
        return None
    if shape is None:
        return _plain(value)
    if isinstance(shape, tuple):
        kind, inner = shape
        if kind == "list":
            return [to_wire(inner, item) for item in value] if isinstance(value, list) else value
        if kind == "map":
            if not isinstance(value, dict):
                return value
            return {key: to_wire(inner, item) for key, item in value.items()}
        return to_wire(_pick(inner, value, wire=False), value)
    if not isinstance(value, dict):
        return value
    by_attr = _by_attr(shape)
    extra = _tables()[0][shape][3]
    out: Dict[str, Any] = {}
    for key, item in value.items():
        if key in by_attr:
            wire, inner = by_attr[key]
            out[wire] = to_wire(inner, item)
        else:
            out[key] = to_wire(extra, item)
    return out

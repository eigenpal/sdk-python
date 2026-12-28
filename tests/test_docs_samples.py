"""The Python samples of the docs: they parse, no import is missing, and every call on the client fits
the method it names. What an answer holds is not checked."""

from __future__ import annotations

import ast
import builtins
import inspect
import re
import textwrap
from pathlib import Path
from typing import Dict, Iterator, List

from eigenpal import EigenPalClient

ROOT = Path(__file__).parents[3]
PAGES = [
    *(page for page in (ROOT / "apps/docs").rglob("*.mdx") if "node_modules" not in page.parts),
    ROOT / "packages/sdk-python/README.md",
]
# Names a sample may use from the samples before it, and those an excerpt (no import) may use as well.
FROM_BEFORE = {"client", "run"}
IN_EXCERPTS = {"intake", "automation", "project", "secret"}


def samples(text: str) -> Iterator[tuple]:
    for match in re.finditer(r"^[ \t]*```python[^\n]*\n(.*?)^[ \t]*```", text, re.S | re.M):
        yield text.count("\n", 0, match.start()) + 1, textwrap.dedent(match[1])


def problems(source: str) -> List[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        return [f"does not parse: {error.msg}"]
    known = set(dir(builtins)) | FROM_BEFORE | {"__name__"}
    if not any(isinstance(node, (ast.Import, ast.ImportFrom)) for node in tree.body):
        known |= IN_EXCERPTS
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            known |= {(alias.asname or alias.name).split(".")[0] for alias in node.names}
        elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            known.add(node.name)
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            known.add(node.id)
        elif isinstance(node, ast.arg):
            known.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            known.add(node.name)
    found: Dict[str, None] = {}
    client = EigenPalClient(api_key="test", project="test")
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id not in known:
            found[f"{node.id} is not defined or imported"] = None
        if not isinstance(node, ast.Call):
            continue
        call = ast.unparse(node.func)
        if call != "EigenPalClient" and not re.fullmatch(r"client(\.\w+)+", call):
            continue
        method = EigenPalClient if call == "EigenPalClient" else client
        try:
            for name in call.split(".")[1:]:
                method = getattr(method, name)
            inspect.signature(method).bind(
                *node.args, **{word.arg: word.value for word in node.keywords if word.arg}
            )
        except (AttributeError, TypeError) as error:
            found[f"{call}: {error}"] = None
    return list(found)


def test_every_python_sample_of_the_docs_fits_the_sdk() -> None:
    found = [
        f"{page.relative_to(ROOT)}:{line}: {problem}"
        for page in PAGES
        for line, source in samples(page.read_text(encoding="utf-8"))
        for problem in problems(source)
    ]
    assert found == []


def test_a_sample_that_no_longer_fits_is_reported() -> None:
    assert problems('client.run("intake", {"file": Path("a.pdf")})') == [
        "Path is not defined or imported"
    ]
    assert problems('client.runs.start("intake")')[0].startswith("client.runs.start: ")
    assert problems('client.run("intake", waits=False)')[0].startswith("client.run: ")
    assert problems("client.run('intake'")[0].startswith("does not parse")
    assert problems('client.run("intake", wait=False)') == []

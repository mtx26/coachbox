"""The software model (docs/model) against the code, so that it cannot drift:

- a name in backticks exists in the code (``module.name``: in that module);
- ``%% sync: calls``: each ``name(`` of the sequence exists in the code;
- ``%% sync: imports``: the module arrows are exactly the imports (``texts`` left out);
- ``%% sync: json-state <model>``: the classes drawn have exactly the fields of the models;
- with ``MERMAID_CLI_IMAGE`` (set by the CI), every Mermaid diagram of the docs renders.
"""

import ast
import importlib
import os
import re
import subprocess
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import BaseModel

from coachbox.__main__ import Settings

ROOT = Path(__file__).parent.parent
MODEL = sorted((ROOT / "docs" / "model").glob("*.md"))
TREES = {
    path.stem: ast.parse(path.read_text()) for path in (ROOT / "src" / "coachbox").glob("*.py")
}
WORD = re.compile(r"[A-Za-z_]\w*")
RAW_BLOCK = re.compile(r"```mermaid\n(.*?)```", re.S)


def _known() -> set[str]:
    """The code's identifiers, the words of its strings, the settings' variables."""
    known = set(TREES) | {f"COACHBOX_{field.upper()}" for field in Settings.model_fields}
    for node in (node for tree in TREES.values() for node in ast.walk(tree)):
        known |= {v for k, v in ast.iter_fields(node) if k in ("id", "attr", "arg", "name")}
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            known |= set(WORD.findall(node.value))
    return known


def _assert_in_code(name: str, where: str, known: set[str]) -> None:
    if (dotted := re.fullmatch(r"(\w+)\.(\w+)", name)) and dotted[1] in TREES:
        module = importlib.import_module(f"coachbox.{dotted[1]}")
        assert hasattr(module, dotted[2]), (
            f"`{name}` in {where}: coachbox.{dotted[1]} has no {dotted[2]}"
        )
    for word in WORD.findall(name):
        assert word in known, f"`{name}` in {where}: no `{word}` in the code; rename it as the code"


def _synced(kind: str) -> list[tuple[str, str, str]]:
    """The blocks marked ``%% sync: <kind> <target>``, entities decoded: (file, block, target)."""
    found = []
    for path in MODEL:
        text = re.sub(r"#(\d+);", lambda m: chr(int(m[1])), path.read_text())
        for block in RAW_BLOCK.findall(text):
            if marker := re.search(rf"%% sync: {kind}\b *(\S*)", block):
                found.append((path.name, block, marker[1]))
    assert found, f"no diagram marked %% sync: {kind}"
    return found


def test_names_in_backticks_exist() -> None:
    known = _known()
    for path in MODEL:
        for name in re.findall(r"`([^`\n]+)`", path.read_text()):
            if "/" not in name:  # a path, not a name
                _assert_in_code(name, path.name, known)


def test_sequence_calls_exist() -> None:
    known = _known()
    for file, block, _ in _synced("calls"):
        for name in re.findall(r"([\w.]+)\(", block):
            _assert_in_code(name, file, known)


def test_module_arrows_are_the_imports() -> None:
    actual = set()
    for module, tree in TREES.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("coachbox"):
                inner = node.module.split(".")[1:] if node.module else []
                actual |= {(module, i) for i in inner or [a.name for a in node.names]}
    actual = {(a, b) for a, b in actual if "texts" not in (a, b)}
    for file, block, _ in _synced("imports"):
        named = dict(re.findall(r'(\w+)\["(\w+):', block))  # node id -> module, else its id
        groups = {
            g: re.findall(r"^\s*(\w+)", body, re.M)
            for g, body in re.findall(r"subgraph (\w+) \[.*?\]\n(.*?)\n\s*end", block, re.S)
        }
        drawn = set()
        for a, b in re.findall(r"^\s*(\w+) (?:-->|-\.[^.]*\.->) (\w+)$", block, re.M):
            for x in groups.get(a, [a]):
                drawn |= {(named.get(x, x), named.get(y, y)) for y in groups.get(b, [b])}
        assert not actual - drawn, f"imports missing from {file}: {sorted(actual - drawn)}"
        assert not drawn - actual, f"arrows of {file} that are no import: {sorted(drawn - actual)}"


def _models(annotation: Any) -> list[type[BaseModel]]:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    return [model for arg in get_args(annotation) for model in _models(arg)]


def test_state_diagram_has_the_state_fields() -> None:
    for file, block, target in _synced("json-state"):
        module, name = target.rsplit(".", 1)
        bodies = dict(re.findall(r"class (\w+) \{\n(.*?)\n\s*\}", block, re.S))
        parts = re.findall(r'^\s*(\w+) "[^"]*" \*-- "[^"]*" (\w+) : (\w+)$', block, re.M)
        todo: list[tuple[str, type[BaseModel]]] = [
            (name, getattr(importlib.import_module(module), name))
        ]
        while todo:
            drawn, model = todo.pop()
            fields = {
                f
                for line in bodies[drawn].splitlines()
                if "{PK}" not in line
                for f in re.findall(r"^\s*(\w+):", line)
            }
            held = {field: part for whole, part, field in parts if whole == drawn}
            expected = set(model.model_fields)
            assert fields | set(held) == expected, (
                f"{drawn} in {file}: add {sorted(expected - fields - set(held))}, "
                f"remove {sorted((fields | set(held)) - expected)} (code: {model.__name__})"
            )
            for field, part in held.items():
                inner = _models(model.model_fields[field].annotation)
                assert [m.__name__ for m in inner] == [part], (
                    f"{drawn}.{field} holds {inner} in {file}"
                )
                todo.append((part, inner[0]))


@pytest.mark.skipif("MERMAID_CLI_IMAGE" not in os.environ, reason="the CI renders the diagrams")
def test_diagrams_render(tmp_path: Path) -> None:
    blocks = [
        b
        for p in [ROOT / "README.md", *(ROOT / "docs").rglob("*.md")]
        for b in RAW_BLOCK.findall(p.read_text())
    ]
    user = f"{os.getuid()}:{os.getgid()}"
    docker = ["docker", "run", "--rm", "--user", user, "-v", f"{tmp_path}:/data"]
    for number, block in enumerate(blocks):
        (tmp_path / f"{number}.mmd").write_text(block)
        files = ["-q", "-i", f"/data/{number}.mmd", "-o", f"/data/{number}.svg"]
        command = [*docker, os.environ["MERMAID_CLI_IMAGE"], *files]
        run = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
        assert run.returncode == 0, (
            f"diagram {number} does not render:\n{block}\n{run.stderr[-800:]}"
        )

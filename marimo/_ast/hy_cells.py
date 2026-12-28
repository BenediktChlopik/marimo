# Copyright 2026 Marimo. All rights reserved.
"""Cells of a `.hy` notebook, written in Hy.

Hy is a Lisp dialect that compiles to Python's AST. A cell is translated
before marimo analyzes it, so definitions, references and reactivity work as
they do for Python cells. Translation expands macros, so macro bodies run
when a cell is compiled, not when it runs.
"""

from __future__ import annotations

import ast
import types
from copy import deepcopy
from typing import TYPE_CHECKING, Any, TypedDict

if TYPE_CHECKING:
    from collections.abc import Callable

# Hy's runtime, under a cell-private name so two Hy cells don't both define it.
_HY_ALIAS = "_hy"


def import_hy() -> Any:
    """The `hy` package. Raises `SyntaxError` if it is not installed."""
    try:
        import hy  # type: ignore[import-not-found,import-untyped,unused-ignore]
    except ImportError as e:
        raise SyntaxError("Hy notebooks require the `hy` package.") from e
    return hy


class CompileOptions(TypedDict, total=False):
    """Arguments of `compile_cell` that depend on the notebook's language."""

    hy: bool


def options(filename: str | None) -> CompileOptions:
    """How to compile the cells of a notebook. Empty for a Python notebook."""
    return {"hy": True} if filename and filename.endswith(".hy") else {}


def is_editor_python(code: str) -> bool:
    """Whether a cell is Python that the editor itself writes.

    Markdown and SQL cells, and the `mo` import they need, stay Python in a
    Hy notebook.
    """
    try:
        body = ast.parse(code).body
    except SyntaxError:
        return False
    match body:
        case [ast.Import(names=[ast.alias(name="marimo", asname="mo")])]:
            return True
        case [
            ast.Expr(value=ast.Call(func=func))
            | ast.Assign(value=ast.Call(func=func))
        ]:
            match func:
                case ast.Attribute(value=ast.Name(id="mo"), attr="md" | "sql"):
                    return True
    return False


def parser(code: str) -> Callable[[str], ast.Module]:
    """A stand-in for `module_compile` for one cell, called repeatedly.

    Translates once: macros may have side effects.
    """
    module = translate(code)
    return lambda _code: deepcopy(module)


def translate(source: str) -> ast.Module:
    """Compile a Hy cell to the Python module marimo analyzes and runs.

    Raises `SyntaxError` if the code is invalid or Hy is not installed.
    """
    hy = import_hy()
    from hy.compiler import (  # type: ignore[import-not-found,import-untyped,unused-ignore]
        hy_compile,
    )

    module: ast.Module
    try:
        module, result = hy_compile(
            hy.read_many(source),
            types.ModuleType("_marimo_hy"),
            get_expr=True,
            filename="<hy>",
            source=source,
        )
    except SyntaxError:
        raise
    except Exception as e:
        raise SyntaxError(f"Hy: {e}") from e

    value = result.body
    if not (isinstance(value, ast.Constant) and value.value is None):
        module.body.append(ast.copy_location(ast.Expr(value), value))

    for node in ast.walk(module):
        if isinstance(node, ast.Name) and node.id == "hy":
            node.id = _HY_ALIAS
        elif isinstance(node, ast.alias) and node.name == "hy":
            node.asname = _HY_ALIAS

    # Hy adds its own import even when nothing uses it.
    if not any(
        isinstance(node, ast.Name) and node.id == _HY_ALIAS
        for node in ast.walk(module)
    ):
        module.body = [
            node
            for node in module.body
            if not (
                isinstance(node, ast.Import)
                and [alias.name for alias in node.names] == ["hy"]
            )
        ]
    return ast.fix_missing_locations(module)

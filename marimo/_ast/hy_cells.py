# Copyright 2026 Marimo. All rights reserved.
"""Cells written in Hy, a Lisp dialect that compiles to Python's AST.

A Hy cell is a cell whose only statement is `mo.hy` with a string literal:

```python
mo.hy(r'''
(setv y (+ x 1))
y
''')
```

The literal is translated before marimo analyzes the cell, so definitions,
references and reactivity work as they do for Python cells. Translation
expands macros, so macro bodies run when a cell is compiled, not when it runs.
"""

from __future__ import annotations

import ast
import types
from typing import Any

# Hy's runtime, under a cell-private name so two Hy cells don't both define it.
_HY_ALIAS = "_hy"


def import_hy() -> Any:
    """The `hy` package. Raises `SyntaxError` if it is not installed."""
    try:
        import hy  # type: ignore[import-not-found,import-untyped,unused-ignore]
    except ImportError as e:
        raise SyntaxError("Hy cells require the `hy` package.") from e
    return hy


def hy_source(module: ast.Module) -> ast.Constant | None:
    """The string literal of a Hy cell, or None for any other cell."""
    match module.body:
        case [
            ast.Expr(
                value=ast.Call(
                    func=ast.Attribute(value=ast.Name(id="mo"), attr="hy"),
                    args=[ast.Constant(value=str()) as literal],
                    keywords=[],
                )
            )
        ]:
            return literal
    return None


def translate(literal: ast.Constant, *, semicolon: bool) -> ast.Module:
    """Compile a Hy cell to the Python module marimo analyzes and runs.

    Raises `SyntaxError` if the Hy code is invalid or Hy is not installed.
    `semicolon` hides the output, as it does for Python cells.
    """
    hy = import_hy()
    module: ast.Module
    from hy.compiler import (  # type: ignore[import-not-found,import-untyped,unused-ignore]
        hy_compile,
    )

    source = str(literal.value)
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
    if semicolon:
        module.body.append(ast.Expr(ast.Constant(None)))

    for node in ast.walk(module):
        if isinstance(node, ast.Name) and node.id == "hy":
            node.id = _HY_ALIAS
        elif isinstance(node, ast.alias) and node.name == "hy":
            node.asname = _HY_ALIAS

    # Line numbers in tracebacks refer to the Python cell.
    ast.increment_lineno(module, literal.lineno - 1)
    return ast.fix_missing_locations(module)

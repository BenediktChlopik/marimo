# Copyright 2026 Marimo. All rights reserved.
"""Notebooks stored as `.hy` files, which are themselves valid Hy.

```hy
(import marimo.hylang [run])
(require marimo.hylang [cell app-options])

(cell _
  (setv y (+ x 1)))

(cell _ :source #[py[
x = 1]py])

(when (= __name__ "__main__")
  (run __file__))
```

A Hy cell holds its forms directly. Any other cell, including one whose Hy
does not parse yet, keeps its code in a `:source` string, so the file is
valid Hy whatever is in the editor. In the editor a Hy cell reads
`mo.hy(r'''...''')`.

The file is read with Hy's reader and is not evaluated.
"""

from __future__ import annotations

import ast
from typing import Any

from marimo._ast.app_config import _AppConfig
from marimo._ast.cell import CellConfig
from marimo._ast.hy_cells import hy_source, import_hy
from marimo._schemas.serialization import (
    AppInstantiation,
    CellDef,
    Header,
    NotebookSerializationV1,
    SetupCell,
)

_PRELUDE = """\
(import marimo.hylang [run])
(require marimo.hylang [cell app-options])
"""
_GUARD = """\
(when (= __name__ "__main__")
  (run __file__))
"""


def wrap(source: str) -> str:
    """The code the editor shows for a Hy cell."""
    for quote in ('"""', "'''"):
        code = f"mo.hy(r{quote}\n{source}\n{quote})"
        if _unwrap(code) == source:
            return code
    return f"mo.hy({chr(10) + source + chr(10)!r})"


def _unwrap(code: str) -> str | None:
    """The Hy source of a cell that can be stored as Hy forms, else None."""
    # Comments or a semicolon around the call would be lost as Hy.
    if not (code.startswith("mo.hy(") and code.endswith(")")):
        return None
    try:
        literal = hy_source(ast.parse(code))
    except SyntaxError:
        return None
    if literal is None:
        return None
    source = str(literal.value)
    return source.removeprefix("\n").removesuffix("\n")


def _string_lines(forms: Any) -> set[int]:
    """Lines (from 0) that continue a string, so must not be re-indented."""
    hy = import_hy()
    lines: set[int] = set()
    pending = list(forms)
    while pending:
        model = pending.pop()
        if isinstance(
            model, (hy.models.String, hy.models.Bytes, hy.models.FString)
        ):
            lines.update(range(model.start_line, model.end_line))
        elif isinstance(model, hy.models.Sequence):
            pending.extend(model)
    return lines


def _forms(source: str) -> list[Any] | None:
    """The forms of `source`, or None if it does not read as Hy."""
    hy = import_hy()
    try:
        return list(hy.read_many(source))
    except Exception:
        return None


def _indent(source: str) -> str | None:
    forms = _forms(source)
    if not forms:
        return None
    skip = _string_lines(forms)
    return "\n".join(
        line if i in skip or not line else f"  {line}"
        for i, line in enumerate(source.split("\n"))
    )


def _quote(text: str) -> str:
    if "]py]" not in text:
        # Hy drops the newline that opens a bracket string.
        return f"#[py[\n{text}]py]"
    return str(import_hy().repr(text)).removeprefix("'")


def _literal(value: Any) -> str:
    return str(import_hy().repr(value)).removeprefix("'")


def _keywords(options: dict[str, Any]) -> str:
    return "".join(
        f" :{key.replace('_', '-')} {_literal(value)}"
        for key, value in options.items()
    )


def serialize(notebook: NotebookSerializationV1) -> str:
    blocks = [_PRELUDE]
    if notebook.header and notebook.header.value:
        blocks.insert(
            0,
            "".join(
                f";;{line.removeprefix('#')}\n"
                for line in notebook.header.value.strip().splitlines()
            ),
        )
    app_options = _AppConfig.from_untrusted_dict(
        notebook.app.options, silent=True
    ).asdict_difference()
    if app_options:
        blocks.append(f"(app-options{_keywords(app_options)})\n")
    for cell in notebook.cells:
        name = "setup" if isinstance(cell, SetupCell) else cell.name or "_"
        config = CellConfig.from_dict(cell.options, warn=False)
        head = f"(cell {name}{_keywords(config.asdict_without_defaults())}"
        source = _unwrap(cell.code)
        body = None if source is None else _indent(source)
        if body is None:
            blocks.append(f"{head} :source {_quote(cell.code)})\n")
        else:
            # A trailing comment would swallow the closing parenthesis.
            end = "\n  )" if ";" in body.rsplit("\n", 1)[-1] else ")"
            blocks.append(f"{head}\n{body}{end}\n")
    blocks.append(_GUARD)
    return "\n".join(blocks)


def _offset(starts: list[int], line: int, column: int) -> int:
    return starts[line - 1] + column - 1


def _cell(content: str, starts: list[int], form: Any) -> CellDef:
    hy = import_hy()
    name = str(form[1])
    options: dict[str, Any] = {}
    last = form[1]
    index = 2
    while index + 1 < len(form) and isinstance(form[index], hy.models.Keyword):
        key, last = form[index], form[index + 1]
        options[key.name.replace("-", "_")] = hy.eval(last)
        index += 2

    code = options.pop("source", None)
    if code is None:
        begin = _offset(starts, last.end_line, last.end_column) + 1
        end = _offset(starts, form.end_line, form.end_column)
        raw = content[begin:end].rstrip()
        first = last.end_line
        skip = _string_lines(form[index:])
        lines = [
            line if first + i - 1 in skip else line.removeprefix("  ")
            for i, line in enumerate(raw.split("\n"), start=0)
        ]
        code = wrap("\n".join(lines).strip("\n"))

    factory = SetupCell if name == "setup" else CellDef
    return factory(
        code=str(code),
        name=name,
        options=options,
        lineno=form.start_line,
        col_offset=0,
        end_lineno=form.end_line,
        end_col_offset=form.end_column,
    )


def deserialize(
    content: str, filepath: str | None = None
) -> NotebookSerializationV1:
    """Read a `.hy` notebook. Raises `SyntaxError` if it is not valid Hy."""
    hy = import_hy()
    forms = list(hy.read_many(content, filename=filepath or "<marimo>"))
    starts = [0]
    for line in content.split("\n"):
        starts.append(starts[-1] + len(line) + 1)

    options: dict[str, Any] = {}
    cells: list[CellDef] = []
    for form in forms:
        if not (isinstance(form, hy.models.Expression) and form):
            continue
        if str(form[0]) == "cell":
            cells.append(_cell(content, starts, form))
        elif str(form[0]) == "app-options":
            for key, value in zip(form[1::2], form[2::2], strict=True):
                options[key.name.replace("-", "_")] = hy.eval(value)

    header = []
    for line in content.split("\n"):
        if not line.startswith(";;"):
            break
        header.append(f"#{line[2:]}")
    return NotebookSerializationV1(
        app=AppInstantiation(options=options),
        header=Header(value="\n".join(header)) if header else None,
        cells=cells,
        filename=filepath,
        valid=bool(cells),
    )

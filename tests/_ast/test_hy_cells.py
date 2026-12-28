# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import ast
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from marimo._ast.compiler import compile_cell
from marimo._convert import hy_notebook
from marimo._runtime.commands import UpdateUserConfigCommand
from marimo._runtime.runtime import Kernel
from marimo._types.ids import CellId_t
from tests.conftest import ExecReqProvider

if TYPE_CHECKING:
    from pathlib import Path

    from marimo._ast.cell import CellImpl

hy = pytest.importorskip("hy")

CELL_ID = CellId_t("0")


def compile_hy(code: str) -> CellImpl:
    return compile_cell(code, CELL_ID, hy=True)


def test_definitions_and_references() -> None:
    cell = compile_hy("(import math [floor])\n(setv y (floor x))\ny")
    assert cell.defs == {"floor", "y"}
    assert cell.refs == {"x"}


def test_hy_runtime_is_private_to_the_cell() -> None:
    assert compile_hy("(setv q '(a b))").defs == {"q"}


@pytest.mark.parametrize("source", ["(setv x", "(defmacro m [] (/ 1 0))\n(m)"])
def test_invalid_hy_is_a_syntax_error(source: str) -> None:
    with pytest.raises(SyntaxError):
        compile_hy(source)


@pytest.mark.parametrize(
    "code", ["import marimo as mo", 'mo.md(r"""\n# Title\n""")']
)
def test_editor_python_stays_python(code: str) -> None:
    assert not compile_hy(code).hy


async def test_hy_notebook_kernel(
    k: Kernel, exec_req: ExecReqProvider
) -> None:
    k.app_metadata.filename = "notebook.hy"
    config = k.user_config.to_dict()
    config["runtime"]["trace_values"] = True
    await k.handle_message(UpdateUserConfigCommand(config=config))

    await k.run(
        [
            exec_req.get("(setv y (+ x 1))"),
            exec_req.get("(setv x 1)"),
            exec_req.get("(setv a '(p))"),
            exec_req.get("(setv b (len '(p q)))"),
        ]
    )

    assert not k.errors
    assert (k.globals["y"], k.globals["b"]) == (2, 2)


NOTEBOOK = """\
;; my notebook

(import marimo.hylang [run])
(require marimo.hylang [cell app-options])

(app-options :width "medium")

(cell _ :hide-code True
  ;; uses x, defined below
  (setv y (+ x 1))
  (print "two
lines" y))

(cell constants
  (setv x 41))

(when (= __name__ "__main__")
  (run __file__))
"""


def test_notebook_round_trips() -> None:
    notebook = hy_notebook.deserialize(NOTEBOOK)

    assert notebook.app.options == {"width": "medium"}
    assert [c.name for c in notebook.cells] == ["_", "constants"]
    assert notebook.cells[0].options == {"hide_code": True}
    assert hy_notebook.serialize(notebook) == NOTEBOOK


@pytest.mark.parametrize(
    "code",
    [
        "",
        "(setv x 1)",
        "(setv x 1) ; note",
        ";; only a comment",
        "(defn f []\n  1)\n\n(f)",
        '(print """\n  two""")',
        "  (setv x 1)\n",
        ":keyword",
        "(setv x",
        "x))",
        'x = "]py]"\n',
        "import marimo as mo",
        'mo.md(r"""\n# Title\n""")',
    ],
)
def test_any_cell_survives_saving(code: str) -> None:
    notebook = hy_notebook.deserialize(NOTEBOOK)
    notebook.cells[0].code = code
    saved = hy_notebook.serialize(notebook)

    # The whole file stays valid Hy.
    list(hy.read_many(saved))
    assert hy_notebook.deserialize(saved).cells[0].code == code


def test_defaults_are_not_written() -> None:
    notebook = hy_notebook.deserialize(NOTEBOOK)
    notebook.app.options["width"] = "compact"
    notebook.cells[0].options = {"hide_code": False, "column": None}

    saved = hy_notebook.serialize(notebook)

    assert "(app-options " not in saved
    assert "(cell _\n" in saved


@pytest.mark.parametrize("command", ["hy", "python"])
def test_notebook_runs_in_dependency_order(
    tmp_path: Path, command: str
) -> None:
    path = tmp_path / "notebook.hy"
    path.write_text(NOTEBOOK, encoding="utf-8")
    args = [sys.executable, "-m", "hy", str(path)]
    if command == "python":
        # What `marimo run` and `marimo edit` load.
        args = [
            sys.executable,
            "-c",
            (
                "import sys; from marimo._ast.load import load_app; "
                "load_app(sys.argv[1]).run()"
            ),
            str(path),
        ]

    result = subprocess.run(args, capture_output=True, text=True, check=True)

    assert result.stdout == "two\nlines 42\n"


def test_a_macro_runs_once_per_compilation() -> None:
    cell = compile_hy(
        "(defmacro m []\n  (import builtins)\n"
        "  (setv builtins.hy-count (+ 1 (getattr builtins 'hy-count 0)))\n"
        "  builtins.hy-count)\n(setv x (m))"
    )
    assert ast.unparse(cell.mod).endswith("x = 1")

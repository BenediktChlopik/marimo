# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from marimo._ast.compiler import compile_cell
from marimo._convert import hy_notebook
from marimo._runtime.runtime import Kernel
from marimo._types.ids import CellId_t
from tests.conftest import ExecReqProvider

if TYPE_CHECKING:
    from pathlib import Path

hy = pytest.importorskip("hy")

CELL_ID = CellId_t("0")


def cell_code(source: str, suffix: str = "") -> str:
    return f'mo.hy(r"""\n{source}\n"""){suffix}'


def test_definitions_and_references() -> None:
    cell = compile_cell(
        cell_code("(import math [floor])\n(setv y (floor x))\ny"), CELL_ID
    )
    assert cell.defs == {"floor", "y"}
    assert cell.refs == {"mo", "x"}


def test_hy_runtime_is_private_to_the_cell() -> None:
    cell = compile_cell(cell_code("(setv q '(a b))"), CELL_ID)
    assert cell.defs == {"q"}


@pytest.mark.parametrize("source", ["(setv x", "(defmacro m [] (/ 1 0))\n(m)"])
def test_invalid_hy_is_a_syntax_error(source: str) -> None:
    with pytest.raises(SyntaxError):
        compile_cell(cell_code(source), CELL_ID)


async def test_hy_cells_are_reactive(
    k: Kernel, exec_req: ExecReqProvider
) -> None:
    use = exec_req.get(cell_code("(setv y (+ x 1))"))
    await k.run(
        [exec_req.get("import marimo as mo"), use, exec_req.get("x = 1")]
    )
    assert k.globals["y"] == 2


async def test_two_hy_cells_do_not_conflict(
    k: Kernel, exec_req: ExecReqProvider
) -> None:
    await k.run(
        [
            exec_req.get("import marimo as mo"),
            exec_req.get(cell_code("(setv a '(x))")),
            exec_req.get(cell_code("(setv b (len '(x y)))")),
        ]
    )
    assert not k.errors
    assert k.globals["b"] == 2


async def test_tracing_leaves_hy_cells_alone(
    k: Kernel, exec_req: ExecReqProvider
) -> None:
    config = k.user_config.to_dict()
    config["runtime"]["trace_values"] = True
    from marimo._runtime.commands import UpdateUserConfigCommand

    await k.handle_message(UpdateUserConfigCommand(config=config))
    await k.run(
        [
            exec_req.get("import marimo as mo"),
            exec_req.get(cell_code("(setv y 5)")),
        ]
    )
    assert k.globals["y"] == 5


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

(cell constants :source #[py[
x = 41]py])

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
        "x = 1",
        'x = "]py]"\n',
        "def broken(:",
        hy_notebook.wrap("(setv x"),
        hy_notebook.wrap('(print """)'),
        hy_notebook.wrap("(setv x 1) ; note"),
        hy_notebook.wrap("(setv x 1)") + ";",
        '# note\nmo.hy("(setv x 1)")',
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

    assert "app-options)" in saved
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
            ("import sys; from marimo._ast.load import load_app; "
             "load_app(sys.argv[1]).run()"),
            str(path),
        ]

    result = subprocess.run(args, capture_output=True, text=True, check=True)

    assert result.stdout == "two\nlines 42\n"

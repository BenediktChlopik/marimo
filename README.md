# marimo with value tracing

A fork of [marimo](https://github.com/marimo-team/marimo) 0.26.1 that shows
what every expression in a cell evaluated to, or raised. It is meant for AI
agents working in a notebook, and for the person watching them.

For marimo itself, see the [upstream README](https://github.com/marimo-team/marimo#readme)
and [docs](https://docs.marimo.io).

## What it looks like

```python
total = <<<round(<<<<<<price===19.5>>> * <<<quantity===3>>>===58.5>>>, 1)===58.5>>>
```

- `<<<expression===value>>>`: the expression's result
- `<<<expression==!Error: message>>>`: the exception it raised

The markers nest down to names, attributes and subscripts.

## Install and run

You need [uv](https://docs.astral.sh/uv/), Node.js and pnpm.

```bash
git clone https://github.com/BenediktChlopik/marimo
cd marimo
uv venv && source .venv/bin/activate
make fe
make py
MARIMO_TRACE_VALUES=1 .venv/bin/marimo edit notebook.py
```

Tracing is off by default. Turn it on with **Trace values** in the user settings
(under **Runtime**) or by setting `MARIMO_TRACE_VALUES` to `1`. A `# no-trace`
comment turns it off for one cell.

## Hy (branch `hy-support`)

Cells and whole notebooks can be written in [Hy](https://hylang.org). Install
it with `uv pip install hy`, then:

```bash
.venv/bin/marimo edit notebook.hy
.venv/bin/hy notebook.hy
```

```hy
(import marimo.hylang [run])
(require marimo.hylang [cell app-options])

(cell _
  (setv y (+ x 1))
  (print y))

(cell _ :source #[py[
x = 41]py])

(when (= __name__ "__main__")
  (run __file__))
```

A cell holds Hy forms, or Python code in a `:source` string. Cells run in
dependency order, not file order. In the editor, a Hy cell is written as
`mo.hy(r'''...''')`, also in `.py` notebooks.

- Opening a notebook expands its macros, so macro code runs before any cell.
- A macro is only visible in the cell that defines or requires it.
- Hy cells are not traced, and have no syntax highlighting.

## What changed

**In the editor:** a cell that has run has a **Code / Trace / Both** switch. The
trace says when the code has changed since the run, and survives a page reload.

**For agents:** `cell.trace` in code mode returns the same text.

| File | Change |
|---|---|
| `marimo/_ast/metaprogrammer.py` | New: the AST transformer |
| `marimo/_ast/instrument.py` | New: records values and renders traces |
| `marimo/_ast/compiler.py` | `compile_cell` accepts a `transform` hook |
| `marimo/_runtime/runtime.py` | Runs the instrumented copy of each cell |
| `marimo/_code_mode/_context.py` | Adds `NotebookCell.trace` |
| `marimo/_messaging/notification.py` | New `cell-trace` message |
| `marimo/_session/`, `marimo/_server/` | Replay traces, send them to editors only |
| `frontend/src/components/editor/cell/trace/` | The switch and trace view |
| `tests/_ast/test_instrument.py` | New tests |

The notebook's dependency graph and saved file stay as they were. The
[debugging guide](docs/guides/debugging.md#tracing-runtime-values) has the user
documentation.

## Limits

- Traces contain runtime data that an agent may send to its model provider.
  Redaction of secrets goes by variable names and is best-effort.
- Only the first 100 iterations of a loop and the first 100 calls of a function
  are traced (fewer in nested loops); the rest run unchanged, so loops show
  close to untraced speed. Exceptions are always reported.
- Functions that do almost nothing per call can be up to 1.5 times slower.
- Code that compiles Python bytecode needs `# no-trace`, except Numba's `jit`
  and `njit`.
- `python notebook.py` and test cells are not traced. `marimo run` never sends
  traces to viewers.
- With tracing on, `mo.cache`-decorated functions hash differently.

## License

Apache 2.0, as upstream. See [LICENSE](LICENSE).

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

You need [uv](https://docs.astral.sh/uv/), Node.js with npm, and pnpm.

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

A `.hy` notebook is written in [Hy](https://hylang.org), cell by cell, like a
Python notebook. Install Hy with `uv pip install hy`, then:

```bash
.venv/bin/marimo edit notebook.hy
.venv/bin/hy notebook.hy
```

The file is valid Hy:

```hy
(import marimo.hylang [run])
(require marimo.hylang [cell app-options])

(cell _
  (setv y (+ x 1))
  (print y))

(cell _
  (setv x 41))

(when (= __name__ "__main__")
  (run __file__))
```

Cells run in dependency order, not file order. The editor shows only the forms
inside `cell`. Markdown and SQL cells stay Python.

- Opening a notebook expands its macros, so macro code runs before any cell.
- A macro is only visible in the cell that defines or requires it.
- Hy cells are not traced.
- A cell that ends with `;` hides its output, as in Python.

## What changed

**In the editor:** a cell that has run has a **Code / Trace / Both** switch. The
trace says when the code has changed since the run, and survives a page reload.

**For agents:** `cell.trace` in code mode returns the same text.

The code is in files of its own: `marimo/_ast/metaprogrammer.py`,
`marimo/_ast/instrument.py`, `marimo/_runtime/tracing.py`,
`marimo/_session/state/cell_traces.py` and
`frontend/src/components/editor/cell/trace/`. marimo's own files only call it,
in a line or two each, so that upstream's changes merge without conflicts.

The notebook's dependency graph and saved file stay as they were. The
[debugging guide](../docs/guides/debugging.md#tracing-runtime-values) has the user
documentation.

## JEPA listener

`marimo.jepa` connects a notebook to the JEPA listener of
[bun-engine](https://github.com/BenediktChlopik/bun-engine) (a private
repository). It turns each message into one vector, predicts the next one, and
says whether a message is new, a repetition, or what was expected.

```python
from marimo.jepa import connect

jepa = connect("Why do sales drop in March?")
jepa.hear("Sales drop because of the holidays.")  # Heard(news=True, ...)
jepa.ahead()  # True if the likely next message has been said already
```

In code mode, an agent can pass it a cell's trace: `jepa.hear(cell.trace)`.

- **bun-engine:** set `BUN_ENGINE_DIR` to your checkout. Otherwise the first
  `connect()` fetches a copy with git; `python -m marimo.jepa` updates it and
  checks the connection.
- **Vectors:** they come from `bun-engine start embed` on port 8081. Pass
  another address with `connect(topic, url=...)`.
- **Learning:** the predictor starts after five sessions with 20 messages in
  all, and only if it beats simple guesses. Only vectors are saved, no text.
- **State changes:** marimo does not track them. Call `hear` and read the
  result in the same cell.

## Staying up to date

A GitHub Action merges upstream's `main` into `main` every day, and `main` into
`hy-support`. It needs a `SYNC_TOKEN` secret that may write contents and
workflows. The same by hand:

```bash
scripts/sync_upstream.sh
```

Generated files (`packages/openapi`, `marimo/_schemas/generated`) are rebuilt
from the merged code. On any other conflict, or if this fork's tests fail in
the Action, the branch stays as it was.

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

Apache 2.0, as upstream. See [LICENSE](../LICENSE).

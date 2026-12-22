# Debugging

## In the marimo editor

### Setting breakpoints with pdb

marimo supports pdb, the Python debugger. Set breakpoints in your code using
the built-in `breakpoint()` function. When the code execution reaches a
breakpoint, it will pause, and you can inspect variables, step through the
code, and evaluate expressions.

Here's a live example of how to use `breakpoint()` in a marimo notebook cell. Type
`help` in the debugger for a list of commands.

/// marimo-embed

```python
@app.cell
def _():
    # Compute triangle numbers
    triangle = 0
    triangle_count = 20
    for i in range(1, triangle_count):
        triangle += i # T_i = sum of 1..i
        # Debug at the 10th iteration
        # as a sanity check. Should be 55.
        if i == 10:
            breakpoint()
    return
```


///

!!! warning "The debugger blocks execution"

    When the debugger is active, you cannot execute cells. Remember to continue
    or quit the debugger to avoid hanging the notebook!

??? note "Adding breakpoints in the stack trace"
    Click the little bug icon in the stack trace to add breakpoints.

    <video muted controls playsinline width="100%" align="center" src="/_static/docs-pdb-breakpoint.webm" alt="Animation showing how to click the bug icon to add PDB breakpoints">
    </video>
    Clicking on the cell link will also take you to the cell where the error occurred.

### Live debugger

!!! warning "Experimental Feature"
    The live debugger is currently experimental and under active development. Features and APIs may change.

Enable **Debugger** under experimental settings to turn on a live debugger for
the notebook editor:

- Click a line in the gutter to set a breakpoint on it. Click it again to
  remove it. Breakpoints are session-only; they're not saved to the notebook
  file.
- While a cell is running, the line it's currently executing is highlighted.
- When execution reaches a breakpoint, the cell drops into `pdb` just like
  `breakpoint()` does.

This setting requires a page refresh to take effect.

### Postmortem debugging

If your code raises an exception, you can use postmortem debugging to inspect
the state of the program at the point where the exception occurred. Click on
the "Launch debugger" button as shown below:

<video muted controls playsinline width="100%" align="center" src="/_static/docs-postmortem-debugging.webm" alt="Video demonstrating postmortem debugging with the Launch debugger button">
</video>

## Debugging notebooks as scripts

Since marimo notebooks are standard Python files, you can run them as scripts
from the command line. The following command will run your marimo notebook and
drop you into the pdb debugger if an exception occurs, or if you hit a
breakpoint.

```bash
python -m pdb your_script.py
```

## Tracing runtime values

marimo can record what every expression in a cell evaluated to, or raised.
Value tracing is off by default. Turn it on with **Trace values** in the user
settings, under **Runtime**, or with an environment variable:

```bash
MARIMO_TRACE_VALUES=1 marimo edit notebook.py
```

The setting applies to each cell the next time it runs, and turning it off
removes the traces shown. It can also go in your `marimo.toml`:

```toml
[runtime]
trace_values = true
```

While the environment variable is set, tracing stays on.

A cell that has run then shows a **Code / Trace / Both** switch. The trace is
the cell's source with each result spliced in, nested down to names,
attributes and subscripts:

```python
total = <<<round(<<<<<<price===19.5>>> * <<<quantity===3>>>===58.5>>>, 1)===58.5>>>
```

`<<<expression===value>>>` is a result, and `<<<expression==!Error: message>>>`
is an exception. AI agents working in the notebook read the same text as
`cell.trace`.

To leave one cell untraced, add a `# no-trace` comment to it.

!!! warning

    A trace contains runtime data, which an AI agent may send to its model
    provider. Values assigned to names that look like secrets are redacted,
    but this is best-effort: don't trace cells that handle sensitive data.

Keep in mind:

- To stay close to untraced speed, only the first 100 iterations of a loop or
  comprehension and the first 100 calls of a function are traced; the rest run
  your code unchanged. Nested loops trace fewer (10, then 3, then 1 per entry).
  The end of the trace says where this happened. Exceptions are reported
  whenever they happen.
- A function that does almost nothing per call can still be up to 1.5 times
  slower. `async for` loops and async comprehensions are traced in full.
- Long values are shortened, and dataframes and arrays show their type and
  shape.
- Functions decorated with Numba's `jit` or `njit` are left as they are. Other
  tools that compile Python bytecode need `# no-trace`.
- Traces are shown only in the editor, never to viewers of `marimo run`.
  Scripts (`python notebook.py`) and test cells are not traced.

## Debugging with AI

marimo provides built-in integration with AI assistants to help you debug your
notebooks.

### Ask about notebook errors

When interacting with the AI chat, you can reference the notebook "Errors" with
the `@-symbol` to bring in comprehensive error information from your notebook,
making it easier to get targeted debugging help.

![Notebook Errors context in marimo](../_static/docs-notebook-errors-context.png)

### Best practices for AI-assisted debugging

**Provide context beyond just the error.** Include information about:
- What you were trying to accomplish
- Recent changes you made to the notebook
- Whether the error is new or recurring
- Related cells that might be involved

**Leverage marimo's debugging tools alongside AI.** Use marimo's [dataflow
tools](../guides/troubleshooting.md#verify-cell-connections) to understand cell
relationships, then share this information with AI assistants for more targeted
advice.

**Ask specific questions.** Instead of "Why is this broken?", try:
- "Why might this reactivity issue be occurring between these cells?"
- "How can I fix this import error in my marimo notebook?"
- "What's the best way to debug this performance issue in my data processing pipeline?"

!!! tip
    AI assistants are particularly helpful for explaining marimo-specific
    concepts like reactive execution, cell dependencies, and the differences
    between marimo notebooks and traditional Jupyter notebooks.

## Integrating with external IDEs

marimo supports debugging with IDEs, like VS Code, which natively support the
`debugpy` library. This allows you to set breakpoints, step through code, and
inspect variables directly from your IDE.

### Running as scripts

You can debug marimo notebooks in VS Code using the following `launch.json`.
This launch configuration will debug a marimo notebook executing it as a
[script](./scripts.md).

```json
{
  "version": "0.2.0",
  "configurations": [
    {
      "type": "python",
      "request": "launch",
      "name": "marimo Debug: script mode",
      "program": "${file}",
      "debugOptions": [
          "--ignore", "*/site-packages/marimo/*"
      ]
    },
  ]
}
```

### Interactive development

Edit mode debugging allows the marimo editor to trigger breakpoints set in an
IDE like VS Code. Running in this mode will automatically start your notebook in
[watch mode](./editor_features/watching.md). Note that the file state and
editor must be consistent for break points to correctly work. If debugging is
not acting as expected, force a notebook save and toggle the relevant
breakpoints.

Use the following `launch.json` configuration to enable edit mode debugging:

```json
{
  "version": "0.2.0",
  "configurations": [
    {
        "type": "debugpy",
        "request": "launch",
        "name": "marimo Debug: edit mode",
        "program": "${file}",
        "console": "integratedTerminal",
        "cwd": "${workspaceFolder}",
        "env": {
            "MARIMO_SCRIPT_EDIT": "1"
        },
        "justMyCode": false
    }
  ]
}
```

<video muted controls loop playsinline width="100%" align="center" src="/_static/docs-debugpy-edit-mode.webm" alt="Video showing debugpy edit mode debugging with VS Code hitting marimo breakpoints">
</video>

!!! note
    This will disable marimo's internal debugging features.

!!! danger
    This mode is blocking in VS Code, so you will need to interact with the
    debugger in your editor to regain control of the marimo notebook.

# Copyright 2026 Marimo. All rights reserved.
"""Value tracing for one kernel; see `marimo._ast.instrument`.

Everything the kernel needs is here, so that `runtime.py` only calls it.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from marimo._ast.instrument import ENABLE_ENV_VAR, Tracer, publish_trace
from marimo._runtime.context.types import safe_get_context
from marimo._runtime.context.utils import get_mode

if TYPE_CHECKING:
    from marimo._ast.cell import CellImpl
    from marimo._config.config_schema import MarimoConfig
    from marimo._runtime.executor import Executor
    from marimo._runtime.runtime import Kernel
    from marimo._types.globals import MutableGlobals
    from marimo._types.ids import CellId_t


class KernelTracing:
    """Turns tracing on and off and runs cells traced while it is on."""

    def __init__(self, kernel: Kernel) -> None:
        self.tracer: Tracer | None = None
        self._kernel = kernel
        kernel._hooks.add_pre_execution(self._clear)

    def update(self, config: MarimoConfig) -> None:
        """Apply the setting. Takes effect on each cell's next run."""
        wanted = config.runtime.trace_values is True or os.environ.get(
            ENABLE_ENV_VAR, ""
        ).lower() in ("1", "true")
        if wanted and self.tracer is None:
            self.tracer = Tracer(
                self._kernel.globals, self._kernel.graph.cells
            )
        elif not wanted and self.tracer is not None:
            self.tracer = None
            for cell in self._kernel.graph.cells.values():
                publish_trace(cell, None)

    def executor(self, executor: Executor) -> Executor:
        """Wrap the kernel's executor, which lives as long as the kernel."""
        return TracingExecutor(self, executor)

    def _clear(self, cell: CellImpl, _ctx: Any) -> None:
        if self.tracer is not None:
            self.tracer.clear(cell)


class TracingExecutor:
    """Runs a cell's instrumented code through the kernel's own executor."""

    def __init__(self, tracing: KernelTracing, executor: Executor) -> None:
        self.name = executor.name
        self._tracing = tracing
        self._executor = executor

    def _active(self) -> Tracer | None:
        # Apps have no reader for traces, so they don't pay for them.
        return None if get_mode() == "run" else self._tracing.tracer

    def execute_cell(self, cell: CellImpl, glbls: MutableGlobals) -> Any:
        tracer = self._active()
        if tracer is None:
            return self._executor.execute_cell(cell, glbls)
        with tracer.running(cell, glbls) as traced:
            return self._executor.execute_cell(traced, glbls)

    async def execute_cell_async(
        self, cell: CellImpl, glbls: MutableGlobals
    ) -> Any:
        tracer = self._active()
        if tracer is None:
            return await self._executor.execute_cell_async(cell, glbls)
        with tracer.running(cell, glbls) as traced:
            return await self._executor.execute_cell_async(traced, glbls)


def current_trace(cell_id: CellId_t, code: str) -> str | None:
    """A cell's trace from the running kernel, or None if it has none."""
    from marimo._runtime.context.kernel_context import KernelRuntimeContext

    ctx = safe_get_context()
    if not isinstance(ctx, KernelRuntimeContext):
        return None
    tracer = ctx._kernel.tracing.tracer
    return None if tracer is None else tracer.digest(cell_id, code)

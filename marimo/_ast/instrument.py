# Copyright 2026 Marimo. All rights reserved.
"""Record what every expression in a cell evaluated to, for agents to read.

Off unless `MARIMO_TRACE_VALUES=1`. The kernel then owns one `Tracer`, which
wraps its executor. Each cell is compiled a second time, instrumented by
`ASTMetaprogrammer`, and that code runs in place of the native code. The
native `CellImpl` is not modified, so the dataflow graph and the cell hashes
used by `mo.cache` stay the same.

`Tracer.digest(cell_id)` returns the cell's source with results spliced in:

    y = <<<<<<int(<<<x===4.0>>>)===4>>> + 1===5>>>
    z = <<<int(<<<s==='abc'>>>)==!ValueError: invalid literal ...>>>

A cell that contains the comment `# no-trace` runs natively. Use it for code
that inspects its own bytecode, such as numba functions.
"""

from __future__ import annotations

import ast
import inspect
import itertools
import os
import re
import reprlib
import sys
import threading
import zlib
from collections import defaultdict
from dataclasses import replace
from functools import partial
from types import GeneratorType, ModuleType
from typing import TYPE_CHECKING, Any, cast

from marimo import _loggers
from marimo._ast.compiler import cell_id_from_filename, compile_cell
from marimo._ast.hy_cells import hy_source
from marimo._ast.metaprogrammer import (
    ATOMS_TO_TRACE,
    BUDGETS,
    TRACE_AFTER_EXPRESSION_FUNCTION_NAME,
    TRACE_BEFORE_EXPRESSION_FUNCTION_NAME,
    TRACE_ENTER_REGION_FUNCTION_NAME,
    TRACE_EXECUTION_ID_NAME,
    TRACE_HEAD_FUNCTION_NAME,
    TRACE_ITER_FUNCTION_NAME,
    TRACE_LEFT_NAME,
    TRACE_SEGMENTS_FUNCTION_NAME,
    TRACE_START_FUNCTION_FUNCTION_NAME,
    TRACE_STATEMENT_FUNCTION_NAME,
    TRACE_TAKE_FUNCTION_NAME,
    TRACE_TICKS_FUNCTION_NAME,
    ASTMetaprogrammer,
    ValueBucket,
)
from marimo._ast.variables import demangle_locals_in_text
from marimo._messaging.notification import CellTraceNotification
from marimo._messaging.notification_utils import broadcast_notification
from marimo._runtime.context.utils import get_mode
from marimo._runtime.scratch import SCRATCH_CELL_ID

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from marimo._ast.cell import CellImpl, SourcePosition
    from marimo._runtime.executor import Executor
    from marimo._types.globals import MutableGlobals
    from marimo._types.ids import CellId_t

LOGGER = _loggers.marimo_logger()

ENABLE_ENV_VAR = "MARIMO_TRACE_VALUES"
OPT_OUT = re.compile(r"#\s*no-trace\b")

MAX_VALUE = 120
_DEFERRED = frozenset({int, float, bool, type(None)})
MAX_DIGEST = 20_000
# Best effort: hides values of expressions whose source looks like a secret.
_SECRET = re.compile(
    r"passw|secret|api_?key|access_?key|private_?key|auth_?token|access_?token",
    re.IGNORECASE,
)

# A node id is `block << _BLOCK_BITS | counter`; the block identifies the cell
# and its source, which keeps ids the same across runs and kernel restarts.
_BLOCK_BITS = 20

# Iterables whose length can be reported next to the traced count.
_SIZED = (range, list, tuple, str, dict, set, frozenset)


# --- values -----------------------------------------------------------------


class _Failure(str):
    """The text of an exception, stored in place of a value."""

    __slots__ = ()


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_VALUE else text[: MAX_VALUE - 1] + "…"


class _Repr(reprlib.Repr):
    def __init__(self) -> None:
        super().__init__()
        self.maxstring = self.maxother = self.maxlong = MAX_VALUE
        self.maxlist = self.maxtuple = self.maxset = self.maxdict = 5
        self.maxlevel = 3

    def repr1(self, x: Any, level: int) -> str:
        # Dataframes and arrays: type and shape, never the contents.
        shape = getattr(type(x), "shape", None) and x.shape
        if isinstance(shape, tuple) and shape:
            return f"{type(x).__name__}{shape}"
        return super().repr1(x, level)


_repr = _Repr()


def summarize(value: Any) -> str:
    try:
        return _clip(_repr.repr(value))
    except Exception:
        return f"<{type(value).__name__}: repr failed>"


# --- runtime hooks ----------------------------------------------------------


class _Run:
    """One execution of a cell body or function: its open expressions."""

    __slots__ = ("id", "stack")
    _ids = itertools.count()

    def __init__(self) -> None:
        self.id = next(self._ids)
        self.stack: list[int] = []

    def __reduce__(self) -> Any:
        return _Run, ()


class _Statement:
    """Context manager around a statement; notes which expression raised."""

    __slots__ = ("depth", "node_id", "run", "tracer")

    def __init__(self, tracer: Tracer | None, node_id: int, run: _Run) -> None:
        self.tracer = tracer
        self.node_id = node_id
        self.run = run

    def __enter__(self) -> None:
        self.depth = len(self.run.stack)

    def __exit__(
        self, _type: object, exc: BaseException | None, _tb: object
    ) -> None:
        stack = self.run.stack
        if exc is not None and self.tracer is not None:
            # The innermost expression still open is the one that raised.
            # Skip expressions of other cells, such as an imported lambda's.
            node_id = _innermost(
                stack[self.depth :], self.node_id >> _BLOCK_BITS, self.node_id
            )
            self.tracer.record_failure(self.run, node_id, exc)
        del stack[self.depth :]


class _Hook(partial):  # type: ignore[type-arg]
    """A function that instrumented code finds in the kernel's globals.

    A `partial`, so that calling it costs no Python frame. Pickles to a
    do-nothing version, so notebook functions can still be sent to other
    processes.
    """

    name: str

    def __reduce__(self) -> Any:
        return _detached_hook, (self.name,)


def _hook(name: str, fn: Callable[..., Any]) -> _Hook:
    hook = _Hook(fn)
    hook.name = name
    return hook


_DETACHED: dict[str, Callable[..., Any]] = {
    TRACE_START_FUNCTION_FUNCTION_NAME: lambda *_: _Run(),
    TRACE_STATEMENT_FUNCTION_NAME: lambda node_id, run: _Statement(
        None, node_id, run
    ),
    TRACE_BEFORE_EXPRESSION_FUNCTION_NAME: lambda *_: None,
    TRACE_AFTER_EXPRESSION_FUNCTION_NAME: lambda _, value: value,
    TRACE_ENTER_REGION_FUNCTION_NAME: lambda *_: None,
    TRACE_TAKE_FUNCTION_NAME: lambda _: False,
    TRACE_ITER_FUNCTION_NAME: lambda _, iterable: iter(iterable),
    TRACE_HEAD_FUNCTION_NAME: lambda *_: (),
    TRACE_TICKS_FUNCTION_NAME: lambda *_: (),
    TRACE_SEGMENTS_FUNCTION_NAME: lambda _, iterable, __: (
        (False, iter(iterable)),
    ),
}


def _detached_hook(name: str) -> _Hook:
    return _hook(name, _DETACHED[name])


# --- one cell ---------------------------------------------------------------

Span = tuple[int, int]


def _innermost(stack: list[int], block: int, default: int) -> int:
    return next(
        (n for n in reversed(stack) if n >> _BLOCK_BITS == block), default
    )


class CellTrace:
    """The instrumented code of one version of a cell, and its values."""

    def __init__(self, cell: CellImpl, block: int) -> None:
        self.code = cell.code
        self.block = block
        self._source = cell.code.replace("\u00a0", " ").encode()
        self._programmer = ASTMetaprogrammer(
            block << _BLOCK_BITS, trace_breakpoints=False
        )
        self._registry = self._programmer.registry
        self.bucket = ValueBucket(self._registry)
        self.atoms: set[int] = set()
        self._spans: dict[int, Span] = {}
        # Sampled regions that used up a budget, and known iterable lengths.
        self.exhausted: dict[int, int] = {}
        self.totals: dict[int, int] = {}

        # Compile against the same file as the native code, so that tracebacks
        # match: the notebook in run mode and for embedded apps.
        assert cell.body is not None
        filename: str | None = cell.body.co_filename
        if cell_id_from_filename(cell.body.co_filename) is not None:
            filename = None
        compiled = compile_cell(
            cell.code,
            cell_id=cell.cell_id,
            filename=filename,
            transform=self._transform,
        )
        self.region_of = self._registry.node_to_region
        assert compiled.body is not None
        self.filename = compiled.body.co_filename
        self.body = compiled.body
        self.last_expr = compiled.last_expr

    def _transform(
        self,
        module: ast.Module,
        expr: ast.Expression,
        position: SourcePosition | None,
    ) -> None:
        hidden = _unrenderable(module) | _unrenderable(expr)
        self._programmer.instrument_module(module)
        self._programmer.instrument_expression(expr)

        starts = [0]
        for line in self._source.split(b"\n"):
            starts.append(starts[-1] + len(line) + 1)
        # In run mode, positions refer to the notebook file.
        self._lines = lines = position.lineno if position else 0
        self._cols = cols = position.col_offset if position else 0
        self._starts = starts
        for node_id, traced in self._registry.id_to_node.items():
            node = cast("ast.expr", traced)
            if isinstance(node, ATOMS_TO_TRACE):
                self.atoms.add(node_id)
            if node in hidden or isinstance(node, ast.Try):
                continue
            end = _header_end(node)
            self._spans[node_id] = (
                starts[node.lineno - lines - 1] + node.col_offset - cols,
                starts[end.end_lineno - lines - 1] + end.end_col_offset - cols,
            )

    def clear(self) -> None:
        self.bucket.values.clear()
        self.exhausted.clear()
        self.totals.clear()

    def calls(self) -> list[int]:
        """Regions whose budget counts calls: functions and lambdas."""
        return [
            region
            for region, owner in self._programmer.sampled.items()
            if isinstance(
                owner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
            )
        ]

    def forget_around(self, span: Span) -> None:
        """Drop the values of the loop or function around `span`.

        It failed in untraced code, so they are from an earlier iteration.
        """
        start, end = span
        around = [
            (stop - begin, begin, stop)
            for begin, stop in map(self._owner_span, self._programmer.sampled)
            if begin <= start and end <= stop
        ]
        if not around:
            return
        _, begin, stop = min(around)
        for values in self.bucket.values.values():
            for other in list(values):
                inner = self._spans.get(other)
                if inner and begin <= inner[0] and inner[1] <= stop:
                    del values[other]

    def _owner_span(self, region: int) -> Span:
        node = cast("ast.expr", self._programmer.sampled[region])
        return self._offsets(
            node.lineno, node.end_lineno, node.col_offset, node.end_col_offset
        ) or (0, 0)

    def frames(self, exc: BaseException) -> list[Span]:
        """Where each of this cell's frames was, outermost first."""
        spans, tb = [], exc.__traceback__
        while tb is not None:
            code = tb.tb_frame.f_code
            if code.co_filename == self.filename:
                positions = next(
                    itertools.islice(
                        code.co_positions(), tb.tb_lasti // 2, None
                    )
                )
                span = self._offsets(*positions)
                if span is not None:
                    spans.append(span)
            tb = tb.tb_next
        return spans

    def locate(self, span: Span) -> int | None:
        """The smallest traced expression around `span`."""
        around = [
            (end - start, node_id)
            for node_id, (start, end) in self._spans.items()
            if start <= span[0]
            and span[1] <= end
            and isinstance(self._registry.id_to_node[node_id], ast.expr)
        ]
        return min(around)[1] if around else None

    def _offsets(
        self,
        lineno: int | None,
        end_lineno: int | None,
        col: int | None,
        end_col: int | None,
    ) -> Span | None:
        if (
            lineno is None
            or end_lineno is None
            or col is None
            or end_col is None
        ):
            return None
        first = lineno - self._lines - 1
        last = end_lineno - self._lines - 1
        # Another cell of the same notebook file is outside the source.
        if not 0 <= first <= last < len(self._starts) - 1:
            return None
        return (
            self._starts[first] + col - self._cols,
            self._starts[last] + end_col - self._cols,
        )

    def _sampling_notes(self) -> str:
        notes = []
        calls = set(self.calls())
        for region, budget in sorted(self.exhausted.items()):
            total = self.totals.get(region)
            if total is not None and total <= budget:
                continue
            owner = cast("ast.expr", self._programmer.sampled[region])
            kind = "calls" if region in calls else "iterations"
            of = "" if total is None else f" of {total}"
            notes.append(
                f"\n# line {owner.lineno - self._lines}: "
                f"traced the first {budget}{of} {kind}"
            )
        return "".join(notes)

    def digest(self) -> str:
        results: dict[Span, str] = {}
        for values in list(self.bucket.values.values()):
            for node_id, value in values.copy().items():
                # Values of `_DEFERRED` types are stored as they are.
                text = value if isinstance(value, str) else summarize(value)
                span = self._spans.get(node_id)
                # A statement and its only expression can share a span.
                if span is None or isinstance(results.get(span), _Failure):
                    continue
                results[span] = text
        text = _annotate(self._source, results)
        if len(text) > MAX_DIGEST:
            text = text[:MAX_DIGEST] + "\n… (truncated)"
        return text + self._sampling_notes()


def _unrenderable(tree: ast.AST) -> set[ast.AST]:
    """Nodes whose position does not mark a piece of source to annotate."""
    nodes: set[ast.AST] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FormattedValue):
            nodes.add(node)
        elif isinstance(node, ast.JoinedStr):
            inner = set(ast.walk(node)) - {node}
            # Before 3.12, positions inside f-strings are wrong. A format
            # spec is a JoinedStr too, but not a string literal.
            nodes |= (
                inner
                if sys.version_info < (3, 12)
                else {n for n in inner if isinstance(n, ast.JoinedStr)}
            )
    return nodes


def _header_end(node: ast.AST) -> Any:
    """The last node of a compound statement's header, or the node itself."""
    if not isinstance(node, ast.stmt):
        return node
    if isinstance(node, (ast.For, ast.AsyncFor)):
        return node.iter
    if isinstance(node, (ast.If, ast.While)):
        return node.test
    if isinstance(node, (ast.With, ast.AsyncWith)):
        return node.items[-1].optional_vars or node.items[-1].context_expr
    if isinstance(node, ast.Match):
        return node.subject
    return node


def _annotate(source: bytes, results: dict[Span, str]) -> str:
    """Splice results into the source, innermost first."""
    # Ordered so that a span directly precedes the spans it contains.
    order = sorted(results, key=lambda s: (s[0], -s[1]))
    index = 0

    def render(start: int, end: int) -> str:
        nonlocal index
        parts, position = [], start
        while index < len(order) and order[index][0] < end:
            span = order[index]
            index += 1
            if span[0] < position or span[1] > end:
                continue
            parts.append(source[position : span[0]].decode())
            raw = source[span[0] : span[1]].decode()
            text = render(*span)
            result = results[span]
            if isinstance(result, _Failure):
                text = f"<<<{text}==!{result}>>>"
            elif _SECRET.search(raw):
                text = f"<<<{text}===<redacted>>>>"
            elif result != raw:
                text = f"<<<{text}==={result}>>>"
            parts.append(text)
            position = span[1]
        parts.append(source[position:end].decode())
        return "".join(parts)

    return render(0, len(source))


# --- one kernel -------------------------------------------------------------


class Tracer:
    """Owns the traces of one kernel's cells."""

    def __init__(self, glbls: MutableGlobals) -> None:
        self._cells: dict[CellId_t, CellTrace | None] = {}
        self._code: dict[CellId_t, str] = {}
        self._blocks: dict[int, CellTrace] = {}
        # Set while a value is summarized: its `__repr__` may be instrumented.
        self._local = threading.local()
        # Traced calls that each function may still make.
        self._left: defaultdict[int, int] = defaultdict(int)
        self._wrapped: TracingExecutor | None = None
        hooks: dict[str, Callable[..., Any]] = {
            TRACE_START_FUNCTION_FUNCTION_NAME: lambda *_: _Run(),
            TRACE_STATEMENT_FUNCTION_NAME: self._statement,
            TRACE_BEFORE_EXPRESSION_FUNCTION_NAME: self._before,
            TRACE_AFTER_EXPRESSION_FUNCTION_NAME: self._after,
            TRACE_ENTER_REGION_FUNCTION_NAME: self._enter_region,
            TRACE_TAKE_FUNCTION_NAME: self._take,
            TRACE_ITER_FUNCTION_NAME: self._iter,
            TRACE_HEAD_FUNCTION_NAME: self._head,
            TRACE_TICKS_FUNCTION_NAME: self._ticks,
            TRACE_SEGMENTS_FUNCTION_NAME: self._segments,
        }
        self._globals = {name: _hook(name, fn) for name, fn in hooks.items()}
        self.install(glbls)

    def install(self, glbls: MutableGlobals) -> None:
        """Make the hooks visible to instrumented code."""
        glbls.update(self._globals)
        glbls[TRACE_LEFT_NAME] = self._left
        glbls.setdefault(TRACE_EXECUTION_ID_NAME, _Run())

    def wrap(self, executor: Executor) -> Executor:
        if self._wrapped is None:
            self._wrapped = TracingExecutor(self, executor)
        return self._wrapped

    def clear(self, cell: CellImpl, _ctx: Any = None) -> None:
        """Pre-execution hook: drop the values of the cell's last run.

        Needed on top of the prologue for runs that never reach the body,
        such as a cell restored from the cache.
        """
        trace = self._cells.get(cell.cell_id)
        if trace is not None:
            trace.clear()
            self._refill(trace)

    def _refill(self, trace: CellTrace) -> None:
        self._left.update(dict.fromkeys(trace.calls(), BUDGETS[0]))

    def forget(self, cell_id: CellId_t) -> None:
        """Release the trace of a cell that was deleted or replaced."""
        self._code.pop(cell_id, None)
        old = self._cells.pop(cell_id, None)
        if old is not None:
            self._blocks.pop(old.block, None)

    def digest(self, cell_id: CellId_t, code: str) -> str | None:
        """The annotated source, or None if this code was not traced."""
        trace = self._cells.get(cell_id)
        if trace is None or trace.code != code:
            return None
        self._local.busy = True
        try:
            return trace.digest()
        finally:
            self._local.busy = False

    # -- compile --

    def instrumented(self, cell: CellImpl) -> CellImpl:
        """The cell with instrumented code, or the cell itself."""
        cell_id = cell.cell_id
        if cell.body is None or cell._test or cell_id == SCRATCH_CELL_ID:
            return cell
        # Instrumenting a Hy cell's Python source would replace its code.
        if hy_source(ast.parse(cell.code)) is not None:
            return cell
        if self._code.get(cell_id) != cell.code:
            self.forget(cell_id)
            self._code[cell_id] = cell.code
            self._cells[cell_id] = trace = self._compile(cell)
            if trace is not None:
                self._blocks[trace.block] = trace
                self._refill(trace)
        trace = self._cells[cell_id]
        if trace is None:
            return cell
        return replace(cell, body=trace.body, last_expr=trace.last_expr)

    def _compile(self, cell: CellImpl) -> CellTrace | None:
        if OPT_OUT.search(cell.code):
            return None
        block = zlib.crc32(f"{cell.cell_id}\0{cell.code}".encode())
        while block in self._blocks:
            block += 1
        try:
            return CellTrace(cell, block)
        except Exception as e:
            LOGGER.warning(
                "Could not trace cell %s, running it untraced: %r",
                cell.cell_id,
                e,
            )
            return None

    def block(self, cell: CellImpl, traced: CellImpl) -> int | None:
        """The block of the trace whose code ran, if any."""
        trace = self._cells.get(cell.cell_id)
        return None if traced is cell or trace is None else trace.block

    # -- hooks --

    def _trace_of(self, region_id: int) -> CellTrace | None:
        return self._blocks.get(region_id >> _BLOCK_BITS)

    def _take(self, region_id: int) -> bool:
        """Use up one traced call."""
        trace = self._trace_of(region_id)
        left = max(self._left[region_id] - 1, 0)
        self._left[region_id] = left
        if trace is not None and not left:
            trace.exhausted[region_id] = BUDGETS[0]
        return trace is not None

    def _iter(self, region_id: int, iterable: Any) -> Any:
        iterator = iter(iterable)
        trace = self._trace_of(region_id)
        if trace is not None and type(iterable) in _SIZED:
            trace.totals[region_id] = len(iterable)
        return iterator

    def _head(
        self, region_id: int, iterator: Any, budget: int
    ) -> Iterator[Any]:
        """The items to trace. Takes no more from `iterator` than it yields."""
        for number, item in zip(range(1, budget + 1), iterator, strict=False):
            trace = self._trace_of(region_id)
            if number == budget and trace is not None:
                trace.exhausted[region_id] = budget
            yield item

    def _ticks(self, region_id: int, budget: int) -> Iterator[Any]:
        return self._head(region_id, itertools.repeat(None), budget)

    def _segments(
        self, region_id: int, iterable: Any, budget: int
    ) -> tuple[tuple[bool, Any], ...]:
        iterator = self._iter(region_id, iterable)
        return (
            (True, self._head(region_id, iterator, budget)),
            (False, iterator),
        )

    def _statement(self, node_id: int, run: _Run) -> _Statement:
        return _Statement(self, node_id, run)

    def _enter_region(self, region_id: int, run: _Run) -> None:
        trace = self._blocks.get(region_id >> _BLOCK_BITS)
        if trace is not None:
            trace.bucket.apply_event(("enter", run.id, region_id))

    def _before(self, node_id: int, run: _Run) -> tuple[int, _Run, int]:
        run.stack.append(node_id)
        return node_id, run, len(run.stack) - 1

    def _after(self, token: tuple[int, _Run, int], value: Any) -> Any:
        node_id, run, depth = token
        del run.stack[depth:]
        trace = self._blocks.get(node_id >> _BLOCK_BITS)
        if trace is None or isinstance(value, GeneratorType):
            return value
        if type(value) in _DEFERRED:
            # Immutable and cheap to keep: summarize only when read.
            region = trace.region_of.get(node_id)
            if region is not None:
                trace.bucket.values.setdefault(region, {})[node_id] = value
            return value
        if inspect.isroutine(value) or (
            node_id in trace.atoms and isinstance(value, (ModuleType, type))
        ):
            return value  # `np`, `len`, a lambda: says nothing new
        self._record(trace, run, node_id, lambda: summarize(value))
        return value

    def record_failure(
        self, run: _Run, node_id: int, exc: BaseException
    ) -> None:
        # Enclosing statements see the same exception as it propagates.
        if getattr(exc, "_marimo_traced_run", None) == run.id:
            return
        trace = self._blocks.get(node_id >> _BLOCK_BITS)
        if trace is None or isinstance(exc, GeneratorExit):
            return
        try:
            exc._marimo_traced_run = run.id  # type: ignore[attr-defined]
        except Exception:
            pass

        frames = trace.frames(exc)
        located = trace.locate(frames[-1]) if frames else None
        if located is not None and located != node_id:
            for span in frames:
                trace.forget_around(span)
            node_id = located

        def text() -> str:
            message = _clip(demangle_locals_in_text(str(exc)))
            name = type(exc).__name__
            return _Failure(f"{name}: {message}" if message else name)

        self._record(trace, run, node_id, text)

    def _record(
        self,
        trace: CellTrace,
        run: _Run,
        node_id: int,
        text: Callable[[], str],
    ) -> None:
        if getattr(self._local, "busy", False):
            return
        self._local.busy = True
        try:
            trace.bucket.apply_event(("value", run.id, node_id, text()))
        except Exception as e:  # tracing must never break a cell
            LOGGER.debug("Failed to record a value: %r", e)
        finally:
            self._local.busy = False


class TracingExecutor:
    """Runs a cell's instrumented code through the kernel's own executor."""

    def __init__(self, tracer: Tracer, executor: Executor) -> None:
        self.name = executor.name
        self._tracer = tracer
        self._executor = executor

    def execute_cell(self, cell: CellImpl, glbls: MutableGlobals) -> Any:
        traced = self._prepare(cell, glbls)
        try:
            return self._executor.execute_cell(traced, glbls)
        except BaseException as e:
            self._fail(self._tracer.block(cell, traced), glbls, e)
            raise
        finally:
            _publish(cell, self._tracer)

    async def execute_cell_async(
        self, cell: CellImpl, glbls: MutableGlobals
    ) -> Any:
        traced = self._prepare(cell, glbls)
        try:
            return await self._executor.execute_cell_async(traced, glbls)
        except BaseException as e:
            self._fail(self._tracer.block(cell, traced), glbls, e)
            raise
        finally:
            _publish(cell, self._tracer)

    def _prepare(self, cell: CellImpl, glbls: MutableGlobals) -> CellImpl:
        # Strict execution replaces the globals before every cell.
        self._tracer.install(glbls)
        traced = self._tracer.instrumented(cell)
        # Drop the previous run's trace while this one is in flight.
        _publish(cell, None)
        return traced

    def _fail(
        self, traced: int | None, glbls: MutableGlobals, error: BaseException
    ) -> None:
        """Record a failure of the trailing expression.

        It is not a statement, so no `_Statement` has seen the exception.
        """
        run = glbls.get(TRACE_EXECUTION_ID_NAME)
        if traced is not None and isinstance(run, _Run) and run.stack:
            exc = error.__cause__ or error
            node_id = _innermost(run.stack, traced, run.stack[-1])
            self._tracer.record_failure(run, node_id, exc)
            run.stack.clear()


def _publish(cell: CellImpl, tracer: Tracer | None) -> None:
    """Send a cell's trace to the editor, or remove it.

    Only in edit mode: a trace contains source code, which app viewers must
    not receive.
    """
    if cell.cell_id == SCRATCH_CELL_ID or get_mode() != "edit":
        return
    try:
        text = tracer.digest(cell.cell_id, cell.code) if tracer else None
        broadcast_notification(
            CellTraceNotification(
                cell_id=cell.cell_id, code=cell.code, trace=text
            )
        )
    except Exception as e:  # tracing must never break a cell
        LOGGER.debug("Failed to publish a trace: %r", e)


def clear_published_trace(cell: CellImpl) -> None:
    """Remove a cell's trace from the editor."""
    _publish(cell, None)


def tracing_enabled(configured: bool) -> bool:
    """Whether the setting or the environment variable asks for tracing."""
    return configured or os.environ.get(ENABLE_ENV_VAR, "").lower() in (
        "1",
        "true",
    )

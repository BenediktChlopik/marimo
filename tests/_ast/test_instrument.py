# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from marimo._ast.instrument import ENABLE_ENV_VAR
from marimo._messaging.notification import CellTraceNotification
from marimo._runtime.commands import (
    ExecuteCellCommand,
    UpdateUserConfigCommand,
)
from marimo._server.api.endpoints.ws.notification_filter import (
    should_filter_operation,
)
from marimo._server.host.events import notification_event
from marimo._session.state.session_view import SessionView
from marimo._types.ids import CellId_t
from tests.conftest import mocked_kernel_session

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from marimo._runtime.runtime import Kernel


def cmd(cell_id: str, code: str) -> ExecuteCellCommand:
    return ExecuteCellCommand(cell_id=CellId_t(cell_id), code=code)


def digest(k: Kernel, cell_id: str) -> str | None:
    assert k.tracing.tracer is not None
    cell = k.graph.cells[CellId_t(cell_id)]
    return k.tracing.tracer.digest(cell.cell_id, cell.code)


@pytest.fixture(params=["autorun", "strict", "lazy"])
def traced(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Generator[Kernel, None, None]:
    monkeypatch.setenv(ENABLE_ENV_VAR, "1")
    kwargs = {
        "autorun": {},
        "strict": {"execution_type": "strict", "reactive_mode": "autorun"},
        "lazy": {"execution_type": "relaxed", "reactive_mode": "lazy"},
    }[request.param]
    with mocked_kernel_session(**kwargs) as tk:
        yield tk.kernel


@pytest.fixture
def untraced_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENABLE_ENV_VAR, raising=False)


def test_off_by_default(untraced_env: None, k: Kernel) -> None:
    del untraced_env
    assert k.tracing.tracer is None


async def test_values_nest_to_the_atoms(traced: Kernel) -> None:
    await traced.run([cmd("a", "x = 4.0"), cmd("b", "y = int(x) + 1")])
    assert traced.globals["y"] == 5
    assert (
        digest(traced, "b") == "y = <<<<<<int(<<<x===4.0>>>)===4>>> + 1===5>>>"
    )


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        # statement
        (
            "s = 'abc'\ny = int(s) + 1",
            (
                "s = 'abc'\ny = <<<int(<<<s==='abc'>>>)==!ValueError: invalid "
                "literal for int() with base 10: 'abc'>>> + 1"
            ),
        ),
        # trailing expression
        (
            "d = {}\nd['k']",
            "d = {}\n<<<<<<d==={}>>>['k']==!KeyError: 'k'>>>",
        ),
        # undefined private name is shown as written
        (
            "_a + 1",
            "<<<_a==!NameError: name '_a' is not defined>>> + 1",
        ),
    ],
)
async def test_exceptions(traced: Kernel, code: str, expected: str) -> None:
    await traced.run([cmd("a", code)])
    assert digest(traced, "a") == expected


async def test_error_inside_a_function(traced: Kernel) -> None:
    await traced.run(
        [cmd("a", "def f(n):\n    return 1 / n"), cmd("b", "r = f(0)")]
    )
    assert "==!ZeroDivisionError" in digest(traced, "b")
    assert "return <<<1 / <<<n===0>>>==!Zero" in digest(traced, "a")


async def test_error_inside_another_cells_lambda(traced: Kernel) -> None:
    await traced.run([cmd("a", "f = lambda n: 1 / n"), cmd("b", "r = f(0)")])
    assert digest(traced, "b") == (
        "r = <<<f(0)==!ZeroDivisionError: division by zero>>>"
    )


async def test_rerun_drops_old_values(traced: Kernel) -> None:
    code = "if flag:\n    a = len('xx')"
    await traced.run([cmd("f", "flag = True"), cmd("a", code)])
    assert "===2>>>" in digest(traced, "a")
    await traced.run([cmd("f", "flag = False")])
    await traced.run([cmd("a", code)])
    assert digest(traced, "a") == "if <<<flag===False>>>:\n    a = len('xx')"


async def test_loop_shows_last_iteration(traced: Kernel) -> None:
    await traced.run([cmd("a", "for i in range(3):\n    j = i * 2")])
    assert "<<<<<<i===2>>> * 2===4>>>" in digest(traced, "a")


@pytest.mark.parametrize(
    "code",
    [
        (
            '"""doc"""\nfrom __future__ import annotations\nx: int = 1\n'
            "def f(a: list[int]) -> int:\n    return a[0]\n"
            "assert f.__annotations__ == {'a': 'list[int]', 'return': 'int'}"
        ),
        "import enum\nclass E(enum.Enum):\n    A = 1\n    B = A + 1\nE.B",
        (
            "import dataclasses\n@dataclasses.dataclass\nclass P:\n"
            "    x: list[int] = dataclasses.field(default_factory=list)\nP().x"
        ),
        (
            "class B:\n    def f(self):\n        return 1\n"
            "class C(B):\n    def f(self):\n        return super().f()\nC().f()"
        ),
        "match [1, 2]:\n    case [a, b] if a < b:\n        r = a + b",
        "xs = [1]\nxs[0] += 1\ndel xs[0]\na, *b = 1, 2",
        (
            "import asyncio\nasync def g(i):\n    await asyncio.sleep(0)\n"
            "    return i\nawait asyncio.gather(g(1), g(2))"
        ),
        "def gen():\n    x = yield 1\n    yield from range(2)\nlist(gen())",
        "n = 3\nf'{n:>{n}} and {n + 1!r}'",
        "# nothing but a comment",
        "x = 1;",
    ],
)
async def test_runs_like_native_code(traced: Kernel, code: str) -> None:
    await traced.run([cmd("a", code)])
    assert traced.graph.cells[CellId_t("a")].run_result_status == "success", (
        traced.stderr if hasattr(traced, "stderr") else None
    )
    digest(traced, "a")


async def test_modules_and_callables_are_not_reported(traced: Kernel) -> None:
    await traced.run([cmd("a", "import math\nr = math.sqrt(16)")])
    assert digest(traced, "a") == "import math\nr = <<<math.sqrt(16)===4.0>>>"


async def test_secrets_are_redacted(traced: Kernel) -> None:
    await traced.run([cmd("a", "api_key = 'sk-123'\nk = api_key")])
    assert "k = <<<api_key===<redacted>>>>" in digest(traced, "a")


async def test_no_trace_comment(traced: Kernel) -> None:
    await traced.run([cmd("a", "# no-trace\nx = len('ab')")])
    assert traced.globals["x"] == 2
    assert digest(traced, "a") is None


async def test_native_cell_and_pickling_are_unaffected(
    traced: Kernel,
) -> None:
    import pickle

    await traced.run([cmd("a", "x = len('ab')")])
    cell = traced.graph.cells[CellId_t("a")]
    assert not any("_trace" in name for name in cell.body.co_names)
    for name in ("_trace_statement", "_trace_execution_id"):
        pickle.loads(pickle.dumps(traced.globals[name]))


@pytest.mark.parametrize("enabled", ["0", "1"])
async def test_persistent_cache_block(
    monkeypatch: pytest.MonkeyPatch, tmp_path, enabled: str
) -> None:
    """A cache hit skips the block, with tracing as without."""
    monkeypatch.setenv(ENABLE_ENV_VAR, enabled)
    log = tmp_path / "ran"
    code = (
        "with mo.persistent_cache('t', save_path=path):\n"
        "    open(log, 'a').write('x')\n"
        "    v = len('abc')"
    )
    with mocked_kernel_session() as tk:
        k = tk.kernel
        await k.run(
            [
                cmd("i", "import marimo as mo"),
                cmd("p", f"path = {str(tmp_path)!r}\nlog = {str(log)!r}"),
                cmd("a", code),
            ]
        )
        await k.run([cmd("a", code)])
        assert k.globals["v"] == 3
        assert log.read_text() == "x"


async def test_agent_sees_trace(traced: Kernel) -> None:
    from marimo._code_mode._context import AsyncCodeModeContext
    from marimo._messaging.notebook.document import (
        NotebookCell,
        NotebookDocument,
        notebook_document_context,
    )

    await traced.run([cmd("a", "x = 2\ny = x * 3")])
    cell = traced.graph.cells[CellId_t("a")]
    doc = NotebookDocument(
        [
            NotebookCell(
                id=cell.cell_id, code=cell.code, name="", config=cell.config
            )
        ]
    )
    with notebook_document_context(doc):
        view = AsyncCodeModeContext(traced).cells["a"]
        assert view.trace == "x = 2\ny = <<<<<<x===2>>> * 3===6>>>"


async def test_deleted_cells_are_released(traced: Kernel) -> None:
    from marimo._runtime.commands import DeleteCellCommand

    tracer = traced.tracing.tracer
    assert tracer is not None
    await traced.run([cmd("a", "x = len('ab')")])
    await traced.delete_cell(DeleteCellCommand(cell_id=CellId_t("a")))
    await traced.run([cmd("b", "y = 1")])
    assert list(tracer._cells) == ["b"]
    assert len(tracer._blocks) == 1


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (
            "t = 0\nfor i in range(1000):\n    t = t + i",
            ("# line 2: traced the first 100 of 1000 iterations",),
        ),
        (
            "i = 0\nwhile i < 1000:\n    i += 1",
            ("# line 2: traced the first 100 iterations",),
        ),
        (
            "d = {i: -i for i in range(1000)}",
            ("# line 1: traced the first 100 of 1000 iterations",),
        ),
        (
            "r = [i for i in range(1000) if i % 2]",
            ("# line 1: traced the first 100 of 1000 iterations",),
        ),
        (
            "def f(i):\n    return -i\nr = sum(map(f, range(1000)))",
            ("# line 1: traced the first 100 calls",),
        ),
    ],
)
async def test_repeated_code_is_sampled(
    traced: Kernel, code: str, expected: tuple[str, ...]
) -> None:
    await traced.run([cmd("a", code)])
    assert not traced.errors
    text = digest(traced, "a") or ""
    for part in expected:
        assert part in text


@pytest.mark.parametrize(
    ("code", "failure"),
    [
        (
            "for i in range(1000):\n    x = 1 / (500 - i)",
            "x = <<<1 / (500 - i)==!ZeroDivisionError",
        ),
        (
            "def f(i):\n    return 1 // (500 - i)\nr = [f(i) for i in range(900)]",
            "return <<<1 // (500 - i)==!ZeroDivisionError",
        ),
        (
            "d = {0: 1}\nr = [d[i // 500] for i in range(1000)]",
            "r = [<<<d[i // 500]==!KeyError",
        ),
        (
            "i = 0\nwhile 1 / (500 - i):\n    i += 1",
            "while <<<1 / (500 - i)==!ZeroDivisionError",
        ),
    ],
)
async def test_failure_after_sampling_is_located(
    traced: Kernel, code: str, failure: str
) -> None:
    await traced.run([cmd("a", code)])
    # The exact expression, with no values left from an earlier iteration.
    assert failure in (digest(traced, "a") or "")


@pytest.mark.parametrize(
    "code",
    [
        "n = 0\ndef f():\n    global n\n    n += 1\nfor _ in range(300):\n    f()\nassert n == 300",
        "def g():\n    for i in range(500):\n        yield i\nassert sum(g()) == 124750",
        "def f(x):\n    'docs'\n    return x\nassert [f(i) for i in range(300)][-1] == 299\nassert f.__doc__ == 'docs'",
        "assert sorted(range(500), key=lambda v: -v)[0] == 499",
        "r = [j for i in range(200) if i for j in range(i) if j]\nassert len(r) == 19701",
    ],
)
async def test_sampling_keeps_behavior(traced: Kernel, code: str) -> None:
    await traced.run([cmd("a", code)])
    assert not traced.errors


async def test_compiled_functions_are_not_instrumented(traced: Kernel) -> None:
    code = "def njit(f):\n    return f\n@njit\ndef f(x):\n    return x + 1\ny = f(1)"
    await traced.run([cmd("a", code)])
    assert "return x + 1\n" in (digest(traced, "a") or "")


def traces(k: Kernel, cell_id: str) -> list[str | None]:
    return [
        op.trace
        for op in k.stream.operations
        if isinstance(op, CellTraceNotification) and op.cell_id == cell_id
    ]


@pytest.fixture
def session_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[str], None]:
    def set_mode(mode: str) -> None:
        monkeypatch.setattr("marimo._ast.instrument.get_mode", lambda: mode)

    return set_mode


async def test_trace_is_sent_to_the_editor(
    traced: Kernel, session_mode: Callable[[str], None]
) -> None:
    session_mode("edit")
    await traced.run([cmd("a", "x = len('ab')")])
    # Cleared while running, then published.
    assert traces(traced, "a") == [None, "x = <<<len('ab')===2>>>"]


async def test_trace_of_a_failed_cell_is_sent(
    traced: Kernel, session_mode: Callable[[str], None]
) -> None:
    session_mode("edit")
    await traced.run([cmd("a", "1 / 0")])
    assert "==!ZeroDivisionError" in (traces(traced, "a")[-1] or "")


async def test_opting_out_removes_the_sent_trace(
    traced: Kernel, session_mode: Callable[[str], None]
) -> None:
    session_mode("edit")
    await traced.run([cmd("a", "x = len('ab')")])
    await traced.run([cmd("a", "# no-trace\nx = len('ab')")])
    assert traces(traced, "a")[-1] is None


async def test_app_viewers_never_receive_traces(
    traced: Kernel, session_mode: Callable[[str], None]
) -> None:
    session_mode("run")
    await traced.run([cmd("a", "secret = len('ab')")])
    assert traces(traced, "a") == []


def test_session_view_replays_traces_to_editors_only() -> None:
    view = SessionView()
    sent = CellTraceNotification(
        cell_id=CellId_t("a"), code="x", trace="<<<x===1>>>"
    )
    view.add_notification(sent)
    assert sent in view.snapshot_notifications(scope="full")
    assert sent not in view.snapshot_notifications(scope="host")
    assert should_filter_operation(sent.name, is_kiosk=True)
    assert notification_event(None, sent) is None
    assert notification_event(None, sent, editor_session=True) is not None

    view.add_notification(
        CellTraceNotification(cell_id=CellId_t("a"), code="x")
    )
    assert not view.cell_traces


@pytest.mark.parametrize(
    "code",
    [
        "out = []\nfor i in range(500):\n    if i == 7:\n        continue\n    if i == 400:\n        break\n    out.append(i)\nelse:\n    out.append('else')\nr = (out, i)",
        "for i in range(500):\n    pass\nelse:\n    r = ('else', i)",
        "for i in range(50):\n    if i == 3:\n        break\nelse:\n    i = 'else'\nr = i",
        "r = list(range(5))\nfor x in r:\n    if x < 700:\n        r.append(x + 5)",
        "it = iter(range(500))\nfor x in it:\n    if x == 99:\n        break\nr = next(it)",
        "it = iter(range(500))\nfor x in it:\n    if x == 100:\n        break\nr = next(it)",
        "i = n = 0\nwhile i < 500:\n    i += 1\n    if i % 2:\n        continue\n    n += i\nelse:\n    n += 1000\nr = (i, n)",
        "i = 0\nwhile True:\n    i += 1\n    if i == 300:\n        break\nelse:\n    i = -1\nr = i",
        "def f():\n    for i in range(500):\n        for j in range(500):\n            if j == 200:\n                return i, j\nr = f()",
        "class A:\n    y = 2\n    for i in range(300):\n        y += 1\n    z = [i for i in range(300)]\nr = (A.y, A.z[-1], sorted(n for n in vars(A) if n[0] != '_'))",
        "def f(n):\n    for i in range(3):\n        if n:\n            return f(n - 1)\n    return 'done'\nr = f(150)",
        "def g():\n    for i in range(300):\n        yield i\na, b = g(), g()\nr = [(next(a), next(b)) for _ in range(250)]",
        "r = ({i % 7 for i in range(500)}, {i: i for i in range(500) if i % 2 if i % 3}, [(i, j) for i in range(300) for j in range(2)])",
        "seen = []\ng = (seen.append(i) for i in range(500))\nfirst = len(seen)\nlist(g)\nr = (first, len(seen))",
        "d = {}\nfor d[len(d)], v in enumerate(range(300)):\n    pass\nr = d",
    ],
)
async def test_sampled_loops_match_native_results(
    traced: Kernel, code: str
) -> None:
    native: dict[str, object] = {}
    exec(code, native)
    await traced.run([cmd("a", code)])
    assert not traced.errors
    assert traced.globals["r"] == native["r"]


async def test_failure_drops_the_callers_stale_values(traced: Kernel) -> None:
    code = (
        "def inv(x):\n    return 1 / (500 - x)\n"
        "r = [inv(n) for n in range(1000)]"
    )
    await traced.run([cmd("a", code)])
    text = digest(traced, "a") or ""
    assert "return <<<1 / (500 - x)==!ZeroDivisionError" in text
    assert "r = [inv(n) for n in range(1000)]" in text


async def test_setting_switches_tracing(untraced_env: None, k: Kernel) -> None:
    del untraced_env

    async def set_tracing(enabled: bool) -> None:
        config = k.user_config.to_dict()
        config["runtime"]["trace_values"] = enabled
        await k.handle_message(UpdateUserConfigCommand(config=config))

    # The executor is in use before the setting changes.
    await k.run([cmd("a", "x = 0")])
    await set_tracing(True)
    await k.run([cmd("a", "x = 1\ny = x + 1")])
    assert digest(k, "a") == "x = 1\ny = <<<<<<x===1>>> + 1===2>>>"

    await set_tracing(False)
    assert k.tracing.tracer is None
    await k.run([cmd("a", "x = 2")])
    assert k.globals["x"] == 2

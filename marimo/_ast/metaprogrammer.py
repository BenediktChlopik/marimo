# Copyright 2026 Marimo. All rights reserved.
"""AST instrumentation and stable trace registry.

Used by `marimo._ast.instrument`, with one `ASTMetaprogrammer` per cell: call
`instrument_module` on the cell's body, then `instrument_expression` on its
trailing expression.
"""

from __future__ import annotations

import ast
import copy
from collections import defaultdict
from collections.abc import Callable
from typing import Any, TypeAlias, cast

TraceEvent: TypeAlias = tuple[Any, ...]

# ---------------------------------------------------------------------------
# Value bucket
# ---------------------------------------------------------------------------


class ValueBucket:
    """The latest repr of every traced expression, grouped by region."""

    def __init__(self, registry: ASTTraceRegistry) -> None:
        self.registry = registry
        self.values: dict[int, dict[int, str]] = {}
        self._descendants: dict[int, set[int]] = {}
        self._active_execution_id: int | None = None
        registry.add_node_deletion_hook(self._on_registry_nodes_deleted)

    # -- applying events ---------------------------------------------------

    def apply_event(self, event: TraceEvent) -> None:
        match event:
            case ("enter", execution_id, region_id):
                self.clear_region_tree(execution_id, region_id)
            case ("value", execution_id, node_id, repr_value):
                self.set_value(execution_id, node_id, repr_value)

    def set_value(
        self,
        execution_id: int,
        node_id: int,
        repr_value: str,
    ) -> None:
        region_id: int | None = self.registry.node_to_region.get(node_id)
        if region_id is None:
            # Ignore stale results for deleted nodes.
            return

        self._active_execution_id = execution_id
        region_values = self.values.setdefault(region_id, {})

        old_value = region_values.get(node_id)
        if old_value == repr_value:
            return

        region_values[node_id] = repr_value

    # -- clearing ----------------------------------------------------------

    def clear_region(self, execution_id: int, region_id: int) -> None:
        self._active_execution_id = execution_id
        self.values.pop(region_id, None)

    def clear_region_tree(self, execution_id: int, region_id: int) -> None:
        """Clear a region and all of its descendants."""
        # Cached: loops enter a region on every iteration, and the hierarchy
        # is fixed once the cell is instrumented.
        found = self._descendants.get(region_id)
        if found is None:
            found = self._region_and_descendants(region_id)
            self._descendants[region_id] = found
        for current in found:
            self.clear_region(execution_id, current)

    def clear_execution(self, execution_id: int) -> None:
        """Clear every stored value."""
        self._active_execution_id = execution_id

        self.values.clear()

    def _region_and_descendants(self, region_id: int) -> set[int]:
        children: defaultdict[int, list[int]] = defaultdict(list)

        for child_id, parent_id in self.registry.region_parent.items():
            if parent_id is not None:
                children[parent_id].append(child_id)

        found: set[int] = set()
        pending = [region_id]

        while pending:
            current = pending.pop()
            if current not in found:
                found.add(current)
                pending.extend(children.get(current, ()))

        return found

    def _on_registry_nodes_deleted(self, node_ids: set[int]) -> None:
        for region_id, region_values in list(self.values.items()):
            for node_id in node_ids:
                region_values.pop(node_id, None)
            if not region_values:
                del self.values[region_id]


# ---------------------------------------------------------------------------
# Generated runtime hook names
# ---------------------------------------------------------------------------

# Keep the names used in generated ASTs centralized here so they can be changed
# consistently without searching through the transformation logic.
TRACE_EXECUTION_ID_NAME = "_trace_execution_id"
TRACE_STATEMENT_FUNCTION_NAME = "_trace_statement"
TRACE_ENTER_REGION_FUNCTION_NAME = "_trace_enter_region"
TRACE_SAMPLE_FUNCTION_NAME = "_trace_sample"
TRACE_LOOP_FUNCTION_NAME = "_trace_loop"
TRACE_PEEK_FUNCTION_NAME = "_trace_peek"
TRACE_START_FUNCTION_FUNCTION_NAME = "_trace_start_function"
TRACE_BEFORE_EXPRESSION_FUNCTION_NAME = "_trace_before_expression"
TRACE_AFTER_EXPRESSION_FUNCTION_NAME = "_trace_after_expression"
TRACE_INTERNAL_EXECUTION_ID_KEYWORD = "_trace_internal_execution_id"

# ---------------------------------------------------------------------------
# Stable AST metadata
# ---------------------------------------------------------------------------

TRACE_NODE_ID_ATTR = "_trace_node_id"
TRACE_REGION_OWNER_ATTR = "_trace_region_owner_id"

SourceSpan = tuple[int, int, int, int]
NodeRespanHook = Callable[
    [int, ast.AST, SourceSpan | None, SourceSpan | None],
    None,
]


def _node_source_span(node: ast.AST) -> SourceSpan | None:
    """Return a node's complete source span, when available."""
    values = (
        getattr(node, "lineno", None),
        getattr(node, "end_lineno", None),
        getattr(node, "col_offset", None),
        getattr(node, "end_col_offset", None),
    )

    if not all(isinstance(value, int) for value in values):
        return None

    return cast(SourceSpan, values)


class ASTTraceRegistry:
    """Store static AST identities and execution-region metadata.

    Expression IDs identify source expressions. Statement IDs identify traced
    statements. Region IDs identify lexical execution regions.

    Neither ID is a runtime execution counter. Node IDs are monotonic and can
    be reserved before an AST is instrumented, then rebound to the copied AST
    nodes used by the compiler. Rebinding changes the Python AST-object mapping
    without changing the logical node ID or triggering deletion hooks.
    """

    def __init__(self, id_base: int = 0) -> None:
        # Stable node identity: AST node <-> node_id.
        self.node_to_id: dict[ast.AST, int] = {}
        self.id_to_node: dict[int, ast.AST] = {}

        # Each traced node belongs to one static region.
        # node_id -> region_id
        self.node_to_region: dict[int, int] = {}

        # Static region hierarchy: region_id -> parent region_id.
        # None means the region has no parent.
        self.region_parent: dict[int, int | None] = {}

        # Node and region IDs count up from `id_base`, so IDs from registries
        # with different bases do not overlap.
        self._next_node_id = id_base
        self._next_region_id = id_base
        self._next_region_owner_id = 0
        self._reserved_node_ids: set[int] = set()

        # A logical region is identified by an owner token plus a role, e.g.
        # (owner 17, "header") or (owner 17, "body"). The public region ID
        # remains an integer for compatibility with runtime instrumentation.
        self._region_key_to_id: dict[object, int] = {}
        self._region_id_to_key: dict[int, object] = {}
        self._active_region_keys: set[object] = {("root",)}

        self._node_deletion_hooks: list[Callable[[set[int]], None]] = []
        self._node_added_hooks: list[Callable[[int, ast.AST, int], None]] = []
        self._node_respan_hooks: list[NodeRespanHook] = []

        # The root region exists for the lifetime of this registry, even before
        # the first AST statement is compiled.
        self._root_region_id = self.register_region(None, key=("root",))

    def add_node_added_hook(
        self,
        hook: Callable[[int, ast.AST, int], None],
    ) -> None:
        """Register a callback for each node ID's first registry binding."""
        self._node_added_hooks.append(hook)

    def add_node_deletion_hook(
        self,
        hook: Callable[[set[int]], None],
    ) -> None:
        """Register a callback invoked when registered node IDs are deleted."""
        self._node_deletion_hooks.append(hook)

    def add_node_respan_hook(self, hook: NodeRespanHook) -> None:
        """Register a callback when a bound node's source span changes."""
        self._node_respan_hooks.append(hook)

    def reserve_node_id(self) -> int:
        """Allocate a monotonic node ID without binding an AST object yet.

        The pipeline uses this to assign IDs to source AST nodes before making
        compilation copies. The ID is bound when the transformer visits a node
        carrying `TRACE_NODE_ID_ATTR`.
        """
        node_id = self._next_node_id
        self._next_node_id += 1
        self._reserved_node_ids.add(node_id)
        return node_id

    def reserve_region_owner_id(self) -> int:
        """Allocate a stable token for an AST region owner.

        This is distinct from node IDs and region IDs. It lets AST nodes which
        are not traceable themselves, such as match cases and exception
        handlers, act as stable owners of suite regions.
        """
        owner_id = self._next_region_owner_id
        self._next_region_owner_id += 1
        return owner_id

    def register_region(
        self,
        parent_region_id: int | None,
        *,
        key: object | None = None,
    ) -> int:
        """Return the stable region for `key` or allocate a new one.

        A keyed region follows its logical owner across AST copies and source
        edits. Its parent relationship is refreshed on each instrumentation
        pass, so moving a surviving owner can change the hierarchy without
        changing the region ID.

        Calls without a key retain the allocate-a-new-region behavior.
        """
        if (
            parent_region_id is not None
            and parent_region_id not in self.region_parent
        ):
            raise ValueError(f"Unknown parent region: {parent_region_id}")

        if key is not None:
            existing_id = self._region_key_to_id.get(key)
            if existing_id is not None and existing_id in self.region_parent:
                # Reparenting must never create a cycle in the region tree.
                ancestor = parent_region_id
                while ancestor is not None:
                    if ancestor == existing_id:
                        raise ValueError(
                            f"Reparenting region {existing_id} under its own descendant"
                        )
                    ancestor = self.region_parent.get(ancestor)

                self.region_parent[existing_id] = parent_region_id
                return existing_id

            if existing_id is not None:
                self._region_key_to_id.pop(key, None)

        region_id = self._next_region_id
        self._next_region_id += 1
        self.region_parent[region_id] = parent_region_id

        if key is not None:
            self._region_key_to_id[key] = region_id
            self._region_id_to_key[region_id] = key

        return region_id

    def bind_node(
        self,
        node: ast.AST,
        node_id: int,
        region_id: int,
    ) -> int:
        """Bind `node` to an existing or reserved ID in `region_id`.

        If the ID already points at a node from an older AST snapshot or
        compilation copy, that old object mapping is replaced. The ID itself
        and any runtime values stored under it are preserved.
        """
        if region_id not in self.region_parent:
            raise ValueError(f"Unknown region: {region_id}")
        if not isinstance(node_id, int) or node_id < 0:
            raise ValueError(f"Invalid node ID: {node_id!r}")

        node_existing_id = self.node_to_id.get(node)
        if node_existing_id is not None and node_existing_id != node_id:
            raise ValueError(
                f"AST node is already bound to node ID {node_existing_id}, "
                f"cannot rebind it to {node_id}"
            )

        old_node = self.id_to_node.get(node_id)
        first_binding = old_node is None

        if old_node is not None and old_node is not node:
            self.node_to_id.pop(old_node, None)

        # Keep the bidirectional mapping consistent while allowing an AST node's
        # region to change as surrounding lexical structure is edited.
        self.node_to_id[node] = node_id
        self.id_to_node[node_id] = node
        self.node_to_region[node_id] = region_id
        self._reserved_node_ids.discard(node_id)
        self._next_node_id = max(self._next_node_id, node_id + 1)
        setattr(node, TRACE_NODE_ID_ATTR, node_id)

        if first_binding:
            for hook in tuple(self._node_added_hooks):
                hook(node_id, node, region_id)

        return node_id

    def rebind_node(self, node: ast.AST, node_id: int) -> bool:
        """Rebind an existing ID and report changes to its source span."""
        old_node = self.id_to_node.get(node_id)
        if old_node is None:
            # Reserved IDs that have not been registered cannot have old overlays.
            return False

        old_span = _node_source_span(old_node)
        new_span = _node_source_span(node)
        region_id = self.node_to_region[node_id]

        self.bind_node(node, node_id, region_id)

        if old_span != new_span:
            for hook in tuple(self._node_respan_hooks):
                hook(node_id, node, old_span, new_span)

        return True

    def register_node(self, node: ast.AST, region_id: int) -> int:
        """Register a traced node, honoring a preassigned stable node ID."""
        if region_id not in self.region_parent:
            raise ValueError(f"Unknown region: {region_id}")

        explicit_id = getattr(node, TRACE_NODE_ID_ATTR, None)
        if explicit_id is not None:
            return self.bind_node(node, explicit_id, region_id)

        # Compatibility for callers that registered a node before stable IDs
        # were attached to source ASTs.
        existing_id = self.node_to_id.get(node)
        if existing_id is not None:
            self.node_to_region[existing_id] = region_id
            setattr(node, TRACE_NODE_ID_ATTR, existing_id)
            return existing_id

        node_id = self.reserve_node_id()
        return self.bind_node(node, node_id, region_id)

    def delete_node_ids(self, node_ids: set[int]) -> set[int]:
        """Delete registered node mappings and clean up orphaned regions.

        IDs that were reserved but never bound are simply retired; deletion
        hooks run only for IDs currently registered to AST objects.
        """
        requested_ids = set(node_ids)
        self._reserved_node_ids.difference_update(requested_ids)
        registered_ids = requested_ids.intersection(self.id_to_node)

        if not registered_ids:
            return set()

        deleted_ids = set(registered_ids)

        for hook in tuple(self._node_deletion_hooks):
            hook(deleted_ids.copy())

        for node_id in registered_ids:
            node = self.id_to_node.pop(node_id)
            self.node_to_id.pop(node, None)
            self.node_to_region.pop(node_id, None)

        # Remove inactive, empty regions that no longer have children.
        # The root region and active keyed regions are preserved.
        self.cleanup_orphan_regions()

        return deleted_ids

    def set_active_region_keys(self, keys: set[object]) -> None:
        """Declare region keys present in the latest accepted source tree."""
        self._active_region_keys = set(keys)
        self.cleanup_orphan_regions()

    def cleanup_orphan_regions(self) -> None:
        """Remove inactive empty regions from leaves upward, retaining root."""
        while True:
            remaining_regions = set(self.node_to_region.values())
            parent_regions = {
                parent_id
                for parent_id in self.region_parent.values()
                if parent_id is not None
            }

            leaves = set()
            for region_id, parent_id in self.region_parent.items():
                if parent_id is None:
                    continue  # Retain the root region.
                if (
                    region_id in remaining_regions
                    or region_id in parent_regions
                ):
                    continue
                key = self._region_id_to_key.get(region_id)
                if key is not None and key in self._active_region_keys:
                    continue
                leaves.add(region_id)

            if not leaves:
                return

            for region_id in leaves:
                self.region_parent.pop(region_id, None)
                key = self._region_id_to_key.pop(region_id, None)
                if (
                    key is not None
                    and self._region_key_to_id.get(key) == region_id
                ):
                    self._region_key_to_id.pop(key, None)


# ---------------------------------------------------------------------------
# AST transformation
# ---------------------------------------------------------------------------

EXPRESSIONS_TO_TRACE = (
    ast.BoolOp,
    ast.NamedExpr,
    ast.BinOp,
    ast.UnaryOp,
    ast.Lambda,
    ast.IfExp,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
    ast.Compare,
    ast.Call,
    ast.FormattedValue,
    ast.JoinedStr,
)

# Leaves of the expression tree, traced only where they are read.
ATOMS_TO_TRACE = (ast.Name, ast.Attribute, ast.Subscript)

# Never evaluated for their value, or not allowed to hold a call: annotations
# (which `from __future__ import annotations` turns back into source text),
# type parameters, and the value of a `type X = ...` statement.
_TYPING_FIELDS = ("annotation", "returns", "type_params")

_SUITE_FIELDS = ("body", "orelse", "finalbody")
_CLAUSE_FIELDS = ("handlers", "cases")
_LOOP_TYPES = (ast.For, ast.AsyncFor, ast.While)

_DOCSTRING_OWNERS = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
)


_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)

# Decorators that compile a function's bytecode, which the hooks would break.
_COMPILERS = frozenset({"jit", "njit", "vectorize", "guvectorize", "cfunc"})


def _is_compiled(node: ast.AST) -> bool:
    for decorator in getattr(node, "decorator_list", []):
        target = (
            decorator.func if isinstance(decorator, ast.Call) else decorator
        )
        name = getattr(target, "attr", None) or getattr(target, "id", None)
        if name in _COMPILERS:
            return True
    return False


def _can_duplicate(statements: list[ast.stmt]) -> bool:
    """A `global` or `nonlocal` may not appear a second time after a use."""
    return not any(
        isinstance(node, (ast.Global, ast.Nonlocal))
        for statement in statements
        for node in ast.walk(statement)
    )


def _hook_call(name: str, args: list[ast.expr], anchor: ast.AST) -> ast.Call:
    call = ast.Call(
        func=ast.Name(id=name, ctx=ast.Load()), args=args, keywords=[]
    )
    ast.copy_location(call, anchor)
    return ast.fix_missing_locations(call)


def _is_docstring(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


class ASTMetaprogrammer(ast.NodeTransformer):
    """Instrument AST statements and expressions for runtime tracing."""

    def __init__(
        self, id_base: int = 0, *, trace_breakpoints: bool = True
    ) -> None:
        self.registry = ASTTraceRegistry(id_base)
        # Pass the execution id to `breakpoint()`. Needs a breakpoint hook
        # that accepts it; pdb's does not.
        self._trace_breakpoints = trace_breakpoints
        self._root_region: int | None = None
        self._current_region: int | None = None
        self._protected_stmt_ids: set[int] = set()
        # Regions that run untraced once their budget is spent: id -> node.
        self.sampled: dict[int, ast.AST] = {}

    def visit(self, node: ast.AST) -> Any:
        if isinstance(node, ast.stmt):
            return self.visit_stmt(node)

        if isinstance(node, EXPRESSIONS_TO_TRACE):
            return self.visit_expr(node)

        if (
            isinstance(node, ATOMS_TO_TRACE)
            and isinstance(node.ctx, ast.Load)
            # pytest's assertion rewriting generates names such as `@py_assert1`.
            and not (isinstance(node, ast.Name) and node.id.startswith("@"))
        ):
            return self.visit_expr(node)

        return super().visit(node)

    def visit_arg(self, node: ast.arg) -> ast.arg:
        """Leave parameters alone: they hold only a name and an annotation."""
        return node

    # ------------------------------------------------------------------
    # Cell entry points
    # ------------------------------------------------------------------

    def instrument_module(self, module: ast.Module) -> ast.Module:
        """Instrument a cell's body in place, and add the run prologue.

        The prologue starts an execution and enters the root region, which
        clears the values of the cell's previous run.
        """
        self.visit(module)
        assert self._root_region is not None

        index = self._leading_protected_count(module)
        prologue = ast.parse(
            f"{TRACE_EXECUTION_ID_NAME} = {TRACE_START_FUNCTION_FUNCTION_NAME}()\n"
            f"{TRACE_ENTER_REGION_FUNCTION_NAME}"
            f"({self._root_region}, {TRACE_EXECUTION_ID_NAME})\n"
        ).body
        if module.body:
            anchor = module.body[min(index, len(module.body) - 1)]
            for statement in prologue:
                for node in ast.walk(statement):
                    ast.copy_location(node, anchor)
        module.body[index:index] = prologue
        return module

    def instrument_expression(
        self, expression: ast.Expression
    ) -> ast.Expression:
        """Instrument a cell's trailing expression, which marimo compiles apart.

        Call `instrument_module` first: the expression belongs to its region.
        """
        if self._root_region is None:
            raise RuntimeError("instrument_module must run first")
        self._current_region = self._root_region
        self.generic_visit(expression)
        return expression

    @staticmethod
    def _leading_protected_count(module: ast.Module) -> int:
        """Count the docstring and future imports, which must stay first."""
        count = 0
        for index, stmt in enumerate(module.body):
            if (index == 0 and _is_docstring(stmt)) or (
                isinstance(stmt, ast.ImportFrom)
                and stmt.module == "__future__"
            ):
                count += 1
            else:
                break
        return count

    # ------------------------------------------------------------------
    # Module handling
    # ------------------------------------------------------------------

    def visit_Module(self, node: ast.Module) -> ast.Module:
        """Establish the root region and transform the module body."""
        if self._root_region is None:
            self._root_region = self.registry.register_region(
                None, key=("root",)
            )

        self._current_region = self._root_region
        self._protected_stmt_ids = {
            id(stmt)
            for stmt in node.body[: self._leading_protected_count(node)]
        }

        self.generic_visit(node)

        return node

    # ------------------------------------------------------------------
    # Stable region ownership
    # ------------------------------------------------------------------

    def _region_key(self, owner: ast.AST, role: str) -> tuple[str, int, str]:
        """Return a stable key for one region owned by an AST node."""
        owner_id = getattr(owner, TRACE_REGION_OWNER_ATTR, None)
        if not isinstance(owner_id, int):
            owner_id = self.registry.reserve_region_owner_id()
            setattr(owner, TRACE_REGION_OWNER_ATTR, owner_id)
        return ("owner", owner_id, role)

    # ------------------------------------------------------------------
    # Statement handling
    # ------------------------------------------------------------------

    def visit_stmt(self, stmt: ast.stmt) -> Any:
        # Protect function and class docstrings.
        if (
            isinstance(stmt, _DOCSTRING_OWNERS)
            and stmt.body
            and _is_docstring(stmt.body[0])
        ):
            self._protected_stmt_ids.add(id(stmt.body[0]))

        # Preserve module docstrings and future imports when the pipeline has
        # explicitly marked those statements as protected.
        if id(stmt) in self._protected_stmt_ids:
            self.generic_visit(stmt)
            return stmt

        if _is_compiled(stmt):
            return stmt

        parent_region = self._current_region
        if parent_region is None:
            raise RuntimeError("Statement visited without an active region")

        # Compound statements get a region for their header. Each non-empty
        # body/case suite gets a child region.
        is_compound = "body" in stmt._fields or "cases" in stmt._fields
        if is_compound:
            statement_region = self.registry.register_region(
                parent_region,
                key=self._region_key(stmt, "header"),
            )
            self._current_region = statement_region
        else:
            statement_region = parent_region

        # Register the statement, honoring the stable ID carried through deepcopy.
        node_id = self.registry.register_node(stmt, statement_region)

        untraced: list[ast.stmt] | None = None
        if isinstance(
            stmt, (*_LOOP_TYPES, ast.FunctionDef, ast.AsyncFunctionDef)
        ) and _can_duplicate(stmt.body):
            untraced = copy.deepcopy(stmt.body)
            if isinstance(stmt, _DOCSTRING_OWNERS) and _is_docstring(
                stmt.body[0]
            ):
                untraced = untraced[1:]
        test = (
            copy.deepcopy(stmt.test) if isinstance(stmt, ast.While) else None
        )

        # Detach suites so generic_visit transforms only the header.
        detached = {
            field: getattr(stmt, field)
            for field in stmt._fields
            if field in _SUITE_FIELDS or field in _CLAUSE_FIELDS
        }
        for field in detached:
            setattr(stmt, field, [])

        # Detach typing-only parts, which must keep their original source.
        typing_fields = [f for f in stmt._fields if f in _TYPING_FIELDS]
        if type(stmt).__name__ == "TypeAlias":  # Python 3.12+
            typing_fields.append("value")
        typing_parts = {field: getattr(stmt, field) for field in typing_fields}
        for field in typing_parts:
            setattr(stmt, field, [] if field == "type_params" else None)

        # Transform the statement header and its expressions.
        self.generic_visit(stmt)

        for field, original_value in typing_parts.items():
            setattr(stmt, field, original_value)

        # Restore and process all suites.
        for field, original_value in detached.items():
            if field in _CLAUSE_FIELDS:
                setattr(stmt, field, original_value)
                for clause in original_value:
                    self._visit_clause(clause, statement_region)
            else:
                setattr(
                    stmt,
                    field,
                    self._visit_suite(
                        original_value,
                        statement_region,
                        stmt,
                        region_role=field,
                        untraced=untraced if field == "body" else None,
                    ),
                )

        self._current_region = parent_region

        # Every instrumented statement is wrapped in the runtime context manager.
        wrapped = self._make_statement_wrapper(node_id, stmt)

        # Each entry into a loop restarts its iteration budget.
        loop_region = next(
            (r for r, owner in self.sampled.items() if owner is stmt), None
        )
        if (
            isinstance(stmt, (ast.For, ast.AsyncFor))
            and loop_region is not None
        ):
            stmt.iter = _hook_call(
                TRACE_LOOP_FUNCTION_NAME,
                [ast.Constant(value=loop_region), stmt.iter],
                stmt.iter,
            )
        elif isinstance(stmt, ast.While) and loop_region is not None:
            # The condition runs as often as the body, so it is sampled too.
            assert test is not None
            stmt.test = ast.copy_location(
                ast.IfExp(
                    test=_hook_call(
                        TRACE_PEEK_FUNCTION_NAME,
                        [
                            ast.Constant(value=loop_region),
                            ast.Constant(value=1),
                        ],
                        test,
                    ),
                    body=stmt.test,
                    orelse=test,
                ),
                test,
            )
            ast.fix_missing_locations(stmt.test)
            reset = ast.Expr(
                _hook_call(
                    TRACE_LOOP_FUNCTION_NAME,
                    [
                        ast.Constant(value=loop_region),
                        ast.Constant(value=None),
                    ],
                    stmt,
                )
            )
            return [
                self._make_region_marker(statement_region, stmt),
                ast.copy_location(reset, stmt),
                wrapped,
            ]

        if is_compound:
            return [
                self._make_region_marker(statement_region, stmt),
                wrapped,
            ]

        return wrapped

    # ------------------------------------------------------------------
    # Exception-handler and match-case handling
    # ------------------------------------------------------------------

    def _visit_clause(
        self,
        clause: ast.ExceptHandler | ast.match_case,
        parent_region_id: int,
    ) -> None:
        """Visit a clause header and its body suite."""
        body = clause.body
        clause.body = []

        previous_region = self._current_region
        self._current_region = parent_region_id

        # Visit the exception type or the guard. A pattern may only hold
        # literals and dotted names, so it cannot be instrumented.
        if isinstance(clause, ast.match_case):
            if clause.guard is not None:
                clause.guard = self.visit(clause.guard)
        else:
            self.generic_visit(clause)

        # The body gets its own child region.
        clause.body = self._visit_suite(
            body, parent_region_id, clause, region_role="body"
        )
        self._current_region = previous_region

    # ------------------------------------------------------------------
    # Suite and region handling
    # ------------------------------------------------------------------

    def _visit_suite(
        self,
        statements: list[ast.stmt],
        parent_region_id: int,
        owner: ast.AST,
        *,
        region_role: str = "body",
        untraced: list[ast.stmt] | None = None,
    ) -> list[ast.stmt]:
        """Create or reuse a lexical region and insert entry instrumentation."""
        if not statements:
            return []

        suite_region = self.registry.register_region(
            parent_region_id,
            key=self._region_key(owner, region_role),
        )
        previous_region = self._current_region
        self._current_region = suite_region

        # Preserve a function/class docstring as the first statement.
        is_docstring_owner = isinstance(
            owner, _DOCSTRING_OWNERS
        ) and _is_docstring(statements[0])
        if is_docstring_owner:
            self._protected_stmt_ids.add(id(statements[0]))

        visited: list[ast.stmt] = []
        for child in statements:
            result = self.visit(child)
            if isinstance(result, list):
                visited.extend(result)
            else:
                visited.append(result)

        self._current_region = previous_region

        # Insert after the docstring, if there is one.
        index = int(
            is_docstring_owner and bool(visited) and _is_docstring(visited[0])
        )

        if isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
            anchor = visited[index] if index < len(visited) else owner
            visited.insert(
                index,
                self._make_execution_id_assignment(
                    TRACE_EXECUTION_ID_NAME,
                    anchor,
                    getattr(owner, TRACE_NODE_ID_ATTR, None),
                ),
            )
            index += 1

        region_anchor: ast.AST = (
            visited[index] if index < len(visited) else owner
        )
        visited.insert(
            index,
            self._make_region_marker(suite_region, region_anchor),
        )

        if not untraced:
            return visited

        self.sampled[suite_region] = owner
        # A docstring stays first, outside the branch.
        start = int(
            is_docstring_owner and bool(visited) and _is_docstring(visited[0])
        )
        branch = ast.If(
            test=_hook_call(
                TRACE_SAMPLE_FUNCTION_NAME,
                [ast.Constant(value=suite_region)],
                owner,
            ),
            body=visited[start:],
            orelse=untraced,
        )
        ast.copy_location(branch, owner)
        return [*visited[:start], ast.fix_missing_locations(branch)]

    @staticmethod
    def _make_region_marker(region_id: int, anchor: ast.AST) -> ast.Expr:
        marker = ast.Expr(
            value=ast.Call(
                func=ast.Name(
                    id=TRACE_ENTER_REGION_FUNCTION_NAME,
                    ctx=ast.Load(),
                ),
                args=[
                    ast.Constant(value=region_id),
                    ast.Name(id=TRACE_EXECUTION_ID_NAME, ctx=ast.Load()),
                ],
                keywords=[],
            )
        )
        ast.copy_location(marker, anchor)
        return ast.fix_missing_locations(marker)

    # ------------------------------------------------------------------
    # Function-local execution ID initialization
    # ------------------------------------------------------------------

    @staticmethod
    def _make_execution_id_assignment(
        local_name: str,
        anchor: ast.AST,
        definition_node_id: int | None = None,
    ) -> ast.Assign:
        """Generate an assignment calling the function-execution hook.

        The hook receives the stable node ID of the function definition so the
        call monitor can link the running call to its definition.
        """
        assignment = ast.Assign(
            targets=[ast.Name(id=local_name, ctx=ast.Store())],
            value=ast.Call(
                func=ast.Name(
                    id=TRACE_START_FUNCTION_FUNCTION_NAME,
                    ctx=ast.Load(),
                ),
                args=(
                    []
                    if definition_node_id is None
                    else [ast.Constant(value=definition_node_id)]
                ),
                keywords=[],
            ),
        )
        ast.copy_location(assignment, anchor)
        return ast.fix_missing_locations(assignment)

    # ------------------------------------------------------------------
    # Statement context-manager wrapping
    # ------------------------------------------------------------------

    @staticmethod
    def _make_statement_wrapper(node_id: int, stmt: ast.stmt) -> ast.With:
        context_call = ast.Call(
            func=ast.Name(
                id=TRACE_STATEMENT_FUNCTION_NAME,
                ctx=ast.Load(),
            ),
            args=[
                ast.Constant(value=node_id),
                ast.Name(id=TRACE_EXECUTION_ID_NAME, ctx=ast.Load()),
            ],
            keywords=[],
        )
        ast.copy_location(context_call, stmt)

        wrapped = ast.With(
            items=[
                ast.withitem(
                    context_expr=context_call,
                    optional_vars=None,
                )
            ],
            body=[stmt],
            type_comment=None,
        )
        ast.copy_location(wrapped, stmt)
        return ast.fix_missing_locations(wrapped)

    # ------------------------------------------------------------------
    # Expression instrumentation
    # ------------------------------------------------------------------

    def visit_expr(self, node: ast.expr) -> ast.Call:
        if self._current_region is None:
            raise RuntimeError("Expression visited without an active region")

        node_id = self.registry.register_node(node, self._current_region)
        original = copy.deepcopy(node) if self._is_repeated(node) else None

        # Visit nested expressions first. The name of a called function is not
        # a value worth recording, but the object of a method call is.
        if isinstance(node, ast.Call) and isinstance(
            node.func, (ast.Name, ast.Attribute)
        ):
            func, node.func = node.func, ast.Constant(value=None)
            self.generic_visit(node)
            self.generic_visit(func)
            node.func = func
        else:
            self.generic_visit(node)

        if original is not None:
            self._sample_repeated(node, original)

        if (
            self._trace_breakpoints
            and isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "breakpoint"
        ):
            if any(
                keyword.arg == TRACE_INTERNAL_EXECUTION_ID_KEYWORD
                for keyword in node.keywords
            ):
                raise ValueError(
                    f"The keyword {TRACE_INTERNAL_EXECUTION_ID_KEYWORD} is reserved"
                )

            node.keywords.append(
                ast.keyword(
                    arg=TRACE_INTERNAL_EXECUTION_ID_KEYWORD,
                    value=ast.Name(
                        id=TRACE_EXECUTION_ID_NAME,
                        ctx=ast.Load(),
                    ),
                )
            )

        before_marker = ast.Call(
            func=ast.Name(
                id=TRACE_BEFORE_EXPRESSION_FUNCTION_NAME,
                ctx=ast.Load(),
            ),
            args=[
                ast.Constant(value=node_id),
                ast.Name(id=TRACE_EXECUTION_ID_NAME, ctx=ast.Load()),
            ],
            keywords=[],
        )
        ast.copy_location(before_marker, node)

        after_marker = ast.Call(
            func=ast.Name(
                id=TRACE_AFTER_EXPRESSION_FUNCTION_NAME,
                ctx=ast.Load(),
            ),
            args=[before_marker, node],
            keywords=[],
        )
        ast.copy_location(after_marker, node)
        return ast.fix_missing_locations(after_marker)

    @staticmethod
    def _is_repeated(node: ast.expr) -> bool:
        """Whether part of `node` can run many times per evaluation."""
        if isinstance(node, ast.Lambda):
            parts: list[ast.AST] = [node.body]
        elif isinstance(node, _COMPREHENSIONS):
            parts = [node]
        else:
            return False
        # A walrus may not be bound twice in a comprehension's scope.
        return not any(
            isinstance(child, ast.NamedExpr)
            for part in parts
            for child in ast.walk(part)
        )

    def _sample_repeated(self, node: ast.expr, original: ast.expr) -> None:
        """Choose between the traced and untraced form of each repeated part."""
        region = self.registry.register_region(
            self._current_region, key=self._region_key(node, "repeated")
        )
        self.sampled[region] = node

        def branch(
            traced: ast.expr, untraced: ast.expr, *, counts: bool = False
        ) -> ast.IfExp:
            args: list[ast.expr] = [ast.Constant(value=region)]
            if not counts:
                args.append(ast.Constant(value=0))
            chosen = ast.IfExp(
                test=_hook_call(
                    TRACE_SAMPLE_FUNCTION_NAME
                    if counts
                    else TRACE_PEEK_FUNCTION_NAME,
                    args,
                    untraced,
                ),
                body=traced,
                orelse=untraced,
            )
            return ast.fix_missing_locations(
                ast.copy_location(chosen, untraced)
            )

        if isinstance(node, ast.Lambda):
            assert isinstance(original, ast.Lambda)
            node.body = branch(node.body, original.body, counts=True)
            return

        assert isinstance(node, _COMPREHENSIONS)
        assert isinstance(original, _COMPREHENSIONS)
        first = node.generators[0]
        # One part counts the iterations: the first to run in each of them.
        counted = bool(first.ifs)
        first.ifs = [
            branch(traced, untraced, counts=index == 0)
            for index, (traced, untraced) in enumerate(
                zip(first.ifs, original.generators[0].ifs, strict=True)
            )
        ]
        if isinstance(node, ast.DictComp):
            assert isinstance(original, ast.DictComp)
            node.key = branch(node.key, original.key, counts=not counted)
            node.value = branch(node.value, original.value)
        else:
            assert not isinstance(original, ast.DictComp)
            node.elt = branch(node.elt, original.elt, counts=not counted)
        first.iter = _hook_call(
            TRACE_LOOP_FUNCTION_NAME,
            [ast.Constant(value=region), first.iter],
            first.iter,
        )

    def delete_ast(self, node: ast.AST) -> set[int]:
        """Delete registry entries belonging to an AST subtree."""
        node_ids = {
            self.registry.node_to_id[ast_node]
            for ast_node in ast.walk(node)
            if ast_node in self.registry.node_to_id
        }
        return self.registry.delete_node_ids(node_ids)

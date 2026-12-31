"""Definition-level upstream subgraph of a node.

The IR (`GraphSpec`) expands every definition (root model, calculation, verification)
into one `NodeSpec` per output leaf. That is the right granularity for evaluation but
the wrong one for aggregation and provenance: any traversal over leaf nodes counts a
definition once per leaf it produces.

This module reduces the leaf graph to **definition granularity** (one node per
`$` / `@calculation` / `?verification` root in a scope) while preserving what a plain
edge set would throw away:

- `InputBinding`: which function parameter is bound to which declared reference, and
  which leaf paths that reference expands to.
- `AssumeEdge`: `@vq.assume` references, kept apart from data dependencies.

`upstream_subgraph()` returns everything a target transitively depends on, so one can
ask both "what is the total of some metadata key over this subgraph?" and "which
root-model fields does this verification ultimately read, through which parameters?".
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from inspect import isclass
from typing import TYPE_CHECKING, Annotated, Any, get_args, get_origin

from ._graph import topological_sort
from ._ir import DefinitionId, GraphSpec, NodeKind, build_graph_spec
from ._models import Project
from ._path import ProjectPath, parse_project_path
from ._table import Table

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from ._ir import DefinitionSpec


@dataclass(frozen=True, slots=True)
class DefinitionNode:
    """A definition (root model, calculation or verification) and the leaves it produces.

    `outputs` lists the value-bearing leaf paths only. A `Table` is stored in the IR both
    as a whole and as one node per key; the whole-table node carries no value and is left out.
    A definition whose type has no leaves at all (e.g. an empty root model) has no outputs
    but is still a node, so a dependency on it stays visible.
    """

    id: DefinitionId
    kind: NodeKind
    outputs: tuple[ProjectPath, ...]
    user_metadata: Mapping[str, Any] = field(default_factory=dict)

    def __hash__(self) -> int:
        return hash(self.id)


@dataclass(frozen=True, slots=True)
class InputBinding:
    """One function parameter of a consumer and where its value comes from.

    `ref` is the declared reference (may be a whole model or `Table`); `leaves` are the
    value-bearing leaf paths it expands to (whole-table nodes excluded).
    """

    param: str
    ref: ProjectPath
    leaves: frozenset[ProjectPath]


@dataclass(frozen=True, slots=True)
class DataEdge:
    """`target` reads data produced by `source`, through the listed parameter bindings.

    `bindings` is empty only for a hand-built `GraphSpec` whose node lists a dependency that
    none of its parameters reads. The dependency is kept as an edge, because evaluation orders
    by it, but it names no parameter and adds no leaves to `input_leaves()`.
    """

    source: DefinitionId
    target: DefinitionId
    bindings: tuple[InputBinding, ...]


@dataclass(frozen=True, slots=True)
class AssumeEdge:
    """`target` carries `@vq.assume(...)` pointing at the verification `source`.

    This is a premise relation, not a data dependency: `source` may itself depend on
    `target`'s output (compute assuming X, then verify X from the result). It is kept
    apart from `DataEdge` and never used for ordering.
    """

    source: DefinitionId
    target: DefinitionId


@dataclass(frozen=True, slots=True)
class UpstreamSubgraph:
    """Everything `target` transitively depends on, at definition granularity.

    `nodes` includes the target itself. `data_edges` and `assume_edges` are sorted
    deterministically. Edge direction is producer -> consumer.
    """

    target: DefinitionId
    nodes: Mapping[DefinitionId, DefinitionNode]
    data_edges: tuple[DataEdge, ...]
    assume_edges: tuple[AssumeEdge, ...]

    def predecessors(self, node_id: DefinitionId) -> frozenset[DefinitionId]:
        """Definitions whose data `node_id` reads directly."""
        return frozenset(edge.source for edge in self.data_edges if edge.target == node_id)

    def successors(self, node_id: DefinitionId) -> frozenset[DefinitionId]:
        """Definitions in this subgraph that read `node_id`'s data directly."""
        return frozenset(edge.target for edge in self.data_edges if edge.source == node_id)

    def assumptions_of(self, node_id: DefinitionId) -> frozenset[DefinitionId]:
        """Verifications that `node_id` assumes via `@vq.assume`."""
        return frozenset(edge.source for edge in self.assume_edges if edge.target == node_id)

    def inputs_of(self, node_id: DefinitionId) -> tuple[InputBinding, ...]:
        """All parameter bindings of `node_id`, grouped by source definition (declaration order within a group)."""
        return tuple(b for edge in self.data_edges if edge.target == node_id for b in edge.bindings)

    def input_leaves(self) -> frozenset[ProjectPath]:
        """Value-bearing root-model leaf paths at the start of every chain (join key for input provenance)."""
        return frozenset(
            leaf
            for edge in self.data_edges
            if self.nodes[edge.source].kind == NodeKind.MODEL
            for binding in edge.bindings
            for leaf in binding.leaves
        )

    def topological_order(self) -> list[DefinitionId]:
        """Definitions ordered so that every producer precedes its consumers (data edges only).

        Assume edges are not ordering constraints: an assumed verification is a premise
        checked after the fact and may itself depend on the assuming definition's output,
        so including them could introduce cycles. Assumed definitions are still part of
        `nodes` and appear in the order wherever their data dependencies place them.

        The order is the same on every run: definitions that become ready together keep the
        order of `nodes` and `data_edges`.
        """
        # Lists, not sets: the sort visits successors in iteration order, and the iteration
        # order of a set of DefinitionId changes with the hash seed of the process.
        successors: dict[DefinitionId, list[DefinitionId]] = {node_id: [] for node_id in self.nodes}
        for edge in self.data_edges:
            if edge.target not in successors[edge.source]:
                successors[edge.source].append(edge.target)
        return topological_sort(successors)

    def propagate_all(
        self,
        key: str,
        *,
        combine: Callable[[Iterable[float]], float],
        default: float = 0.0,
    ) -> dict[DefinitionId, float]:
        """Propagate a numeric metadata value along the DAG and return the result at every node.

        In topological order, each node gets::

            value(node) = own(node) + combine(value(p) for p in predecessors(node))

        where ``own(node)`` is ``node.user_metadata[key]`` (or ``default`` when the key is
        absent) and ``predecessors`` are the sources of the data edges into the node.
        ``combine`` is only called for nodes with at least one predecessor; input nodes get
        their own value.

        Assume edges do not take part: an assumed verification is a premise, not an input,
        and may itself read the assuming definition's output. Assumed definitions are still
        in ``nodes`` (so set-style totals include them) and get their own propagated value
        from their data dependencies.

        This is a recurrence along paths, not a reduction over the node set. With
        ``combine=max`` it yields the critical-path length (parallel makespan). With
        ``combine=sum`` a dependency shared by several paths (diamond) is counted once per
        path, so it is **not** a sequential total: for that, iterate ``nodes`` instead.

        Args:
            key: Metadata key to read from each node's ``user_metadata``.
            combine: Merges the propagated values of a node's predecessors (e.g. ``max``, ``sum``).
            default: Own value for nodes whose metadata lacks ``key``.

        Raises:
            TypeError: If a node's value under ``key`` is not a real number.

        """
        values: dict[DefinitionId, float] = {}
        for node_id in self.topological_order():
            own = self.nodes[node_id].user_metadata.get(key, default)
            if isinstance(own, bool) or not isinstance(own, (int, float)):
                msg = f"Metadata '{key}' of {node_id} must be a number, got {type(own).__name__}: {own!r}"
                raise TypeError(msg)
            preds = self.predecessors(node_id)
            if preds:
                own += combine(values[p] for p in sorted(preds, key=str))
            values[node_id] = own
        return values

    def propagate(
        self,
        key: str,
        *,
        combine: Callable[[Iterable[float]], float],
        default: float = 0.0,
    ) -> float:
        """Propagate a numeric metadata value along the DAG and return the result at ``target``.

        See ``propagate_all`` for the recurrence, the ``combine=sum`` caveat and the arguments.

        Example:
            >>> sub = upstream_subgraph(project, "Power::?verify_margin")
            >>> sub.propagate("compute_time_s", combine=max)  # critical path, parallel makespan
            35.0

        """
        return self.propagate_all(key, combine=combine, default=default)[self.target]

    def __len__(self) -> int:
        return len(self.nodes)

    def __contains__(self, node_id: object) -> bool:
        return node_id in self.nodes


# =============================================================================
# Reduction
# =============================================================================


class DefinitionNotFoundError(KeyError):
    """The requested target (or a definition another one refers to) is not a definition in the graph."""

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else ""


def _is_under(leaf: ProjectPath, ref: ProjectPath) -> bool:
    """True if `leaf` is `ref` itself or lies below it in the same definition."""
    return (
        leaf.scope == ref.scope
        and leaf.path.root == ref.path.root
        and leaf.path.parts[: len(ref.path.parts)] == ref.path.parts
    )


def _is_table_type(type_: Any) -> bool:
    if get_origin(type_) is Annotated:
        type_ = get_args(type_)[0]
    origin = get_origin(type_) or type_
    return isclass(origin) and issubclass(origin, Table)


def _value_leaves(spec: GraphSpec) -> dict[DefinitionId, tuple[ProjectPath, ...]]:
    """Node IDs that carry a value, per definition: every node except the whole-table ones.

    `Table` fields appear in the IR as the whole table plus the nodes of each entry; only
    the latter (and non-table leaves) hold values. The whole table is recognised by its
    output type, so it is left out even when its entries have no leaves of their own
    (a table of empty models).
    """
    leaves: dict[DefinitionId, list[ProjectPath]] = {}
    for path, node in spec.nodes.items():
        if not _is_table_type(node.output_type):
            leaves.setdefault(node.definition_id, []).append(path)
    return {definition_id: tuple(sorted(paths, key=str)) for definition_id, paths in leaves.items()}


def _resolve_target(target: ProjectPath | str | DefinitionId) -> DefinitionId:
    if isinstance(target, DefinitionId):
        return target
    if isinstance(target, str):
        target = parse_project_path(target)
    return DefinitionId.from_path(target)


class _Reducer:
    """Collects definition-level nodes and edges while walking upstream of a target.

    Reads the `GraphSpec` only: `definitions` says what exists and what each definition
    declares, `nodes` gives the leaves a declared reference expands to.
    """

    def __init__(self, spec: GraphSpec, *, follow_assumes: bool) -> None:
        self.spec = spec
        self.value_leaves = _value_leaves(spec)
        self.follow_assumes = follow_assumes
        self.nodes: dict[DefinitionId, DefinitionNode] = {}
        self.data_edges: list[DataEdge] = []
        self.assume_edges: list[AssumeEdge] = []

    def definition(self, node_id: DefinitionId, *, referred_by: DefinitionId) -> DefinitionSpec:
        """Look up a definition that `referred_by` reads or assumes."""
        if node_id not in self.spec.definitions:
            msg = f"Definition not found: {node_id} (referred to by {referred_by})"
            raise DefinitionNotFoundError(msg)
        return self.spec.definitions[node_id]

    def add_node(self, definition: DefinitionSpec) -> None:
        if definition.id not in self.nodes:
            self.nodes[definition.id] = DefinitionNode(
                id=definition.id,
                kind=definition.kind,
                outputs=self.value_leaves.get(definition.id, ()),
                user_metadata=definition.user_metadata,
            )

    def bindings(self, definition: DefinitionSpec) -> tuple[InputBinding, ...]:
        """Parameter bindings of a definition: each declared reference with the value leaves below it."""
        return tuple(
            InputBinding(
                param=param,
                ref=ref,
                leaves=frozenset(
                    leaf for leaf in self.value_leaves.get(DefinitionId.from_path(ref), ()) if _is_under(leaf, ref)
                ),
            )
            for param, ref in definition.param_mapping.items()
        )

    def unbound_sources(self, definition: DefinitionSpec, bound: Iterable[DefinitionId]) -> list[DefinitionId]:
        """Definitions among the node dependencies of `definition` that no parameter refers to.

        `build_graph_spec` derives the dependencies from the parameter references, so this is
        empty for every spec it builds. A hand-built `GraphSpec` may list more.
        """
        dependencies = {
            DefinitionId.from_path(dependency)
            for output in definition.outputs
            for dependency in self.spec.nodes[output].dependencies
        }
        return sorted(dependencies - set(bound) - {definition.id}, key=str)

    def expand(self, definition: DefinitionSpec) -> Iterable[DefinitionSpec]:
        """Record edges into `definition` and yield the definitions to visit next."""
        by_source: dict[DefinitionId, list[InputBinding]] = {}
        for binding in self.bindings(definition):
            by_source.setdefault(DefinitionId.from_path(binding.ref), []).append(binding)
        for source_id in self.unbound_sources(definition, by_source):
            by_source[source_id] = []
        for source_id, bindings in by_source.items():
            if source_id != definition.id:
                source = self.definition(source_id, referred_by=definition.id)
                self.data_edges.append(DataEdge(source=source_id, target=definition.id, bindings=tuple(bindings)))
                yield source
        for assumed_id in sorted(definition.assumed, key=str):
            if assumed_id not in self.spec.definitions:
                msg = f"Assumed verification not found: {assumed_id} (assumed by {definition.id})"
                raise DefinitionNotFoundError(msg)
            assumed = self.spec.definitions[assumed_id]
            self.assume_edges.append(AssumeEdge(source=assumed_id, target=definition.id))
            if self.follow_assumes:
                yield assumed
            else:
                self.add_node(assumed)

    def run(self, target_id: DefinitionId) -> UpstreamSubgraph:
        if target_id not in self.spec.definitions:
            msg = f"Definition not found: {target_id}"
            raise DefinitionNotFoundError(msg)
        target = self.spec.definitions[target_id]
        self.add_node(target)
        queue: deque[DefinitionSpec] = deque([target])
        expanded: set[DefinitionId] = set()
        while queue:
            definition = queue.popleft()
            if definition.id in expanded:
                continue
            expanded.add(definition.id)
            for source in self.expand(definition):
                self.add_node(source)
                queue.append(source)
        return UpstreamSubgraph(
            target=target_id,
            nodes=dict(sorted(self.nodes.items(), key=lambda kv: str(kv[0]))),
            data_edges=tuple(sorted(set(self.data_edges), key=lambda e: (str(e.source), str(e.target)))),
            assume_edges=tuple(sorted(set(self.assume_edges), key=lambda e: (str(e.source), str(e.target)))),
        )


def upstream_subgraph(
    source: Project | GraphSpec,
    target: ProjectPath | str | DefinitionId,
    *,
    follow_assumes: bool = True,
) -> UpstreamSubgraph:
    """Return the definition-level subgraph upstream of `target`.

    Args:
        source: A `Project` (its `GraphSpec` is built) or an already built `GraphSpec`.
            Both give the same result: the reduction reads the `GraphSpec` only.
        target: The definition to start from, as a `ProjectPath`, a `'Scope::path'` string
            (e.g. `"Power::?verify_margin"`), or a `DefinitionId`. Any leaf of the definition
            may be given; the whole definition is used.
        follow_assumes: If True (default), traversal continues through verifications referenced
            by `@vq.assume`, so the result contains the full assumption closure. If False, the
            assume edges and the assumed verifications are included but traversal does not continue
            through an assume edge. The upstream of an assumed verification is then present only
            where a data path reaches it as well.

    A definition whose type has no leaves (e.g. an empty root model that another scope reads
    as a whole) is included as a node with empty `outputs`, with its user metadata and its
    own inputs like any other definition.

    Raises:
        DefinitionNotFoundError: If `target`, or a definition that the upstream refers to,
            is not in `GraphSpec.definitions` (a subclass of `KeyError`).

    """
    spec = build_graph_spec(source) if isinstance(source, Project) else source
    return _Reducer(spec, follow_assumes=follow_assumes).run(_resolve_target(target))

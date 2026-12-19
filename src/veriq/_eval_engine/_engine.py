"""Core evaluation engine for computation graphs."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from veriq._graph import DependencyGraph
from veriq._ir import DefinitionId, NodeKind
from veriq._path import (
    CalcPath,
    ModelPath,
    ProjectPath,
    VerificationPath,
    get_value_by_parts,
    iter_leaf_path_parts,
)

from ._resolution import hydrate_inputs
from ._tree import PathNode, ScopeTree, build_scope_trees

if TYPE_CHECKING:
    from collections.abc import Generator

    from veriq._ir import GraphSpec

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class EvaluationResult:
    """Result of evaluating a computation graph.

    This is an immutable data structure containing all computed values
    organized as a tree structure, validity tracking, and any errors
    that occurred during evaluation.

    The tree structure provides:
    - Natural parent-child navigation for paths
    - No duplication between composite and leaf values
    - Extensibility for dependency visualization and interactive exploration

    Attributes:
        scopes: Tree-structured values organized by scope name.
        errors: List of (node_path, error_message) for any failed evaluations.
        raw_values: For verifications overridden to False because an assumption failed,
            the value the verification function actually returned. Empty otherwise.
        validity: Mapping from node path to validity status. True means the node's
            assumptions hold, False means an assumed verification failed.

    """

    scopes: dict[str, ScopeTree] = field(default_factory=dict)
    errors: list[tuple[ProjectPath, str]] = field(default_factory=list)
    validity: dict[ProjectPath, bool] = field(default_factory=dict)
    raw_values: dict[ProjectPath, Any] = field(default_factory=dict)

    @property
    def success(self) -> bool:
        """Check if evaluation completed without errors."""
        return len(self.errors) == 0

    def get_value(self, path: ProjectPath, *, raw: bool = False) -> Any:
        """Get a computed value by path.

        Navigates the tree structure to find the value at the given path.

        Args:
            path: The ProjectPath to look up.
            raw: If True, return the value the function actually produced, even for a
                verification that was overridden to False because an assumption it relies
                on failed (see `raw_values`). Default False returns the overridden value.

        Returns:
            The computed value at the given path.

        Raises:
            KeyError: If no value exists at the given path.

        """
        if raw and path in self.raw_values:
            return self.raw_values[path]
        scope_tree = self.scopes.get(path.scope)
        if scope_tree is None:
            msg = f"Scope '{path.scope}' not found"
            raise KeyError(msg)

        # Find the root node based on path type
        root_node: PathNode | None = None
        if isinstance(path.path, ModelPath):
            root_node = scope_tree.model
        elif isinstance(path.path, CalcPath):
            root_node = scope_tree.get_calculation(path.path.calc_name)
        elif isinstance(path.path, VerificationPath):
            root_node = scope_tree.get_verification(path.path.verification_name)

        if root_node is None:
            msg = f"Path '{path}' not found"
            raise KeyError(msg)

        # Navigate to the specific node
        current = root_node
        for part in path.path.parts:
            child = current.get_child(part)
            if child is None:
                msg = f"Path '{path}' not found"
                raise KeyError(msg)
            current = child

        if current.value is None and not current.is_leaf:
            msg = f"Path '{path}' is an intermediate node with no value"
            raise KeyError(msg)

        return current.value

    def get_scope_tree(self, scope_name: str) -> ScopeTree | None:
        """Get the tree for a specific scope.

        Args:
            scope_name: The name of the scope to look up.

        Returns:
            The ScopeTree for the scope, or None if not found.

        """
        return self.scopes.get(scope_name)

    def iter_leaf_values(self) -> Generator[tuple[ProjectPath, Any]]:
        """Iterate over all leaf path-value pairs.

        Yields:
            Tuples of (ProjectPath, value) for each leaf node in the tree.

        """
        for scope_tree in self.scopes.values():
            for node in scope_tree.iter_all_nodes():
                for leaf in node.iter_leaves():
                    yield leaf.path, leaf.value

    def has_value(self, path: ProjectPath) -> bool:
        """Check if a value exists at the given path.

        Args:
            path: The ProjectPath to check.

        Returns:
            True if a value exists at the path, False otherwise.

        """
        try:
            self.get_value(path)
        except KeyError:
            return False
        else:
            return True

    def is_valid(self, path: ProjectPath) -> bool:
        """Check if a value at path is valid (all assumptions hold).

        Args:
            path: The ProjectPath to check.

        Returns:
            True if the value is valid (assumptions hold), False otherwise.
            Returns True if the path is not in the validity dict (no assumptions).

        """
        return self.validity.get(path, True)


def _get_function_key(path: ProjectPath) -> str:
    """Get a unique key for the function associated with a path.

    Multiple leaf paths may share the same underlying function.
    This key identifies the function so we only call it once.
    """
    return f"{path.scope}::{path.path.root}"


def _check_validity(  # noqa: C901, PLR0912
    graph_spec: GraphSpec,
    values: dict[ProjectPath, Any],
    eval_order: list[ProjectPath],
) -> tuple[dict[ProjectPath, bool], dict[ProjectPath, Any]]:
    """Check validity based on assumed verifications.

    A node is invalid if:
    1. It assumes a verification that returned False (or was not evaluated)
    2. It depends on a node that is invalid (transitive invalidity)

    IMPORTANT: This function modifies `values` in place - invalid verification
    values are overridden to False to ensure consistent behavior for all API users.

    Args:
        graph_spec: The specification of nodes and their dependencies.
        values: The computed values dict (will be modified in place for invalid verifications).
        eval_order: The topological order of evaluation.

    Returns:
        Tuple of (validity, raw_values): validity maps paths to validity status
        (True = valid); raw_values holds the pre-override value of every verification
        that was overridden to False.

    """
    validity: dict[ProjectPath, bool] = dict.fromkeys(values, True)

    # First pass: Check direct assumptions, once per definition (all its output leaves share them)
    for definition in graph_spec.definitions.values():
        assumption_holds = True
        for assumed in definition.assumed:
            # Check ALL leaf paths of the verification (for Table[K, bool])
            verif_results = [values.get(p) for p in values if DefinitionId.from_path(p) == assumed]
            # Assumption holds only if ALL verification results are True
            if not all(v is True for v in verif_results if v is not None):
                assumption_holds = False
                break

        # Mark the outputs invalid if an assumed verification failed
        if not assumption_holds:
            for output_path in definition.outputs:
                validity[output_path] = False

    # Second pass: Propagate invalidity through dependencies (in topological order)
    for path in eval_order:
        if path not in validity:
            continue
        if not validity[path]:
            continue  # Already invalid

        spec = graph_spec.nodes.get(path)
        if spec is None:
            continue

        # Check if any dependency is invalid
        for dep_path in spec.dependencies:
            if not validity.get(dep_path, True):
                validity[path] = False
                break

    # Override invalid verification values to False, keeping the original value aside.
    # This ensures consistent behavior for both Python API and CLI users
    raw_values: dict[ProjectPath, Any] = {}
    for path, is_valid in validity.items():
        if not is_valid and isinstance(path.path, VerificationPath) and path in values:
            raw_values[path] = values[path]
            values[path] = False

    return validity, raw_values


def _make_output_leaf_path(
    base_path: ProjectPath,
    leaf_parts: tuple,
) -> ProjectPath:
    """Create an output leaf path from a base path and leaf parts."""
    if isinstance(base_path.path, CalcPath):
        leaf_path = CalcPath(root=base_path.path.root, parts=leaf_parts)
    elif isinstance(base_path.path, VerificationPath):
        leaf_path = VerificationPath(root=base_path.path.root, parts=leaf_parts)
    else:
        msg = f"Cannot create output leaf path for: {type(base_path.path)}"
        raise TypeError(msg)

    return ProjectPath(scope=base_path.scope, path=leaf_path)


def evaluate_graph(  # noqa: C901
    graph_spec: GraphSpec,
    initial_values: dict[ProjectPath, Any],
) -> EvaluationResult:
    """Evaluate the computation graph with given initial values.

    This is a pure function that:
    1. Builds a DependencyGraph from the GraphSpec
    2. Validates the graph (checks for cycles, missing dependencies)
    3. Computes topological order
    4. Evaluates each node in order, resolving dependencies from computed values

    Args:
        graph_spec: The specification of nodes and their dependencies.
        initial_values: Values for MODEL nodes (input data from TOML/etc).

    Returns:
        EvaluationResult containing computed values and any errors.

    Example:
        >>> spec = build_graph_spec(project)
        >>> initial = {path: value for path, value in model_data}
        >>> result = evaluate_graph(spec, initial)
        >>> if result.success:
        ...     print(result.values)

    """
    # Build the dependency graph from node specs
    edges: list[tuple[ProjectPath, ProjectPath]] = []
    for node in graph_spec.nodes.values():
        edges.extend((dep, node.id) for dep in node.dependencies)

    graph = DependencyGraph.from_edges(edges)

    # Add isolated nodes (MODEL nodes with no dependents may not have edges)
    # We need to ensure all nodes are in the graph for proper ordering

    # Validate the graph
    validation_errors = graph.validate()
    if validation_errors:
        return EvaluationResult(
            scopes={},
            errors=[
                (
                    ProjectPath(
                        scope="__validation__",
                        path=ModelPath(root="$", parts=()),
                    ),
                    err,
                )
                for err in validation_errors
            ],
        )

    # Get evaluation order
    try:
        eval_order = graph.topological_order()
    except ValueError as e:
        return EvaluationResult(
            scopes={},
            errors=[
                (
                    ProjectPath(
                        scope="__validation__",
                        path=ModelPath(root="$", parts=()),
                    ),
                    str(e),
                ),
            ],
        )

    # Initialize values with initial_values
    values: dict[ProjectPath, Any] = dict(initial_values)
    errors: list[tuple[ProjectPath, str]] = []

    # Track which functions have been evaluated
    # (Multiple leaf paths share the same underlying function)
    evaluated_functions: set[str] = set()

    logger.debug("Starting evaluation with %d nodes in order", len(eval_order))

    for node_path in eval_order:
        # Skip if already have value (MODEL node or already computed)
        if node_path in values:
            logger.debug("Skipping %s (already has value)", node_path)
            continue

        spec = graph_spec.nodes.get(node_path)
        if spec is None:
            errors.append((node_path, f"No spec found for node {node_path}"))
            continue

        if spec.kind == NodeKind.MODEL:
            errors.append((node_path, f"Missing initial value for model node {node_path}"))
            continue

        # For CALCULATION and VERIFICATION nodes: the function belongs to the definition
        definition = graph_spec.definitions.get(spec.definition_id)
        if definition is None or definition.compute_fn is None:
            errors.append((node_path, f"No compute function for node {node_path}"))
            continue

        # Check if we've already evaluated this function
        func_key = _get_function_key(node_path)
        if func_key in evaluated_functions:
            # Value should already be computed by the first leaf path
            continue

        logger.debug("Evaluating %s", node_path)

        # Hydrate inputs from leaf values
        try:
            input_values = hydrate_inputs(
                definition.param_mapping,
                values,
                graph_spec,
            )
        except KeyError as e:
            errors.append((node_path, f"Missing dependency value: {e}"))
            continue

        # Call the function
        try:
            result = definition.compute_fn(**input_values)
        except Exception as e:  # noqa: BLE001 - Collect user-function failures without catching interrupts.
            errors.append((node_path, f"Evaluation error: {e}"))
            continue

        logger.debug("Result for %s: %r", node_path, result)

        # Decompose result into leaf values
        # The definition's output type gives the full output structure
        for leaf_parts in iter_leaf_path_parts(definition.output_type):
            leaf_ppath = _make_output_leaf_path(node_path, leaf_parts)
            leaf_value = get_value_by_parts(result, leaf_parts)
            values[leaf_ppath] = leaf_value
            logger.debug("  Set %s = %r", leaf_ppath, leaf_value)

        evaluated_functions.add(func_key)

    # Check validity based on assumed verifications
    # Note: _check_validity modifies values in place for invalid verifications
    # (invalid verifications are overridden to False)
    validity, raw_values = _check_validity(graph_spec, values, eval_order)

    # Build tree structure from flat values
    scopes = build_scope_trees(values)

    return EvaluationResult(scopes=scopes, errors=errors, validity=validity, raw_values=raw_values)

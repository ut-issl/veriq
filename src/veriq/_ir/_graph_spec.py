"""Graph specification containing all node specs."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ._definition_spec import DefinitionId

if TYPE_CHECKING:
    from typing_extensions import TypeForm

    from veriq._path import ProjectPath

    from ._definition_spec import DefinitionSpec
    from ._node_spec import NodeKind, NodeSpec


@dataclass(frozen=True, slots=True)
class GraphSpec:
    """Specification of the entire computation graph.

    This is an immutable collection that fully describes the computation graph at two
    levels: `definitions` holds what the user declared (one entry per root model,
    calculation and verification), `nodes` holds the output leaves they expand to,
    which is the granularity of evaluation. It can be:
    - Validated for correctness
    - Transformed into a DependencyGraph for evaluation
    - (Future) Serialized/deserialized for caching

    Attributes:
        nodes: Mapping from node ID (ProjectPath) to NodeSpec.
        definitions: Mapping from definition ID to DefinitionSpec. A definition whose
            output type has no leaves has an entry here but no node.
        scope_names: Tuple of scope names in the graph.
        type_registry: Mapping from ProjectPath to type for type resolution.
            This allows looking up types at any path without traversing
            the user-facing Project structure.

    Example:
        >>> spec = GraphSpec(
        ...     nodes={path1: node1, path2: node2},
        ...     definitions={definition1.id: definition1, definition2.id: definition2},
        ...     scope_names=("Power", "Thermal"),
        ...     type_registry={path1: float, path2: bool},
        ... )
        >>> spec.get_nodes_by_kind(NodeKind.CALCULATION)
        [node1]

    """

    nodes: dict[ProjectPath, NodeSpec] = field(default_factory=dict)
    definitions: dict[DefinitionId, DefinitionSpec] = field(default_factory=dict)
    scope_names: tuple[str, ...] = field(default_factory=tuple)
    type_registry: dict[ProjectPath, TypeForm[Any]] = field(default_factory=dict)

    def get_node(self, path: ProjectPath) -> NodeSpec:
        """Get a node by its path.

        Args:
            path: The ProjectPath identifying the node.

        Returns:
            The NodeSpec at the given path.

        Raises:
            KeyError: If no node exists at the given path.

        """
        return self.nodes[path]

    def get_definition(self, path: ProjectPath) -> DefinitionSpec:
        """Get the definition a path belongs to.

        Args:
            path: The ID of a node, or any other path below a definition's root.

        Returns:
            The DefinitionSpec of the root model, calculation or verification.

        Raises:
            KeyError: If the graph has no such definition.

        """
        return self.definitions[DefinitionId.from_path(path)]

    def get_nodes_by_kind(self, kind: NodeKind) -> list[NodeSpec]:
        """Get all nodes of a specific kind.

        Args:
            kind: The NodeKind to filter by.

        Returns:
            List of NodeSpecs with the specified kind.

        """
        return [node for node in self.nodes.values() if node.kind == kind]

    def get_nodes_in_scope(self, scope_name: str) -> list[NodeSpec]:
        """Get all nodes in a specific scope.

        Args:
            scope_name: The name of the scope to filter by.

        Returns:
            List of NodeSpecs in the specified scope.

        """
        return [node for node in self.nodes.values() if node.id.scope == scope_name]

    def get_type(self, path: ProjectPath) -> TypeForm[Any]:
        """Get the type at a specific path.

        Args:
            path: The ProjectPath to look up.

        Returns:
            The type at the given path.

        Raises:
            KeyError: If the path is not in the type registry.

        """
        return self.type_registry[path]

    def __len__(self) -> int:
        """Return the number of nodes in the graph."""
        return len(self.nodes)

    def __contains__(self, path: ProjectPath) -> bool:
        """Check if a node exists at the given path."""
        return path in self.nodes

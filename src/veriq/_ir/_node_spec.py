"""Node specification for computation graphs."""

from dataclasses import dataclass, field
from enum import StrEnum, auto
from typing import TYPE_CHECKING, Any

from ._definition_spec import DefinitionId

if TYPE_CHECKING:
    from typing_extensions import TypeForm

    from veriq._path import ProjectPath


class NodeKind(StrEnum):
    """The kind of node in the computation graph."""

    MODEL = auto()  # Input data from model (leaf values)
    CALCULATION = auto()  # Computed value
    VERIFICATION = auto()  # Verification check (returns bool or Table[K, bool])


@dataclass(frozen=True, slots=True)
class NodeSpec:
    """Specification of a computation node: one output leaf of a definition.

    This is a pure, immutable data structure, the intermediate representation between
    the user-facing API and the evaluation engine. It holds leaf-level data only. What
    belongs to the definition as a whole (function, parameter mapping, user metadata,
    assumptions) is stored once in the `DefinitionSpec` that `definition_id` names:
    `graph_spec.definitions[node.definition_id]`.

    Attributes:
        id: Unique identifier (ProjectPath) for this node.
        kind: Whether this is a MODEL, CALCULATION, or VERIFICATION node.
        dependencies: Set of node IDs this node depends on (leaf-level paths).
        output_type: The Python type of this node's output (the leaf type).
        field_metadata: Metadata declared on the root-model field definition via
            `Annotated[T, vq.Meta(...)]`, merged along the path from the root model to
            this leaf (nearest wins). Only MODEL nodes carry it; empty otherwise.

    Example:
        One output leaf of a calculation that reads voltage and current:

        >>> NodeSpec(
        ...     id=ProjectPath("Power", CalcPath("@compute_power", ())),
        ...     kind=NodeKind.CALCULATION,
        ...     dependencies=frozenset({
        ...         ProjectPath("Power", ModelPath("$", (AttributePart("voltage"),))),
        ...         ProjectPath("Power", ModelPath("$", (AttributePart("current"),))),
        ...     }),
        ...     output_type=float,
        ... )

    """

    id: ProjectPath
    kind: NodeKind
    dependencies: frozenset[ProjectPath]
    output_type: TypeForm[Any]
    field_metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def definition_id(self) -> DefinitionId:
        """The definition this node is an output leaf of."""
        return DefinitionId.from_path(self.id)

    def is_input(self) -> bool:
        """Check if this is an input node (MODEL kind with no dependencies)."""
        return self.kind == NodeKind.MODEL and len(self.dependencies) == 0

    def __hash__(self) -> int:
        """Hash based on the node ID."""
        return hash(self.id)

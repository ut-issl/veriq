"""Definition specification: the facts shared by every output leaf of one definition."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

    from typing_extensions import TypeForm

    from veriq._path import ProjectPath

    from ._node_spec import NodeKind


@dataclass(frozen=True, slots=True)
class DefinitionId:
    """Identity of a definition: a scope and a path root (`$`, `@name` or `?name`)."""

    scope: str
    root: str

    @classmethod
    def from_path(cls, path: ProjectPath) -> DefinitionId:
        """Return the definition that `path` (any leaf or the root itself) belongs to."""
        return cls(scope=path.scope, root=path.path.root)

    def __str__(self) -> str:
        """Format as `Scope::root`, the same spelling as a `ProjectPath` without parts."""
        return f"{self.scope}::{self.root}"


@dataclass(frozen=True, slots=True)
class DefinitionSpec:
    """Specification of one definition: a root model, a calculation or a verification.

    A definition is what the user declares once (`@scope.root_model()`, `@scope.calculation()`,
    `@scope.verification()`). The graph expands it into one `NodeSpec` per output leaf for
    evaluation; everything that belongs to the definition as a whole is stored here, once.
    Only facts that follow directly from the project definition are kept. Derived data
    (edges between definitions, upstream closures, orderings) is computed by the consumers.

    Attributes:
        id: Unique identifier of the definition.
        kind: Whether this is a MODEL, CALCULATION, or VERIFICATION definition.
        output_type: The full output type: the root model class, or the declared return
            type of the function, before leaf expansion.
        outputs: IDs of the nodes this definition expands to, in expansion order. Empty when
            the output type has no leaves (e.g. an empty root model); the definition still
            exists and can be referenced.
        param_mapping: Maps function parameter names to the declared dependency paths,
            before leaf expansion. Empty for MODEL definitions.
        assumed: Verifications this definition assumes via `@vq.assume`.
        compute_fn: Function to compute the value. None for MODEL definitions.
        xfail: Whether a verification is expected to fail. False for other kinds.
        user_metadata: User-defined metadata given via the `metadata=` argument of the
            `root_model` / `calculation` / `verification` decorators. The dict is the one
            stored on the definition, not a copy.

    """

    id: DefinitionId
    kind: NodeKind
    output_type: TypeForm[Any]
    outputs: tuple[ProjectPath, ...] = ()
    param_mapping: dict[str, ProjectPath] = field(default_factory=dict)
    assumed: frozenset[DefinitionId] = frozenset()
    compute_fn: Callable[..., Any] | None = None
    xfail: bool = False
    user_metadata: dict[str, Any] = field(default_factory=dict)

    def __hash__(self) -> int:
        """Hash based on the definition ID."""
        return hash(self.id)

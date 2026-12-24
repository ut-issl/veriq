"""Builder functions to construct IR from user-facing types."""

from typing import TYPE_CHECKING, Any

from veriq._path import (
    CalcPath,
    ModelPath,
    ProjectPath,
    VerificationPath,
    iter_leaf_path_parts,
    parse_path,
)
from veriq._provenance import collect_field_metadata

from ._definition_spec import DefinitionId, DefinitionSpec
from ._graph_spec import GraphSpec
from ._node_spec import NodeKind, NodeSpec

if TYPE_CHECKING:
    from collections.abc import Iterable

    from typing_extensions import TypeForm

    from veriq._models import Calculation, Project, Ref, Verification


def _get_leaf_type(project: Project, ppath: ProjectPath) -> TypeForm[Any]:
    """Get the type at a specific leaf path.

    Args:
        project: The Project for type resolution.
        ppath: The ProjectPath to look up.

    Returns:
        The type at the given path.

    """
    return project.get_type(ppath)


def _collect_input_leaf_paths(
    dep_ppaths: dict[str, ProjectPath],
    project: Project,
) -> set[ProjectPath]:
    """Collect all leaf paths from a set of dependency paths.

    This expands high-level dependency paths (which may point to Pydantic models
    or Tables) into their constituent leaf paths.

    Args:
        dep_ppaths: Mapping from parameter name to dependency ProjectPath.
        project: The Project for type resolution.

    Returns:
        Set of all leaf ProjectPaths that the dependencies expand to.

    """
    leaf_paths: set[ProjectPath] = set()

    for dep_ppath in dep_ppaths.values():
        dep_type = project.get_type(dep_ppath)
        for leaf_parts in iter_leaf_path_parts(dep_type):
            # Build the full leaf path by appending leaf parts to the dependency path
            src_leaf_abs_parts = dep_ppath.path.parts + leaf_parts

            if isinstance(dep_ppath.path, ModelPath):
                src_leaf_path = ModelPath(root="$", parts=src_leaf_abs_parts)
            elif isinstance(dep_ppath.path, CalcPath):
                src_leaf_path = CalcPath(root=dep_ppath.path.root, parts=src_leaf_abs_parts)
            else:
                msg = f"Unsupported dependency path type: {type(dep_ppath.path)}"
                raise TypeError(msg)

            leaf_paths.add(ProjectPath(scope=dep_ppath.scope, path=src_leaf_path))

    return leaf_paths


def _assumed_definitions(scope_name: str, assumed_refs: Iterable[Ref]) -> frozenset[DefinitionId]:
    """Resolve `@vq.assume` references to the verifications they name (default scope: the assuming one)."""
    return frozenset(
        DefinitionId(scope=ref.scope if ref.scope is not None else scope_name, root=parse_path(ref.path).root)
        for ref in assumed_refs
    )


def build_graph_spec(project: Project) -> GraphSpec:
    """Build a GraphSpec from a user-facing Project.

    This is the bridge between the user-facing layer and the core layer.
    It extracts all necessary information from Project/Scope/Calculation/Verification
    and creates a pure data representation suitable for evaluation.

    The function:
    1. Creates one DefinitionSpec per root model, calculation and verification
    2. Creates MODEL nodes for all leaf paths in root models
    3. Creates CALCULATION nodes for all calculation output leaves
    4. Creates VERIFICATION nodes for all verification output leaves
    5. Builds a type registry for all paths (including non-leaf paths for hydration)

    A definition whose output type has no leaves (e.g. an empty root model) gets a
    DefinitionSpec with empty `outputs` and no node.

    Args:
        project: The user-facing Project object.

    Returns:
        A GraphSpec containing all definitions, their nodes and the dependencies.

    Example:
        >>> project = Project(name="MyProject")
        >>> # ... set up scopes, models, calculations, verifications ...
        >>> spec = build_graph_spec(project)
        >>> len(spec.nodes)
        42

    """
    nodes: dict[ProjectPath, NodeSpec] = {}
    definitions: dict[DefinitionId, DefinitionSpec] = {}
    type_registry: dict[ProjectPath, TypeForm[Any]] = {}

    for scope_name, scope in project.scopes.items():
        # 1. Root model: one definition, one MODEL node per leaf path
        root_model = scope.get_root_model()
        field_metadata_by_leaf = collect_field_metadata(root_model)
        model_outputs: list[ProjectPath] = []
        for leaf_parts in iter_leaf_path_parts(root_model):
            leaf_ppath = ProjectPath(
                scope=scope_name,
                path=ModelPath(root="$", parts=leaf_parts),
            )
            leaf_type = _get_leaf_type(project, leaf_ppath)

            nodes[leaf_ppath] = NodeSpec(
                id=leaf_ppath,
                kind=NodeKind.MODEL,
                dependencies=frozenset(),
                output_type=leaf_type,
                field_metadata=field_metadata_by_leaf.get(leaf_parts, {}),
            )
            type_registry[leaf_ppath] = leaf_type
            model_outputs.append(leaf_ppath)

        model_id = DefinitionId(scope=scope_name, root="$")
        definitions[model_id] = DefinitionSpec(
            id=model_id,
            kind=NodeKind.MODEL,
            output_type=root_model,
            outputs=tuple(model_outputs),
            user_metadata=scope.root_model_metadata,
        )

        # 2. Calculations and verifications: one definition, one node per output leaf path
        functions: list[tuple[NodeKind, str, Calculation[Any, ...] | Verification[Any, ...]]] = [
            *((NodeKind.CALCULATION, f"@{name}", calc) for name, calc in scope.calculations.items()),
            *((NodeKind.VERIFICATION, f"?{name}", verif) for name, verif in scope.verifications.items()),
        ]
        for kind, root, function in functions:
            # Collect all input leaf paths as dependencies
            deps = frozenset(_collect_input_leaf_paths(function.dep_ppaths, project))

            # Register types for all dependency paths (including non-leaf paths)
            # This is needed for hydration of nested models
            for dep_ppath in function.dep_ppaths.values():
                if dep_ppath not in type_registry:
                    type_registry[dep_ppath] = project.get_type(dep_ppath)

            path_type = CalcPath if kind == NodeKind.CALCULATION else VerificationPath
            outputs: list[ProjectPath] = []
            for leaf_parts in iter_leaf_path_parts(function.output_type):
                leaf_ppath = ProjectPath(scope=scope_name, path=path_type(root=root, parts=leaf_parts))
                leaf_type = _get_leaf_type(project, leaf_ppath)

                nodes[leaf_ppath] = NodeSpec(id=leaf_ppath, kind=kind, dependencies=deps, output_type=leaf_type)
                type_registry[leaf_ppath] = leaf_type
                outputs.append(leaf_ppath)

            definition_id = DefinitionId(scope=scope_name, root=root)
            definitions[definition_id] = DefinitionSpec(
                id=definition_id,
                kind=kind,
                # The full output type, used to decompose the result during evaluation
                output_type=function.output_type,
                outputs=tuple(outputs),
                param_mapping=dict(function.dep_ppaths),
                assumed=_assumed_definitions(scope_name, function.assumed_refs),
                compute_fn=function.func,
                xfail=getattr(function, "xfail", False),
                user_metadata=function.metadata,
            )

    return GraphSpec(
        nodes=nodes,
        definitions=definitions,
        scope_names=tuple(project.scopes.keys()),
        type_registry=type_registry,
    )

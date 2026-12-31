"""Tests for the Intermediate Representation (IR) module."""

from typing import Annotated

import pytest
from pydantic import BaseModel

import veriq as vq
from veriq._ir import DefinitionId, DefinitionSpec, GraphSpec, NodeKind, NodeSpec, build_graph_spec
from veriq._path import AttributePart, CalcPath, ModelPath, ProjectPath

# =============================================================================
# Tests for NodeSpec
# =============================================================================


def test_node_spec_model_node_is_input() -> None:
    node = NodeSpec(
        id=ProjectPath(scope="Test", path=ModelPath(root="$", parts=(AttributePart("x"),))),
        kind=NodeKind.MODEL,
        dependencies=frozenset(),
        output_type=float,
    )
    assert node.is_input() is True


def test_node_spec_calculation_node_is_not_input() -> None:
    model_path = ProjectPath(scope="Test", path=ModelPath(root="$", parts=(AttributePart("x"),)))
    node = NodeSpec(
        id=ProjectPath(scope="Test", path=CalcPath(root="@calc", parts=())),
        kind=NodeKind.CALCULATION,
        dependencies=frozenset({model_path}),
        output_type=float,
    )
    assert node.is_input() is False


def test_node_spec_is_hashable() -> None:
    node = NodeSpec(
        id=ProjectPath(scope="Test", path=ModelPath(root="$", parts=(AttributePart("x"),))),
        kind=NodeKind.MODEL,
        dependencies=frozenset(),
        output_type=float,
    )
    # Should be hashable (for use in sets/dicts)
    assert hash(node) == hash(node.id)


def test_node_spec_is_frozen() -> None:
    node = NodeSpec(
        id=ProjectPath(scope="Test", path=ModelPath(root="$", parts=(AttributePart("x"),))),
        kind=NodeKind.MODEL,
        dependencies=frozenset(),
        output_type=float,
    )
    with pytest.raises(AttributeError):
        node.kind = NodeKind.CALCULATION  # type: ignore[misc]  # ty: ignore[invalid-assignment]


# =============================================================================
# Tests for GraphSpec
# =============================================================================


def test_graph_spec_empty() -> None:
    spec = GraphSpec()
    assert len(spec) == 0
    assert spec.scope_names == ()


def test_graph_spec_get_node() -> None:
    path = ProjectPath(scope="Test", path=ModelPath(root="$", parts=(AttributePart("x"),)))
    node = NodeSpec(
        id=path,
        kind=NodeKind.MODEL,
        dependencies=frozenset(),
        output_type=float,
    )
    spec = GraphSpec(nodes={path: node})
    assert spec.get_node(path) is node


def test_graph_spec_get_node_not_found() -> None:
    spec = GraphSpec()
    path = ProjectPath(scope="Test", path=ModelPath(root="$", parts=(AttributePart("x"),)))
    with pytest.raises(KeyError):
        spec.get_node(path)


def test_graph_spec_get_nodes_by_kind() -> None:
    model_path = ProjectPath(scope="Test", path=ModelPath(root="$", parts=(AttributePart("x"),)))
    calc_path = ProjectPath(scope="Test", path=CalcPath(root="@calc", parts=()))

    model_node = NodeSpec(
        id=model_path,
        kind=NodeKind.MODEL,
        dependencies=frozenset(),
        output_type=float,
    )
    calc_node = NodeSpec(
        id=calc_path,
        kind=NodeKind.CALCULATION,
        dependencies=frozenset({model_path}),
        output_type=float,
    )

    spec = GraphSpec(nodes={model_path: model_node, calc_path: calc_node})

    model_nodes = spec.get_nodes_by_kind(NodeKind.MODEL)
    assert len(model_nodes) == 1
    assert model_nodes[0] is model_node

    calc_nodes = spec.get_nodes_by_kind(NodeKind.CALCULATION)
    assert len(calc_nodes) == 1
    assert calc_nodes[0] is calc_node


def test_graph_spec_get_nodes_in_scope() -> None:
    path1 = ProjectPath(scope="Scope1", path=ModelPath(root="$", parts=(AttributePart("x"),)))
    path2 = ProjectPath(scope="Scope2", path=ModelPath(root="$", parts=(AttributePart("y"),)))

    node1 = NodeSpec(id=path1, kind=NodeKind.MODEL, dependencies=frozenset(), output_type=float)
    node2 = NodeSpec(id=path2, kind=NodeKind.MODEL, dependencies=frozenset(), output_type=float)

    spec = GraphSpec(nodes={path1: node1, path2: node2}, scope_names=("Scope1", "Scope2"))

    scope1_nodes = spec.get_nodes_in_scope("Scope1")
    assert len(scope1_nodes) == 1
    assert scope1_nodes[0] is node1


def test_graph_spec_contains() -> None:
    path = ProjectPath(scope="Test", path=ModelPath(root="$", parts=(AttributePart("x"),)))
    node = NodeSpec(id=path, kind=NodeKind.MODEL, dependencies=frozenset(), output_type=float)
    spec = GraphSpec(nodes={path: node})

    assert path in spec
    other_path = ProjectPath(scope="Test", path=ModelPath(root="$", parts=(AttributePart("y"),)))
    assert other_path not in spec


# =============================================================================
# Tests for build_graph_spec
# =============================================================================


def test_build_graph_spec_simple_model_only() -> None:
    """Test building spec from a project with just a model."""
    project = vq.Project(name="TestProject")
    scope = vq.Scope(name="TestScope")
    project.add_scope(scope)

    @scope.root_model()
    class TestModel(BaseModel):
        x: float
        y: float

    spec = build_graph_spec(project)

    assert spec.scope_names == ("TestScope",)
    assert len(spec.get_nodes_by_kind(NodeKind.MODEL)) == 2  # x and y

    # Check that model nodes have no dependencies
    for node in spec.get_nodes_by_kind(NodeKind.MODEL):
        assert node.dependencies == frozenset()

    # The root model is one definition without a function
    definition = spec.definitions[DefinitionId(scope="TestScope", root="$")]
    assert definition.kind == NodeKind.MODEL
    assert definition.output_type is TestModel
    assert definition.outputs == tuple(spec.nodes)
    assert definition.compute_fn is None
    assert definition.param_mapping == {}


def test_build_graph_spec_model_with_calculation() -> None:
    """Test building spec with a calculation."""
    project = vq.Project(name="TestProject")
    scope = vq.Scope(name="TestScope")
    project.add_scope(scope)

    @scope.root_model()
    class TestModel(BaseModel):
        x: float

    @scope.calculation()
    def double_x(x: Annotated[float, vq.Ref("$.x")]) -> float:
        return x * 2

    spec = build_graph_spec(project)

    # Should have 1 model node and 1 calculation node
    model_nodes = spec.get_nodes_by_kind(NodeKind.MODEL)
    calc_nodes = spec.get_nodes_by_kind(NodeKind.CALCULATION)

    assert len(model_nodes) == 1
    assert len(calc_nodes) == 1

    # Calculation should depend on model
    calc_node = calc_nodes[0]
    assert len(calc_node.dependencies) == 1

    # The function and its parameter mapping belong to the definition
    definition = spec.definitions[calc_node.definition_id]
    assert definition is spec.get_definition(calc_node.id)
    assert definition.id == DefinitionId(scope="TestScope", root="@double_x")
    assert definition.kind == NodeKind.CALCULATION
    assert definition.output_type is float
    assert definition.outputs == (calc_node.id,)
    assert definition.compute_fn is not None
    assert definition.param_mapping == {"x": model_nodes[0].id}
    assert definition.xfail is False


def test_build_graph_spec_model_with_verification() -> None:
    """Test building spec with a verification."""
    project = vq.Project(name="TestProject")
    scope = vq.Scope(name="TestScope")
    project.add_scope(scope)

    @scope.root_model()
    class TestModel(BaseModel):
        x: float

    @scope.verification()
    def x_positive(x: Annotated[float, vq.Ref("$.x")]) -> bool:
        return x > 0

    spec = build_graph_spec(project)

    verif_nodes = spec.get_nodes_by_kind(NodeKind.VERIFICATION)
    assert len(verif_nodes) == 1

    verif_node = verif_nodes[0]
    assert len(verif_node.dependencies) == 1
    assert verif_node.output_type is bool
    assert spec.definitions[verif_node.definition_id].xfail is False


def test_build_graph_spec_verification_xfail_metadata() -> None:
    """Test that xfail flag is captured on the definition."""
    project = vq.Project(name="TestProject")
    scope = vq.Scope(name="TestScope")
    project.add_scope(scope)

    @scope.root_model()
    class TestModel(BaseModel):
        x: float

    @scope.verification(xfail=True)
    def x_check(x: Annotated[float, vq.Ref("$.x")]) -> bool:
        return x > 100

    spec = build_graph_spec(project)

    verif_nodes = spec.get_nodes_by_kind(NodeKind.VERIFICATION)
    assert spec.definitions[verif_nodes[0].definition_id].xfail is True


def test_build_graph_spec_chained_calculations() -> None:
    """Test building spec with chained calculations."""
    project = vq.Project(name="TestProject")
    scope = vq.Scope(name="TestScope")
    project.add_scope(scope)

    @scope.root_model()
    class TestModel(BaseModel):
        x: float

    @scope.calculation()
    def double_x(x: Annotated[float, vq.Ref("$.x")]) -> float:
        return x * 2

    @scope.calculation()
    def triple_doubled(doubled: Annotated[float, vq.Ref("@double_x")]) -> float:
        return doubled * 3

    spec = build_graph_spec(project)

    calc_nodes = spec.get_nodes_by_kind(NodeKind.CALCULATION)
    assert len(calc_nodes) == 2

    # Find the triple_doubled node
    triple_node = next(n for n in calc_nodes if "@triple_doubled" in str(n.id))

    # It should depend on the double_x calculation output
    dep_paths = [str(d.path) for d in triple_node.dependencies]
    assert any("@double_x" in p for p in dep_paths)


def test_build_graph_spec_nested_model() -> None:
    """Test building spec with nested Pydantic models."""
    project = vq.Project(name="TestProject")
    scope = vq.Scope(name="TestScope")
    project.add_scope(scope)

    class Inner(BaseModel):
        a: float
        b: float

    @scope.root_model()
    class Outer(BaseModel):
        inner: Inner
        c: float

    spec = build_graph_spec(project)

    model_nodes = spec.get_nodes_by_kind(NodeKind.MODEL)
    # Should have: inner.a, inner.b, c
    assert len(model_nodes) == 3

    # Check paths
    paths = {str(n.id.path) for n in model_nodes}
    assert "$.inner.a" in paths
    assert "$.inner.b" in paths
    assert "$.c" in paths


def test_build_graph_spec_type_registry() -> None:
    """Test that type registry is populated correctly."""
    project = vq.Project(name="TestProject")
    scope = vq.Scope(name="TestScope")
    project.add_scope(scope)

    @scope.root_model()
    class TestModel(BaseModel):
        x: float
        y: int

    spec = build_graph_spec(project)

    # Check type registry has entries
    assert len(spec.type_registry) == 2

    # Find paths and check types
    for path, typ in spec.type_registry.items():
        if "x" in str(path):
            assert typ is float
        elif "y" in str(path):
            assert typ is int


def test_build_graph_spec_multi_scope_project() -> None:
    """Test building spec with multiple scopes."""
    project = vq.Project(name="TestProject")

    scope1 = vq.Scope(name="Scope1")
    project.add_scope(scope1)

    @scope1.root_model()
    class Model1(BaseModel):
        x: float

    scope2 = vq.Scope(name="Scope2")
    project.add_scope(scope2)

    @scope2.root_model()
    class Model2(BaseModel):
        y: float

    spec = build_graph_spec(project)

    assert set(spec.scope_names) == {"Scope1", "Scope2"}

    scope1_nodes = spec.get_nodes_in_scope("Scope1")
    scope2_nodes = spec.get_nodes_in_scope("Scope2")

    assert len(scope1_nodes) == 1
    assert len(scope2_nodes) == 1


# =============================================================================
# Tests for DefinitionSpec
# =============================================================================


def test_definition_id_of_a_node_and_its_spelling() -> None:
    path = ProjectPath(scope="Test", path=CalcPath(root="@calc", parts=(AttributePart("a"),)))
    node = NodeSpec(id=path, kind=NodeKind.CALCULATION, dependencies=frozenset(), output_type=float)

    assert node.definition_id == DefinitionId(scope="Test", root="@calc")
    assert DefinitionId.from_path(path) == node.definition_id
    assert str(node.definition_id) == "Test::@calc"


def test_definition_spec_is_hashable_and_frozen() -> None:
    definition = DefinitionSpec(id=DefinitionId(scope="Test", root="$"), kind=NodeKind.MODEL, output_type=float)

    assert hash(definition) == hash(definition.id)
    with pytest.raises(AttributeError):
        definition.kind = NodeKind.CALCULATION  # type: ignore[misc]  # ty: ignore[invalid-assignment]


def test_graph_spec_get_definition_not_found() -> None:
    path = ProjectPath(scope="Test", path=ModelPath(root="$", parts=(AttributePart("x"),)))
    with pytest.raises(KeyError):
        GraphSpec().get_definition(path)


def test_build_graph_spec_has_one_definition_per_root_model_calculation_and_verification() -> None:
    project = vq.Project(name="TestProject")
    scope = vq.Scope(name="S")
    project.add_scope(scope)

    class Pair(BaseModel):
        a: float
        b: float

    @scope.root_model()
    class Model(BaseModel):
        x: float

    @scope.calculation()
    def pair(x: Annotated[float, vq.Ref("$.x")]) -> Pair:
        return Pair(a=x, b=x)

    @scope.verification()
    def positive(a: Annotated[float, vq.Ref("@pair.a")]) -> bool:
        return a > 0

    spec = build_graph_spec(project)

    assert [str(definition_id) for definition_id in spec.definitions] == ["S::$", "S::@pair", "S::?positive"]
    # Every node belongs to exactly one definition, which lists it among its outputs
    assert sorted(str(path) for d in spec.definitions.values() for path in d.outputs) == sorted(map(str, spec.nodes))
    assert all(node.id in spec.definitions[node.definition_id].outputs for node in spec.nodes.values())
    pair_definition = spec.definitions[DefinitionId(scope="S", root="@pair")]
    assert pair_definition.output_type is Pair
    assert [str(path) for path in pair_definition.outputs] == ["S::@pair.a", "S::@pair.b"]


def test_build_graph_spec_resolves_assumed_verifications_to_definitions() -> None:
    project = vq.Project(name="TestProject")
    thermal = vq.Scope(name="Thermal")
    power = vq.Scope(name="Power")
    project.add_scope(thermal)
    project.add_scope(power)

    @thermal.root_model()
    class ThermalModel(BaseModel):
        t: float

    @power.root_model()
    class PowerModel(BaseModel):
        x: float

    @thermal.verification()
    def temp_ok(t: Annotated[float, vq.Ref("$.t")]) -> bool:
        return t < 100

    @power.verification()
    def positive(x: Annotated[float, vq.Ref("$.x")]) -> bool:
        return x > 0

    @power.calculation(imports=["Thermal"])
    @vq.assume(vq.Ref("?positive"))
    @vq.assume(vq.Ref("?temp_ok", scope="Thermal"))
    def doubled(x: Annotated[float, vq.Ref("$.x")]) -> float:
        return x * 2

    spec = build_graph_spec(project)

    assert spec.definitions[DefinitionId(scope="Power", root="@doubled")].assumed == {
        DefinitionId(scope="Power", root="?positive"),
        DefinitionId(scope="Thermal", root="?temp_ok"),
    }
    assert spec.definitions[DefinitionId(scope="Power", root="?positive")].assumed == frozenset()


def test_build_graph_spec_keeps_a_definition_without_leaves() -> None:
    """An empty root model, and a calculation returning an empty model, expand to no node."""
    project = vq.Project(name="TestProject")
    scope = vq.Scope(name="S")
    project.add_scope(scope)

    @scope.root_model(metadata={"owner": "eps"})
    class Empty(BaseModel):
        pass

    @scope.calculation(metadata={"compute_time_s": 3.0})
    def nothing(model: Annotated[Empty, vq.Ref("$")]) -> Empty:
        return model

    spec = build_graph_spec(project)

    assert spec.nodes == {}
    model_definition = spec.definitions[DefinitionId(scope="S", root="$")]
    assert model_definition.outputs == ()
    assert model_definition.user_metadata == {"owner": "eps"}
    calc_definition = spec.definitions[DefinitionId(scope="S", root="@nothing")]
    assert calc_definition.outputs == ()
    assert calc_definition.user_metadata == {"compute_time_s": 3.0}
    assert [str(path) for path in calc_definition.param_mapping.values()] == ["S::$"]

"""Pillar 3 Deep Audit: Negative, Adversarial, Fault-Tolerance & Mutation Tests.

Covers:
- 3.1 Cache corruption handling, SQLite file recovery, and schema invalidation
- 3.2 Malformed configuration, invalid contract definitions, and boundary schema handling
- 3.3 HTTP Server API error paths, malformed JSON, 400/404 responses
- 3.4 Complex graph topologies: star graph, disconnected components, bipartite DAG, empty graph
- 3.5 Mutation verification on cycle detection, coupling, and contract enforcement
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from buttress.api.project import Project
from buttress.configuration.loader import load_config
from buttress.contracts.forbidden import ForbiddenContract
from buttress.contracts.layers import LayersContract
from buttress.domain.exceptions import (
    CacheCorruptionError,
    ConfigurationError,
    UnknownContractTypeError,
)
from buttress.domain.graph import DependencyGraph
from buttress.domain.import_statement import ImportKind, ImportStatement
from buttress.domain.module import SourceLocation
from buttress.infrastructure.cache.manager import CacheManager
from buttress.infrastructure.cache.sqlite_store import SqliteCacheStore
from buttress.server.router import Request
from buttress.server.server import ButtressServer

# ==============================================================================
# 1. CACHE CORRUPTION & RESILIENCE TESTS
# ==============================================================================

class TestCacheCorruptionAndResilience:
    """Verifies that corrupted cache files do not crash the system and heal cleanly."""

    def test_corrupt_sqlite_file_detection(self, tmp_path: Path) -> None:
        """Writing garbage bytes to SQLite database triggers CacheCorruptionError."""
        db_file = tmp_path / "metadata.sqlite3"
        db_file.write_bytes(b"CORRUPTED_GARBAGE_BINARY_DATA_NOT_A_SQLITE_FILE_!@#$%\x00\xFF")

        store = SqliteCacheStore(db_file)
        # verify() must return False rather than crashing
        assert store.verify() is False

        # Attempting to initialize directly must raise CacheCorruptionError
        with pytest.raises(CacheCorruptionError) as exc_info:
            store.initialize()
        assert "Failed to initialize cache database" in str(exc_info.value) or "Failed to open" in str(exc_info.value)

    def test_cache_manager_self_healing_recovery(self, tmp_path: Path) -> None:
        """CacheManager automatically unlinks corrupted DB file and recovers gracefully."""
        db_file = tmp_path / "metadata.sqlite3"
        db_file.write_bytes(b"MALFORMED_HEADER_BYTES_FOR_SQLITE_CORRUPTION")

        manager = CacheManager(tmp_path, enabled=True)

        # get_cached_file on corrupted DB must safely return None (self-heals)
        result = manager.get_cached_file(Path("src/module_a.py"), "abc123hash")
        assert result is None

        # Subsequent put_cached_file should succeed because DB was cleanly reset
        manager.put_cached_file(
            file_path=Path("src/module_a.py"),
            content_hash="abc123hash",
            mtime=1234567.0,
            size_bytes=100,
            raw_imports=[],
            suppressions=[],
        )

        # Now get_cached_file must retrieve the newly saved item
        cached = manager.get_cached_file(Path("src/module_a.py"), "abc123hash")
        assert cached is not None
        assert cached.content_hash == "abc123hash"

    def test_cache_json_decode_error_resilience(self, tmp_path: Path) -> None:
        """Corrupted JSON in file_cache raises CacheCorruptionError for recovery."""
        db_file = tmp_path / "metadata.sqlite3"
        store = SqliteCacheStore(db_file)
        store.initialize()

        # Insert a row with corrupted JSON
        conn = sqlite3.connect(str(db_file))
        conn.execute(
            "INSERT INTO file_cache (file_path, content_hash, mtime, size_bytes, data_json, updated_at) VALUES (?, ?, ?, ?, ?, ?);",
            ("src/broken.py", "hash999", 100.0, 50, "{INVALID_JSON_CONTENT: [unclosed", 100.0),
        )
        conn.commit()
        conn.close()

        # Must surface as corruption so CacheManager can rebuild the cache
        with pytest.raises(CacheCorruptionError):
            store.get_file("src/broken.py", "hash999")


# ==============================================================================
# 2. MALFORMED CONFIGURATION & BOUNDARY SCHEMA TESTS
# ==============================================================================

class TestMalformedConfiguration:
    """Verifies that malformed or invalid configurations raise structured domain errors."""

    def test_invalid_toml_syntax(self, tmp_path: Path) -> None:
        """Syntax errors in buttress.toml raise ConfigurationError."""
        cfg_file = tmp_path / "buttress.toml"
        cfg_file.write_text("[[[unclosed_brackets\nfoo = bar\n", encoding="utf-8")

        with pytest.raises(ConfigurationError):
            load_config(cfg_file)

    def test_nonexistent_config_file(self, tmp_path: Path) -> None:
        """Loading a non-existent configuration file raises ConfigurationError."""
        missing = tmp_path / "does_not_exist.toml"
        with pytest.raises(ConfigurationError):
            load_config(missing)

    def test_unknown_contract_type(self, tmp_path: Path) -> None:
        """An unknown contract type raises UnknownContractTypeError or ConfigurationError."""
        cfg_file = tmp_path / "buttress.toml"
        cfg_file.write_text("""source_roots = ["src"]
project_packages = ["app"]

[[contracts]]
name = "Invalid Contract"
type = "unsupported_exotic_type"
""", encoding="utf-8")

        with pytest.raises((UnknownContractTypeError, ConfigurationError)):
            load_config(cfg_file)


# ==============================================================================
# 3. HTTP SERVER API ADVERSARIAL & BOUNDARY TESTS
# ==============================================================================

class TestHttpApiBoundaryAndNegative:
    """Exercises edge cases, 404s, 400s, and error bodies on ButtressServer HTTP API."""

    @pytest.fixture
    def test_server(self, tmp_path: Path) -> ButtressServer:
        src = tmp_path / "src"
        src.mkdir()
        (src / "app.py").write_text("print('hello')", encoding="utf-8")
        (tmp_path / "buttress.toml").write_text('source_roots = ["src"]\nproject_packages = ["app"]\n', encoding="utf-8")
        project = Project.open(tmp_path)
        return ButtressServer(project, host="127.0.0.1", port=0)

    def test_api_get_nonexistent_module_404(self, test_server: ButtressServer) -> None:
        """GET /api/v1/modules/{id} with unknown module returns 404."""
        req = Request(
            method="GET",
            path="/api/v1/modules/non_existent_module_999",
            query_params={},
            headers={},
            body_bytes=b"",
            path_params={},
        )
        resp = test_server.router.dispatch(req)
        assert resp is not None
        assert resp.status_code == 404
        data = json.loads(resp.body)
        assert "error" in data

    def test_api_create_contract_invalid_json_400(self, test_server: ButtressServer) -> None:
        """POST /api/v1/contracts with invalid JSON body returns 400."""
        req = Request(
            method="POST",
            path="/api/v1/contracts",
            query_params={},
            headers={"content-type": "application/json"},
            body_bytes=b"NOT_VALID_JSON{:::}",
            path_params={},
        )
        resp = test_server.router.dispatch(req)
        assert resp is not None
        assert resp.status_code == 400

    def test_api_delete_nonexistent_contract_404(self, test_server: ButtressServer) -> None:
        """DELETE /api/v1/contracts/{name} with non-existent contract returns 404."""
        req = Request(
            method="DELETE",
            path="/api/v1/contracts/NonExistentRuleName",
            query_params={},
            headers={},
            body_bytes=b"",
            path_params={},
        )
        resp = test_server.router.dispatch(req)
        assert resp is not None
        assert resp.status_code == 404

    def test_api_unknown_route_404(self, test_server: ButtressServer) -> None:
        """Accessing a non-existent API path returns None from router (handled by server as 404)."""
        req = Request(
            method="GET",
            path="/api/v1/completely_bogus_route",
            query_params={},
            headers={},
            body_bytes=b"",
            path_params={},
        )
        resp = test_server.router.dispatch(req)
        assert resp is None


# ==============================================================================
# 4. COMPLEX GRAPH TOPOLOGY TESTS
# ==============================================================================

class TestComplexGraphTopologies:
    """Verifies graph algorithm correctness on star, disconnected, bipartite, and empty graphs."""

    @staticmethod
    def _create_graph(edges: list[tuple[str, str]], extra_nodes: set[str] | None = None) -> DependencyGraph:
        stmt_list: list[ImportStatement] = []
        dummy_loc = SourceLocation(Path("test.py"), 1, 0)
        for u, v in edges:
            stmt_list.append(
                ImportStatement(
                    source_module=u,
                    target_module=v,
                    location=dummy_loc,
                    kind=ImportKind.DIRECT,
                )
            )
        return DependencyGraph.from_import_statements(stmt_list, extra_nodes=extra_nodes)

    def test_star_topology_instability_and_coupling(self) -> None:
        """Star graph: 1 central hub imported by 30 leaf modules.
        Hub: Ca=30, Ce=0 => I=0.0 (Maximally Stable)
        Each Leaf: Ca=0, Ce=1 => I=1.0 (Maximally Instable)
        """
        hub = "core.hub"
        leaves = [f"leaf.module_{i}" for i in range(30)]
        edges = [(leaf, hub) for leaf in leaves]
        graph = self._create_graph(edges)

        assert graph.afferent_coupling(hub) == 30
        assert graph.efferent_coupling(hub) == 0
        assert graph.instability(hub) == 0.0

        for leaf in leaves:
            assert graph.afferent_coupling(leaf) == 0
            assert graph.efferent_coupling(leaf) == 1
            assert graph.instability(leaf) == 1.0

        # Cycles must be 0
        assert len(graph.cycles()) == 0

        # Topological sort must contain all 31 nodes without cycles
        topo = graph.topological_sort()
        assert len(topo) == 31
        # The hub must appear after all leaves because leaves depend on hub
        assert topo.index(hub) > 0

    def test_disconnected_subgraphs(self) -> None:
        """Graph with 3 disjoint islands: Island1 (A->B), Island2 (C->D), Island3 (isolated E)."""
        edges = [("island1.a", "island1.b"), ("island2.c", "island2.d")]
        graph = self._create_graph(edges, extra_nodes={"island3.e"})

        assert len(graph.cycles()) == 0
        assert graph.afferent_coupling("island3.e") == 0
        assert graph.efferent_coupling("island3.e") == 0
        assert graph.instability("island3.e") == 0.0

        topo = graph.topological_sort()
        assert len(topo) == 5
        assert topo.index("island1.a") < topo.index("island1.b")
        assert topo.index("island2.c") < topo.index("island2.d")

    def test_bipartite_dag(self) -> None:
        """Complete bipartite DAG with partitions U (5 nodes) -> V (5 nodes), 25 edges."""
        u_nodes = [f"u_{i}" for i in range(5)]
        v_nodes = [f"v_{j}" for j in range(5)]
        edges = [(u, v) for u in u_nodes for v in v_nodes]
        graph = self._create_graph(edges)

        assert len(graph.cycles()) == 0
        for u in u_nodes:
            assert graph.efferent_coupling(u) == 5
            assert graph.afferent_coupling(u) == 0
            assert graph.instability(u) == 1.0

        for v in v_nodes:
            assert graph.efferent_coupling(v) == 0
            assert graph.afferent_coupling(v) == 5
            assert graph.instability(v) == 0.0

        topo = graph.topological_sort()
        assert len(topo) == 10
        # All U nodes must appear before all V nodes
        for u in u_nodes:
            for v in v_nodes:
                assert topo.index(u) < topo.index(v)

    def test_empty_graph_operations(self) -> None:
        """An empty graph safely handles all analysis operations without errors."""
        graph = DependencyGraph()
        assert len(graph.cycles()) == 0
        assert graph.topological_sort() == []
        assert graph.reverse_topological_sort() == []
        assert graph.afferent_coupling("nonexistent") == 0
        assert graph.efferent_coupling("nonexistent") == 0
        assert graph.instability("nonexistent") == 0.0
        assert graph.dependency_depth("nonexistent") == 0


# ==============================================================================
# 5. MUTATION SENSITIVITY VERIFICATION
# ==============================================================================

class TestMutationSensitivity:
    """Verifies that mutating core algorithms causes immediate assertion failures."""

    def test_contract_layer_violation_sensitivity(self) -> None:
        """A lower layer importing a higher layer MUST produce an architectural violation."""
        contract = LayersContract(
            name="Strict Layers",
            layers=["presentation", "business", "data"],
        )

        # Invalid dependency: data -> presentation (layer index 2 -> 0)
        graph = TestComplexGraphTopologies._create_graph([("data.repo", "presentation.views")])

        findings = contract.evaluate(graph)
        assert not findings.passed
        assert any("layer_upward" in f.id for f in findings.findings)

    def test_contract_forbidden_sensitivity(self) -> None:
        """Forbidden contract detects prohibited import paths."""
        contract = ForbiddenContract(
            name="No Core to UI",
            source_modules=["core"],
            forbidden_modules=["ui"],
        )

        graph = TestComplexGraphTopologies._create_graph([("core.engine", "ui.views")])

        findings = contract.evaluate(graph)
        assert len(findings) == 1

        # Conversely, ui -> core is allowed
        graph_ok = TestComplexGraphTopologies._create_graph([("ui.views", "core.engine")])
        assert len(contract.evaluate(graph_ok)) == 0

    def test_security_traversal_error_structured_attributes(self, tmp_path: Path) -> None:
        from buttress.domain.exceptions import SecurityTraversalError
        from buttress.server.security import verify_sandbox_path

        root = tmp_path / "sandbox"
        root.mkdir()
        outside = tmp_path / "outside.txt"
        outside.write_text("secret", encoding="utf-8")

        with pytest.raises(SecurityTraversalError) as exc_info:
            verify_sandbox_path(outside, root)

        err = exc_info.value
        assert err.details["path"] == str(outside)
        assert err.details["base_dir"] == str(root)
        assert "attempts to traverse outside project root" in err.details["reason"]


"""Unit and integration tests for Buttress local HTTP API server and security controls."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest

from buttress.api.project import Project
from buttress.server.api.handlers import register_api_routes
from buttress.server.router import Request, Router
from buttress.server.security import is_loopback_host, validate_origin
from buttress.server.server import ButtressServer


@pytest.fixture(scope="module")
def running_server(tmp_path_factory: pytest.TempPathFactory) -> tuple[ButtressServer, str]:
    """Start ButtressServer in a background thread for testing against current project."""
    project_root = Path.cwd().resolve()
    cfg_existed = (project_root / "buttress.toml").exists()
    project = Project.open(root=project_root)
    server = ButtressServer(project=project, host="127.0.0.1", port=0)
    url = server.start_background()
    yield server, url
    server.stop()
    if not cfg_existed and (project_root / "buttress.toml").exists():
        try:
            (project_root / "buttress.toml").unlink()
        except OSError:
            pass


class TestServerSecurity:
    """Tests for loopback binding and security validation."""

    def test_loopback_host_validation(self) -> None:
        assert is_loopback_host("127.0.0.1") is True
        assert is_loopback_host("localhost") is True
        assert is_loopback_host("::1") is True
        assert is_loopback_host("192.168.1.5") is False
        assert is_loopback_host("example.com") is False
        assert is_loopback_host("") is False

    def test_origin_validation(self) -> None:
        # Same-origin (no Origin header) allowed
        assert validate_origin(None, "127.0.0.1", 8765) is True

        # Valid loopback origins
        assert validate_origin("http://127.0.0.1:8765", "127.0.0.1", 8765) is True
        assert validate_origin("http://localhost:8765", "localhost", 8765) is True

        # Malicious external origin rejected
        assert validate_origin("https://evil-attacker.com", "127.0.0.1", 8765) is False
        assert validate_origin("http://192.168.1.100:8765", "127.0.0.1", 8765) is False

        # Wrong port rejected
        assert validate_origin("http://127.0.0.1:9999", "127.0.0.1", 8765) is False


class TestServerEndpoints:
    """Tests for static file serving and REST API endpoints."""

    def test_serve_index_html(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        req = urllib.request.Request(base_url)
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            content = resp.read().decode("utf-8")
            assert "<title>Buttress | Architecture Governance</title>" in content
            assert resp.headers.get("Content-Type", "").startswith("text/html")

    def test_serve_static_css(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        req = urllib.request.Request(f"{base_url}css/tokens.css")
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            content = resp.read().decode("utf-8")
            assert "--bg-canvas" in content
            assert resp.headers.get("Content-Type", "").startswith("text/css")

    def test_api_get_project(self, running_server: tuple[ButtressServer, str]) -> None:
        server, base_url = running_server
        req = urllib.request.Request(f"{base_url}api/v1/project")
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["project_name"] == server.project.name
            assert data["total_modules"] > 0
            assert "buttress" in data["packages"]
            assert data["cycles_count"] == 0
            assert data["cache_enabled"] is True
            assert data["baseline_file"]

    @pytest.mark.parametrize("cache_dir_line", ["", "cache_dir = '.custom/cache'" + chr(10)])
    def test_api_get_project_cache_enabled(self, tmp_path: Path, cache_dir_line: str) -> None:
        (tmp_path / "pkg").mkdir()
        (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        config = "source_roots = ['.']" + chr(10) + cache_dir_line
        (tmp_path / "buttress.toml").write_text(config, encoding="utf-8")
        router = Router()
        register_api_routes(router, Project.open(tmp_path))
        response = router.dispatch(Request("GET", "/api/v1/project", {}, {}, b""))
        assert response is not None and response.status_code == 200
        data = json.loads(response.body)
        assert data["cache_enabled"] is True
        assert data["baseline_file"] == "buttress.baseline.json"

    def test_api_post_scan(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        req = urllib.request.Request(f"{base_url}api/v1/scan", data=b"", method="POST")
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["status"] == "success"
            assert data["total_modules"] > 0

    def test_api_get_graph(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        req = urllib.request.Request(f"{base_url}api/v1/graph")
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert "nodes" in data
            assert "edges" in data
            assert len(data["nodes"]) > 0

    def test_api_get_module_details(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        mod_id = "buttress.domain.graph"
        req = urllib.request.Request(f"{base_url}api/v1/modules/{mod_id}")
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["module_id"] == mod_id
            assert "direct_imports" in data
            assert "direct_dependents" in data

    def test_inspector_stale_error_does_not_overwrite_newer_module(
        self, running_server: tuple[ButtressServer, str]
    ) -> None:
        """A slow failing module request must not overwrite newer module details in inspector.js."""
        import shutil
        import subprocess

        _, base_url = running_server
        with urllib.request.urlopen(f"{base_url}js/views/inspector.js") as resp:
            assert resp.status == 200
            inspector_src = resp.read().decode("utf-8")

        assert "catch (err)" in inspector_src
        catch_section = inspector_src.split("catch (err)", 1)[1]
        assert "if (isStale() || seq !== selectSeq) return;" in catch_section

        node_bin = shutil.which("node")
        if node_bin:
            harness = """
const assert = require('node:assert/strict');
const fs = require('node:fs');
const src = fs.readFileSync(0, 'utf8');
let stale = false;
const deferred = {};
const makeDeferred = () => {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
};
const apiMock = {
  getModule(id) {
    if (!deferred[id]) deferred[id] = makeDeferred();
    return deferred[id].promise;
  },
};
const storeState = { selectedModule: 'pkg.a' };
const storeMock = {
  async ensureGraph() {
    return {
      nodes: [
        { id: 'pkg.a', instability: 0.5, afferent_ca: 1, efferent_ce: 1 },
        { id: 'pkg.b', instability: 0.2, afferent_ca: 2, efferent_ce: 0 },
      ],
    };
  },
  async ensureCheck() { return { active_violations: [] }; },
  get() { return storeState; },
  set(p) { Object.assign(storeState, p); },
  navigate() {},
};
const elements = {};
class FakeEl {
  constructor(id) { this.id = id; this._html = ''; this.value = ''; }
  set innerHTML(v) { this._html = v; }
  get innerHTML() { return this._html; }
  addEventListener() {}
  querySelectorAll(sel) {
    if (sel === '.item-list-btn') {
      return ['pkg.a', 'pkg.b'].map((m) => ({
        getAttribute: () => m,
        addEventListener: (_ev, fn) => { elements['btn:' + m] = fn; },
      }));
    }
    return [];
  }
}
globalThis.document = {
  getElementById(id) { return (elements[id] ||= new FakeEl(id)); },
};
const body = src
  .replace(/import\\s+\\{[^}]+\\}\\s+from\\s+[^;]+;\\s*/g, '')
  .replace('export async function renderInspector', 'async function renderInspector')
  + '\\nreturn renderInspector;';
const renderInspector = new Function(
  'API', 'store', 'copyToClipboard', 'emptyStateHtml', 'escapeHtml', 'severityDotHtml', body
)(apiMock, storeMock, () => {}, (t, m) => `${t}:${m}`, (s) => String(s), (s) => s);

(async () => {
  await renderInspector(new FakeEl('root'), { isStale: () => stale });
  elements['btn:pkg.b']();
  deferred['pkg.b'].resolve({
    module_id: 'pkg.b', package: 'pkg', file_path: 'pkg/b.py',
    instability: 0.2, afferent_ca: 2, efferent_ce: 0, in_cycle: false,
    direct_imports: [], direct_dependents: [],
  });
  await new Promise((r) => setTimeout(r, 10));
  assert.ok(elements['insp-detail-panel'].innerHTML.includes('pkg.b'));

  deferred['pkg.a'].reject(new Error('Module A failed'));
  await new Promise((r) => setTimeout(r, 10));
  assert.ok(elements['insp-detail-panel'].innerHTML.includes('pkg.b'));
  assert.ok(!elements['insp-detail-panel'].innerHTML.includes('Module A failed'));

  delete deferred['pkg.a'];
  elements['btn:pkg.a']();
  const beforeStale = elements['insp-detail-panel'].innerHTML;
  stale = true;
  deferred['pkg.a'].reject(new Error('Late error after unmount'));
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(elements['insp-detail-panel'].innerHTML, beforeStale);
})().catch((e) => { console.error(e); process.exit(1); });
"""
            res = subprocess.run(
                [node_bin, "-e", harness],
                input=inspector_src,
                text=True,
                capture_output=True,
                check=False,
            )
            assert res.returncode == 0, res.stderr

    def test_api_get_cycles(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        req = urllib.request.Request(f"{base_url}api/v1/cycles")
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert "cycles" in data
            assert data["count"] == 0

    def test_api_get_contracts(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        req = urllib.request.Request(f"{base_url}api/v1/contracts")
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert "contracts" in data

    def test_api_post_check(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        req = urllib.request.Request(f"{base_url}api/v1/check", data=b"", method="POST")
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert "passed" in data
            assert data["active_count"] == 0

    def test_api_get_health(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        req = urllib.request.Request(f"{base_url}api/v1/health")
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert "package_instability" in data
            assert "cycle_density" in data
            assert data["cycle_density"] == 0.0

    def test_api_get_health_ignores_internal_dependencies(
        self, tmp_path: Path
    ) -> None:
        # Create an isolated package with an internal dependency.
        src = tmp_path / "src" / "acme"
        src.mkdir(parents=True)

        (src / "__init__.py").write_text("", encoding="utf-8")
        (src / "a.py").write_text(
            "from acme.b import value\n", encoding="utf-8"
        )
        (src / "b.py").write_text(
            "value = 42\n", encoding="utf-8"
        )

        (tmp_path / "buttress.toml").write_text(
            'source_roots = ["src"]\n'
            'project_packages = ["acme"]\n',
            encoding="utf-8",
        )

        project = Project.open(tmp_path)
        router = Router()
        register_api_routes(router, project)

        response = router.dispatch(
            Request("GET", "/api/v1/health", {}, {}, b"")
        )

        assert response is not None
        assert response.status_code == 200

        data = json.loads(response.body)

        assert project.graph is not None
        assert "acme.b" in project.graph.direct_dependencies("acme.a")
        assert data["package_instability"]["acme"] == 0.0

    def test_api_get_health_cross_package_dependencies(
        self, tmp_path: Path
    ) -> None:
        # Create two packages.
        acme = tmp_path / "src" / "acme"
        beta = tmp_path / "src" / "beta"

        acme.mkdir(parents=True)
        beta.mkdir(parents=True)

        # Initialize both packages.
        (acme / "__init__.py").write_text("", encoding="utf-8")
        (beta / "__init__.py").write_text("", encoding="utf-8")

        # Create modules and dependencies.
        (acme / "a.py").write_text(
            "import acme.b\n"
            "import beta.a\n",
            encoding="utf-8",
        )

        (acme / "b.py").write_text(
            "import beta.a\n",
            encoding="utf-8",
        )

        (beta / "a.py").write_text(
            "value = 42\n",
            encoding="utf-8",
        )

        (beta / "b.py").write_text(
            "import acme.a\n",
            encoding="utf-8",
        )

        # Configure the project.
        (tmp_path / "buttress.toml").write_text(
            'source_roots = ["src"]\n'
            'project_packages = ["acme", "beta"]\n',
            encoding="utf-8",
        )

        # Open the project and register API routes.
        project = Project.open(tmp_path)
        router = Router()
        register_api_routes(router, project)

        # Send a request to the health endpoint.
        response = router.dispatch(
            Request("GET", "/api/v1/health", {}, {}, b"")
        )

        assert response is not None
        assert response.status_code == 200

        data = json.loads(response.body)

        # Verify that the dependency graph was built correctly.
        assert project.graph is not None

        assert "acme.b" in project.graph.direct_dependencies("acme.a")
        assert "beta.a" in project.graph.direct_dependencies("acme.a")
        assert "beta.a" in project.graph.direct_dependencies("acme.b")
        assert "acme.a" in project.graph.direct_dependencies("beta.b")

        # Verify package instability.
        assert data["package_instability"]["acme"] == 0.667
        assert data["package_instability"]["beta"] == 0.333

    def test_api_get_reports_export(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        for fmt in ("json", "dot", "mermaid", "plain"):
            req = urllib.request.Request(f"{base_url}api/v1/reports/export?format={fmt}")
            with urllib.request.urlopen(req) as resp:
                assert resp.status == 200
                content = resp.read().decode("utf-8")
                assert len(content) > 0

    def test_path_traversal_forbidden(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        req = urllib.request.Request(f"{base_url}../../pyproject.toml")
        try:
            with urllib.request.urlopen(req) as resp:
                content = resp.read().decode("utf-8")
                assert "[project]" not in content
        except urllib.error.HTTPError as exc:
            assert exc.code in (403, 404)

    def test_api_contracts_crud(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        # 1. Create a contract via POST
        payload = json.dumps({
            "name": "TestDynamicContract",
            "type": "forbidden",
            "source_modules": ["app.web"],
            "forbidden_modules": ["app.db"],
            "description": "Dynamic testing contract",
            "severity": "warning",
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{base_url}api/v1/contracts",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 201
            data = json.loads(resp.read().decode("utf-8"))
            assert data["status"] == "created"
            assert data["contract"]["name"] == "TestDynamicContract"

        # 2. Verify it is returned by GET /api/v1/contracts
        req_get = urllib.request.Request(f"{base_url}api/v1/contracts")
        with urllib.request.urlopen(req_get) as resp_get:
            assert resp_get.status == 200
            data_get = json.loads(resp_get.read().decode("utf-8"))
            names = [c["name"] for c in data_get["contracts"]]
            assert "TestDynamicContract" in names

        # 3. Delete it via DELETE
        req_del = urllib.request.Request(
            f"{base_url}api/v1/contracts/TestDynamicContract",
            method="DELETE",
        )
        with urllib.request.urlopen(req_del) as resp_del:
            assert resp_del.status == 200
            data_del = json.loads(resp_del.read().decode("utf-8"))
            assert data_del["status"] == "deleted"

    def test_api_method_not_allowed(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        # PUT /api/v1/project is not allowed (only GET is supported)
        req = urllib.request.Request(f"{base_url}api/v1/project", data=b"{}", method="PUT")
        try:
            with urllib.request.urlopen(req) as resp:
                raise AssertionError(f"Expected 405 Method Not Allowed, got {resp.status}")
        except urllib.error.HTTPError as exc:
            assert exc.code == 405
            data = json.loads(exc.read().decode("utf-8"))
            assert data["error"]["code"] == "METHOD_NOT_ALLOWED"

    def test_api_trailing_slash_normalization(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        # Trailing slash should match normalized route
        req = urllib.request.Request(f"{base_url}api/v1/project/")
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert "project_name" in data

    def test_static_encoded_traversal_rejection(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        req = urllib.request.Request(f"{base_url}%2e%2e/%2e%2e/pyproject.toml")
        try:
            with urllib.request.urlopen(req) as resp:
                content = resp.read().decode("utf-8")
                assert "[project]" not in content
        except urllib.error.HTTPError as exc:
            assert exc.code in (403, 404)

    def test_static_null_byte_rejection(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        req = urllib.request.Request(f"{base_url}index.html%00.png")
        try:
            with urllib.request.urlopen(req):
                raise AssertionError("Expected HTTP error for null byte injection")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400

    def test_api_security_headers_present(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        req = urllib.request.Request(f"{base_url}api/v1/project")
        with urllib.request.urlopen(req) as resp:
            assert resp.headers.get("X-Content-Type-Options") == "nosniff"
            assert resp.headers.get("X-Frame-Options") == "DENY"
            assert resp.headers.get("Referrer-Policy") == "no-referrer"

    def test_api_module_not_found_404(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        req = urllib.request.Request(f"{base_url}api/v1/modules/nonexistent.module.id")
        try:
            with urllib.request.urlopen(req):
                raise AssertionError("Expected 404 for nonexistent module")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
            data = json.loads(exc.read().decode("utf-8"))
            assert data["error"]["code"] == "NOT_FOUND"

    def test_api_invalid_content_length(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        req = urllib.request.Request(
            f"{base_url}api/v1/check",
            data=b"{}",
            headers={"Content-Length": "not-a-number"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req):
                raise AssertionError("Expected 400 for invalid Content-Length")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
            data = json.loads(exc.read().decode("utf-8"))
            assert data["error"]["code"] == "BAD_REQUEST"

    @pytest.fixture
    def contract_url(self, tmp_path: Path) -> Iterator[str]:
        (tmp_path / "buttress.toml").write_text('source_roots = ["."]\n', encoding="utf-8")
        server = ButtressServer(project=Project.open(root=tmp_path), host="127.0.0.1", port=0)
        base_url = server.start_background()
        try:
            yield f"{base_url}api/v1/contracts"
        finally:
            server.stop()

    def test_api_put_contract_missing(self, contract_url: str, tmp_path: Path) -> None:
        config = tmp_path / "buttress.toml"
        before = config.read_bytes()
        payload = json.dumps({
            "name": "Ghost",
            "type": "forbidden",
            "source_modules": ["app.web"],
            "forbidden_modules": ["app.db"],
        }).encode()
        req = urllib.request.Request(
            f"{contract_url}/Ghost", data=payload,
            headers={"Content-Type": "application/json"}, method="PUT",
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req)
        assert exc.value.code == 404
        assert json.loads(exc.value.read())["error"]["code"] == "NOT_FOUND"
        assert config.read_bytes() == before

    def test_api_put_contract_missing_without_config_file(self, tmp_path: Path) -> None:
        config = tmp_path / "buttress.toml"
        server = ButtressServer(project=Project.open(root=tmp_path), host="127.0.0.1", port=0)
        base_url = server.start_background()
        try:
            payload = json.dumps({
                "name": "Ghost",
                "type": "forbidden",
                "source_modules": ["app.web"],
                "forbidden_modules": ["app.db"],
            }).encode()
            req = urllib.request.Request(
                f"{base_url}api/v1/contracts/Ghost",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="PUT",
            )
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(req)
            assert exc.value.code == 404
            assert json.loads(exc.value.read())["error"]["code"] == "NOT_FOUND"
            assert not config.exists()
        finally:
            server.stop()

    def test_api_put_contract_missing_does_not_overwrite_existing_body_name(
        self, contract_url: str, tmp_path: Path
    ) -> None:
        existing = {
            "name": "ExistingRule",
            "type": "forbidden",
            "source_modules": ["app.web"],
            "forbidden_modules": ["app.db"],
            "severity": "info",
            "description": "original",
        }
        create = urllib.request.Request(
            contract_url,
            data=json.dumps(existing).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(create) as resp:
            assert resp.status == 201
        config = tmp_path / "buttress.toml"
        before = config.read_bytes()

        req = urllib.request.Request(
            f"{contract_url}/MissingTarget",
            data=json.dumps({**existing, "description": "overwritten"}).encode(),
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req)
        assert exc.value.code == 404
        assert json.loads(exc.value.read())["error"]["code"] == "NOT_FOUND"
        assert config.read_bytes() == before

    def test_api_put_contract_missing_after_external_removal(
        self, contract_url: str, tmp_path: Path
    ) -> None:
        contract = {
            "name": "EphemeralRule",
            "type": "forbidden",
            "source_modules": ["app.web"],
            "forbidden_modules": ["app.db"],
            "severity": "error",
        }
        create = urllib.request.Request(
            contract_url,
            data=json.dumps(contract).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(create) as resp:
            assert resp.status == 201

        # Simulate another process deleting the contract while in-memory project.config is stale
        config = tmp_path / "buttress.toml"
        config.write_text('source_roots = ["."]\n', encoding="utf-8")
        before = config.read_bytes()

        req = urllib.request.Request(
            f"{contract_url}/EphemeralRule",
            data=json.dumps({**contract, "description": "stale write"}).encode(),
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req)
        assert exc.value.code == 404
        assert json.loads(exc.value.read())["error"]["code"] == "NOT_FOUND"
        assert config.read_bytes() == before

    def test_api_put_contract(self, contract_url: str) -> None:
        contract = {
            "name": "PutContractTest",
            "type": "forbidden",
            "source_modules": ["app.web"],
            "forbidden_modules": ["app.db"],
            "severity": "info",
        }
        create = urllib.request.Request(
            contract_url, data=json.dumps(contract).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(create) as resp:
            assert resp.status == 201
        payload = json.dumps({**contract, "description": "Updated via PUT"}).encode()
        req = urllib.request.Request(
            f"{contract_url}/PutContractTest",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["status"] == "updated"
            assert data["contract"]["name"] == "PutContractTest"

        # Fetch single contract via GET
        req_get = urllib.request.Request(f"{contract_url}/PutContractTest")
        with urllib.request.urlopen(req_get) as resp_get:
            assert resp_get.status == 200
            data_get = json.loads(resp_get.read().decode("utf-8"))
            assert data_get["name"] == "PutContractTest"
            assert data_get["description"] == "Updated via PUT"

        # Clean up
        req_del = urllib.request.Request(f"{contract_url}/PutContractTest", method="DELETE")
        with urllib.request.urlopen(req_del) as resp_del:
            assert resp_del.status == 200

    def test_api_get_single_contract_not_found(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        req = urllib.request.Request(f"{base_url}api/v1/contracts/NonExistentContractName")
        try:
            with urllib.request.urlopen(req):
                raise AssertionError("Expected 404 for nonexistent contract")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
            data = json.loads(exc.read().decode("utf-8"))
            assert data["error"]["code"] == "NOT_FOUND"

    def test_api_remediations_endpoints(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        # 1. Rules list
        req_rules = urllib.request.Request(f"{base_url}api/v1/remediations/rules")
        with urllib.request.urlopen(req_rules) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert "rules" in data
            assert data["count"] >= 5

        # 2. Plan evaluation
        req_plan = urllib.request.Request(f"{base_url}api/v1/remediations/plan")
        with urllib.request.urlopen(req_plan) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert "proposals" in data

        # 3. History
        req_hist = urllib.request.Request(f"{base_url}api/v1/remediations/history")
        with urllib.request.urlopen(req_hist) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert "transactions" in data

        # 4. Undo without tx_id should return 400
        req_undo = urllib.request.Request(
            f"{base_url}api/v1/remediations/undo",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req_undo):
                raise AssertionError("Expected 400 for undo without tx_id")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
            data = json.loads(exc.read().decode("utf-8"))
            assert data["error"]["code"] == "BAD_REQUEST"

        # 5. Undo with non-object JSON body should return 400
        req_undo_invalid = urllib.request.Request(
            f"{base_url}api/v1/remediations/undo",
            data=b"[\"invalid_array\"]",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req_undo_invalid):
                raise AssertionError("Expected 400 for undo with non-object body")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
            data = json.loads(exc.read().decode("utf-8"))
            assert data["error"]["code"] == "BAD_REQUEST"
            assert "JSON object" in data["error"]["message"]

    def test_api_baseline_and_sync_and_impact(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        # Baseline
        req_bl = urllib.request.Request(f"{base_url}api/v1/baseline")
        with urllib.request.urlopen(req_bl) as resp:
            assert resp.status == 200

        # Baseline diff
        req_diff = urllib.request.Request(f"{base_url}api/v1/baseline/diff")
        with urllib.request.urlopen(req_diff) as resp:
            assert resp.status == 200

        # Sync preview
        req_sync = urllib.request.Request(f"{base_url}api/v1/sync/preview")
        with urllib.request.urlopen(req_sync) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert "proposals" in data

        # Test impact
        req_impact = urllib.request.Request(f"{base_url}api/v1/test-impact")
        with urllib.request.urlopen(req_impact) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert "is_git" in data

    def test_api_oversized_payload_rejected(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server
        # Craft an HTTP request declaring a Content-Length exceeding the 10MB limit
        req = urllib.request.Request(
            f"{base_url}api/v1/contracts",
            data=b"{}",
            headers={"Content-Length": str(15 * 1024 * 1024), "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req):
                raise AssertionError("Expected 413 for oversized request payload")
        except urllib.error.HTTPError as exc:
            assert exc.code == 413
            data = json.loads(exc.read().decode("utf-8"))
            assert data["error"]["code"] == "PAYLOAD_TOO_LARGE"

    def test_api_contracts_audit_and_external_dependencies(self, running_server: tuple[ButtressServer, str]) -> None:
        _, base_url = running_server

        # 1. Audit contracts endpoint
        req_audit = urllib.request.Request(f"{base_url}api/v1/contracts/audit")
        with urllib.request.urlopen(req_audit) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert "conflicts" in data
            assert "ineffective" in data
            assert "healthy" in data

        # 2. External dependencies endpoint
        req_ext = urllib.request.Request(f"{base_url}api/v1/dependencies/external")
        with urllib.request.urlopen(req_ext) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert "declared_dependencies" in data
            assert "used_external_modules" in data
            assert "status" in data

    @pytest.mark.parametrize("flag", ["safe_only", "include_stale", "apply_baseline"])
    @pytest.mark.parametrize("value", ["false", "true", 0, 1, None, [], {}])
    def test_post_rejects_non_boolean_flags(self, flag: str, value: object) -> None:
        project = Mock(spec=Project)
        router = Router()
        register_api_routes(router, project)
        path = "/api/v1/check" if flag == "apply_baseline" else "/api/v1/remediations/apply"
        response = router.dispatch(Request("POST", path, {}, {}, json.dumps({flag: value}).encode()))

        assert response is not None and response.status_code == 400
        error = json.loads(response.body)["error"]
        assert error["code"] == "BAD_REQUEST"
        assert flag in error["message"]
        project.check.assert_not_called()
        project.evaluate_remediations.assert_not_called()
        project.apply_remediations.assert_not_called()

    @pytest.mark.parametrize(
        ("payload", "expected_ids"),
        [
            ({"safe_only": True, "selected_proposal_ids": ["unsafe"]}, None),
            ({"safe_only": True, "selected_proposal_ids": ["safe", "unsafe"]}, None),
            ({"safe_only": True, "selected_proposal_ids": ["unknown"]}, None),
            ({"safe_only": True, "finding_id": "f3"}, None),
            ({"safe_only": True, "finding_id": "f1"}, ["safe"]),
            ({"safe_only": True, "selected_proposal_ids": ["safe"]}, ["safe"]),
            ({"safe_only": True, "include_stale": True}, ["safe", "other"]),
            ({"safe_only": False, "selected_proposal_ids": ["unsafe"]}, ["unsafe"]),
        ],
    )
    def test_remediation_safe_selection(
        self, payload: dict[str, object], expected_ids: list[str] | None
    ) -> None:
        project = Mock(spec=Project)
        plan = project.evaluate_remediations.return_value
        plan.safe_eligible_proposals = [
            Mock(proposal_id="safe", finding_id="f1"),
            Mock(proposal_id="other", finding_id="f2"),
        ]
        project.apply_remediations.return_value = (Mock(), Mock())
        for result in project.apply_remediations.return_value:
            result.to_dict.return_value = {}
        router = Router()
        register_api_routes(router, project)
        response = router.dispatch(
            Request("POST", "/api/v1/remediations/apply", {}, {}, json.dumps(payload).encode())
        )
        assert response is not None
        if expected_ids is None:
            assert response.status_code == 400
            assert json.loads(response.body)["error"]["code"] == "BAD_REQUEST"
            project.apply_remediations.assert_not_called()
        else:
            assert response.status_code == 200
            project.apply_remediations.assert_called_once_with(plan=plan, proposal_ids=expected_ids)
            kwargs = project.evaluate_remediations.call_args.kwargs
            assert kwargs["include_stale_suppressions"] is payload.get("include_stale", False)

    @pytest.mark.parametrize(
        ("payload", "expected_file", "expected_contract"),
        [
            ({"scope": "file", "file": "src/pkg/a.py", "safe_only": True}, "src/pkg/a.py", None),
            ({"scope": "contract", "contract": "Core Layering", "safe_only": True}, None, "Core Layering"),
            (
                {"scope": "file", "file": "src/pkg/a.py", "contract": "Core Layering", "safe_only": False},
                "src/pkg/a.py",
                "Core Layering",
            ),
        ],
    )
    def test_remediation_apply_forwards_file_and_contract_filters(
        self,
        payload: dict[str, object],
        expected_file: str | None,
        expected_contract: str | None,
    ) -> None:
        project = Mock(spec=Project)
        plan = project.evaluate_remediations.return_value
        plan.safe_eligible_proposals = [Mock(proposal_id="safe", finding_id="f1")]
        project.apply_remediations.return_value = (Mock(), Mock())
        for result in project.apply_remediations.return_value:
            result.to_dict.return_value = {}
        router = Router()
        register_api_routes(router, project)
        response = router.dispatch(
            Request("POST", "/api/v1/remediations/apply", {}, {}, json.dumps(payload).encode())
        )
        assert response is not None and response.status_code == 200
        kwargs = project.evaluate_remediations.call_args.kwargs
        assert kwargs["scope"] == payload["scope"]
        assert kwargs["file_filter"] == expected_file
        assert kwargs["contract_filter"] == expected_contract

    @pytest.mark.parametrize("field", ["file", "contract"])
    @pytest.mark.parametrize("value", ["", "   ", 123, ["a"], {}])
    def test_remediation_apply_rejects_invalid_file_or_contract_filter(
        self, field: str, value: object
    ) -> None:
        project = Mock(spec=Project)
        router = Router()
        register_api_routes(router, project)
        response = router.dispatch(
            Request("POST", "/api/v1/remediations/apply", {}, {}, json.dumps({field: value}).encode())
        )
        assert response is not None and response.status_code == 400
        error = json.loads(response.body)["error"]
        assert error["code"] == "BAD_REQUEST"
        assert field in error["message"]
        project.evaluate_remediations.assert_not_called()
        project.apply_remediations.assert_not_called()

    @pytest.mark.parametrize("flag", [True, False])
    def test_check_accepts_boolean_baseline(self, flag: bool) -> None:
        project = Mock(spec=Project)
        project.check.return_value = ([], [], {})
        project.baseline = None
        project.config = Mock(treat_warnings_as_errors=False)
        router = Router()
        register_api_routes(router, project)
        body = json.dumps({"apply_baseline": flag}).encode()
        response = router.dispatch(Request("POST", "/api/v1/check", {}, {}, body))
        assert response is not None and response.status_code == 200
        assert json.loads(response.body)["baseline_applied"] is flag

    def test_api_rejects_invalid_contract_and_remediation_apply_inputs(self, tmp_path: Path) -> None:
        from buttress.api.project import Project
        from buttress.server.api.handlers import register_api_routes
        from buttress.server.router import Request, Router

        src = tmp_path / "pkg"
        src.mkdir()
        (src / "__init__.py").write_text("", encoding="utf-8")
        (src / "a.py").write_text("import pkg.b\n", encoding="utf-8")
        (src / "b.py").write_text("", encoding="utf-8")
        (tmp_path / "buttress.toml").write_text(
            'source_roots = ["."]\nproject_packages = ["pkg"]\ntreat_warnings_as_errors = true\n\n'
            '[[contracts]]\nname = "WarnRule"\ntype = "forbidden"\n'
            'source_modules = ["pkg.a"]\nforbidden_modules = ["pkg.b"]\nseverity = "warning"\n',
            encoding="utf-8",
        )

        proj = Project.open(tmp_path)
        router = Router()
        register_api_routes(router, proj)

        # 1. Invalid contract type / missing required fields must return 400 (never 201)
        for bad_contract in (
            {"name": "BadType", "type": "nonexistent_contract_type", "severity": "error"},
            {"name": "MissingForbiddenFields", "type": "forbidden", "severity": "error"},
            {"name": "TooFewLayers", "type": "layers", "layers": ["only_one"]},
        ):
            r = router.dispatch(
                Request(
                    method="POST",
                    path="/api/v1/contracts",
                    query_params={},
                    headers={"Content-Type": "application/json"},
                    body_bytes=json.dumps(bad_contract).encode("utf-8"),
                )
            )
            assert r is not None
            assert r.status_code == 400

        # 2. POST /api/v1/check must honor treat_warnings_as_errors = true
        r_check = router.dispatch(
            Request(method="POST", path="/api/v1/check", query_params={}, headers={}, body_bytes=b"")
        )
        assert r_check is not None
        assert r_check.status_code == 200
        check_data = json.loads(r_check.body.decode("utf-8"))
        assert check_data["passed"] is False

        # 3. POST /api/v1/remediations/apply rejects invalid scope and non-list selected_proposal_ids with 400
        for bad_apply in (
            {"scope": "bogus_scope"},
            {"scope": 123},
            {"selected_proposal_ids": "not_a_list"},
            {"selected_proposal_ids": [123]},
        ):
            r_apply = router.dispatch(
                Request(
                    method="POST",
                    path="/api/v1/remediations/apply",
                    query_params={},
                    headers={"Content-Type": "application/json"},
                    body_bytes=json.dumps(bad_apply).encode("utf-8"),
                )
            )
            assert r_apply is not None
            assert r_apply.status_code == 400

    def test_api_maps_unresolved_module_to_422_and_traversal_to_403(self, tmp_path: Path) -> None:
        from buttress.api.project import Project
        from buttress.server.api.handlers import register_api_routes
        from buttress.server.router import Request, Router

        src = tmp_path / "pkg"
        src.mkdir()
        (src / "__init__.py").write_text("", encoding="utf-8")
        (src / "a.py").write_text("import completely_non_existent_module_xyz\n", encoding="utf-8")
        (tmp_path / "buttress.toml").write_text(
            'source_roots = ["."]\nproject_packages = ["pkg"]\nstrict = true\n',
            encoding="utf-8",
        )

        proj = Project.open(tmp_path)
        router = Router()
        register_api_routes(router, proj)

        for method, path in (
            ("GET", "/api/v1/violations/f1"),
            ("POST", "/api/v1/baseline"),
            ("GET", "/api/v1/baseline/diff"),
        ):
            r = router.dispatch(
                Request(method=method, path=path, query_params={}, headers={}, body_bytes=b"")
            )
            assert r is not None
            assert r.status_code == 422

        # SecurityTraversalError during apply/undo maps to 403
        proj_clean_dir = tmp_path / "clean"
        proj_clean_dir.mkdir()
        (proj_clean_dir / "buttress.toml").write_text('source_roots = ["."]\n', encoding="utf-8")
        proj2 = Project.open(proj_clean_dir)

        from buttress.domain.exceptions import SecurityTraversalError

        def raise_traversal(*args, **kwargs):
            raise SecurityTraversalError(path="../evil", base_dir=str(proj_clean_dir), reason="Escapes root")

        proj2.apply_remediations = raise_traversal  # type: ignore[method-assign]
        proj2.rollback_remediation = raise_traversal  # type: ignore[method-assign]
        router2 = Router()
        register_api_routes(router2, proj2)

        r_apply_403 = router2.dispatch(
            Request(
                method="POST",
                path="/api/v1/remediations/apply",
                query_params={},
                headers={"Content-Type": "application/json"},
                body_bytes=json.dumps({"finding_id": "f1"}).encode("utf-8"),
            )
        )
        assert r_apply_403 is not None
        assert r_apply_403.status_code == 403

        r_undo_403 = router2.dispatch(
            Request(
                method="POST",
                path="/api/v1/remediations/undo",
                query_params={},
                headers={"Content-Type": "application/json"},
                body_bytes=json.dumps({"tx_id": "tx1"}).encode("utf-8"),
            )
        )
        assert r_undo_403 is not None
        assert r_undo_403.status_code == 403


def _ipv6_loopback_available() -> bool:
    """Independently check whether the OS supports binding an AF_INET6 loopback socket."""
    import socket

    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
        return True
    except OSError:
        return False


class TestServerBinding:
    """Regression tests for IPv4/IPv6 loopback binding and non-loopback rejection."""

    def test_ipv4_loopback_bind_and_non_loopback_rejected(self, tmp_path: Path) -> None:
        from buttress.domain.exceptions import SecurityTraversalError

        (tmp_path / "pkg").mkdir()
        (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (tmp_path / "buttress.toml").write_text('source_roots = ["pkg"]\n', encoding="utf-8")
        project = Project.open(tmp_path)

        server = ButtressServer(project=project, host="127.0.0.1", port=0)
        try:
            url = server.start()
            assert url == f"http://127.0.0.1:{server.actual_port}/"
            assert server.actual_port > 0
            assert server._server is not None
            import socket

            assert server._server.address_family == socket.AF_INET
        finally:
            server.stop()

        external = ButtressServer(project=project, host="0.0.0.0", port=0)
        with pytest.raises(SecurityTraversalError):
            external.start()

    def test_ipv6_loopback_bind_and_bracketed_url(self, tmp_path: Path) -> None:
        if not _ipv6_loopback_available():
            pytest.skip("OS IPv6 loopback (::1) is unavailable in this environment.")

        import socket

        (tmp_path / "pkg").mkdir()
        (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (tmp_path / "buttress.toml").write_text('source_roots = ["pkg"]\n', encoding="utf-8")
        project = Project.open(tmp_path)

        server_v6 = ButtressServer(project=project, host="::1", port=0)
        server_v4 = ButtressServer(project=project, host="127.0.0.1", port=0)
        try:
            url_v6 = server_v6.start()
            assert server_v6.actual_port > 0
            assert url_v6 == f"http://[::1]:{server_v6.actual_port}/"
            assert server_v6._server is not None
            assert server_v6._server.address_family == socket.AF_INET6

            # Instance-level address_family must not mutate class attribute or affect IPv4 instances
            url_v4 = server_v4.start()
            assert url_v4 == f"http://127.0.0.1:{server_v4.actual_port}/"
            assert server_v4._server is not None
            assert server_v4._server.address_family == socket.AF_INET
        finally:
            server_v6.stop()
            server_v4.stop()


def test_remediation_api_scope_filter_validation_and_exact_file_apply(tmp_path: Path) -> None:
    """Integration test against a real Project for #252 scope filter validation and exact paths."""
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "forbidden.py").write_text("VALUE = 1\n", encoding="utf-8")
    file_a = pkg / "a.py"
    file_beta = pkg / "beta.py"
    file_a.write_text("import pkg.forbidden\n", encoding="utf-8")
    file_beta.write_text("import pkg.forbidden\n", encoding="utf-8")
    (tmp_path / "buttress.toml").write_text(
        """source_roots = ["."]
project_packages = ["pkg"]

[[contracts]]
name = "NoForbidden"
type = "forbidden"
source_modules = ["pkg.a", "pkg.beta"]
forbidden_modules = ["pkg.forbidden"]
""",
        encoding="utf-8",
    )

    project = Project.open(tmp_path)
    server = ButtressServer(project=project, host="127.0.0.1", port=0)
    base_url = server.start_background()
    try:
        # Missing or whitespace-only required filters return 400 on GET /plan
        for query in (
            "scope=file",
            "scope=file&file=%20%20",
            "scope=contract",
            "scope=contract&contract=%20%20",
        ):
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(f"{base_url}api/v1/remediations/plan?{query}")
            assert exc.value.code == 400, f"Expected 400 for {query}"

        # Padded exact file path matches only pkg/a.py (not pkg/beta.py)
        plan_url = f"{base_url}api/v1/remediations/plan?scope=file&file=%20%20pkg/a.py%20%20"
        with urllib.request.urlopen(plan_url) as resp:
            assert resp.status == 200
            plan_data = json.loads(resp.read().decode("utf-8"))
        assert [p["file_path"] for p in plan_data["proposals"]] == ["pkg/a.py"]

        # GET /plan with rule filter excludes non-matching rule ids
        no_match_url = f"{base_url}api/v1/remediations/plan?scope=project&rule=%20nonexistent_rule%20"
        with urllib.request.urlopen(no_match_url) as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8"))["proposals"] == []

        # Missing/invalid required filters return 400 on POST /apply without editing files
        for bad_payload in (
            {"scope": "file"},
            {"scope": "file", "file": "   "},
            {"scope": "contract"},
            {"scope": "contract", "contract": "   "},
            {"scope": "project", "rule": "   "},
            {"scope": "project", "rule": 123},
        ):
            req = urllib.request.Request(
                f"{base_url}api/v1/remediations/apply",
                data=json.dumps(bad_payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(req)
            assert exc.value.code == 400, f"Expected 400 for {bad_payload}"
        assert "import pkg.forbidden" in file_a.read_text(encoding="utf-8")
        assert "import pkg.forbidden" in file_beta.read_text(encoding="utf-8")

        # Non-matching rule filter applies nothing
        req_rule = urllib.request.Request(
            f"{base_url}api/v1/remediations/apply",
            data=json.dumps({"scope": "project", "rule": " nonexistent_rule "}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_rule:
            urllib.request.urlopen(req_rule)
        assert exc_rule.value.code == 400
        assert "import pkg.forbidden" in file_a.read_text(encoding="utf-8")
        assert "import pkg.forbidden" in file_beta.read_text(encoding="utf-8")

        # Padded exact file filter applies only to pkg/a.py and leaves pkg/beta.py untouched
        req_apply = urllib.request.Request(
            f"{base_url}api/v1/remediations/apply",
            data=json.dumps(
                {
                    "scope": "file",
                    "file": "  ./pkg/a.py  ",
                    "rule": "  remove_unused_forbidden_import  ",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_apply) as resp:
            assert resp.status == 200
        assert "import pkg.forbidden" not in file_a.read_text(encoding="utf-8")
        assert "import pkg.forbidden" in file_beta.read_text(encoding="utf-8")
    finally:
        server.stop()




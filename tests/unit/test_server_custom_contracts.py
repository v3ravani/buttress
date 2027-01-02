"""Unit tests for REST API custom contract routes and type introspection (Milestone M8)."""

from __future__ import annotations

import json
from pathlib import Path

from buttress.api.project import Project
from buttress.configuration.models import ButtressConfig
from buttress.server.api.handlers import register_api_routes
from buttress.server.router import Request, Router


def test_api_get_contract_types_direct(tmp_path: Path) -> None:
    """Test GET /api/v1/contracts/types returns registered contract types."""
    cfg = ButtressConfig()
    proj = Project(root=tmp_path, config=cfg)

    router = Router()
    register_api_routes(router, proj)

    req = Request(
        method="GET",
        path="/api/v1/contracts/types",
        headers={},
        query_params={},
        body_bytes=b"",
    )
    resp = router.dispatch(req)
    assert resp is not None
    assert resp.status_code == 200

    data = json.loads(resp.body.decode("utf-8"))
    assert "types" in data
    assert data["count"] >= 7

    type_names = {t["contract_type"] for t in data["types"]}
    assert "forbidden" in type_names
    assert "layers" in type_names
    assert "acyclic_siblings" in type_names


def test_api_contracts_crud_with_custom_contract(tmp_path: Path) -> None:
    """Test creating, reading, and deleting a custom plugin contract via REST API."""
    plugin_file = tmp_path / "custom_naming_plugin.py"
    plugin_file.write_text(
        """from buttress.contracts.base import ContractBase

class CustomNamingContract(ContractBase):
    contract_type = "custom_naming"
    required_fields = ("prefix",)
    def __init__(self, name: str, prefix: str = "", **kwargs):
        super().__init__(name, **kwargs)
        self.prefix = prefix
    def evaluate(self, graph, context=None):
        return self.create_result(passed=True)
""",
        encoding="utf-8",
    )
    cfg_file = tmp_path / "buttress.toml"
    cfg_file.write_text('packages = ["app"]\nplugins = ["custom_naming_plugin.py"]\ncontracts = []\n', encoding="utf-8")

    proj = Project.open(tmp_path, allow_plugins=True)
    router = Router()
    register_api_routes(router, proj)

    # 1. POST /api/v1/contracts
    post_body = json.dumps({
        "name": "CustomNamingRule",
        "type": "custom_naming",
        "description": "Custom rule via REST API",
        "severity": "warning",
        "prefix": "srv_",
    }).encode("utf-8")

    post_req = Request(
        method="POST",
        path="/api/v1/contracts",
        headers={"Content-Type": "application/json"},
        query_params={},
        body_bytes=post_body,
    )
    post_resp = router.dispatch(post_req)
    assert post_resp is not None
    assert post_resp.status_code == 201

    # 2. GET /api/v1/contracts
    get_req = Request(
        method="GET",
        path="/api/v1/contracts",
        headers={},
        query_params={},
        body_bytes=b"",
    )
    get_resp = router.dispatch(get_req)
    assert get_resp is not None
    assert get_resp.status_code == 200
    contracts_data = json.loads(get_resp.body.decode("utf-8"))
    assert contracts_data["count"] == 1
    c0 = contracts_data["contracts"][0]
    assert c0["name"] == "CustomNamingRule"
    assert c0["type"] == "custom_naming"
    assert c0["prefix"] == "srv_"

    # 3. DELETE /api/v1/contracts/CustomNamingRule
    del_req = Request(
        method="DELETE",
        path="/api/v1/contracts/CustomNamingRule",
        headers={},
        query_params={},
        body_bytes=b"",
    )
    del_resp = router.dispatch(del_req)
    assert del_resp is not None
    assert del_resp.status_code == 200

    # 4. GET /api/v1/contracts is now empty
    get_resp2 = router.dispatch(get_req)
    assert get_resp2 is not None
    assert json.loads(get_resp2.body.decode("utf-8"))["count"] == 0


def test_api_check_with_custom_contract(tmp_path: Path) -> None:
    """Test POST /api/v1/check evaluates custom contract plugin and formats findings."""
    src_dir = tmp_path / "src" / "demo_app"
    src_dir.mkdir(parents=True)
    (src_dir / "__init__.py").write_text("", encoding="utf-8")
    (src_dir / "core.py").write_text("x = 10\n", encoding="utf-8")

    plugin_file = tmp_path / "api_custom_rule.py"
    plugin_file.write_text(
        """from buttress.contracts.base import ContractBase

class ApiCustomRule(ContractBase):
    contract_type = "api_custom"
    def evaluate(self, graph, context=None):
        return self.create_result(passed=True)
""",
        encoding="utf-8",
    )

    cfg_file = tmp_path / "buttress.toml"
    cfg_file.write_text(
        """source_roots = ["src"]
project_packages = ["demo_app"]
plugins = ["api_custom_rule.py"]

[[contracts]]
name = "API Custom Rule"
type = "api_custom"
""",
        encoding="utf-8",
    )

    proj = Project.open(tmp_path, allow_plugins=True)
    router = Router()
    register_api_routes(router, proj)

    check_req = Request(
        method="POST",
        path="/api/v1/check",
        headers={},
        query_params={},
        body_bytes=b"",
    )
    check_resp = router.dispatch(check_req)
    assert check_resp is not None
    assert check_resp.status_code == 200

    data = json.loads(check_resp.body.decode("utf-8"))
    assert data["passed"] is True
    assert data["active_count"] == 0

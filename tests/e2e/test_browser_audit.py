"""Playwright Live Browser Automation and Visual Quality Audit for Buttress UI 2.0.

Covers:
- Application launch, server lifecycle, zero runtime console/page/HTTP errors
- All 11 UI 2.0 workspace views rendering live API data
- Interactive flows across Graph, Module Inspector, Dependencies, Contracts, Violations,
  Remediation AST Diffs, Test Impact, Baselines, Reports, and Settings
- Responsive layout across 7 viewports (desktop, tablet, mobile) with zero horizontal overflow
- Strict monochrome light theme luminance and zero-badge policy verification
- Keyboard navigation and WCAG accessible table toggle
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Generator
from urllib.parse import parse_qs, urlparse

import pytest

pytest.importorskip("playwright", reason="playwright is required for live browser E2E tests")
from playwright.sync_api import Browser, Page, Route, expect, sync_playwright

from buttress.api.project import Project
from buttress.server.server import ButtressServer


@pytest.fixture(scope="module")
def audit_project(tmp_path_factory: pytest.TempPathFactory) -> Generator[tuple[ButtressServer, str, Path], None, None]:
    """Sets up a multi-module Python project with contracts, cycles, and violations."""
    root = tmp_path_factory.mktemp("audit_e2e_project")
    src = root / "src"
    src.mkdir()
    app = src / "ecommerce"
    app.mkdir()

    (app / "__init__.py").write_text("", encoding="utf-8")
    (app / "models.py").write_text("class Product: pass\nclass Cart: pass\n", encoding="utf-8")
    (app / "domain.py").write_text(
        "from ecommerce.models import Product\nimport ecommerce.external_api\nclass DomainService: pass\n",
        encoding="utf-8",
    )
    (app / "services.py").write_text("from ecommerce.domain import DomainService\nfrom ecommerce.models import Cart\n", encoding="utf-8")
    (app / "web.py").write_text("from ecommerce.services import DomainService\nimport ecommerce.external_api\n", encoding="utf-8")
    (app / "external_api.py").write_text("import ecommerce.web\n", encoding="utf-8")

    cfg_file = root / "buttress.toml"
    cfg_file.write_text(
        """source_roots = ["src"]
project_packages = ["ecommerce"]

[[contracts]]
name = "Core Layering"
type = "layers"
containers = ["ecommerce"]
layers = ["web", "services", "domain", "models"]

[[contracts]]
name = "No Direct External Web"
type = "forbidden"
source_modules = ["ecommerce.domain"]
forbidden_modules = ["ecommerce.external_api"]

[[modules]]
path = "ecommerce.models"
depends_on = []
cannot_depend_on = ["ecommerce.web"]
""",
        encoding="utf-8",
    )

    project = Project.open(root)
    server = ButtressServer(project, host="127.0.0.1", port=0)
    server_url = server.start_background()

    yield server, server_url, root

    server.stop()


@pytest.fixture(scope="module")
def browser() -> Generator[Browser, None, None]:
    """Launch headless Chromium browser, or skip if browser binaries are not installed."""
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Playwright browser binary not installed in this environment: {exc}")
        yield b
        b.close()


class TestBrowserAuditAndInteractionMatrix:
    """Live browser testing of all 11 UI 2.0 views, interactions, viewports, and visual compliance."""

    EVIDENCE_DIR = Path(".buttress/evidence/ui-2.0")

    VIEWPORTS = {
        "desktop_1920": {"width": 1920, "height": 1080},
        "tablet_1024": {"width": 1024, "height": 768},
        "mobile_390": {"width": 390, "height": 844},
    }

    VIEWS = [
        ("overview", "Overview"),
        ("architecture", "Architecture"),
        ("dependencies", "Dependency Explorer"),
        ("inspector", "Module Inspector"),
        ("contracts", "Contracts"),
        ("violations", "Violations"),
        ("remediation", "Remediation"),
        ("impact", "Test Impact"),
        ("baselines", "Baselines & Drift"),
        ("reports", "Reports"),
        ("settings", "Settings"),
    ]

    def test_01_server_startup_monochrome_and_zero_errors(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify initial load produces 0 errors, monochrome light surfaces, and clean shell."""
        _, url, _ = audit_project
        context = browser.new_context(viewport={"width": 1920, "height": 1080})
        page = context.new_page()

        console_errors: list[str] = []
        page_errors: list[str] = []
        failed_requests: list[str] = []
        http_errors: list[str] = []

        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("requestfailed", lambda req: failed_requests.append(f"{req.method} {req.url} - {req.failure}"))
        page.on("response", lambda res: http_errors.append(f"{res.status} {res.url}") if res.status >= 400 else None)

        response = page.goto(url, wait_until="networkidle")
        assert response is not None and response.status == 200
        page.wait_for_selector(".app-shell", state="visible")

        # Strict light theme monochrome background check
        bg_body = page.evaluate("getComputedStyle(document.body).backgroundColor")
        bg_sidebar = page.evaluate("getComputedStyle(document.querySelector('.sidebar')).backgroundColor")
        assert bg_body == "rgb(255, 255, 255)", f"Expected white canvas, got {bg_body}"
        assert bg_sidebar == "rgb(248, 248, 247)", f"Expected #F8F8F7 sidebar, got {bg_sidebar}"

        assert len(console_errors) == 0, f"Console errors: {console_errors}"
        assert len(page_errors) == 0, f"Page errors: {page_errors}"
        assert len(failed_requests) == 0, f"Failed requests: {failed_requests}"
        assert len(http_errors) == 0, f"HTTP 4xx/5xx responses: {http_errors}"
        context.close()

    def test_02_all_11_views_render_and_capture_screenshots(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Navigate all 11 views, assert real rendered content without HTTP errors, and save evidence screenshots."""
        _, url, _ = audit_project
        self.EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

        for vp_name, vp_dims in self.VIEWPORTS.items():
            context = browser.new_context(viewport=vp_dims)
            page = context.new_page()
            http_errors: list[str] = []
            page_errors: list[str] = []
            page.on(
                "response",
                lambda res, errs=http_errors: errs.append(f"{res.status} {res.url}") if res.status >= 400 else None,
            )
            page.on("pageerror", lambda err, errs=page_errors: errs.append(str(err)))

            page.goto(url, wait_until="networkidle")

            for route, _title in self.VIEWS:
                page.evaluate(f"window.location.hash = '#{route}'")
                view_elem = page.locator(f"#view-{route}")
                view_elem.wait_for(state="visible", timeout=5000)
                page.wait_for_timeout(120)
                assert view_elem.is_visible(), f"View #view-{route} should be visible"
                content = view_elem.inner_text()
                assert "{{" not in content, f"Unrendered template literal found in {route}"

                screenshot_path = self.EVIDENCE_DIR / f"{route}_{vp_name}.png"
                page.screenshot(path=str(screenshot_path))
                assert screenshot_path.exists() and screenshot_path.stat().st_size > 1000

            assert len(http_errors) == 0, f"HTTP errors during {vp_name}: {http_errors}"
            assert len(page_errors) == 0, f"Page errors during {vp_name}: {page_errors}"
            context.close()

    def test_03_zero_badges_policy_compliance(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Strictly verify zero badge/pill classes exist across all 11 views."""
        _, url, _ = audit_project
        context = browser.new_context(viewport={"width": 1920, "height": 1080})
        page = context.new_page()
        page.goto(url, wait_until="networkidle")

        for route, _ in self.VIEWS:
            page.evaluate(f"window.location.hash = '#{route}'")
            page.wait_for_timeout(200)
            badge_elements = page.query_selector_all(".badge, .brand-badge, .pill, [class*='badge-'], [class*='pill-']")
            assert len(badge_elements) == 0, f"Zero-badge violation in #{route}: {len(badge_elements)}"

        context.close()

    def test_04_architecture_clustered_graph_and_table_toggle(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify 2D clustered SVG graph renders non-linear node layout, zoom/fit controls, and table toggle."""
        _, url, _ = audit_project
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.goto(f"{url}#architecture", wait_until="networkidle")

        svg_canvas = page.locator("#main-graph-svg")
        page.wait_for_selector("#main-graph-svg .node-group", state="visible")
        assert svg_canvas.is_visible()
        assert page.locator("#main-graph-svg .cluster-box").count() >= 1
        assert page.locator("#main-graph-svg .node-group").count() >= 4

        # Switch Group By parameter -> Stability Tiers splits nodes into multiple containers
        page.select_option("#arch-group-by", "stability")
        page.wait_for_timeout(150)
        assert page.locator("#main-graph-svg .cluster-box").count() >= 2

        page.select_option("#arch-group-by", "depth")
        page.wait_for_timeout(150)
        assert page.locator("#main-graph-svg .cluster-box").count() >= 2

        page.select_option("#arch-group-by", "auto")
        page.wait_for_timeout(150)

        # Toggle Accessible Table View
        toggle_btn = page.locator("#btn-toggle-view-mode")
        toggle_btn.click()
        page.wait_for_timeout(150)
        table_container = page.locator("#accessible-table-view")
        assert table_container.is_visible()
        assert page.locator("#accessible-table-view th[scope='col']").count() >= 4

        # Toggle back to Graph
        toggle_btn.click()
        page.wait_for_timeout(150)
        assert svg_canvas.is_visible()

        context.close()

    def test_05_contract_builder_keyboard_and_crud_persistence(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify contract creation drawer opens, closes on Escape, saves to buttress.toml, and deletes cleanly."""
        _, url, _ = audit_project
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.goto(f"{url}#contracts", wait_until="networkidle")

        add_btn = page.locator("#btn-toggle-new-contract")
        page.wait_for_selector("#btn-toggle-new-contract", state="visible")
        add_btn.click()
        page.wait_for_timeout(150)

        panel = page.locator("#new-contract-panel")
        assert panel.is_visible()
        page.keyboard.press("Escape")
        page.wait_for_timeout(150)
        assert not panel.is_visible()

        # Reopen, create policy, verify it appears in table, then delete via modal
        add_btn.click()
        page.wait_for_timeout(150)
        page.fill("#contract-name", "TestDynamicPolicy")
        page.select_option("#contract-type", "forbidden")
        page.fill("#contract-desc", "Disallow direct access to external APIs")
        page.fill("#rule-sources", "ecommerce.domain")
        page.fill("#rule-forbidden", "ecommerce.external_api")
        page.click("#create-contract-form button[type='submit']")
        page.wait_for_timeout(400)
        assert not panel.is_visible()
        assert "TestDynamicPolicy" in page.locator("#contracts-list").inner_text()

        # Delete created policy via custom monochrome confirmation modal
        page.locator(".btn-del-c[data-name='TestDynamicPolicy']").click()
        page.wait_for_selector("#confirm-modal-backdrop", state="visible")
        page.locator("#confirm-modal-accept").click()
        page.wait_for_timeout(350)
        assert "TestDynamicPolicy" not in page.locator("#contracts-list").inner_text()

        context.close()

    def test_06_responsive_mobile_drawer_navigation(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify mobile drawer opens, closes via overlay & Escape, and navigates cleanly."""
        _, url, _ = audit_project
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page.goto(url, wait_until="networkidle")

        menu_btn = page.locator("#btn-mobile-menu")
        assert menu_btn.is_visible()

        menu_btn.click()
        page.wait_for_timeout(200)
        assert page.locator(".sidebar").is_visible()
        overlay = page.locator(".mobile-overlay")
        assert overlay.is_visible()

        overlay.click(position={"x": 340, "y": 120})
        page.wait_for_timeout(200)
        assert not overlay.is_visible()

        menu_btn.click()
        page.wait_for_timeout(200)
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)
        assert not overlay.is_visible()

        menu_btn.click()
        page.wait_for_timeout(200)
        page.locator(".nav-item[data-view='violations']").click()
        page.wait_for_timeout(300)
        assert not overlay.is_visible()
        assert page.locator("#view-violations").is_visible()

        context.close()

    def test_07_all_seven_viewports_responsive_layout(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify layout adaptation and zero horizontal overflow across all 7 standard viewports."""
        _, url, _ = audit_project
        viewports = [
            ("desktop_1920", 1920, 1080),
            ("laptop_1440", 1440, 900),
            ("small_laptop_1280", 1280, 720),
            ("tablet_1024", 1024, 768),
            ("tablet_768", 768, 1024),
            ("mobile_390", 390, 844),
            ("small_mobile_320", 320, 568),
        ]

        for vp_name, width, height in viewports:
            context = browser.new_context(viewport={"width": width, "height": height})
            page = context.new_page()
            page.goto(url, wait_until="networkidle")

            scroll_width = page.evaluate("document.body.scrollWidth")
            inner_width = page.evaluate("window.innerWidth")
            assert scroll_width <= inner_width + 1, (
                f"Horizontal overflow on {vp_name}: scrollWidth={scroll_width}, innerWidth={inner_width}"
            )

            if width < 640:
                assert page.locator("#btn-mobile-menu").is_visible()
                assert not page.locator(".sidebar").is_visible()
            elif width < 1024:
                assert page.locator(".sidebar").is_visible()
                sidebar_w = page.evaluate("document.querySelector('.sidebar').getBoundingClientRect().width")
                assert 60 <= sidebar_w <= 68, f"Expected compact tablet sidebar rail, got {sidebar_w}"
            else:
                assert page.locator(".sidebar").is_visible()
                sidebar_w = page.evaluate("document.querySelector('.sidebar').getBoundingClientRect().width")
                assert 224 <= sidebar_w <= 240, f"Expected 232px desktop sidebar, got {sidebar_w}"

            context.close()

    def test_08_end_to_end_workflows_and_exports(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify global search, scan, node -> Module Inspector navigation, Remediation diff, Reports & Settings."""
        _, url, _ = audit_project
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.goto(url, wait_until="networkidle")

        # 1. Global Scan & Workspace Popover
        page.locator("#btn-global-scan").click()
        page.wait_for_timeout(350)
        assert page.locator("#project-name-display").inner_text() != ""

        page.locator("#workspace-trigger").click()
        assert page.locator("#workspace-popover").is_visible()
        page.keyboard.press("Escape")

        # 2. Global Topbar Search jump to Module Inspector
        search = page.locator("#global-search-input")
        search.fill("ecommerce.domain")
        page.wait_for_selector("#global-search-results .search-result-item", state="visible")
        page.locator("#global-search-results .search-result-item[data-action='module']").first.click()
        page.wait_for_timeout(300)
        assert page.locator("#view-inspector").is_visible()
        assert "ecommerce.domain" in page.locator("#insp-detail-panel").inner_text()

        # 3. Dependency Explorer search & Path Tracer
        page.evaluate("window.location.hash = '#dependencies'")
        page.wait_for_timeout(250)
        page.fill("#dep-search-input", "ecommerce.web")
        page.click("#btn-inspect-dep")
        page.wait_for_timeout(300)
        assert "ecommerce.web" in page.locator("#dep-details-panel").inner_text()

        # 4. Architecture node click -> Details drawer
        page.evaluate("window.location.hash = '#architecture'")
        page.wait_for_timeout(300)
        page.select_option("#pkg-filter-select", "ecommerce")
        page.click("#btn-fit-view")
        node = page.locator("#main-graph-svg .node-group").first
        node.click()
        page.wait_for_function(
            "() => (document.querySelector('#arch-node-details')?.innerText || '').toUpperCase().includes('INSTABILITY')"
        )
        assert "INSTABILITY" in page.locator("#arch-node-details").inner_text().upper()

        # 5. Remediation AST Diff Workbench & Sync Tab
        page.evaluate("window.location.hash = '#remediation'")
        page.wait_for_timeout(350)
        assert page.locator("#rem-suggestions-list").is_visible()
        assert page.locator("#rem-diff-container").is_visible()
        page.click("[data-rem-mode='sync']")
        assert page.locator("#sync-proposals-panel").is_visible()

        # 6. Reports exports
        page.evaluate("window.location.hash = '#reports'")
        page.wait_for_timeout(300)
        export_links = page.locator("a[download]")
        assert export_links.count() == 5
        for i in range(export_links.count()):
            href = export_links.nth(i).get_attribute("href")
            assert href is not None and "/api/v1/reports/export?format=" in href

        # 7. Settings 7 sub-tabs
        page.evaluate("window.location.hash = '#settings'")
        page.wait_for_timeout(300)
        page.click("[data-set-tab='analysis']")
        assert "STATIC ANALYSIS" in page.locator("#settings-panel-host").inner_text().upper()

        context.close()

    def test_09_settings_editing_help_and_about_workflows(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify live Settings editing, discard, validation preservation, Help CLI/copy, and About metadata."""
        _, url, root = audit_project
        context = browser.new_context(
            viewport={"width": 1440, "height": 900},
            permissions=["clipboard-read", "clipboard-write"],
        )
        page = context.new_page()
        page.goto(f"{url}#settings", wait_until="networkidle")

        # 1. Verify all 7 Settings nav tabs exist
        nav_tabs = page.locator(".settings-tab-btn")
        assert nav_tabs.count() == 7

        # 2. Verify Project read-only values vs editable inputs + Discard flow
        assert root.name in page.locator("#settings-panel-host").inner_text()
        cache_input = page.locator("#set-cache-dir")
        cache_input.fill(".buttress/temp_cache")
        cache_input.dispatch_event("input")
        assert page.locator("#settings-unsaved-bar").is_visible()
        page.click("#btn-settings-discard")
        assert not page.locator("#settings-unsaved-bar").is_visible()
        assert page.locator("#set-cache-dir").input_value() == ""

        # 3. Modify boolean & string settings, save, reload, and verify persistence
        page.click("[data-set-tab='analysis']")
        page.uncheck("#set-strict")
        page.check("#set-include-ext")
        page.click("[data-set-tab='project']")
        page.fill("#set-cache-dir", ".buttress/cache_e2e")
        page.locator("#set-cache-dir").dispatch_event("input")
        assert page.locator("#settings-unsaved-bar").is_visible()

        page.click("#btn-settings-save")
        page.wait_for_selector("#settings-rescan-banner", state="visible")

        # Reload browser page to confirm TOML durability
        page.reload(wait_until="networkidle")
        page.wait_for_selector("#set-cache-dir", state="visible")
        assert page.locator("#set-cache-dir").input_value() == ".buttress/cache_e2e"
        page.click("[data-set-tab='analysis']")
        assert not page.is_checked("#set-strict")
        assert page.is_checked("#set-include-ext")

        # 4. Verify backend validation rejection preserves user input without losing edits
        page.click("[data-set-tab='project']")
        page.fill("#set-source-roots", "nonexistent_source_root_xyz")
        page.locator("#set-source-roots").dispatch_event("input")
        page.click("#btn-settings-save")
        page.wait_for_selector("#settings-error-banner", state="visible")
        assert "does not exist" in page.locator("#settings-error-banner").inner_text()
        assert page.locator("#set-source-roots").input_value() == "nonexistent_source_root_xyz"
        page.click("#btn-settings-discard")

        # Restore defaults cleanly for subsequent inspection
        page.click("[data-set-tab='analysis']")
        page.check("#set-strict")
        page.uncheck("#set-include-ext")
        page.click("[data-set-tab='project']")
        page.fill("#set-cache-dir", "")
        page.locator("#set-cache-dir").dispatch_event("input")
        page.click("#btn-settings-save")
        page.wait_for_timeout(300)

        # 5. Help section: CLI command search, copy example, Troubleshooting, Docs
        page.click("[data-set-tab='help']")
        page.wait_for_selector("#help-cli-search", state="visible")
        page.fill("#help-cli-search", "check")
        assert page.locator("[data-cli-cmd='buttress check']").is_visible()
        page.locator("[data-cli-cmd='buttress check'] .btn-copy-cli").click()

        page.click("[data-help-tab='start']")
        start_text = page.locator("#help-tab-body").inner_text()
        assert "buttress check -f sarif -o buttress.sarif" in start_text
        assert "buttress report --format sarif" not in start_text
        page.click("[data-help-tab='troubleshoot']")
        assert "CFG_MISSING" in page.locator("#help-ts-list").inner_text()
        page.click("[data-help-tab='docs']")
        assert "—" not in page.title()
        assert page.title() == "Buttress | Architecture Governance"
        assert page.locator(".btn-read-local-doc").count() == 0
        gh_links = page.locator(".btn-github-doc")
        assert gh_links.count() == 13
        assert page.locator(".btn-github-doc svg").count() == 13
        for idx in range(gh_links.count()):
            href = gh_links.nth(idx).get_attribute("href") or ""
            assert href.startswith("https://github.com/v3ravani/buttress/blob/main/docs/")
            assert "/prd/" not in href

        # 6. About section: verified version, logo, icons, concise links, no Git Commit row
        page.click("[data-set-tab='about']")
        page.wait_for_selector(".about-brand-header", state="visible")
        assert page.locator(".about-logo-img").count() == 1
        about_text = page.locator("#settings-panel-host").inner_text()
        from buttress.version import __version__

        assert "git commit" not in about_text.lower()
        assert __version__ in about_text
        assert "viraj ravani" in about_text
        assert "ravaniviraj@gmail.com" in about_text
        assert page.locator("a[href='mailto:ravaniviraj@gmail.com'] svg").count() == 1
        assert page.locator("a[href='https://github.com/v3ravani'] svg").count() == 1
        assert "linkedin" not in about_text.lower()

        context.close()

    @pytest.mark.parametrize(
        "safety", ["safe", "potential_side_effects", "potential_behavioral_change", "requires_attention"]
    )
    def test_selected_fix_safety_confirmation(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser, safety: str
    ) -> None:
        _, url, _ = audit_project

        def set_safety(route: Route) -> None:
            response = route.fetch()
            proposal = response.json()
            proposal["safety"] = safety
            route.fulfill(response=response, json=proposal)

        with browser.new_context() as context:
            page = context.new_page()
            apply_requests: list[str] = []
            page.on(
                "request",
                lambda req: apply_requests.append(req.url)
                if req.method == "POST" and req.url.endswith("/api/v1/remediations/apply")
                else None,
            )
            page.route("**/api/v1/remediations/preview/*", set_safety)
            page.goto(f"{url}#remediation", wait_until="networkidle")
            page.locator("#rem-suggestions-list .item-list-btn").first.click()
            page.locator("#btn-apply-single-fix").click()
            body = page.locator("#confirm-modal-body")
            accept = page.locator("#confirm-modal-accept")
            expect(body).to_be_visible()
            if safety == "safe":
                expect(body).not_to_contain_text("Warning")
                expect(accept).to_have_class(re.compile(r"\bbtn-primary\b"))
                expect(accept).to_be_focused()
                page.keyboard.press("Escape")
                expect(page.locator("#confirm-modal-backdrop")).to_be_hidden()
                expect(page.locator("#btn-apply-single-fix")).to_be_focused()
            else:
                expect(body).to_contain_text("Warning")
                expect(body).to_contain_text(safety)
                expect(accept).to_have_class(re.compile(r"\bbtn-danger-outline\b"))
                expect(page.locator("#confirm-modal-cancel")).to_be_focused()
                page.keyboard.press("Enter")
                expect(page.locator("#confirm-modal-backdrop")).to_be_hidden()
                expect(page.locator("#btn-apply-single-fix")).to_be_focused()
                assert apply_requests == []

    def test_10_remediation_preview_apply_history_and_undo(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify live Remediation preview diff, atomic apply confirmation, transaction history, and rollback."""
        _, url, root = audit_project
        domain_file = root / "src" / "ecommerce" / "domain.py"
        original_content = domain_file.read_text(encoding="utf-8")

        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.goto(f"{url}#remediation", wait_until="networkidle")

        # Wait for proposals to load and verify at least one auto-fixable proposal appears
        page.wait_for_selector("#rem-suggestions-list .item-list-btn", state="visible")
        page.locator("#rem-suggestions-list .item-list-btn").first.click()
        page.wait_for_selector("#rem-diff-container .diff-shell", state="visible")

        apply_btn = page.locator("#btn-apply-single-fix")
        if apply_btn.is_enabled():
            apply_btn.click()
            page.wait_for_selector("#confirm-modal-accept", state="visible")
            with page.expect_response("**/api/v1/remediations/apply") as apply_response:
                page.click("#confirm-modal-accept")
            assert apply_response.value.ok, apply_response.value.text()

            # File on disk should reflect applied remediation
            modified_content = domain_file.read_text(encoding="utf-8")
            assert modified_content != original_content

            # Switch to History & Undo tab, undo transaction, verify original source restored
            page.click("[data-rem-mode='history']")
            page.wait_for_selector(".btn-undo-tx", state="visible")
            page.locator(".btn-undo-tx").first.click()
            page.wait_for_selector("#confirm-modal-accept", state="visible")
            with page.expect_response("**/api/v1/remediations/undo") as undo_response:
                page.click("#confirm-modal-accept")
            assert undo_response.value.ok, undo_response.value.text()

            restored_content = domain_file.read_text(encoding="utf-8")
            assert restored_content == original_content

        context.close()

    @pytest.mark.parametrize("flow", ["single", "batch"], ids=["single-fix", "apply-all-safe"])
    @pytest.mark.parametrize(
        ("verification", "expected_variant", "expected_text"),
        [
            (
                {
                    "status": "success",
                    "passed": True,
                    "message": "All target violations resolved.",
                },
                "pass",
                "All target violations resolved.",
            ),
            (
                {
                    "status": "violation_remains",
                    "passed": False,
                    "message": "The target violation remains.",
                },
                "err",
                "The target violation remains.",
            ),
            (
                {
                    "status": "regression_introduced",
                    "passed": False,
                    "message": "A new violation was introduced.",
                },
                "err",
                "A new violation was introduced.",
            ),
            (None, "err", "No verification result was returned."),
        ],
        ids=["verified", "violation-remains", "regression", "verification-missing"],
    )
    def test_11_remediation_apply_toasts_reflect_verification(
        self,
        audit_project: tuple[ButtressServer, str, Path],
        browser: Browser,
        flow: str,
        verification: dict[str, object] | None,
        expected_variant: str,
        expected_text: str,
    ) -> None:
        _, url, _ = audit_project
        transaction_id = "tx-issue-53-test"
        response = {
            "status": "applied",
            "transaction": {"tx_id": transaction_id},
        }
        if verification is not None:
            response["verification"] = verification

        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.route(
            "**/api/v1/remediations/apply",
            lambda route: route.fulfill(status=200, json=response),
        )
        page.goto(f"{url}#remediation", wait_until="networkidle")
        page.wait_for_selector("#rem-suggestions-list .item-list-btn", state="visible")

        if flow == "single":
            page.locator("#rem-suggestions-list .item-list-btn").first.click()
            apply_button = page.locator("#btn-apply-single-fix")
            apply_button.wait_for(state="visible")
            assert apply_button.is_enabled()
            apply_button.click()
            page.wait_for_selector("#confirm-modal-accept", state="visible")
            page.click("#confirm-modal-accept")
        else:
            apply_button = page.locator("#btn-fix-all")
            assert apply_button.is_enabled()
            apply_button.click()
            page.wait_for_selector("#confirm-modal-accept", state="visible")
            page.click("#confirm-modal-accept")

        toast = page.locator("#toast-region .toast").last
        toast.wait_for(state="visible")
        toast_text = toast.inner_text()
        assert transaction_id in toast_text
        assert expected_text in toast_text
        assert "applied" in toast_text.lower()
        assert "rolled back" not in toast_text.lower()
        assert expected_variant in (toast.get_attribute("class") or "").split()
        toast_title = toast.locator(".toast-title").inner_text().lower()
        if verification is None:
            assert "verification unavailable" in toast_title
        elif verification["passed"] is False:
            assert "verification failed" in toast_title
        else:
            assert toast_title == ("fix applied" if flow == "single" else "batch fix applied")

        context.close()

    def test_12_custom_contract_builder_and_module_policy_persistence(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify non-standard Contract Builder types (module_policy/custom fields) persist via UI."""
        _, url, root = audit_project

        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.goto(f"{url}#contracts", wait_until="networkidle")

        page.wait_for_selector("#btn-toggle-new-contract", state="visible")
        page.click("#btn-toggle-new-contract")
        page.wait_for_selector("#new-contract-panel", state="visible")

        page.select_option("#contract-type", "module_policy")
        page.fill("#contract-name", "E2EModulePolicyRule")
        page.fill("#contract-desc", "Enforce strict domain imports")
        page.wait_for_selector("#rule-custom-json", state="visible")
        page.fill("#rule-custom-json", '{"policies": [{"path": "ecommerce.domain", "depends_on": ["ecommerce.models"]}]}')
        page.click("#create-contract-form button[type='submit']")

        page.wait_for_timeout(400)
        assert "E2EModulePolicyRule" in page.locator("#contracts-list").inner_text()
        toml_text = (root / "buttress.toml").read_text(encoding="utf-8")
        assert "E2EModulePolicyRule" in toml_text
        assert "policies" in toml_text

        # Create and edit a declarative contract with info severity via UI (must preserve type & severity)
        page.click("#btn-toggle-new-contract")
        page.wait_for_selector("#new-contract-panel", state="visible")
        page.select_option("#contract-type", "declarative")
        page.select_option("#contract-severity", "info")
        page.fill("#contract-name", "E2EDeclarativeInfo")
        page.fill("#contract-desc", "Declarative boundary rule")
        page.wait_for_selector("#custom-sources", state="visible")
        page.fill("#custom-sources", "ecommerce.models")
        page.fill("#custom-forbidden", "ecommerce.web")
        page.click("#create-contract-form button[type='submit']")
        page.wait_for_timeout(400)
        assert "E2EDeclarativeInfo" in page.locator("#contracts-list").inner_text()

        # Click Edit on E2EDeclarativeInfo and re-save without changing type/severity
        page.locator(".btn-edit-c[data-name='E2EDeclarativeInfo']").click()
        page.wait_for_selector("#new-contract-panel", state="visible")
        assert page.locator("#contract-type").input_value() == "declarative"
        assert page.locator("#contract-severity").input_value() == "info"
        page.fill("#contract-desc", "Updated declarative rule")
        page.click("#create-contract-form button[type='submit']")
        page.wait_for_timeout(400)
        assert "Updated declarative rule" in (root / "buttress.toml").read_text(encoding="utf-8")

        # Clicking Settings Help/About tabs immediately after navigation must produce zero pageerrors
        page_errors = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.goto(f"{url}#settings", wait_until="domcontentloaded")
        page.locator("[data-set-tab='project']").click()
        page.locator("[data-set-tab='help']").click()
        page.wait_for_timeout(400)
        assert page_errors == []

        context.close()

    def test_13_contract_audit_displays_evaluation_errors(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify Contracts Audit panel displays evaluation_errors safely alongside existing sections."""
        _, url, _ = audit_project

        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page_errors: list[str] = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        audit_responses = [
            {
                "conflicts": ["RuleA vs RuleB"],
                "ineffective": ["UnusedRule"],
                "stale_suppressions": [{"rule_name": "IgnoreX", "file": "app.py", "line": 4}],
                "evaluation_errors": [
                    {
                        "contract": "BrokenDependencyRule",
                        "contract_type": "custom",
                        "error": "RuntimeError: Deliberate contract evaluation failure <img src=x onerror=window.__xss=1>",
                    }
                ],
                "total_contracts": 1,
                "healthy": False,
            },
            {
                "conflicts": [],
                "ineffective": [],
                "stale_suppressions": [],
                "total_contracts": 1,
                "healthy": True,
            },
        ]
        call_index = 0

        def handle_audit_route(route) -> None:  # type: ignore[no-untyped-def]
            nonlocal call_index
            payload = audit_responses[min(call_index, len(audit_responses) - 1)]
            call_index += 1
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(payload),
            )

        page.route("**/api/v1/contracts/audit", handle_audit_route)
        page.goto(f"{url}#contracts", wait_until="networkidle")

        audit_btn = page.locator("#btn-audit-contracts")
        audit_btn.wait_for(state="visible")
        audit_btn.click()

        audit_panel = page.locator("#contracts-audit-panel")
        audit_panel.wait_for(state="visible")
        errors_section = page.locator("#contracts-audit-evaluation-errors")
        errors_section.wait_for(state="visible")

        panel_text = audit_panel.inner_text()
        assert "Attention Needed" in panel_text
        assert "No contradicting rules" not in panel_text
        assert "Conflicts: RuleA vs RuleB" in panel_text
        assert "Ineffective: UnusedRule" in panel_text
        assert "Stale inline suppressions (1)" in panel_text

        errors_text = errors_section.inner_text()
        assert "Contract Evaluation Errors (1)" in errors_text
        assert "BrokenDependencyRule" in errors_text
        assert "Type: custom" in errors_text
        assert (
            "RuntimeError: Deliberate contract evaluation failure <img src=x onerror=window.__xss=1>"
            in errors_text
        )
        assert page.locator("#contracts-audit-evaluation-errors img").count() == 0
        assert page.evaluate("Boolean(window.__xss)") is False

        # Re-audit with healthy response (omitting evaluation_errors) must hide error section
        audit_btn.click()
        audit_panel.locator(".status-indicator.pass").wait_for(state="visible")
        assert page.locator("#contracts-audit-evaluation-errors").count() == 0
        assert "No contradicting rules, ineffective declarations, or stale suppressions found." in audit_panel.inner_text()
        assert page_errors == []

        context.close()

    def test_14_contract_builder_advanced_layers_round_trip(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify advanced layers controls create, reload, validate, clear, and persist."""
        _, url, root = audit_project
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page_errors: list[str] = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.goto(f"{url}#contracts", wait_until="networkidle")

        page.click("#btn-toggle-new-contract")
        page.wait_for_selector("#new-contract-panel", state="visible")
        page.fill("#contract-name", "AdvancedLayersE2E")
        page.select_option("#contract-type", "layers")
        page.fill("#contract-desc", "Advanced layering from the Contract Builder")
        page.fill("#rule-layers", "web\nservices, workers\ndomain")
        page.fill("#rule-containers", "ecommerce")
        page.locator("#contract-advanced-fields summary").click()
        page.locator(".optional-layer-option[value='web']").check()
        page.fill("#rule-exhaustive-ignores", "legacy\necommerce.generated.*")

        page.click("#btn-add-dimension")
        first_dimension = page.locator(".dimension-group").nth(0)
        first_dimension.locator(".dimension-name").fill("technical")
        first_dimension.locator(".dimension-layers").fill("web\nservices, workers\ndomain")
        first_dimension.locator(".dimension-containers").fill("ecommerce")
        first_dimension.locator(".dimension-optional-layer-option[value='web']").check()
        first_dimension.locator(".dimension-exhaustive-ignores").fill("legacy")
        first_dimension.locator(".dimension-closed").check()
        first_dimension.locator(".dimension-exhaustive").check()

        page.click("#btn-add-dimension")
        second_dimension = page.locator(".dimension-group").nth(1)
        second_dimension.locator(".dimension-name").fill("domain")
        second_dimension.locator(".dimension-layers").fill("billing\nidentity")

        page.fill("#rule-ignore-imports", "ecommerce.legacy -> ecommerce.models")
        page.select_option("#rule-unmatched-ignore-severity", "hint")
        page.click("#create-contract-form button[type='submit']")
        page.wait_for_selector("#new-contract-panel", state="hidden")
        assert "AdvancedLayersE2E" in page.locator("#contracts-list").inner_text()

        def saved_contract() -> dict[str, object]:
            try:
                import tomllib
            except ModuleNotFoundError:
                import tomli as tomllib  # type: ignore[no-redef]

            data = tomllib.loads((root / "buttress.toml").read_text(encoding="utf-8"))
            return next(c for c in data["contracts"] if c["name"] == "AdvancedLayersE2E")

        saved = saved_contract()
        assert saved["layers"] == ["web", ["services", "workers"], "domain"]
        assert saved["optional_layers"] == ["web"]
        assert saved["exhaustive_ignores"] == ["legacy", "ecommerce.generated.*"]
        assert saved["dimensions"] == [
            {
                "name": "technical",
                "layers": ["web", ["services", "workers"], "domain"],
                "containers": ["ecommerce"],
                "optional_layers": ["web"],
                "exhaustive": True,
                "exhaustive_ignores": ["legacy"],
                "closed": True,
            },
            {"name": "domain", "layers": ["billing", "identity"]},
        ]
        assert saved["ignore_imports"] == ["ecommerce.legacy -> ecommerce.models"]
        assert saved["unmatched_ignore_severity"] == "hint"

        page.reload(wait_until="networkidle")
        page.locator(".btn-edit-c[data-name='AdvancedLayersE2E']").click()
        page.wait_for_selector("#new-contract-panel", state="visible")
        assert page.locator("#contract-advanced-fields").get_attribute("open") is not None
        assert page.locator(".dimension-group").count() == 2
        assert page.locator(".dimension-group").nth(0).locator(".dimension-name").input_value() == "technical"
        assert page.locator(".optional-layer-option[value='web']").is_checked()
        assert page.locator("#rule-ignore-imports").input_value() == "ecommerce.legacy -> ecommerce.models"
        assert page.locator("#rule-unmatched-ignore-severity").input_value() == "hint"

        # Invalid dimension layers are rejected inline and do not reach disk.
        page.locator(".dimension-group").nth(0).locator(".dimension-layers").fill("web")
        page.click("#create-contract-form button[type='submit']")
        page.wait_for_selector("#contract-form-error", state="visible")
        assert "at least 2 layers" in page.locator("#contract-form-error").inner_text()
        assert page.locator("#new-contract-panel").is_visible()
        assert saved_contract()["dimensions"] == saved["dimensions"]

        # Restore, then clear every advanced option and save the plain contract.
        page.locator(".dimension-group").nth(0).locator(".dimension-layers").fill(
            "web\nservices, workers\ndomain"
        )
        page.locator(".optional-layer-option[value='web']").uncheck()
        page.fill("#rule-exhaustive-ignores", "")
        page.fill("#rule-ignore-imports", "")
        page.select_option("#rule-unmatched-ignore-severity", "warning")
        while page.locator(".dimension-group").count():
            page.locator(".dimension-group").nth(0).locator(".btn-remove-dimension").click()
        page.click("#create-contract-form button[type='submit']")
        page.wait_for_selector("#new-contract-panel", state="hidden")

        cleared = saved_contract()
        assert cleared["layers"] == ["web", ["services", "workers"], "domain"]
        for field in (
            "optional_layers",
            "exhaustive_ignores",
            "dimensions",
            "ignore_imports",
            "unmatched_ignore_severity",
        ):
            assert field not in cleared

        page.locator(".btn-del-c[data-name='AdvancedLayersE2E']").click()
        page.wait_for_selector("#confirm-modal-backdrop", state="visible")
        page.locator("#confirm-modal-accept").click()
        page.wait_for_timeout(350)
        assert "AdvancedLayersE2E" not in page.locator("#contracts-list").inner_text()
        assert page_errors == []
        context.close()

    def test_15_contract_builder_type_switch_stale_optional_and_error_clearing(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify type switching, stale optional layer handling, full-width inputs, and error clearing."""
        server, url, root = audit_project
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page_errors: list[str] = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        def read_contract(name: str) -> dict[str, object]:
            try:
                import tomllib
            except ModuleNotFoundError:
                import tomli as tomllib  # type: ignore[no-redef]

            data = tomllib.loads((root / "buttress.toml").read_text(encoding="utf-8"))
            return next(c for c in data["contracts"] if c["name"] == name)

        # Seed a layers contract with dict-form dimensions, ignore settings, and a stale optional layer.
        cfg_path = root / "buttress.toml"
        original_toml = cfg_path.read_text(encoding="utf-8")
        cfg_path.write_text(
            original_toml
            + """
[[contracts]]
name = "SwitchLayersTest"
type = "layers"
description = "Switch type regression contract"
severity = "warning"
layers = ["web", "services", "domain"]
optional_layers = ["web", "ghost"]
exhaustive = true
exhaustive_ignores = ["legacy"]
dimensions = { technical = ["web", ["services", "models"], "domain"] }
ignore_imports = ["ecommerce.domain -> ecommerce.web"]
unmatched_ignore_severity = "info"
""",
            encoding="utf-8",
        )
        server.project.scan(force=True)
        try:
            page.goto(f"{url}#contracts", wait_until="networkidle")
            page.locator(".btn-edit-c[data-name='SwitchLayersTest']").click()
            page.wait_for_selector("#new-contract-panel", state="visible")

            # Verify full-width advanced textareas match container width.
            widths = page.evaluate(
                """() => ['rule-exhaustive-ignores', 'rule-ignore-imports'].map((id) => {
                    const el = document.getElementById(id);
                    return { id, ratio: el.getBoundingClientRect().width / el.parentElement.getBoundingClientRect().width };
                })"""
            )
            for item in widths:
                assert item["ratio"] >= 0.9, f"{item['id']} too narrow: {item}"

            # Stale optional layer from disk is shown checked with notice and blocked on save.
            assert page.locator(".optional-layer-option[value='ghost']").is_checked()
            page.click("#btn-save-contract")
            page.wait_for_selector("#contract-form-error", state="visible")
            assert "ghost" in page.locator("#contract-form-error").inner_text()

            # Closing and reopening New Contract clears stale error message.
            page.click("#btn-cancel-new-contract")
            page.wait_for_selector("#new-contract-panel", state="hidden")
            page.click("#btn-toggle-new-contract")
            page.wait_for_selector("#new-contract-panel", state="visible")
            assert not page.locator("#contract-form-error").is_visible()
            page.click("#btn-cancel-new-contract")

            # Reopen edit: rename checked top-level and dimension optional layers; old names drop cleanly.
            page.locator(".btn-edit-c[data-name='SwitchLayersTest']").click()
            page.wait_for_selector("#new-contract-panel", state="visible")
            assert not page.locator("#contract-form-error").is_visible()
            page.fill("#rule-layers", "api\nservices\ndomain")
            assert page.locator(".optional-layer-option[value='web']").count() == 0
            assert page.locator(".optional-layer-option[value='ghost']").count() == 0
            page.locator(".dimension-group").nth(0).locator(".dimension-layers").fill(
                "web\n\nservices, models\n\ndomain"
            )
            page.locator(".dimension-group").nth(0).locator(".dimension-optional-layer-option[value='web']").check()
            page.locator(".dimension-group").nth(0).locator(".dimension-layers").fill(
                "api\nservices, models\ndomain"
            )
            assert (
                page.locator(".dimension-group")
                .nth(0)
                .locator(".dimension-optional-layer-option[value='web']")
                .count()
                == 0
            )

            # Cancel leaves saved TOML untouched.
            page.click("#btn-cancel-contract-bottom")
            assert read_contract("SwitchLayersTest")["layers"] == ["web", "services", "domain"]
            assert read_contract("SwitchLayersTest")["optional_layers"] == ["web", "ghost"]

            # Reopen, switch layers -> public_interface -> forbidden (multiple type switches).
            page.locator(".btn-edit-c[data-name='SwitchLayersTest']").click()
            page.wait_for_selector("#new-contract-panel", state="visible")
            page.select_option("#contract-type", "public_interface")
            assert page.locator("#contract-advanced-fields").count() == 0
            page.select_option("#contract-type", "forbidden")
            assert page.locator("#rule-ignore-imports").input_value() == "ecommerce.domain -> ecommerce.web"
            assert page.locator("#rule-unmatched-ignore-severity").input_value() == "info"
            page.fill("#rule-sources", "ecommerce.domain")
            page.fill("#rule-forbidden", "ecommerce.web")
            # Blank separator line in ignore_imports is accepted.
            page.fill(
                "#rule-ignore-imports",
                "\necommerce.domain -> ecommerce.web\n\necommerce.models -> ecommerce.web\n",
            )
            page.click("#btn-save-contract")
            page.wait_for_selector("#new-contract-panel", state="hidden")

            saved = read_contract("SwitchLayersTest")
            assert saved["type"] == "forbidden"
            assert saved["description"] == "Switch type regression contract"
            assert saved["severity"] == "warning"
            assert saved["source_modules"] == ["ecommerce.domain"]
            assert saved["forbidden_modules"] == ["ecommerce.web"]
            assert saved["ignore_imports"] == [
                "ecommerce.domain -> ecommerce.web",
                "ecommerce.models -> ecommerce.web",
            ]
            assert saved["unmatched_ignore_severity"] == "info"
            for leaked in (
                "layers",
                "containers",
                "closed",
                "exhaustive",
                "exhaustive_ignores",
                "optional_layers",
                "dimensions",
            ):
                assert leaked not in saved

            assert page_errors == []
        finally:
            cfg_path.write_text(original_toml, encoding="utf-8")
            server.project.scan(force=True)
            context.close()

    def test_16_dynamic_save_button_label_and_unmatched_ignore_diagnostics(
        self,
        audit_project: tuple[ButtressServer, str, Path],
        browser: Browser,
        tmp_path: Path,
    ) -> None:
        """Verify dynamic config filename labels and meaningful unmatched-ignore table diagnostics."""
        _, url, _ = audit_project
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page_errors: list[str] = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        # 1. buttress.toml project shows "Save to buttress.toml".
        page.goto(f"{url}#contracts", wait_until="networkidle")
        page.click("#btn-toggle-new-contract")
        page.wait_for_selector("#new-contract-panel", state="visible")
        assert page.locator("#btn-save-contract").inner_text().strip() == "Save to buttress.toml"
        assert "buttress.toml" in page.locator("#contracts-subtitle").inner_text()
        assert page_errors == []
        context.close()

        # 2. pyproject.toml project shows "Save to pyproject.toml" and renders unmatched-ignore details.
        py_root = tmp_path / "pyproject_ui"
        pkg = py_root / "src" / "pkg"
        for rel, text in {
            "__init__.py": "",
            "web.py": "from pkg import domain\n",
            "domain.py": "from pkg import web\n",
        }.items():
            fp = pkg / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(text, encoding="utf-8")

        py_cfg = py_root / "pyproject.toml"
        py_cfg.write_text(
            '[project]\nname = "demo-ui"\nversion = "0.1.0"\n\n'
            '[tool.buttress]\nsource_roots = ["src"]\nproject_packages = ["pkg"]\n\n'
            '[[tool.buttress.contracts]]\n'
            'name = "PkgForbidden"\n'
            'type = "forbidden"\n'
            'source_modules = ["pkg.domain"]\n'
            'forbidden_modules = ["pkg.web"]\n'
            'ignore_imports = ["pkg.nonexistent -> pkg.other"]\n'
            'unmatched_ignore_severity = "hint"\n',
            encoding="utf-8",
        )

        py_project = Project.open(root=py_root, config=py_cfg)
        py_server = ButtressServer(py_project, host="127.0.0.1", port=0)
        py_url = py_server.start_background()
        py_ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        py_page = py_ctx.new_page()
        py_errors: list[str] = []
        py_page.on("pageerror", lambda err: py_errors.append(str(err)))
        try:
            py_page.goto(f"{py_url}#contracts", wait_until="networkidle")
            assert "pyproject.toml" in py_page.locator("#contracts-subtitle").inner_text()
            py_page.locator(".btn-edit-c[data-name='PkgForbidden']").click()
            py_page.wait_for_selector("#new-contract-panel", state="visible")
            assert (
                py_page.locator("#btn-save-contract").inner_text().strip()
                == "Save to pyproject.toml"
            )
            py_page.fill("#contract-desc", "Saved to pyproject.toml via UI")
            py_page.click("#btn-save-contract")
            py_page.wait_for_selector("#new-contract-panel", state="hidden")
            assert not (py_root / "buttress.toml").exists()

            py_page.reload(wait_until="networkidle")
            py_page.locator(".btn-edit-c[data-name='PkgForbidden']").click()
            py_page.wait_for_selector("#new-contract-panel", state="visible")
            assert (
                py_page.locator("#contract-desc").input_value()
                == "Saved to pyproject.toml via UI"
            )
            py_page.click("#btn-cancel-new-contract")

            # Verify Violations table displays meaningful fallback for unmatched-ignore hints.
            py_page.goto(f"{py_url}#violations", wait_until="networkidle")
            py_page.wait_for_selector("#vio-table-wrap table", state="visible")
            hint_row = py_page.locator("#vio-table-wrap tbody tr", has_text="Hint")
            assert hint_row.count() == 1
            hint_text = hint_row.inner_text()
            assert (
                "Configured ignore rule 'pkg.nonexistent -> pkg.other' did not match any imported dependencies."
                in hint_text
            )
            assert "Config rule" in hint_text
            assert ".py:" not in hint_text

            # Normal violation with real location still renders path and file:line.
            err_row = py_page.locator("#vio-table-wrap tbody tr", has_text="Error")
            assert err_row.count() == 1
            err_text = err_row.inner_text()
            assert "pkg.domain" in err_text
            assert "pkg.web" in err_text
            assert "src/pkg/domain.py:1" in err_text

            # Clicking the unmatched-ignore row shows Config rule in diagnostic detail panel.
            hint_row.click()
            py_page.wait_for_timeout(300)
            detail_text = py_page.locator("#vio-detail-panel").inner_text()
            assert "Config rule" in detail_text
            assert "pkg.nonexistent -> pkg.other" in detail_text
            assert py_errors == []
        finally:
            py_ctx.close()
            py_server.stop()

    def test_architecture_wheel_after_repeated_filters(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """One wheel event must update the graph exactly once after controller recreation."""
        _, url, _ = audit_project
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        try:
            page = context.new_page()
            page.goto(f"{url}#architecture", wait_until="networkidle")
            page.wait_for_selector("#main-graph-svg .node-group", state="visible")

            for _ in range(3):
                page.fill("#arch-search-input", "ecommerce.models")
                page.fill("#arch-search-input", "")
                page.select_option("#pkg-filter-select", "ecommerce")
                page.select_option("#pkg-filter-select", "all")
                page.click("#btn-toggle-edges")
                page.click("#btn-toggle-cycles")
                page.click("#btn-toggle-cycles")
                page.select_option("#arch-group-by", "stability")
                page.select_option("#arch-group-by", "auto")

            layer = page.locator("#graph-viewport-layer")
            result = layer.evaluate(
                """layer => {
                    const scale = () => {
                        const transforms = layer.transform.baseVal;
                        return transforms.getItem(transforms.numberOfItems - 1).matrix.a;
                    };
                    const before = scale();
                    // Stale controllers can overwrite the same transform, leaving the
                    // final scale looking correct. Count every write, not just the result.
                    const observer = new MutationObserver(() => {});
                    observer.observe(layer, {
                        attributes: true, attributeFilter: ["transform"]
                    });
                    const event = new WheelEvent("wheel", {
                        deltaY: -100, bubbles: true, cancelable: true
                    });
                    layer.closest("#graph-canvas-wrap").dispatchEvent(event);
                    const writes = observer.takeRecords().length;
                    observer.disconnect();
                    return { before, after: scale(), writes, prevented: event.defaultPrevented };
                }"""
            )

            assert result["prevented"], "Wheel event should prevent native scrolling"
            assert result["writes"] == 1, f"Expected one transform update, got {result['writes']}"
            assert result["after"] == pytest.approx(result["before"] * 1.12, abs=0.002)
        finally:
            context.close()

    def test_no_duplicate_api_requests_on_load_and_navigation(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Initial load and sidebar navigation must render each view once without duplicate API calls."""
        _, url, _ = audit_project
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        try:
            page = context.new_page()
            requests_seen: list[str] = []
            page.on(
                "request",
                lambda req: requests_seen.append(req.url.removeprefix(url))
                if "/api/v1/" in req.url
                else None,
            )

            page.goto(f"{url}/", wait_until="networkidle")
            page.wait_for_selector("#view-overview", state="visible")
            page.wait_for_timeout(150)

            overview_counts: dict[str, int] = {}
            for path in requests_seen:
                overview_counts[path] = overview_counts.get(path, 0) + 1
            duplicates_on_load = {k: v for k, v in overview_counts.items() if v > 1}
            assert duplicates_on_load == {}, f"Duplicate API requests on initial load: {duplicates_on_load}"

            requests_seen.clear()
            page.click('.nav-item[data-view="remediation"]')
            page.wait_for_selector("#view-remediation", state="visible")
            page.wait_for_timeout(150)

            nav_counts: dict[str, int] = {}
            for path in requests_seen:
                nav_counts[path] = nav_counts.get(path, 0) + 1
            duplicates_on_nav = {k: v for k, v in nav_counts.items() if v > 1}
            assert duplicates_on_nav == {}, f"Duplicate API requests on navigation: {duplicates_on_nav}"
        finally:
            context.close()

    def test_architecture_filtered_summary_and_selection(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        _, url, _ = audit_project
        with browser.new_context() as context:
            page = context.new_page()
            page.goto(f"{url}#architecture")
            summary = page.locator("#arch-graph-summary")
            expect(summary).to_contain_text("· 1 cycle")
            page.click("#btn-toggle-view-mode")
            page.locator(".btn-table-inspect[data-mod='ecommerce.domain']").click()
            details = page.locator("#arch-details-body")
            expect(details).to_contain_text("ecommerce.domain")
            page.fill("#arch-search-input", "ecommerce.domain")
            expect(details).to_contain_text("ecommerce.domain")
            expect(summary).to_have_text("1 module · 1 container · 0 edges · 0 cycles")
            page.fill("#arch-search-input", "ecommerce.models")
            expect(details).to_contain_text("No Module Selected")
            page.fill("#arch-search-input", "")
            assert summary.inner_text().endswith("· 1 cycle")
            expect(details).to_contain_text("No Module Selected")

    def test_violations_workbench_stacks_on_mobile_and_preserves_desktop(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Keep the violations table usable on mobile without changing desktop layout."""
        _, url, _ = audit_project
        findings = [
            {
                "id": f"mobile-finding-{i}",
                "rule_name": f"Mobile Finding {i}",
                "severity": "error",
            }
            for i in range(1, 14)
        ]

        def configure_routes(page) -> None:
            page.route(
                "**/api/v1/check",
                lambda route: route.fulfill(json={"active_violations": findings}),
            )
            page.route(
                "**/api/v1/violations/**",
                lambda route: route.fulfill(json=findings[0]),
            )

        # At 390px, the table and diagnostic panel must stack vertically.
        with browser.new_context(viewport={"width": 390, "height": 844}) as context:
            page = context.new_page()
            configure_routes(page)
            page.goto(f"{url}#violations", wait_until="networkidle")

            table_panel = page.locator(
                ".violations-workbench > .panel"
            ).first
            detail_panel = page.locator(
                'aside.panel[aria-label="Violation diagnostic details"]'
            )

            expect(table_panel).to_be_visible()
            expect(page.locator("#vio-sev-filter")).to_be_visible()
            expect(page.locator("#vio-status-filter")).to_be_visible()
            expect(page.locator("#vio-rule-filter")).to_be_visible()
            expect(page.locator("#vio-search-input")).to_be_visible()
            expect(page.locator("#vio-pagination")).to_be_visible()
            expect(detail_panel).to_be_visible()

            table_box = table_panel.bounding_box()
            detail_box = detail_panel.bounding_box()
            assert table_box is not None and table_box["width"] > 0
            assert detail_box is not None and detail_box["width"] > 0
            assert detail_box["y"] >= table_box["y"] + table_box["height"] - 1, (
                "Diagnostic Detail should be below the violations table on mobile"
            )

            scroll_width = page.evaluate("document.documentElement.scrollWidth")
            inner_width = page.evaluate("window.innerWidth")
            assert scroll_width <= inner_width + 1, (
                f"Horizontal document overflow: {scroll_width}px > {inner_width}px"
            )

            # Thirteen findings exercise the 12-row page size and pagination.
            expect(page.locator("#vio-table-wrap tbody tr")).to_have_count(12)
            page.locator("#vio-next-page").click()
            expect(page.locator("#vio-table-wrap tbody tr")).to_have_count(1)

            # Search should remain usable on the narrow viewport.
            page.fill("#vio-search-input", "Mobile Finding 13")
            expect(page.locator("#vio-table-wrap tbody tr")).to_have_count(1)
            expect(page.locator("#vio-table-wrap tbody")).to_contain_text(
                "Mobile Finding 13"
            )

        # At desktop width, the diagnostic panel must remain beside the table.
        with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
            page = context.new_page()
            configure_routes(page)
            page.goto(f"{url}#violations", wait_until="networkidle")

            table_box = page.locator(
                ".violations-workbench > .panel"
            ).first.bounding_box()
            detail_box = page.locator(
                'aside.panel[aria-label="Violation diagnostic details"]'
            ).bounding_box()

            assert table_box is not None and table_box["width"] > 0
            assert detail_box is not None and detail_box["width"] > 0
            assert detail_box["x"] >= table_box["x"] + table_box["width"] - 1, (
                "Diagnostic Detail should remain beside the table on desktop"
            )

    def test_violation_severity_and_hidden_selection(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        _, url, _ = audit_project
        findings = [
            {"id": level, "rule_name": f"Rule {level}", "severity": level}
            for level in ("error", "warning", "info", "hint")
        ]
        with browser.new_context() as context:
            page = context.new_page()
            page.route("**/api/v1/check", lambda route: route.fulfill(json={"active_violations": findings}))
            page.route("**/api/v1/violations/error", lambda route: route.fulfill(json=findings[0]))
            page.goto(f"{url}#violations")
            details = page.locator("#vio-detail-panel")
            expect(details).to_contain_text("Rule error")
            for level in ("error", "warning", "info", "hint"):
                page.select_option("#vio-sev-filter", level)
                expect(page.locator("#vio-table-wrap tbody tr")).to_have_attribute("data-vid", level)
                expect(details).to_contain_text("Rule error" if level == "error" else "No Violation Selected")
            page.select_option("#vio-sev-filter", "all")
            expect(page.locator("#vio-table-wrap tbody tr")).to_have_count(4)
            expect(page.locator("#vio-table-wrap .row-selected")).to_have_count(0)

    def test_non_git_impact_and_overview(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        _, url, _ = audit_project
        with browser.new_context() as context:
            page = context.new_page()
            page.goto(f"{url}#impact")
            impact = page.locator("#impact-body")
            expect(impact).to_contain_text("All tests (non-Git fallback)")
            expect(impact).not_to_contain_text("100%")
            expect(impact).not_to_contain_text("No Modules Impacted")
            page.goto(f"{url}#overview")
            activity = page.locator("#ov-activity-body")
            expect(activity).to_contain_text("All tests (non-Git fallback)")
            expect(activity).not_to_contain_text("Working Tree Blast Radius")
            expect(activity).not_to_contain_text("0 files")

    def test_git_impact_preserves_module_metrics(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        _, url, _ = audit_project
        with browser.new_context() as context:
            page = context.new_page()
            impact = {
                "is_git": True,
                "all_tests_triggered": False,
                "changed_modules": ["ecommerce.models"],
                "impacted_modules": ["ecommerce.models", "ecommerce.domain"],
            }
            page.route("**/api/v1/test-impact", lambda route: route.fulfill(json=impact))
            page.goto(f"{url}#impact")
            expect(page.locator("#impact-body")).to_contain_text("Workspace Module Impact Ratio")
            expect(page.locator("#impacted-mods-list .btn-imp-mod")).to_have_count(2)
            page.goto(f"{url}#overview")
            expect(page.locator("#ov-activity-body")).to_contain_text("Working Tree Blast Radius")

    def test_remediation_scope_control_visibility_and_project_restore(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify file/contract dropdown visibility across scopes and project restoration."""
        _, url, _ = audit_project
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        console_errors: list[str] = []
        page_errors: list[str] = []
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        try:
            page.goto(f"{url}#remediation", wait_until="networkidle")
            scope_sel = page.locator("#sel-rem-scope")
            file_sel = page.locator("#sel-rem-file")
            contract_sel = page.locator("#sel-rem-contract")

            expect(scope_sel).to_have_value("project")
            expect(file_sel).to_be_hidden()
            expect(contract_sel).to_be_hidden()
            page.wait_for_selector("#rem-suggestions-list .item-list-btn", state="visible")

            page.select_option("#sel-rem-scope", "file")
            expect(file_sel).to_be_visible()
            expect(file_sel).to_have_value("")
            expect(contract_sel).to_be_hidden()

            page.select_option("#sel-rem-scope", "contract")
            expect(contract_sel).to_be_visible()
            expect(contract_sel).to_have_value("")
            expect(file_sel).to_be_hidden()

            page.select_option("#sel-rem-scope", "project")
            expect(file_sel).to_be_hidden()
            expect(contract_sel).to_be_hidden()
            page.wait_for_selector("#rem-suggestions-list .item-list-btn", state="visible")
            assert console_errors == []
            assert page_errors == []
        finally:
            context.close()

    def test_remediation_empty_target_and_late_response_guards(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify empty file/contract targets block filtered fetches and reject late responses."""
        _, url, _ = audit_project
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        console_errors: list[str] = []
        page_errors: list[str] = []
        plan_queries: list[dict[str, list[str]]] = []
        held_routes: list[tuple[str, object]] = []
        hold_next_file = False
        fail_next_contract = False

        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        def handle_plan(route) -> None:  # type: ignore[no-untyped-def]
            nonlocal hold_next_file, fail_next_contract
            qs = parse_qs(urlparse(route.request.url).query)
            plan_queries.append(qs)
            scope = qs.get("scope", [""])[0]
            if scope == "file" and hold_next_file:
                hold_next_file = False
                held_routes.append(("file", route))
                return
            if scope == "contract" and fail_next_contract:
                fail_next_contract = False
                held_routes.append(("contract", route))
                return
            route.continue_()

        page.route("**/api/v1/remediations/plan*", handle_plan)
        try:
            page.goto(f"{url}#remediation", wait_until="networkidle")
            page.wait_for_selector("#rem-suggestions-list .item-list-btn", state="visible")

            # Switching to file scope allows option-cache project fetch, never file= fetch.
            before_file_idx = len(plan_queries)
            page.select_option("#sel-rem-scope", "file")
            page.wait_for_selector("#sel-rem-file option[value='src/ecommerce/domain.py']", state="attached")
            file_entry_queries = plan_queries[before_file_idx:]
            assert all("file" not in q and "contract" not in q for q in file_entry_queries)
            assert all(q.get("scope") == ["project"] for q in file_entry_queries)
            expect(page.locator("#sel-rem-file")).to_have_value("")
            expect(page.locator("#rem-suggestions-list")).to_contain_text("Select a File")
            expect(page.locator("#btn-fix-all")).to_be_disabled()
            expect(page.locator("#btn-apply-single-fix")).to_be_disabled()
            assert page.locator("#rem-diff-container .diff-line").count() == 0

            # Trigger a file plan request, revert to empty target mid-flight, then deliver late response.
            hold_next_file = True
            page.select_option("#sel-rem-file", "src/ecommerce/domain.py")
            while not any(kind == "file" for kind, _ in held_routes):
                page.wait_for_timeout(10)
            page.select_option("#sel-rem-file", "")
            _, held_file_route = held_routes.pop(0)
            held_file_route.continue_()  # type: ignore[attr-defined]
            page.wait_for_timeout(150)

            expect(page.locator("#sel-rem-file")).to_have_value("")
            expect(page.locator("#rem-suggestions-list")).to_contain_text("Select a File")
            expect(page.locator("#btn-fix-all")).to_be_disabled()
            expect(page.locator("#btn-apply-single-fix")).to_be_disabled()

            # Switching to contract scope must not issue contract= query.
            before_contract_idx = len(plan_queries)
            page.select_option("#sel-rem-scope", "contract")
            page.wait_for_selector("#sel-rem-contract option[value='Core Layering']", state="attached")
            contract_entry_queries = plan_queries[before_contract_idx:]
            assert contract_entry_queries == []
            expect(page.locator("#sel-rem-contract")).to_have_value("")
            expect(page.locator("#rem-suggestions-list")).to_contain_text("Select a Contract")
            expect(page.locator("#btn-fix-all")).to_be_disabled()
            expect(page.locator("#btn-apply-single-fix")).to_be_disabled()
            assert console_errors == []

            # Trigger a contract request, revert to empty target mid-flight, then fail it late.
            fail_next_contract = True
            page.select_option("#sel-rem-contract", "Core Layering")
            while not any(kind == "contract" for kind, _ in held_routes):
                page.wait_for_timeout(10)
            page.select_option("#sel-rem-contract", "")
            _, held_contract_route = held_routes.pop(0)
            held_contract_route.fulfill(  # type: ignore[attr-defined]
                status=500,
                content_type="application/json",
                body=json.dumps({"error": {"code": "ERR", "message": "Late failure"}}),
            )
            page.wait_for_timeout(150)

            expect(page.locator("#sel-rem-contract")).to_have_value("")
            expect(page.locator("#rem-suggestions-list")).to_contain_text("Select a Contract")
            expect(page.locator("#rem-suggestions-list")).not_to_contain_text("Late failure")
            expect(page.locator("#btn-fix-all")).to_be_disabled()
            expect(page.locator("#btn-apply-single-fix")).to_be_disabled()
            unexpected_console = [msg for msg in console_errors if "status of 500" not in msg]
            assert unexpected_console == []
            assert page_errors == []
        finally:
            while held_routes:
                _, leftover = held_routes.pop(0)
                leftover.abort()  # type: ignore[attr-defined]
            context.close()

    def test_remediation_filtered_requests_and_stale_switch_guard(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify exact file/contract query parameters, filtered rendering, and stale-switch protection."""
        _, url, _ = audit_project
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        console_errors: list[str] = []
        page_errors: list[str] = []
        plan_queries: list[dict[str, list[str]]] = []
        contracts_calls = 0
        held_file_routes: list[tuple[dict[str, object], object]] = []
        hold_target_file: str | None = None

        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        def make_proposal(fid: str, rule: str, file_path: str) -> dict[str, object]:
            return {
                "proposal_id": f"prop-{fid}",
                "finding_id": fid,
                "rule_name": rule,
                "file_path": file_path,
                "fixability": "automatic",
                "safety": "safe",
                "explanation": f"Fix {rule} in {file_path}",
                "diff": {
                    "added_lines": 1,
                    "removed_lines": 1,
                    "unified_diff": f"--- a/{file_path}\n+++ b/{file_path}\n@@ -1 +1 @@\n-old\n+new\n",
                },
            }

        plans = {
            ("project", None, None): {
                "scope": "project",
                "total_files": 2,
                "eligible_proposals_count": 2,
                "safe_eligible_proposals_count": 2,
                "proposals": [
                    make_proposal("f-domain", "FileDomainRule", "src/ecommerce/domain.py"),
                    make_proposal("f-web", "FileWebRule", "src/ecommerce/web.py"),
                ],
            },
            ("file", "src/ecommerce/domain.py", None): {
                "scope": "file",
                "total_files": 1,
                "eligible_proposals_count": 1,
                "safe_eligible_proposals_count": 1,
                "proposals": [make_proposal("f-domain", "FileDomainRule", "src/ecommerce/domain.py")],
            },
            ("file", "src/ecommerce/web.py", None): {
                "scope": "file",
                "total_files": 1,
                "eligible_proposals_count": 1,
                "safe_eligible_proposals_count": 1,
                "proposals": [make_proposal("f-web", "FileWebRule", "src/ecommerce/web.py")],
            },
            ("contract", None, "Core Layering"): {
                "scope": "contract",
                "total_files": 1,
                "eligible_proposals_count": 1,
                "safe_eligible_proposals_count": 1,
                "proposals": [make_proposal("c-layers", "Core Layering", "src/ecommerce/web.py")],
            },
            ("contract", None, "No Direct External Web"): {
                "scope": "contract",
                "total_files": 1,
                "eligible_proposals_count": 1,
                "safe_eligible_proposals_count": 1,
                "proposals": [
                    make_proposal("c-ext", "No Direct External Web", "src/ecommerce/domain.py")
                ],
            },
        }
        previews = {
            p["finding_id"]: p
            for plan in plans.values()
            for p in plan["proposals"]  # type: ignore[index]
        }

        def handle_plan(route) -> None:  # type: ignore[no-untyped-def]
            nonlocal hold_target_file
            qs = parse_qs(urlparse(route.request.url).query)
            plan_queries.append(qs)
            scope = qs.get("scope", [""])[0]
            file_arg = qs.get("file", [None])[0]
            contract_arg = qs.get("contract", [None])[0]
            payload = plans[(scope, file_arg, contract_arg)]
            if scope == "file" and file_arg == hold_target_file:
                hold_target_file = None
                held_file_routes.append((payload, route))
                return
            route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

        def handle_preview(route) -> None:  # type: ignore[no-untyped-def]
            fid = urlparse(route.request.url).path.rsplit("/", 1)[-1]
            route.fulfill(status=200, content_type="application/json", body=json.dumps(previews[fid]))

        def handle_contracts(route) -> None:  # type: ignore[no-untyped-def]
            nonlocal contracts_calls
            contracts_calls += 1
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "contracts": [
                            {"name": "Core Layering"},
                            {"name": "No Direct External Web"},
                        ]
                    }
                ),
            )

        page.route("**/api/v1/remediations/plan*", handle_plan)
        page.route("**/api/v1/remediations/preview/*", handle_preview)
        page.route("**/api/v1/contracts", handle_contracts)

        try:
            page.goto(f"{url}#remediation", wait_until="networkidle")
            page.wait_for_selector("#rem-suggestions-list .item-list-btn", state="visible")

            # Selecting a file sends exact file query param and renders matching proposal.
            page.select_option("#sel-rem-scope", "file")
            page.wait_for_selector("#sel-rem-file option[value='src/ecommerce/domain.py']", state="attached")
            page.select_option("#sel-rem-file", "src/ecommerce/domain.py")
            expect(page.locator("#rem-suggestions-list")).to_contain_text("FileDomainRule")
            expect(page.locator("#rem-suggestions-list")).not_to_contain_text("FileWebRule")
            assert plan_queries[-1]["scope"] == ["file"]
            assert plan_queries[-1]["file"] == ["src/ecommerce/domain.py"]
            assert "contract" not in plan_queries[-1]

            # Switching rapidly while earlier file response is delayed must not overwrite newer filter.
            hold_target_file = "src/ecommerce/domain.py"
            page.select_option("#sel-rem-file", "src/ecommerce/domain.py")
            while not held_file_routes:
                page.wait_for_timeout(10)
            page.select_option("#sel-rem-file", "src/ecommerce/web.py")
            expect(page.locator("#rem-suggestions-list")).to_contain_text("FileWebRule")
            stale_payload, stale_route = held_file_routes.pop(0)
            stale_route.fulfill(  # type: ignore[attr-defined]
                status=200,
                content_type="application/json",
                body=json.dumps(stale_payload),
            )
            page.wait_for_timeout(150)
            expect(page.locator("#rem-suggestions-list")).to_contain_text("FileWebRule")
            expect(page.locator("#rem-suggestions-list")).not_to_contain_text("FileDomainRule")
            expect(page.locator("#rem-impact-summary")).to_contain_text("FileWebRule")

            # Selecting a contract sends exact contract query param and renders matching proposal.
            page.select_option("#sel-rem-scope", "contract")
            page.wait_for_selector("#sel-rem-contract option[value='Core Layering']", state="attached")
            page.select_option("#sel-rem-contract", "Core Layering")
            expect(page.locator("#rem-suggestions-list")).to_contain_text("Core Layering")
            assert plan_queries[-1]["scope"] == ["contract"]
            assert plan_queries[-1]["contract"] == ["Core Layering"]
            assert "file" not in plan_queries[-1]

            page.select_option("#sel-rem-contract", "No Direct External Web")
            expect(page.locator("#rem-suggestions-list")).to_contain_text("No Direct External Web")
            expect(page.locator("#rem-suggestions-list")).not_to_contain_text("Core Layering")
            project_queries = [q for q in plan_queries if q.get("scope") == ["project"]]
            assert len(project_queries) == 1
            assert contracts_calls == 1
            assert console_errors == []
            assert page_errors == []
        finally:
            while held_file_routes:
                _, leftover = held_file_routes.pop(0)
                leftover.abort()  # type: ignore[attr-defined]
            context.close()

    def test_remediation_zero_proposal_targets_and_project_scope(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify zero-proposal messaging, cleared diff/details, and button state for each scope."""
        _, url, _ = audit_project
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        console_errors: list[str] = []
        page_errors: list[str] = []
        project_calls = 0

        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        initial_proposal = {
            "proposal_id": "prop-initial",
            "finding_id": "f-initial",
            "rule_name": "InitialActiveRule",
            "file_path": "src/ecommerce/domain.py",
            "fixability": "automatic",
            "safety": "safe",
            "explanation": "Initial active rule explanation",
            "diff": {
                "added_lines": 1,
                "removed_lines": 1,
                "unified_diff": "--- a/src/ecommerce/domain.py\n+++ b/src/ecommerce/domain.py\n@@ -1 +1 @@\n-old\n+new\n",
            },
        }
        empty_plan = {
            "total_files": 0,
            "eligible_proposals_count": 0,
            "safe_eligible_proposals_count": 0,
            "proposals": [],
        }

        def handle_plan(route) -> None:  # type: ignore[no-untyped-def]
            nonlocal project_calls
            qs = parse_qs(urlparse(route.request.url).query)
            scope = qs.get("scope", [""])[0]
            if scope == "project":
                project_calls += 1
                if project_calls == 1:
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(
                            {
                                "scope": "project",
                                "total_files": 1,
                                "eligible_proposals_count": 1,
                                "safe_eligible_proposals_count": 1,
                                "proposals": [initial_proposal],
                            }
                        ),
                    )
                    return
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({"scope": "project", **empty_plan}),
                )
                return
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"scope": scope, **empty_plan}),
            )

        page.route("**/api/v1/remediations/plan*", handle_plan)
        page.route(
            "**/api/v1/remediations/preview/*",
            lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(initial_proposal)),
        )
        page.route(
            "**/api/v1/contracts",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"contracts": [{"name": "Core Layering"}]}),
            ),
        )

        try:
            page.goto(f"{url}#remediation", wait_until="networkidle")
            page.wait_for_selector("#rem-suggestions-list .item-list-btn", state="visible")
            assert page.locator("#rem-diff-container .diff-line").count() > 0
            expect(page.locator("#btn-fix-all")).to_be_enabled()
            expect(page.locator("#btn-apply-single-fix")).to_be_enabled()

            # Zero proposals under file scope.
            page.select_option("#sel-rem-scope", "file")
            page.wait_for_selector("#sel-rem-file option[value='src/ecommerce/domain.py']", state="attached")
            page.select_option("#sel-rem-file", "src/ecommerce/domain.py")
            expect(page.locator("#rem-suggestions-list")).to_contain_text("No proposals for this target")
            expect(page.locator("#rem-suggestions-list")).not_to_contain_text("All contracts are clean")
            expect(page.locator("#rem-impact-summary")).not_to_contain_text("InitialActiveRule")
            expect(page.locator("#btn-fix-all")).to_be_disabled()
            expect(page.locator("#btn-apply-single-fix")).to_be_disabled()
            assert page.locator("#rem-diff-container .diff-line").count() == 0

            # Zero proposals under contract scope.
            page.select_option("#sel-rem-scope", "contract")
            page.wait_for_selector("#sel-rem-contract option[value='Core Layering']", state="attached")
            page.select_option("#sel-rem-contract", "Core Layering")
            expect(page.locator("#rem-suggestions-list")).to_contain_text("No proposals for this target")
            expect(page.locator("#rem-suggestions-list")).not_to_contain_text("All contracts are clean")
            expect(page.locator("#rem-impact-summary")).not_to_contain_text("InitialActiveRule")
            expect(page.locator("#btn-fix-all")).to_be_disabled()
            expect(page.locator("#btn-apply-single-fix")).to_be_disabled()
            assert page.locator("#rem-diff-container .diff-line").count() == 0

            # Project scope retains original zero-proposal copy after cache invalidation / fresh check.
            page.click("#chk-rem-include-stale")
            page.select_option("#sel-rem-scope", "project")
            expect(page.locator("#rem-suggestions-list")).to_contain_text("Zero Active Proposals")
            expect(page.locator("#rem-suggestions-list")).to_contain_text("All contracts are clean")
            assert console_errors == []
            assert page_errors == []
        finally:
            context.close()

    def test_remediation_filters_responsive_at_320px(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify file and contract filter controls remain usable without overflow at 320px."""
        _, url, _ = audit_project
        context = browser.new_context(viewport={"width": 320, "height": 568})
        page = context.new_page()
        console_errors: list[str] = []
        page_errors: list[str] = []
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        def assert_fits_without_overlap(control_selector: str) -> None:
            metrics = page.evaluate(
                """(sel) => {
                    const scopeBox = document.getElementById('sel-rem-scope').getBoundingClientRect();
                    const ctrlBox = document.querySelector(sel).getBoundingClientRect();
                    const overlapX = Math.min(scopeBox.right, ctrlBox.right) - Math.max(scopeBox.left, ctrlBox.left);
                    const overlapY = Math.min(scopeBox.bottom, ctrlBox.bottom) - Math.max(scopeBox.top, ctrlBox.top);
                    return {
                        docScrollWidth: document.documentElement.scrollWidth,
                        bodyScrollWidth: document.body.scrollWidth,
                        innerWidth: window.innerWidth,
                        scopeBox: { x: scopeBox.x, right: scopeBox.right, y: scopeBox.y, bottom: scopeBox.bottom, width: scopeBox.width, height: scopeBox.height },
                        ctrlBox: { x: ctrlBox.x, right: ctrlBox.right, y: ctrlBox.y, bottom: ctrlBox.bottom, width: ctrlBox.width, height: ctrlBox.height },
                        overlaps: overlapX > 1 && overlapY > 1,
                    };
                }""",
                control_selector,
            )
            assert metrics["docScrollWidth"] <= metrics["innerWidth"] + 1, f"Doc overflow: {metrics}"
            assert metrics["bodyScrollWidth"] <= metrics["innerWidth"] + 1, f"Body overflow: {metrics}"
            assert metrics["ctrlBox"]["width"] > 0 and metrics["ctrlBox"]["height"] > 0
            assert metrics["ctrlBox"]["x"] >= 0 and metrics["ctrlBox"]["right"] <= metrics["innerWidth"] + 1
            assert not metrics["overlaps"], f"Filter overlaps scope selector at 320px: {metrics}"

        try:
            page.goto(f"{url}#remediation", wait_until="networkidle")
            page.wait_for_selector("#sel-rem-scope", state="visible")

            page.select_option("#sel-rem-scope", "file")
            page.wait_for_selector("#sel-rem-file option[value='src/ecommerce/domain.py']", state="attached")
            expect(page.locator("#sel-rem-file")).to_be_visible()
            expect(page.locator("#sel-rem-file")).to_be_enabled()
            assert_fits_without_overlap("#sel-rem-file")
            page.select_option("#sel-rem-file", "src/ecommerce/domain.py")
            expect(page.locator("#sel-rem-file")).to_have_value("src/ecommerce/domain.py")

            page.select_option("#sel-rem-scope", "contract")
            page.wait_for_selector("#sel-rem-contract option[value='Core Layering']", state="attached")
            expect(page.locator("#sel-rem-contract")).to_be_visible()
            expect(page.locator("#sel-rem-contract")).to_be_enabled()
            assert_fits_without_overlap("#sel-rem-contract")
            page.select_option("#sel-rem-contract", "Core Layering")
            expect(page.locator("#sel-rem-contract")).to_have_value("Core Layering")

            assert console_errors == []
            assert page_errors == []
        finally:
            context.close()

    def test_remediation_apply_all_forwards_active_scope_filter(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify Apply All Safe forwards active file/contract filters to POST /api/v1/remediations/apply."""
        _, url, _ = audit_project
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        console_errors: list[str] = []
        page_errors: list[str] = []
        apply_payloads: list[dict[str, object]] = []

        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        def make_proposal(fid: str, rule: str, file_path: str) -> dict[str, object]:
            return {
                "proposal_id": f"prop-{fid}",
                "finding_id": fid,
                "rule_name": rule,
                "file_path": file_path,
                "fixability": "automatic",
                "safety": "safe",
                "explanation": f"Fix {rule}",
                "diff": {
                    "added_lines": 1,
                    "removed_lines": 1,
                    "unified_diff": f"--- a/{file_path}\n+++ b/{file_path}\n@@ -1 +1 @@\n-old\n+new\n",
                },
            }

        plans = {
            ("project", None, None): {
                "scope": "project",
                "total_files": 2,
                "eligible_proposals_count": 2,
                "safe_eligible_proposals_count": 2,
                "proposals": [
                    make_proposal("f-domain", "FileDomainRule", "src/ecommerce/domain.py"),
                    make_proposal("f-web", "FileWebRule", "src/ecommerce/web.py"),
                ],
            },
            ("file", "src/ecommerce/domain.py", None): {
                "scope": "file",
                "total_files": 1,
                "eligible_proposals_count": 1,
                "safe_eligible_proposals_count": 1,
                "proposals": [make_proposal("f-domain", "FileDomainRule", "src/ecommerce/domain.py")],
            },
            ("contract", None, "Core Layering"): {
                "scope": "contract",
                "total_files": 1,
                "eligible_proposals_count": 1,
                "safe_eligible_proposals_count": 1,
                "proposals": [make_proposal("c-layers", "Core Layering", "src/ecommerce/web.py")],
            },
        }
        previews = {
            p["finding_id"]: p
            for plan in plans.values()
            for p in plan["proposals"]  # type: ignore[index]
        }

        def handle_plan(route) -> None:  # type: ignore[no-untyped-def]
            qs = parse_qs(urlparse(route.request.url).query)
            scope = qs.get("scope", [""])[0]
            file_arg = qs.get("file", [None])[0]
            contract_arg = qs.get("contract", [None])[0]
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(plans[(scope, file_arg, contract_arg)]),
            )

        def handle_apply(route) -> None:  # type: ignore[no-untyped-def]
            apply_payloads.append(json.loads(route.request.post_data or "{}"))
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "status": "applied",
                        "transaction": {"tx_id": "tx-test"},
                        "verification": {"passed": True, "message": "ok"},
                    }
                ),
            )

        page.route("**/api/v1/remediations/plan*", handle_plan)
        page.route(
            "**/api/v1/remediations/preview/*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(previews[urlparse(route.request.url).path.rsplit("/", 1)[-1]]),
            ),
        )
        page.route("**/api/v1/remediations/apply", handle_apply)
        page.route(
            "**/api/v1/contracts",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"contracts": [{"name": "Core Layering"}]}),
            ),
        )

        try:
            page.goto(f"{url}#remediation", wait_until="networkidle")
            page.wait_for_selector("#rem-suggestions-list .item-list-btn", state="visible")

            page.select_option("#sel-rem-scope", "file")
            page.wait_for_selector("#sel-rem-file option[value='src/ecommerce/domain.py']", state="attached")
            page.select_option("#sel-rem-file", "src/ecommerce/domain.py")
            expect(page.locator("#rem-suggestions-list")).to_contain_text("FileDomainRule")
            expect(page.locator("#btn-fix-all")).to_be_enabled()
            page.click("#btn-fix-all")
            with page.expect_response("**/api/v1/remediations/apply") as file_apply_resp:
                page.click("#confirm-modal-accept")
            assert file_apply_resp.value.status == 200
            expect(page.locator("#toast-region .toast")).to_have_count(1)
            expect(page.locator("#toast-region")).to_contain_text("Batch fix applied")
            expect(page.locator("#rem-suggestions-list")).to_contain_text("FileDomainRule")
            assert apply_payloads[-1]["scope"] == "file"
            assert apply_payloads[-1]["file"] == "src/ecommerce/domain.py"
            assert "contract" not in apply_payloads[-1]

            with page.expect_response("**/api/v1/contracts") as contracts_resp:
                page.select_option("#sel-rem-scope", "contract")
            assert contracts_resp.value.status == 200
            page.wait_for_selector("#sel-rem-contract option[value='Core Layering']", state="attached")
            page.select_option("#sel-rem-contract", "Core Layering")
            expect(page.locator("#rem-suggestions-list")).to_contain_text("Core Layering")
            expect(page.locator("#btn-fix-all")).to_be_enabled()
            page.click("#btn-fix-all")
            with page.expect_response("**/api/v1/remediations/apply") as contract_apply_resp:
                page.click("#confirm-modal-accept")
            assert contract_apply_resp.value.status == 200
            expect(page.locator("#toast-region .toast")).to_have_count(2)
            expect(page.locator("#rem-suggestions-list")).to_contain_text("Core Layering")
            assert apply_payloads[-1]["scope"] == "contract"
            assert apply_payloads[-1]["contract"] == "Core Layering"
            assert "file" not in apply_payloads[-1]

            assert console_errors == []
            assert page_errors == []
        finally:
            context.close()

    def test_contract_builder_ownership_colons_and_field_clearing(
        self, tmp_path: Path, browser: Browser
    ) -> None:
        """Verify #253: colon-containing ownership_map, cleared optional/plugin fields, and legacy alias removal."""
        import sys

        if sys.version_info >= (3, 11):
            import tomllib
        else:
            import tomli as tomllib

        pkg = tmp_path / "demo_pkg"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "a.py").write_text("VALUE = 1\n", encoding="utf-8")
        (pkg / "b.py").write_text("VALUE = 2\n", encoding="utf-8")
        cfg_file = tmp_path / "buttress.toml"
        cfg_file.write_text(
            """source_roots = ["."]
project_packages = ["demo_pkg"]

[[contracts]]
name = "NamingRule"
type = "custom"
capability = "naming_convention"
module_pattern = "demo_pkg.*"
required_prefix = "svc_"
required_suffix = "_api"
regex_pattern = "^svc_.*_api$"

[[contracts]]
name = "LegacyForbidden"
type = "custom"
capability = "forbidden_dependencies"
source_pattern = "demo_pkg.a"
forbidden_pattern = "demo_pkg.b"

[[contracts]]
name = "LegacyAllowed"
type = "custom"
capability = "allowed_dependencies"
source_pattern = "demo_pkg.a"
allowed_targets = ["demo_pkg.b"]

[[contracts]]
name = "LegacyMaxDep"
type = "custom"
capability = "max_dependency_limit"
module_patterns = ["demo_pkg.*"]
metric = "efferent"
max_count = 5
""",
            encoding="utf-8",
        )

        project = Project.open(tmp_path)
        server = ButtressServer(project, host="127.0.0.1", port=0)
        url = server.start_background()
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        console_errors: list[str] = []
        page_errors: list[str] = []
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        def contracts_by_name() -> dict[str, dict[str, object]]:
            raw = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
            return {c["name"]: c for c in raw.get("contracts", [])}

        try:
            page.goto(f"{url}#contracts", wait_until="networkidle")

            # 1. ownership_map values containing colons round-trip intact across reload and re-edit
            page.click("#btn-toggle-new-contract")
            page.wait_for_selector("#new-contract-panel", state="visible")
            page.fill("#contract-name", "OwnershipColons")
            page.select_option("#contract-type", "custom")
            page.select_option("#rule-custom-capability", "module_ownership")
            page.fill("#custom-ownership-map", "demo_pkg.a*: team:payments:core\n: ignored_empty_key")
            with page.expect_response("**/api/v1/contracts") as create_resp:
                page.click("#create-contract-form button[type='submit']")
            assert create_resp.value.status in (200, 201)
            expect(page.locator("#new-contract-panel")).to_be_hidden()
            assert contracts_by_name()["OwnershipColons"]["ownership_map"] == {
                "demo_pkg.a*": "team:payments:core"
            }

            page.reload(wait_until="networkidle")
            page.locator(".btn-edit-c[data-name='OwnershipColons']").click()
            expect(page.locator("#custom-ownership-map")).to_have_value("demo_pkg.a*: team:payments:core")
            with page.expect_response("**/api/v1/contracts/OwnershipColons") as resave_resp:
                page.click("#create-contract-form button[type='submit']")
            assert resave_resp.value.status == 200
            assert contracts_by_name()["OwnershipColons"]["ownership_map"] == {
                "demo_pkg.a*": "team:payments:core"
            }

            # 2. Clearing optional naming_convention fields deletes them from TOML
            page.locator(".btn-edit-c[data-name='NamingRule']").click()
            page.fill("#custom-prefix", "")
            page.fill("#custom-regex", "")
            with page.expect_response("**/api/v1/contracts/NamingRule") as naming_resp:
                page.click("#create-contract-form button[type='submit']")
            assert naming_resp.value.status == 200
            saved_naming = contracts_by_name()["NamingRule"]
            assert "required_prefix" not in saved_naming
            assert "regex_pattern" not in saved_naming
            assert saved_naming["required_suffix"] == "_api"

            # 3. Editing legacy alias contracts removes superseded keys instead of duplicating them
            for cname, expected_present, expected_absent in (
                ("LegacyForbidden", ("source_modules", "forbidden_modules"), ("source_pattern", "forbidden_pattern")),
                ("LegacyAllowed", ("source_modules", "allowed_targets"), ("source_pattern",)),
                ("LegacyMaxDep", ("module_pattern",), ("module_patterns",)),
            ):
                page.locator(f".btn-edit-c[data-name='{cname}']").click()
                with page.expect_response(f"**/api/v1/contracts/{cname}") as leg_resp:
                    page.click("#create-contract-form button[type='submit']")
                assert leg_resp.value.status == 200
                saved = contracts_by_name()[cname]
                for key in expected_present:
                    assert key in saved, f"Expected {key} in {cname}: {saved}"
                for key in expected_absent:
                    assert key not in saved, f"Legacy key {key} should be removed from {cname}: {saved}"

            # 4. Clearing an optional generic plugin contract field removes it from the PUT payload
            plugin_put_payloads: list[dict[str, object]] = []
            page.route(
                "**/api/v1/contracts/types",
                lambda route: route.fulfill(
                    status=200,
                    json={
                        "types": [
                            {
                                "contract_type": "mock_plugin",
                                "class_name": "MockPlugin",
                                "description": "Mock plugin contract",
                                "is_builtin": False,
                                "required_fields": ["target"],
                                "optional_fields": ["note"],
                            }
                        ]
                    },
                ),
            )
            page.route(
                "**/api/v1/contracts",
                lambda route: route.fulfill(
                    status=200,
                    json={
                        "config_file": "buttress.toml",
                        "contracts": [
                            {
                                "name": "MockPluginRule",
                                "type": "mock_plugin",
                                "severity": "error",
                                "target": "demo_pkg",
                                "note": "remove me",
                            }
                        ],
                    },
                )
                if route.request.method == "GET"
                else route.continue_(),
            )
            page.route(
                "**/api/v1/contracts/MockPluginRule",
                lambda route: (
                    plugin_put_payloads.append(json.loads(route.request.post_data or "{}")),
                    route.fulfill(status=200, json={"status": "updated"}),
                )[1],
            )
            page.reload(wait_until="networkidle")
            page.locator(".btn-edit-c[data-name='MockPluginRule']").click()
            note_input = page.locator(".custom-field-input[data-field='note']")
            expect(note_input).to_have_value("remove me")
            note_input.fill("")
            with page.expect_response("**/api/v1/contracts/MockPluginRule") as plugin_resp:
                page.click("#create-contract-form button[type='submit']")
            assert plugin_resp.value.status == 200
            assert len(plugin_put_payloads) == 1
            assert plugin_put_payloads[0]["target"] == "demo_pkg"
            assert "note" not in plugin_put_payloads[0]

            assert console_errors == []
            assert page_errors == []
        finally:
            context.close()
            server.stop()

    def test_web_ui_polish_fixes_issue_266(
        self, audit_project: tuple[ButtressServer, str, Path], browser: Browser
    ) -> None:
        """Verify #266: Help tab bar wraps at 390px, Violations preserves rule filter, Undo reflects failed verification, and dynamic labels."""
        _, url, _ = audit_project

        # 1. Help .tab-bar wraps within 390px viewport with no clipping or horizontal overflow
        mobile_ctx = browser.new_context(viewport={"width": 390, "height": 844})
        mobile_page = mobile_ctx.new_page()
        try:
            mobile_page.goto(f"{url}#settings", wait_until="networkidle")
            mobile_page.locator("[data-set-tab='help']").click()
            mobile_page.wait_for_selector("#settings-panel-host .tab-bar", state="visible")
            metrics = mobile_page.evaluate(
                """() => {
                    const bar = document.querySelector('#settings-panel-host .tab-bar');
                    const rect = bar.getBoundingClientRect();
                    return {
                        right: rect.right,
                        innerWidth: window.innerWidth,
                        scrollWidth: document.documentElement.scrollWidth,
                        flexWrap: getComputedStyle(bar).flexWrap,
                    };
                }"""
            )
            assert metrics["flexWrap"] == "wrap"
            assert metrics["right"] <= metrics["innerWidth"] + 1, f"Help tab-bar clipped: {metrics}"
            assert metrics["scrollWidth"] <= metrics["innerWidth"] + 1, f"Horizontal overflow: {metrics}"
        finally:
            mobile_ctx.close()

        # 2. Violations preserves selected rule filter across Re-run Check
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        console_errors: list[str] = []
        page_errors: list[str] = []
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        try:
            page.goto(f"{url}#violations", wait_until="networkidle")
            rule_select = page.locator("#vio-rule-filter")
            rule_select.wait_for(state="visible")
            options = [
                opt
                for opt in rule_select.locator("option").evaluate_all("els => els.map(e => e.value)")
                if opt and opt != "all"
            ]
            assert options, "Expected at least one violation rule option"
            chosen_rule = options[0]
            rule_select.select_option(chosen_rule)
            with page.expect_response("**/api/v1/check*") as check_resp:
                page.click("#vio-rerun-btn")
            assert check_resp.value.status == 200
            expect(rule_select).to_have_value(chosen_rule)

            # 3. Undo toast uses err variant when verification fails or is missing
            page.route(
                "**/api/v1/remediations/history",
                lambda route: route.fulfill(
                    status=200,
                    json={
                        "transactions": [
                            {
                                "tx_id": "tx-undo-fail",
                                "timestamp": "2026-12-31T00:00:00Z",
                                "applied_files": ["src/ecommerce/domain.py"],
                                "status": "applied",
                                "proposal_count": 1,
                            }
                        ]
                    },
                ),
            )
            page.route(
                "**/api/v1/remediations/undo",
                lambda route: route.fulfill(
                    status=200,
                    json={
                        "status": "rolled_back",
                        "transaction": {"tx_id": "tx-undo-fail"},
                        "verification": {"passed": False, "message": "Violation still present after undo."},
                    },
                ),
            )
            page.goto(f"{url}#remediation", wait_until="networkidle")
            page.click("[data-rem-mode='history']")
            page.wait_for_selector(".btn-undo-tx", state="visible")
            page.locator(".btn-undo-tx").first.click()
            page.wait_for_selector("#confirm-modal-accept", state="visible")
            with page.expect_response("**/api/v1/remediations/undo") as undo_resp:
                page.click("#confirm-modal-accept")
            assert undo_resp.value.status == 200
            toast = page.locator("#toast-region .toast").last
            toast.wait_for(state="visible")
            assert "err" in (toast.get_attribute("class") or "").split()
            assert "pass" not in (toast.get_attribute("class") or "").split()
            assert "verification failed" in toast.inner_text().lower()

            # 4. Dynamic config_file in Remediation Sync and baseline_file in Baselines
            page.click("[data-rem-mode='sync']")
            expect(page.locator("#rem-sync-title")).to_contain_text("buttress.toml")

            page.goto(f"{url}#baselines", wait_until="networkidle")
            expect(page.locator("#baseline-page-subtitle")).to_contain_text("buttress.baseline.json")
            page.click("#btn-snapshot-baseline")
            expect(page.locator("#confirm-modal-backdrop")).to_contain_text("buttress.baseline.json")
            page.keyboard.press("Escape")

            assert console_errors == []
            assert page_errors == []
        finally:
            ctx.close()


class TestStaleAsyncResponsesIssue320:
    """Regression tests for #320: late responses must never overwrite newer UI state."""

    ERROR_BODY = {"error": {"code": "ERR", "message": "Late failure"}}

    @pytest.fixture
    def page(self, browser: Browser) -> Generator[Page, None, None]:
        """Fresh page per test that also fails on uncaught JavaScript errors."""
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page_errors: list[str] = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        yield page
        context.close()
        assert page_errors == []

    @staticmethod
    def _hold(page: Page, pattern: str, method: str = "GET") -> list[Route]:
        """Intercept matching requests and keep them pending until the test resolves them."""
        held: list[Route] = []

        def handler(route: Route) -> None:
            if route.request.method == method:
                held.append(route)
            else:
                route.fallback()

        page.route(pattern, handler)
        return held

    @staticmethod
    def _wait_held(page: Page, held: list[Route], count: int) -> None:
        for _ in range(500):
            if len(held) >= count:
                return
            page.wait_for_timeout(10)
        pytest.fail(f"Expected {count} held request(s), got {len(held)}")

    @staticmethod
    def _deliver(page: Page, route: Route, payload: object, status: int = 200) -> None:
        """Resolve a held request and let the page process the response."""
        with page.expect_response(lambda res: res.request == route.request):
            route.fulfill(status=status, json=payload)
        page.wait_for_timeout(150)

    @pytest.mark.parametrize("status", [200, 500])
    @pytest.mark.parametrize(
        ("tab", "endpoint"), [("help", "**/api/v1/help/cli"), ("about", "**/api/v1/about")]
    )
    def test_settings_late_tab_response_keeps_active_tab(
        self,
        audit_project: tuple[ButtressServer, str, Path],
        page: Page,
        tab: str,
        endpoint: str,
        status: int,
    ) -> None:
        _, url, _ = audit_project
        page.goto(f"{url}#settings", wait_until="networkidle")
        held = self._hold(page, endpoint)
        page.click(f"[data-set-tab='{tab}']")
        self._wait_held(page, held, 1)
        page.click("[data-set-tab='analysis']")
        expect(page.locator("#set-strict")).to_be_visible()

        self._deliver(page, held[0], {} if status == 200 else self.ERROR_BODY, status)

        expect(page.locator("#set-strict")).to_be_visible()
        expect(page.locator("#settings-panel-host")).not_to_contain_text("Late failure")

    def test_settings_failed_save_is_ignored_after_leaving_view(
        self, audit_project: tuple[ButtressServer, str, Path], page: Page
    ) -> None:
        _, url, _ = audit_project
        page.goto(f"{url}#settings", wait_until="networkidle")
        held = self._hold(page, "**/api/v1/settings", method="PUT")
        page.fill("#set-cache-dir", "custom-cache")
        page.click("#btn-settings-save")
        self._wait_held(page, held, 1)
        page.click(".nav-item[data-view='reports']")
        expect(page.locator("#view-reports")).to_be_visible()

        self._deliver(page, held[0], self.ERROR_BODY, 400)

        # Immediate check: a retrying expect() would pass once the toast auto-dismissed.
        assert page.locator("#toast-region .toast").count() == 0

    @pytest.mark.parametrize("status", [200, 500])
    def test_baselines_older_load_does_not_overwrite_newer_load(
        self, audit_project: tuple[ButtressServer, str, Path], page: Page, status: int
    ) -> None:
        _, url, _ = audit_project

        def diff(rule: str) -> dict[str, object]:
            return {
                "has_drift": True,
                "new_violations_count": 1,
                "new_violations": [{"rule_name": rule, "source": "app.a", "target": "app.b"}],
                "resolved_entries": [],
            }

        held = self._hold(page, "**/api/v1/baseline/diff")
        page.route(
            "**/api/v1/baseline",
            lambda route: route.fulfill(json={"exists": True, "count": 1, "entries": []}),
        )
        page.goto(f"{url}#baselines")
        self._wait_held(page, held, 1)
        page.click("#btn-snapshot-baseline")
        page.click("#confirm-modal-accept")
        self._wait_held(page, held, 2)

        self._deliver(page, held[1], diff("NewerRule"))
        expect(page.locator("#baseline-tab-content")).to_contain_text("NewerRule")
        self._deliver(
            page, held[0], diff("OlderRule") if status == 200 else self.ERROR_BODY, status
        )

        # Re-filtering re-renders from view state, so this also proves the state was not replaced.
        page.fill("#baseline-search", "rule")
        expect(page.locator("#baseline-tab-content")).to_contain_text("NewerRule")
        expect(page.locator("#baseline-tab-content")).not_to_contain_text("OlderRule")
        expect(page.locator("#baseline-kpi-region")).not_to_contain_text("Late failure")

    @pytest.mark.parametrize(
        ("query", "expected_rule"),
        [
            ("app.db", "NewRule"),
            ("bypasses facade", "NewRule"),
            ("app.legacy", "ResolvedRule"),
        ],
    )
    def test_baselines_drift_filter_matches_target_and_message(
        self,
        audit_project: tuple[ButtressServer, str, Path],
        page: Page,
        query: str,
        expected_rule: str,
    ) -> None:
        _, url, _ = audit_project
        page.route(
            "**/api/v1/baseline/diff",
            lambda route: route.fulfill(
                json={
                    "new_violations": [
                        {
                            "rule_name": "NewRule",
                            "source": "app.web",
                            "target": "app.db",
                            "message": "Import bypasses facade",
                        }
                    ],
                    "resolved_entries": [
                        {
                            "rule_name": "ResolvedRule",
                            "source_module": "app.jobs",
                            "target_module": "app.legacy",
                        }
                    ],
                }
            ),
        )
        page.goto(f"{url}#baselines", wait_until="networkidle")
        rows = page.locator("#baseline-tab-content tbody tr")
        expect(rows).to_have_count(2)

        page.fill("#baseline-search", query)

        expect(rows).to_have_count(1)
        expect(rows).to_contain_text(expected_rule)

    @pytest.mark.parametrize("status", [200, 500])
    def test_contract_audit_older_response_does_not_overwrite_newer(
        self, audit_project: tuple[ButtressServer, str, Path], page: Page, status: int
    ) -> None:
        _, url, _ = audit_project
        page.goto(f"{url}#contracts", wait_until="networkidle")
        held = self._hold(page, "**/api/v1/contracts/audit")
        page.click("#btn-audit-contracts")
        page.click("#btn-audit-contracts")
        self._wait_held(page, held, 2)
        panel = page.locator("#contracts-audit-panel")

        self._deliver(page, held[1], {"healthy": True, "total_contracts": 22})
        expect(panel).to_contain_text("22 active")
        older = {"healthy": True, "total_contracts": 11} if status == 200 else self.ERROR_BODY
        self._deliver(page, held[0], older, status)

        expect(panel).to_contain_text("22 active")

    def test_global_search_older_failure_keeps_newer_results(
        self, audit_project: tuple[ButtressServer, str, Path], page: Page
    ) -> None:
        _, url, _ = audit_project
        page.goto(f"{url}#settings", wait_until="networkidle")
        held = self._hold(page, "**/api/v1/contracts")
        page.fill("#global-search-input", "core")
        self._wait_held(page, held, 1)
        page.fill("#global-search-input", "core layering")
        self._wait_held(page, held, 2)
        dropdown = page.locator("#global-search-results")

        self._deliver(
            page, held[1], {"contracts": [{"name": "Core Layering", "type": "layers"}]}
        )
        expect(dropdown).to_contain_text("Core Layering")
        self._deliver(page, held[0], self.ERROR_BODY, 500)

        expect(dropdown).to_be_visible()

    @pytest.mark.parametrize("start_view", ["reports", "contracts"])
    def test_global_search_contract_opens_filtered_contracts_view_once(
        self, audit_project: tuple[ButtressServer, str, Path], page: Page, start_view: str
    ) -> None:
        _, url, _ = audit_project
        page.goto(f"{url}#{start_view}", wait_until="networkidle")
        page.fill("#global-search-input", "core layering")
        page.click("#global-search-results [data-action='contract']")

        rows = page.locator("#contracts-list tbody tr")
        expect(page.locator("#contract-search-input")).to_have_value("Core Layering")
        expect(rows).to_have_count(1)
        expect(rows).to_contain_text("Core Layering")

        # The selection applies to that navigation only, not to later visits.
        page.click(".nav-item[data-view='reports']")
        expect(page.locator("#view-reports")).to_be_visible()
        page.click(".nav-item[data-view='contracts']")
        expect(page.locator("#contracts-list")).to_contain_text("No Direct External Web")
        expect(page.locator("#contract-search-input")).to_have_value("")

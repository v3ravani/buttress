# Security Model and Hardening Controls

Buttress is designed as an offline-first local governance tool. It operates exclusively on local source trees without transmitting source code or telemetry over the network, and exposes an optional loopback-only web interface (`buttress show`). This document specifies every security boundary enforced in code and verified in `tests/unit/test_security_hardening.py` and `tests/unit/test_server.py`.

## 1. Local HTTP Server Threat Model (`buttress show`)

When launching the Web UI (`src/buttress/server/server.py`, `security.py`, `router.py`), untrusted browser tabs on the developer's machine must be prevented from interacting with the local API or rebinding hostnames.

| Defense Layer | Implementation | Attack Vector Mitigated |
| --- | --- | --- |
| Loopback Bind Enforcement | `is_loopback_host()` restricts `--host` to `127.0.0.1`, `localhost`, or `::1`. Non-loopback hosts raise `SecurityTraversalError`. | Remote network exposure of workspace inspection or TOML write endpoints. |
| HTTP `Host` Validation | `validate_host(host_header, port)` strictly parses `Host` as an authority (`host` or `host:port`, including bracketed IPv6), rejecting userinfo (`@`), paths, queries, fragments, parameters, whitespace/control characters, invalid hostnames/IPs, non-loopback authorities, and invalid or mismatched ports with HTTP `403`. | DNS rebinding and raw HTTP authority-parser bypasses attempting to proxy commands through malformed or non-loopback `Host` headers. |
| CSRF `Origin` Validation | `validate_origin(origin, configured_host, port)` accepts only HTTP Origins matching the configured loopback hostname and effective bound port. When Origin is absent, a supplied Referer is checked against the same authority; requests with neither remain allowed under the existing policy. Rejected authorities receive HTTP `403`. | Cross-site request forgery from third-party websites firing POST/PUT/DELETE requests to localhost. |
| Strict `OPTIONS` CORS | The request handler validates Origin before dispatch, and `Router.dispatch` reflects only the explicitly validated Origin with `Vary: Origin`; it never emits `Access-Control-Allow-Origin: *` or reflects an unvalidated header. | Arbitrary browser cross-origin reads against local project endpoints. |
| Content Security Policy & Headers | Sets `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Referrer-Policy: no-referrer`. | Script injection (XSS), clickjacking, MIME sniffing, and referrer leakage. |
| Request Body Size Bound | Enforces `10 MB` payload limit (`413 PAYLOAD_TOO_LARGE`) and rejects invalid `Content-Length` (`400`). | Memory exhaustion denial-of-service against the local server. |
| Concurrency Locking | `ButtressThreadingServer.api_lock` (`RLock`) serializes API dispatch against project state and TOML mutations. | Race conditions across concurrent UI requests corrupting `buttress.toml`. |

## 2. Filesystem Sandboxing & Path Traversal Prevention

All filesystem inputs originating from HTTP queries, manifest lookups, or persisted remediation records are confined strictly inside their expected directory boundary:

- **Static UI Assets (`_serve_static_file`):** Rejects null bytes (`400`), decodes URL segments, and calls `target_file.relative_to(static_dir.resolve())`, returning HTTP `403 FORBIDDEN` on `../` traversal attempts.
- **Configured Baselines (`resolve_configured_baseline_path`):** Resolves configured baseline destinations against the canonical project root, follows symlinks, and rejects paths that resolve outside the project. CLI, SDK, and Web API baseline reads/writes use this shared resolver; explicit CLI `baseline create --output` destinations remain caller-supplied paths.
- **External Dependency Manifests (`Project.check_external_dependencies`):** Validates custom `manifest_path` parameters against `project.root` using `Path.relative_to()`. Traversal outside the repository raises `SecurityTraversalError` (HTTP `403` on `/api/v1/dependencies/external?manifest=...`).
- **Remediation Targets & Backups (`TransactionManager` & `BaseRemediationRule`):** `BaseRemediationRule._get_file_and_source` checks `full_path.relative_to(root)` before reading source code during analysis, and `TransactionManager._resolve_safe_path()` validates every edited source path and transaction `backup_path` before writing or restoring. Even if `.buttress/remediation_history.json` is tampered with, rollback rejects outside `backup_path` targets with `SecurityTraversalError`.
- **Documentation Allowlist & Package-Root Isolation (`read_local_doc`, `get_about_metadata`):** Only reads files listed explicitly in `DOC_CATALOG` inside `src/buttress/server/api/metadata.py` when `_find_package_root()` verifies an authentic Buttress source checkout (`[project].name == "buttress"` owning the imported package). Wheel/virtual-environment installs (`site-packages`/`dist-packages`) never walk upward into an enclosing target repository's `pyproject.toml`, `.git`, or `docs/` directory.

## 3. Subprocess, TOML & Plugin Boundaries

### Git Subprocess Safety (`GitAdapter`)
- Invokes `git` using explicit argument lists (`subprocess.run([git_binary, ...], shell=False)`), eliminating shell metacharacter injection.
- Validates `base_ref` and `head_ref` via `_validate_git_ref`, rejecting empty strings, null bytes, and flag-prefixed refs starting with `-` (preventing flag injection such as `--output=...` or `-c ...`).

### Configuration Editing (`PUT /api/v1/settings`)
- Restricts writable keys to an explicit allowlist (`_EDITABLE_SETTING_KEYS`), rejects environment-overridden keys (`BUTTRESS_*`) rather than letting silent overrides mislead users, validates types and directory paths via `validate_configuration_semantics`, refuses adding or executing repository-defined `plugins` unless the server started with explicit plugin trust enabled (`--allow-plugins` or `BUTTRESS_TRUST_PLUGINS=1`), and patches TOML through atomic temp-file writes.

### Plugin Execution Trust Model
- Plugins configured in `buttress.toml` or `pyproject.toml` (`plugins = [...]`) run arbitrary Python code inside the developer's Python interpreter and are **disabled by default**.
- Loading repository-defined plugins requires explicit opt-in via `--allow-plugins` on the CLI, `BUTTRESS_TRUST_PLUGINS=1` in the environment, or `allow_plugins=True` in the Python SDK (`Project.open()`, `check_project()`, `scan_project()`, `load_config()`, `validate_configuration_semantics()`). Passing `allow_plugins=False` explicitly overrides the environment variable.
- Without opt-in, `Project.open()`, `validate_configuration_semantics()`, `PUT /api/v1/settings`, and CLI commands (`check`, `config validate`, `baseline`, `contracts audit`, `show`, `fix`) refuse to execute configured plugins with `ConfigurationError` (`CFG_PLUGINS_UNTRUSTED`); `buttress contracts list` skips repository plugins with a warning and lists built-in contracts only.
- Installed Python entry-point plugins (`buttress.contracts`, `buttress.remediations`) remain part of the trusted Python environment. Only enable `--allow-plugins` or `BUTTRESS_TRUST_PLUGINS=1` for repositories whose plugin code you have reviewed.

## 4. Reporting Vulnerabilities

If you discover a security bug or bypass, contact the maintainer directly at `ravaniviraj@gmail.com` (`https://github.com/v3ravani`) with reproduction details before public disclosure.

# Buttress Documentation

Welcome to the Buttress documentation. All technical guides are organized below by topic.

## Getting Started

- [Setup and Installation Guide](setup.md) — Installing Buttress, setting up development environments with `uv` or `pip`, and starting the Web UI.
- [System Requirements and Environment Constraints](requirements.md) — Supported Python versions, dependencies, optional extras, and platform notes.
- [CLI Command Reference](cli.md) — Commands, flags, configuration discovery, and exit codes.
- [Public Python SDK and REST API Reference](api-reference.md) — `buttress.api` SDK and `/api/v1/*` loopback REST endpoints.

## Architecture & Internals

- [System Architecture](system-architecture.md) — Layered module structure, boundaries, and concurrency design.
- [Data Flow and Execution Pipelines](data-flow.md) — End-to-end scan, check, remediation, and test-impact pipelines.
- [Domain Entities and State Relationships](entity-relationship.md) — Domain models, configuration schemas, graph structures, and persistence formats.
- [Dependency Extraction Architecture](dependency-extraction.md) — Module discovery, AST/LibCST import extraction, inline suppressions, and caching.
- [Dependency Graph Architecture](dependency-graph.md) — Graph representation, traversal, cycle detection, and querying.

## Contracts, Remediation & Integrations

- [Architectural Contracts & Policy Specification](contracts.md) — Built-in, declarative, and custom architectural contract rules.
- [Automated Remediation Engine & Rollback Architecture](remediation.md) — LibCST source patching, verification, and rollback overview.
- [Auto-Remediation Pipeline](remediation-pipeline.md) — End-to-end pipeline from violation detection to verified patch application.
- [Transaction & Rollback Architecture](transaction-rollback.md) — Path containment, stale-file checks, backups, locking, and rollback guarantees in `TransactionManager`.
- [Local LSP Diagnostic Adapter](lsp-diagnostics.md) — Publishing Buttress findings as local UTF-16 LSP diagnostic notifications.

## Security, Testing & Operations

- [Security Model and Hardening Controls](security.md) — Loopback server guards, Host/Origin/CSP checks, sandboxing, and plugin trust model.
- [Testing, Linting, and Verification Guide](testing.md) — Unit, security, parity, benchmark, and Playwright E2E test suites.
- [Troubleshooting and Error Reference](troubleshooting.md) — Typed error codes, root causes, diagnostics, and recovery steps.

## Contributing

- [Contributing Guide](contributing.md) — Contributor workflow, plugin development, and coding standards (also see root [CONTRIBUTING.md](../CONTRIBUTING.md)).

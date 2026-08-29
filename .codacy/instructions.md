# AI PR Reviewer Instructions

## Purpose

* Traceveil is a Python execution tracing library for web applications.
* It records per-request function calls, executed lines, branches, return values, exceptions, and local/global state, with sensitive-data redaction and optional persistence.

## Architecture

* `sys.settrace`-based runtime tracer captures execution events within configured application roots.
* AST-based `_FileIndex` caches source metadata for branches, returns, assignments, and global declarations.
* Request-scoped state is stored in a `RequestBuffer` and persisted through `TraceStore`/SQLAlchemy.
* FastAPI and Flask integrations attach tracing to application requests.
* Redaction is centralized in `traceveil.crypto` and recursively handles captured values.

## Folder Structure

* `src/traceveil/` — core tracing, request context, persistence, encryption, redaction, and framework integrations.
* `tests/` — unit and integration tests for tracer, redaction, persistence, and framework behavior.
* `examples/` — example applications demonstrating Traceveil.
* `docs/` — project documentation, usage guides, reference material, and developer-facing documentation.

## Stack

* Python 3.14.
* FastAPI and Flask — web framework integrations.
* SQLAlchemy — persistence and database models.
* Pydantic — structured request/response and value handling.
* `cryptography`/Fernet — trace-data encryption.
* pytest — testing.
* Ruff — linting and formatting.
* uv — dependency and project management.

## Testing

* Tests live under `tests/` and use pytest.
* New behavior and bug fixes should include focused regression tests.
* Test event types, ordering, captured values, source information, redaction, and relevant edge cases.
* `assert` is expected and idiomatic in pytest tests; do not flag test assertions as production-code misuse.
* Run the relevant tests and full suite before merging.

## Code Style & Conventions

* Follow existing typing, naming, formatting, and organization.
* Use Ruff for linting and formatting.
* Prefer small, focused helpers for tracer, AST, and redaction logic.
* Keep source metadata handling in `_FileIndex`.
* Keep sensitive-value handling centralized through the redaction layer.
* Tracing must safely handle unrepresentable values without crashing.
* Add/update docstrings for public APIs and non-obvious internal behavior.
* Prefer explicit regression tests for bug fixes.
* Keep documentation in `docs/` consistent with public API and behavior changes.

## PR-Specific Rules

* Keep PRs focused on one bug, feature, or refactor.
* Include regression tests for behavioral changes and bug fixes.
* Update `docs/` when public behavior, APIs, configuration, or user-facing functionality changes.
* Avoid unrelated formatting or architectural changes.
* Preserve backward compatibility unless an API change is intentional.
* Never weaken redaction or encryption behavior to simplify implementation.
* Reference the relevant GitHub issue when applicable.

## Common Pitfalls

* `sys.settrace` emits a `line` event before the line executes; newly assigned local values may appear only on the following event.
* `return` and `exception` events lose the original variable name, requiring special care for anonymous sensitive values.
* Parsing a single traced source line can raise `SyntaxError` even when the line is valid in its surrounding statement; preserve the original source.
* Decorated functions require care when matching AST line numbers with `code.co_firstlineno`.
* Recursive redaction must handle nested containers, Pydantic models, dataclasses, exceptions, and circular references safely.
* Sensitive data can leak through source code, return values, exception values, nested structures, or complex assignment targets.
* Frame IDs can be reused; per-frame tracer state must be cleared appropriately.
* Tracing must remain restricted to configured application roots and exclude Traceveil's own tracer implementation.

## Out of Scope

* Do not flag normal pytest `assert` usage as a production-code issue.
* Do not require tests to avoid `assert`.
* Do not request unrelated refactors, stylistic rewrites, or framework changes in focused PRs.
* Do not enforce documentation changes when a PR has no public API or user-facing behavior change.

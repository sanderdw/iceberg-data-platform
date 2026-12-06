# Architectural Decisions

1. **Scoped personal tokens (`user-tokens` 1.1.0):** Every notebook session authenticates to Polaris as the signed-in person (`portal-...`), scoped to `(team, environment, read|write)` plus read-only received team shares. Token renewal flows through `nb-gateway` (`/internal/notebooks/{id}/token`), which renews the Keycloak session and mints a fresh scoped token from the Bridge.
2. **Launcher isolation (`nb-launcher`):** `nb-gateway` holds no Docker socket. `nb-launcher` creates per-session networks, connects `nb-gateway`, Polaris, and RustFS by their Bridge labels, and starts the hardened marimo runtime container.
3. **Clean `notebook.*` package:** Runtime helpers live under `notebook.*` (`notebook.connection`, `notebook.duckdb_connection`, `notebook.semantic`, `notebook.display`) with no dependency on core portal code.

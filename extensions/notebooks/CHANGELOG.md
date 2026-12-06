# Changelog

## 0.1.0 - unreleased

- Extracted marimo notebooks from the core User Portal into a standalone Bridge 1.1.0 extension (`extensions/notebooks`).
- Uses Bridge `user-tokens` so every notebook session authenticates to Polaris as the signed-in user (`portal-...`), scoped strictly to one team, environment, and access level.
- Isolates container creation into a dedicated `nb-launcher` service so the web gateway never holds the Docker socket.

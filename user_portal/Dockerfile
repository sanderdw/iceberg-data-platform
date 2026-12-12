FROM node:25-alpine AS web
WORKDIR /web/sql_web
COPY user_portal/sql_web/package.json user_portal/sql_web/package-lock.json ./
RUN npm ci
COPY user_portal/sql_web/ ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.13.13 AS uv
FROM python:3.14.10-slim
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md README.md ./
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --group users --group oidc --group mcp --group otel
# Table previews read Iceberg with DuckDB; they never download extensions at runtime.
ENV DUCKDB_EXTENSION_DIRECTORY=/opt/duckdb/extensions
COPY user_portal/duckdb_extensions.py ./user_portal/
RUN /app/.venv/bin/python user_portal/duckdb_extensions.py
COPY scripts/setup.py ./scripts/
COPY server/__init__.py server/catalog_metadata.py server/models.py server/polaris.py server/storage.py server/oidc.py server/entrypoints.py server/validation.py server/mcp_auth.py server/extensions.py server/agent_workspace.py ./server/
COPY user_portal/__init__.py user_portal/app.py user_portal/directory.py user_portal/__main__.py ./user_portal/
COPY user_portal/preview.py user_portal/mcp_server.py user_portal/workspace.py ./user_portal/
COPY user_portal/sql ./user_portal/sql
COPY user_portal/sql_worker ./user_portal/sql_worker
RUN useradd --uid 10001 --no-create-home worker && chown -R worker:worker /opt/duckdb
COPY user_portal/semantic ./user_portal/semantic
COPY user_portal/public ./user_portal/public
COPY --from=web /web/public/sql ./user_portal/public/sql
COPY user_portal/client ./user_portal/client
# Agent skills for `iceberg_connect.py init`; the portal serves only those for users.
COPY .agents/skills ./.agents/skills
COPY public/fonts ./user_portal/public/fonts
COPY public/favicon.svg ./user_portal/public/favicon.svg
COPY public/docs.js ./user_portal/public/docs.js
COPY public/design-system.css public/apps-menu.js public/apps-menu.css public/account-menu.js public/account-menu.css public/sign-in.css ./user_portal/public/
USER 10001:10001
EXPOSE 3002
CMD ["/app/.venv/bin/python", "-m", "user_portal"]

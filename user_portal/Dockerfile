# The user portal and its SQL worker. Context: the repository root.
FROM node:26.15.1-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS web
WORKDIR /web/sql_web
COPY user_portal/sql_web/package.json user_portal/sql_web/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --ignore-scripts --no-audit --no-fund
COPY user_portal/sql_web/ ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv
FROM python:3.14.11-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1 DUCKDB_EXTENSION_DIRECTORY=/opt/duckdb/extensions
# No pip at run time: uv installs the dependencies at build time (also drop the copy ensurepip would reinstall).
RUN python -m pip uninstall --yes --disable-pip-version-check pip \
    && rm /usr/local/lib/python3.*/ensurepip/_bundled/pip-*.whl \
    && useradd --uid 10001 --no-create-home worker
# The base image ships no bytecode and nothing is cached at run time, so without this step every process
# compiles the standard library again. The skipped modules never run here. Checked by source hash, not
# modification time: a rebuilt or copied layer can't turn it off and an edited file can't run stale.
RUN python -m compileall -q --invalidation-mode checked-hash -x '/(ensurepip|idlelib|pydoc_data|site-packages|tests?|tkinter|turtledemo)/' /usr/local/lib/python3.*
RUN install -d -m 700 -o 10001 -g 10001 /data/mcp-quality
WORKDIR /app
COPY pyproject.toml uv.lock ./
# uv is mounted for this step only, so the image carries no package manager of its own.
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project --group users --group oidc --group mcp --group otel
# Table previews read Iceberg with DuckDB; they never download extensions at runtime.
COPY user_portal/duckdb_extensions.py ./user_portal/
RUN /app/.venv/bin/python user_portal/duckdb_extensions.py && chown -R worker:worker /opt/duckdb
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md README.md ./
COPY scripts/setup.py ./scripts/
COPY server/__init__.py server/catalog_metadata.py server/models.py server/polaris.py server/storage.py server/oidc.py server/entrypoints.py server/validation.py server/static_files.py server/mcp_auth.py server/extensions.py server/agent_workspace.py ./server/
COPY user_portal/__init__.py user_portal/app.py user_portal/directory.py user_portal/__main__.py ./user_portal/
COPY user_portal/lineage.py user_portal/preview.py user_portal/mcp_server.py user_portal/mcp_quality.py user_portal/workspace.py ./user_portal/
COPY user_portal/sql ./user_portal/sql
COPY user_portal/sql_worker ./user_portal/sql_worker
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
# After the last COPY of Python code: the same for the application.
RUN python -m compileall -q --invalidation-mode checked-hash server scripts user_portal
USER 10001:10001
EXPOSE 3002
CMD ["/app/.venv/bin/python", "-m", "user_portal"]

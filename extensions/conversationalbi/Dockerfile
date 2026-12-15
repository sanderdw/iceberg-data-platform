# Conversational BI gateway and agent (one process, ports 3007 and 3017). Context: extensions/conversationalbi.
FROM node:26.15.0-slim@sha256:d1bc497dd8ceb2b022365a924f667bca16d1cfe64079911ede70f426a8346818 AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
# No install scripts: nothing phones home at build time.
RUN --mount=type=cache,target=/root/.npm SCARF_ANALYTICS=false npm ci --ignore-scripts --no-audit --no-fund
COPY web/ ./
RUN npx vite build --outDir /conversationalbi/public

FROM ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 AS uv
FROM python:3.14.11-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1 DUCKDB_EXTENSION_DIRECTORY=/opt/duckdb/extensions
# No pip at run time: uv installs the dependencies at build time (also drop the copy ensurepip would reinstall).
RUN python -m pip uninstall --yes --disable-pip-version-check pip \
    && rm /usr/local/lib/python3.*/ensurepip/_bundled/pip-*.whl \
    && useradd --uid 10001 --no-create-home cbi && mkdir -p /data && chown 10001:10001 /data
WORKDIR /app
COPY pyproject.toml uv.lock ./
# uv is mounted for this step only, so the image carries no package manager of its own.
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project --group otel
# The extensions come from DuckDB's signed repository once, not again on every source change.
RUN --mount=type=bind,source=conversationalbi/duckdb_extensions.py,target=/tmp/duckdb_extensions.py \
    /app/.venv/bin/python /tmp/duckdb_extensions.py
COPY README.md ./
COPY conversationalbi ./conversationalbi
COPY contracts ./contracts
COPY --from=web /conversationalbi/public ./conversationalbi/public
USER 10001:10001
ENV PORT=3007 AGENT_PORT=3017 HOST=0.0.0.0 PYDANTIC_AI_NO_BANNER=1 DO_NOT_TRACK=1 HOME=/tmp
EXPOSE 3007
CMD ["/app/.venv/bin/python", "-m", "conversationalbi"]

# Conversational BI gateway and agent (one process, ports 3007 and 3017). Context: extensions/conversationalbi.
FROM node:26.15.1-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
# No install scripts: nothing phones home at build time.
RUN --mount=type=cache,target=/root/.npm SCARF_ANALYTICS=false npm ci --ignore-scripts --no-audit --no-fund
COPY web/ ./
RUN npx vite build --outDir /conversationalbi/public

FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv
FROM python:3.14.11-slim@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0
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

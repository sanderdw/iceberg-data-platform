# The dbt extension's service image: the API/MCP/viewer (dbt-portal) and the launcher. Context: extensions/dbt.
FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv
FROM python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1
# No pip at run time: uv installs the dependencies at build time (also drop the copy ensurepip would reinstall).
# The launcher (root, no capabilities) writes run artifacts; the portal (10001) only reads them.
RUN python -m pip uninstall --yes --disable-pip-version-check pip \
    && rm /usr/local/lib/python3.*/ensurepip/_bundled/pip-*.whl \
    && useradd --uid 10001 --create-home dbt && mkdir -p /data/artifacts /artifacts && chown 10001:10001 /data
WORKDIR /app
COPY pyproject.toml uv.lock ./
# uv is mounted for this step only, so the image carries no package manager of its own.
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project --group launcher --group otel
COPY README.md LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY dbt_portal ./dbt_portal
COPY launcher ./launcher
COPY platform_macros ./platform_macros
COPY templates ./templates
COPY contracts ./contracts
COPY skills ./skills
USER 10001:10001
ENV DBT_STATE_DIR=/data PORT=3004 HOST=0.0.0.0
EXPOSE 3004
CMD ["/app/.venv/bin/python", "-m", "dbt_portal"]

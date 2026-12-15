# The Maintenance extension's service image: the API/MCP/page (mnt-gateway) and the launcher. Context: extensions/maintenance.
FROM ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 AS uv
FROM python:3.14.11-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1
# No pip at run time: uv installs the dependencies at build time (also drop the copy ensurepip would reinstall).
# The launcher (root, no capabilities) writes run artifacts; the gateway (10001) only reads them.
RUN python -m pip uninstall --yes --disable-pip-version-check pip \
    && rm /usr/local/lib/python3.*/ensurepip/_bundled/pip-*.whl \
    && useradd --uid 10001 --create-home maintenance && mkdir -p /data/artifacts /artifacts && chown 10001:10001 /data
WORKDIR /app
COPY pyproject.toml uv.lock ./
# uv is mounted for this step only, so the image carries no package manager of its own.
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project --group launcher --group otel
COPY README.md LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY maintenance ./maintenance
COPY launcher ./launcher
COPY contracts ./contracts
COPY skills ./skills
USER 10001:10001
ENV MNT_STATE_DIR=/data PORT=3013 HOST=0.0.0.0
EXPOSE 3013
CMD ["/app/.venv/bin/python", "-m", "maintenance"]

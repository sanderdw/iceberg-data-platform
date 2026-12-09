# The platform image: portal, bridge, monitor and the Keycloak bootstrap. Context: the repository root.
FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv
FROM python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1
# No pip at run time: uv installs the dependencies at build time (also drop the copy ensurepip would reinstall).
RUN python -m pip uninstall --yes --disable-pip-version-check pip \
    && rm /usr/local/lib/python3.*/ensurepip/_bundled/pip-*.whl \
    && useradd --uid 10001 --create-home portal
WORKDIR /app
COPY pyproject.toml uv.lock ./
# uv is mounted for this step only, so the image carries no package manager of its own.
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project --group oidc --group mcp --group otel
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md README.md ./
COPY server ./server
COPY scripts/setup.py ./scripts/setup.py
COPY public ./public
COPY contracts/bridge ./contracts/bridge
USER 10001:10001
ENV HOST=0.0.0.0 PORT=3000
EXPOSE 3000
CMD ["/app/.venv/bin/python", "-m", "server"]

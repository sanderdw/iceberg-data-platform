# The platform image: portal, bridge, monitor and the Keycloak bootstrap. Context: the repository root.
FROM ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 AS uv
FROM python:3.14.11-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1
# No pip at run time: uv installs the dependencies at build time (also drop the copy ensurepip would reinstall).
RUN python -m pip uninstall --yes --disable-pip-version-check pip \
    && rm /usr/local/lib/python3.*/ensurepip/_bundled/pip-*.whl \
    && useradd --uid 10001 --create-home portal
# The base image ships no bytecode and nothing is cached at run time, so without this step every process
# compiles the standard library again. The skipped modules never run here. Checked by source hash, not
# modification time: a rebuilt or copied layer can't turn it off and an edited file can't run stale.
RUN python -m compileall -q --invalidation-mode checked-hash -x '/(ensurepip|idlelib|pydoc_data|site-packages|tests?|tkinter|turtledemo)/' /usr/local/lib/python3.*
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
# After the last COPY of Python code: the same for the application.
RUN python -m compileall -q --invalidation-mode checked-hash server scripts
USER 10001:10001
ENV HOST=0.0.0.0 PORT=3000
EXPOSE 3000
CMD ["/app/.venv/bin/python", "-m", "server"]

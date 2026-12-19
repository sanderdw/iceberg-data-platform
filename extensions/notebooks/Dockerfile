# The Notebooks extension's service image: the API/MCP/page (nb-gateway) and the launcher. Context: extensions/notebooks.
FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv
FROM python:3.14.11-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1
# No pip at run time: uv installs the dependencies at build time (also drop the copy ensurepip would reinstall).
RUN python -m pip uninstall --yes --disable-pip-version-check pip \
    && rm /usr/local/lib/python3.*/ensurepip/_bundled/pip-*.whl \
    && useradd --uid 10001 --no-create-home notebooks
WORKDIR /app
COPY pyproject.toml uv.lock ./
# uv is mounted for this step only, so the image carries no package manager of its own.
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project --group launcher --group otel
COPY README.md LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY notebooks_portal ./notebooks_portal
COPY launcher ./launcher
COPY contracts ./contracts
COPY skills ./skills
# Copy the starter template and example notebooks so nb-gateway can seed/copy examples into team folders.
COPY runner/notebook/template.py ./runner/notebook/template.py
COPY runner/notebook/examples ./runner/notebook/examples
USER 10001:10001
EXPOSE 3016
CMD ["/app/.venv/bin/python", "-m", "notebooks_portal"]

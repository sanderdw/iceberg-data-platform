FROM ghcr.io/astral-sh/uv:0.13.14 AS uv
FROM python:3.14.10-slim
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md README.md ./
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --group launcher --group otel
COPY notebooks_portal ./notebooks_portal
COPY launcher ./launcher
COPY contracts ./contracts
COPY skills ./skills
# Copy the starter template and example notebooks so nb-gateway can seed/copy examples into team folders.
COPY runner/notebook/template.py ./runner/notebook/template.py
COPY runner/notebook/examples ./runner/notebook/examples
RUN useradd --uid 10001 --no-create-home notebooks
USER 10001:10001
EXPOSE 3016
CMD ["/app/.venv/bin/python", "-m", "notebooks_portal"]

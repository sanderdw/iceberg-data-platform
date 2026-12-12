# Machine Learning gateway and agent (one process, ports 3015 and 3020) and the launcher. Context: extensions/ml.
FROM node:26-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
# No install scripts: nothing phones home at build time.
RUN SCARF_ANALYTICS=false npm ci --ignore-scripts --no-audit --no-fund
COPY web/ ./
RUN mkdir -p /ml && npx vite build --outDir /ml/public

FROM ghcr.io/astral-sh/uv:0.13.14 AS uv
FROM python:3.14.10-slim
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1
COPY pyproject.toml uv.lock README.md LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --group launcher --group otel --no-install-project
COPY ml ./ml
COPY launcher ./launcher
COPY contracts ./contracts
COPY skills ./skills
COPY --from=web /ml/public ./ml/public
# The launcher (root, no capabilities) writes run artifacts; the gateway (10001) only reads them.
RUN useradd --uid 10001 --no-create-home ml && mkdir -p /data/artifacts /artifacts && chown 10001:10001 /data
USER 10001:10001
ENV ML_STATE_DIR=/data PORT=3015 AGENT_PORT=3020 HOST=0.0.0.0 PYDANTIC_AI_NO_BANNER=1 DO_NOT_TRACK=1 HOME=/tmp
EXPOSE 3015
CMD ["/app/.venv/bin/python", "-m", "ml"]

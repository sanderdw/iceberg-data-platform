# Machine Learning gateway and agent (one process, ports 3015 and 3020) and the launcher. Context: extensions/ml.
FROM node:26.15.0-slim@sha256:d1bc497dd8ceb2b022365a924f667bca16d1cfe64079911ede70f426a8346818 AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
# No install scripts: nothing phones home at build time.
RUN --mount=type=cache,target=/root/.npm SCARF_ANALYTICS=false npm ci --ignore-scripts --no-audit --no-fund
COPY web/ ./
RUN npx vite build --outDir /ml/public

FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv
FROM python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1
# No pip at run time: uv installs the dependencies at build time (also drop the copy ensurepip would reinstall).
# The launcher (root, no capabilities) writes run artifacts; the gateway (10001) only reads them.
RUN python -m pip uninstall --yes --disable-pip-version-check pip \
    && rm /usr/local/lib/python3.*/ensurepip/_bundled/pip-*.whl \
    && useradd --uid 10001 --no-create-home ml && mkdir -p /data/artifacts /artifacts && chown 10001:10001 /data
WORKDIR /app
COPY pyproject.toml uv.lock ./
# uv is mounted for this step only, so the image carries no package manager of its own.
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project --group launcher --group otel
COPY README.md LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY ml ./ml
COPY launcher ./launcher
COPY contracts ./contracts
COPY skills ./skills
COPY --from=web /ml/public ./ml/public
USER 10001:10001
ENV ML_STATE_DIR=/data PORT=3015 AGENT_PORT=3020 HOST=0.0.0.0 PYDANTIC_AI_NO_BANNER=1 DO_NOT_TRACK=1 HOME=/tmp
EXPOSE 3015
CMD ["/app/.venv/bin/python", "-m", "ml"]

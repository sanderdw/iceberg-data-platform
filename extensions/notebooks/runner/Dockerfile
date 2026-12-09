# The marimo run image. Built with context extensions/notebooks.
FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv
FROM python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
# marimo installs a notebook's extra packages with uv at run time, so this image keeps it.
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app \
    OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=2 MKL_NUM_THREADS=2 NUMEXPR_NUM_THREADS=2 ARROW_IO_THREADS=2 \
    POLARS_MAX_THREADS=2 POLARS_ASYNC_THREAD_COUNT=2 _RJEM_MALLOC_CONF=background_thread:false \
    DUCKDB_EXTENSION_DIRECTORY=/opt/duckdb/extensions RUNTIME__DLTHUB_TELEMETRY=false
# No pip: notebooks install their extra packages with uv (above); also drop the copy ensurepip would reinstall.
RUN python -m pip uninstall --yes --disable-pip-version-check pip \
    && rm /usr/local/lib/python3.*/ensurepip/_bundled/pip-*.whl \
    && useradd --uid 10001 --create-home notebook && mkdir /work && touch /work/.keep && chown -R 10001:10001 /work
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-project --group runner
COPY runner/duckdb_extensions.py ./runner/duckdb_extensions.py
RUN /app/.venv/bin/python runner/duckdb_extensions.py
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md README.md ./
COPY runner/notebook ./notebook
USER 10001:10001
WORKDIR /work
EXPOSE 2718
CMD ["/app/.venv/bin/python", "-m", "notebook.start"]

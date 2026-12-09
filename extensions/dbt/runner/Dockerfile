# The isolated run image. Built with context extensions/dbt; it has no network at run time.
FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv
FROM python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/runner/.venv PYTHONDONTWRITEBYTECODE=1
# No pip at run time: uv installs the dependencies at build time (also drop the copy ensurepip would reinstall).
RUN python -m pip uninstall --yes --disable-pip-version-check pip \
    && rm /usr/local/lib/python3.*/ensurepip/_bundled/pip-*.whl \
    && useradd --uid 10001 --no-create-home runner
WORKDIR /opt/runner
COPY pyproject.toml uv.lock ./
# dbt-oss verifies the sha256 of the platform wheel it installs (see its sdist's assets.json).
# uv is mounted for this step only, so the image carries no package manager of its own.
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --only-group runner --no-install-project
ENV HOME=/opt/runner/home ADBC_DRIVER_PATH=/opt/runner/adbc PYTHONPATH=/opt/runner
# The driver and extensions are fetched once, not again on every runner change.
COPY runner/__init__.py runner/install.py ./runner/
RUN /opt/runner/.venv/bin/python -m runner.install && /opt/runner/.venv/bin/dbt --version
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY runner ./runner
ENV PATH=/opt/runner/.venv/bin:$PATH XDG_CACHE_HOME=/tmp/cache DBT_SEND_ANONYMOUS_USAGE_STATS=false DO_NOT_TRACK=1
USER 10001:10001
WORKDIR /work
ENTRYPOINT ["/opt/runner/.venv/bin/python", "-m", "runner.entrypoint"]

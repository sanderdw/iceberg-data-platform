# The isolated run image. Built with context extensions/dbt; it has no network at run time.
FROM ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 AS uv
FROM python:3.14.11-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e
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

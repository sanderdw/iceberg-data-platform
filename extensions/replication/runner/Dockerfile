# The isolated run image for PostgreSQL sources, built on OLake's own image (Apache-2.0) so Dependabot
# proposes OLake updates. Built with context extensions/replication. Each run reaches only the
# platform's catalog and storage on an internal network, and its source through an egress network.
# The start-up program (runner/) uses Python's standard library only.
FROM ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 AS uv
FROM olakego/source-postgres:v1.2.7@sha256:0286b02673a370118764a570014d12c74487d313f238f6d46844c799d8473500
# uv is mounted only to install Python, so it leaves no layer behind.
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv --mount=type=cache,target=/root/.cache/uv <<SH
set -eu
export UV_PYTHON_INSTALL_DIR=/opt/python UV_PYTHON_PREFERENCE=only-managed
uv python install --no-bin 3.14
python=$(uv python find 3.14)
ln -s "$python" /usr/local/bin/python3
# No pip at run time, nor the copy ensurepip would reinstall.
bundled=$("$python" -c "import ensurepip, pathlib; print(pathlib.Path(ensurepip.__file__).parent / '_bundled')")
"$python" -m pip uninstall --yes --disable-pip-version-check --root-user-action=ignore --break-system-packages pip
rm "$bundled"/pip-*.whl
useradd --uid 10001 --no-create-home runner
SH
WORKDIR /opt/runner
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY runner ./runner
ENV PYTHONPATH=/opt/runner PYTHONDONTWRITEBYTECODE=1 HOME=/tmp TELEMETRY_DISABLED=true OLAKE_BIN=/home/olake
RUN python3 -c "import runner.entrypoint, runner.remote" && /home/olake --help >/dev/null
USER 10001:10001
WORKDIR /work
ENTRYPOINT ["/usr/local/bin/python3", "-m", "runner.entrypoint"]

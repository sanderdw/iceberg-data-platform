# Installation

Install and start Docker with Compose v2. On [macOS](https://docs.docker.com/desktop/setup/install/mac-install/) and [Windows](https://docs.docker.com/desktop/setup/install/windows-install/), use Docker Desktop with Linux containers. Allocate at least 4 GiB of Docker memory. Images support AMD64 and ARM64.

To run the platform on a Kubernetes cluster instead, see [Install on Kubernetes](install-kubernetes.md).

## Install the latest release

```bash
# Linux / macOS
curl -fsSL https://github.com/sanderdw/iceberg-data-platform/releases/latest/download/install.sh | sh
```

```powershell
# Windows PowerShell
irm https://github.com/sanderdw/iceberg-data-platform/releases/latest/download/install.ps1 | iex
```

The installer does the following:

- downloads and verifies the release bundle
- creates `.env` with random credentials in `~/iceberg-data-platform` (`$HOME\iceberg-data-platform` on Windows)
- pulls the images and starts both Compose projects
- puts `iceberg_connect.py` next to `.env`, so you can [connect your own tools](connect.md) such as Python, the DuckDB CLI or DBeaver
- ends with where to sign in first: the administration portal, `platform-admin` and, on a new installation, the temporary password (you choose a new one at first sign-in). It also lists the commands to stop and start the platform and the bundled [agent skills](agent-skills.md)

The bundled `iceberg_connect.py` uses the default local addresses. If you changed `POLARIS_PUBLIC_URL` or the Keycloak address, for example with `quick-share`, download it from the user portal instead (**Catalog › Connect from your computer**). The portal fills in your addresses.

You don't need a source checkout, Python or Node.js. Continue with the [first steps](first-steps.md).

The installer scripts and archives are available in the [release assets](https://github.com/sanderdw/iceberg-data-platform/releases/latest) for inspection.

## Add extensions

The installer can also add [Notebooks (marimo)](notebooks.md), [Conversational BI](conversational-bi.md), [dbt pipelines](dbt.md), [Ingestion (dlt)](ingestion.md), [Replication (OLake)](replication.md) (beta), [Maintenance](maintenance.md) (beta), [Machine Learning](machine-learning.md) and, with Conversational BI, [Evaluations](evaluations.md); in a terminal it asks for each one. See [extensions](extensions.md#install).

## Install a specific version

Replace `latest/download` with `download/vX.Y.Z`. The bundle, Compose files and images are all pinned to that version:

```bash
curl -fsSL https://github.com/sanderdw/iceberg-data-platform/releases/download/v1.0.0/install.sh | sh
```

## Test a branch

Branches publish previews under `BRANCH-preview`. Here `BRANCH` is the branch name in lowercase, with other characters written as `-` (`feature/foo` becomes `feature-foo`). See [publishing a branch](develop/releasing.md#publish-a-branch-for-testers).

```bash
curl -fsSL https://github.com/sanderdw/iceberg-data-platform/releases/download/BRANCH-preview/install.sh | sh
```

```powershell
irm https://github.com/sanderdw/iceberg-data-platform/releases/download/BRANCH-preview/install.ps1 | iex
```

Rerun the command to get a newer preview. Installations never update automatically. Previews and stable releases share project names, ports and volumes, so use a separate Docker environment to run both.

## Choose a directory

```bash
curl -fsSL https://github.com/sanderdw/iceberg-data-platform/releases/latest/download/install.sh | sh -s -- --dir "$HOME/my-iceberg"
```

```powershell
$env:ICEBERG_INSTALL_DIR = "$HOME\my-iceberg"
irm https://github.com/sanderdw/iceberg-data-platform/releases/latest/download/install.ps1 | iex
```

Use a directory outside a source checkout that Docker can access. Docker Desktop shares your home directory by default.

## Update or restart

To update, run the installer again. It keeps `.env` and the data volumes, saves the previous Compose files as `.bak`, and pulls the new images. Save your notebook work first, and read the release notes before updating.

To restart without downloading anything, run from the installation directory:

```bash
docker compose up -d --wait
docker compose -f compose.users.yaml up -d --wait users
docker compose -f conversationalbi/compose.yaml up -d --wait   # with Conversational BI
docker compose -f dbt/compose.yaml up -d --wait                # with dbt pipelines
docker compose -f ingestion/compose.yaml up -d --wait          # with Ingestion (dlt)
docker compose -f replication/compose.yaml up -d --wait        # with Replication (OLake)
docker compose -f maintenance/compose.yaml up -d --wait        # with Maintenance
docker compose -f evaluations/compose.yaml up -d --wait        # with Evaluations
docker compose -f ml/compose.yaml up -d --wait                 # with Machine Learning
docker compose -f notebooks/compose.yaml up -d --wait          # with Notebooks (marimo)
```

## Stop and preserve data

Stop extensions before the core stacks (stopping Notebooks closes running marimo sessions cleanly):

```bash
docker compose -f notebooks/compose.yaml down          # with Notebooks (marimo)
docker compose -f ml/compose.yaml down                 # with Machine Learning
docker compose -f evaluations/compose.yaml down        # with Evaluations
docker compose -f maintenance/compose.yaml down        # with Maintenance
docker compose -f conversationalbi/compose.yaml down   # with Conversational BI
docker compose -f dbt/compose.yaml down                # with dbt pipelines
docker compose -f replication/compose.yaml down        # with Replication (OLake)
docker compose -f ingestion/compose.yaml down          # with Ingestion (dlt)
docker compose -f compose.users.yaml down
docker compose down
```

`down` keeps all data. `docker compose down --volumes` deletes the PostgreSQL, pgAdmin, RustFS and Keycloak data, so never use it during an upgrade. Team notebook files (when Notebooks is installed) live in separate `iceberg-notebooks-work-*` volumes, and neither command removes them. Keep `.env` together with the volumes, and back both up before destructive maintenance.

## Remove the platform

These steps remove everything the platform put on your machine: its containers, networks, volumes and images, and the installation directory. They touch only this platform's own Docker objects, so other Docker projects keep theirs.

!!! danger "This deletes all data"
    All tables, notebooks, accounts and settings are deleted and can't be recovered. Back up anything you want to keep first, including `.env`.

1. Stop every Compose project and delete its volumes. Run this from the installation directory, extensions first; skip the lines of extensions you didn't install:

    ```bash
    docker compose -f notebooks/compose.yaml down --volumes --remove-orphans          # with Notebooks (marimo)
    docker compose -f ml/compose.yaml down --volumes --remove-orphans                 # with Machine Learning
    docker compose -f evaluations/compose.yaml down --volumes --remove-orphans        # with Evaluations
    docker compose -f maintenance/compose.yaml down --volumes --remove-orphans        # with Maintenance
    docker compose -f conversationalbi/compose.yaml down --volumes --remove-orphans   # with Conversational BI
    docker compose -f dbt/compose.yaml down --volumes --remove-orphans                # with dbt pipelines
    docker compose -f replication/compose.yaml down --volumes --remove-orphans        # with Replication (OLake)
    docker compose -f ingestion/compose.yaml down --volumes --remove-orphans          # with Ingestion (dlt)
    docker compose -f compose.users.yaml down --volumes --remove-orphans
    docker compose down --volumes --remove-orphans
    ```

2. Delete what the extensions created outside Compose: the containers and networks of their runs and notebook sessions, and the team notebook volumes (`iceberg-notebooks-work-*`), which `down --volumes` doesn't remove. Each command selects only objects with the platform's own labels:

    ```bash
    # Linux / macOS
    for id in $(docker ps -aq --filter label=io.iceberg-platform.extension); do docker rm -f "$id"; done
    for id in $(docker network ls -q --filter label=io.iceberg-platform.extension); do docker network rm "$id"; done
    for name in $(docker volume ls -q --filter label=io.iceberg-notebooks.runtime); do docker volume rm "$name"; done
    ```

    ```powershell
    # Windows PowerShell
    docker ps -aq --filter label=io.iceberg-platform.extension | ForEach-Object { docker rm -f $_ }
    docker network ls -q --filter label=io.iceberg-platform.extension | ForEach-Object { docker network rm $_ }
    docker volume ls -q --filter label=io.iceberg-notebooks.runtime | ForEach-Object { docker volume rm $_ }
    ```

3. Delete the platform's images, which all come from `ghcr.io/sanderdw`:

    ```bash
    # Linux / macOS
    for image in $(docker image ls --format '{{.Repository}}:{{.Tag}}' --filter 'reference=ghcr.io/sanderdw/*'); do docker image rm "$image"; done
    ```

    ```powershell
    # Windows PowerShell
    docker image ls --format '{{.Repository}}:{{.Tag}}' --filter 'reference=ghcr.io/sanderdw/*' | ForEach-Object { docker image rm $_ }
    ```

    The platform also uses public images such as `postgres`, `quay.io/keycloak/keycloak`, `apache/polaris`, `rustfs/rustfs` and `dpage/pgadmin4`. Other projects may share them, so these steps leave them. Remove one with `docker image rm` if nothing else needs it.

4. Delete the installation directory (`~/iceberg-data-platform` unless you [chose another](#choose-a-directory)):

    ```bash
    # Linux / macOS
    cd ~ && rm -rf ~/iceberg-data-platform
    ```

    ```powershell
    # Windows PowerShell
    Set-Location $HOME; Remove-Item -Recurse -Force "$HOME\iceberg-data-platform"
    ```

5. Check that nothing is left. Each command should print only its header line:

    ```bash
    docker ps -a --filter label=io.iceberg-platform.extension
    docker volume ls --filter label=io.iceberg-notebooks.runtime
    docker image ls --filter 'reference=ghcr.io/sanderdw/*'
    docker compose ls --all --filter name=iceberg
    ```

On Kubernetes, see [uninstall](install-kubernetes.md#uninstall) instead.

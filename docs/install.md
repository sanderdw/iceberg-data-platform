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

If Docker reports a port conflict, see [What if a port is already allocated?](faq.md#what-if-a-port-is-already-allocated).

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
curl -fsSL https://github.com/sanderdw/iceberg-data-platform/releases/download/v1.0.2/install.sh | sh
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

Use these steps for a Docker Compose installation on Linux, macOS or Windows PowerShell. For Kubernetes, see [uninstall](install-kubernetes.md#uninstall).

!!! danger "This permanently deletes local data"
    Back up the data you need, including team notebooks, credentials and `.env`. These steps delete tables, accounts, settings, run history and local MCP feedback. To keep them, [stop the platform](#stop-and-preserve-data) instead.

### Check the installation

Open the [installation directory](#choose-a-directory) in a terminal. The default is `~/iceberg-data-platform` on Linux and macOS or `$HOME\iceberg-data-platform` in PowerShell. Keep the Compose files and `.env` until the end.

```console
docker context show
docker compose ls --all
```

Check the Docker context and the **Config Files** paths. Only remove projects whose paths match this installation. A preview, a source checkout and an installed release can share project names and data on one Docker engine. Stop if the listed projects belong to an installation you want to keep. Let running jobs finish and close notebook sessions.

### Remove containers and Compose volumes

If you installed [OpenMetadata](openmetadata.md) separately, run `docker compose down --volumes` from `extensions/openmetadata` first. This also removes the local demo catalog's data if you used the demo. An external OpenMetadata server is unaffected. Return to the installation directory.

Run only the lines for extensions you installed. The bundle contains Compose files even for extensions you skipped. Each installed extension has its own `.env`.

```console
docker compose --env-file notebooks/.env -f notebooks/compose.yaml down --volumes
docker compose --env-file ml/.env -f ml/compose.yaml down --volumes
docker compose --env-file evaluations/.env -f evaluations/compose.yaml down --volumes
docker compose --env-file maintenance/.env -f maintenance/compose.yaml down --volumes
docker compose --env-file conversationalbi/.env -f conversationalbi/compose.yaml down --volumes
docker compose --env-file dbt/.env -f dbt/compose.yaml down --volumes
docker compose --env-file replication/.env -f replication/compose.yaml down --volumes
docker compose --env-file ingestion/.env -f ingestion/compose.yaml down --volumes
```

Then remove the user portal and the core services, including optional pgAdmin.

```console
docker compose -f compose.users.yaml down --volumes
docker compose --profile pgadmin down --volumes
```

### Check for leftover runs and team notebooks

Extensions can create containers, networks and notebook volumes outside Compose. The commands below **list** candidates across the current Docker engine. Check the names and labels before removing anything.

```console
docker ps -a --filter label=io.iceberg-platform.extension
docker network ls --filter label=io.iceberg-platform.extension
docker volume ls --filter label=io.iceberg-notebooks.runtime
```

For each leftover run or notebook session from this installation, substitute its actual ID or name below. Skip empty lists. Remove containers first so they release their networks and volumes. The `-v` flag removes anonymous work volumes. Team notebooks live in separate named volumes, normally `iceberg-notebooks-work-*`. Check each one with `docker volume inspect VOLUME_NAME` before deleting it.

```console
docker stop CONTAINER_ID
docker rm -v CONTAINER_ID
docker network rm NETWORK_ID
docker volume rm VOLUME_NAME
```

If Docker reports a resource is still in use, inspect its attachments and retry the affected Compose command after removing the leftover run. Never force removal of a resource another project uses.

### Remove downloaded images

List the platform image tags and compare them with the `image` entries in the installation's Compose files. Include runner and runtime images. Older releases can also have tags on this machine.

```console
docker image ls --filter "reference=ghcr.io/sanderdw/iceberg-*" --format "{{.Repository}}:{{.Tag}}"
```

Remove only the exact tags you recognize and no longer need. For example, this removes the tag for the 1.0.2 administration portal.

```console
docker image rm ghcr.io/sanderdw/iceberg-data-platform-portal:1.0.2
```

Other projects may share public images such as PostgreSQL, Keycloak, Polaris, RustFS and pgAdmin. Leave shared images in place. Avoid system-wide prune commands.

### Verify removal and delete the directory

Repeat the container, network, notebook volume and image listings above. Also check for Compose projects, networks and volumes, including any left by a partial installation.

```console
docker compose ls --all
docker network ls --filter name=iceberg
docker volume ls --filter name=iceberg
```

Only entries belonging to this installation should be gone. If any remain, inspect them and check the matching Compose command before deleting the configuration. For a leftover Compose volume, verify the `com.docker.compose.project` label and the volume name against your Compose file before using `docker volume rm VOLUME_NAME`.

Finally, leave the installation directory and delete that directory in your file manager, Finder or File Explorer. Check the path first, especially if you chose a custom directory. Keep any unrelated files and backups outside it.

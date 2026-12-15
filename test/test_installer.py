"""Exercise downloaded installers without touching the host Docker daemon."""

import hashlib
import io
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from scripts.release import installer_source

ROOT = Path(__file__).resolve().parents[1]
CBI_SETUP = ROOT / "extensions/conversationalbi/scripts/setup.py"
CBI_VARIABLES = runpy.run_path(str(CBI_SETUP))["PASSTHROUGH"]
DBT_SETUP = ROOT / "extensions/dbt/scripts/setup.py"
ING_SETUP = ROOT / "extensions/ingestion/scripts/setup.py"
REP_SETUP = ROOT / "extensions/replication/scripts/setup.py"
MNT_SETUP = ROOT / "extensions/maintenance/scripts/setup.py"
EVAL_SETUP = ROOT / "extensions/evaluations/scripts/setup.py"
ML_SETUP = ROOT / "extensions/ml/scripts/setup.py"
NB_SETUP = ROOT / "extensions/notebooks/scripts/setup.py"
# `docker run` of the platform image: run the script on the installation directory with only the
# variables the installer names with -e, as Docker would. Without -i the container's stdin is no
# terminal; an empty pipe, because Windows reports NUL (DEVNULL) as one.
FAKE_RUN = '''import os, subprocess, sys
args = sys.argv[1:]
image = next(i for i, arg in enumerate(args) if arg.startswith("ghcr.io/"))
names = [args[i + 1] for i in range(image) if args[i] == "-e"]
install = os.environ["ICEBERG_INSTALL_DIR"]
command = [install + arg[len("/install"):] if arg.startswith("/install/") else arg for arg in args[image + 1:]]
env = {"PATH": os.environ["PATH"], **{name: os.environ[name] for name in names if name in os.environ}}
sys.exit(subprocess.run([sys.executable, *command], env=env, input=b"").returncode)
'''
POWERSHELL = os.environ.get("ICEBERG_TEST_POWERSHELL") or shutil.which(
    "powershell" if sys.platform == "win32" else "pwsh"
)


pytestmark = pytest.mark.installer
# Release tag -> image tag: the documented latest release, a branch preview and a pinned version.
CHANNELS = {"latest": "latest", "keycloak-123-1": "keycloak-123-1", "v0.2.1": "0.2.1"}
# The tag only changes the download URLs and image tags, which assert_started checks. The install and
# rerun tests run on every channel; the other scenarios on the latest release.
every_channel = pytest.mark.parametrize("release_tag", CHANNELS, indirect=True)


@pytest.fixture
def release_tag(request):
    return getattr(request, "param", "latest")


@pytest.fixture
def installer_env(tmp_path, release_tag):
    release = tmp_path / "release"
    release.mkdir()
    archive_name = "iceberg-data-platform-0.2.1-install.tar.gz"
    archive = release / archive_name
    with tarfile.open(archive, "w:gz") as tar:
        for name, data in {
            "compose.yaml": b"name: iceberg-platform\n",
            "compose.users.yaml": b"name: iceberg-workspaces\n",
            "pgadmin/servers.json": b"{}",
            ".env.example": b"PORTAL_PASSWORD=replace-with-generated-password\nCOMPOSE_PROFILES=\n",
            "scripts/setup.py": (ROOT / "scripts/setup.py").read_bytes(),
            "iceberg_connect.py": b"# helper\n",
            ".agents/skills/quick-share/SKILL.md": b"---\nname: quick-share\n---\n",
            ".agents/skills/demo-company/SKILL.md": b"---\nname: demo-company\n---\n",
            "conversationalbi/compose.yaml": b"name: iceberg-conversationalbi\n",
            "conversationalbi/scripts/setup.py": CBI_SETUP.read_bytes(),
            "dbt/compose.yaml": b"name: iceberg-dbt\n",
            "dbt/scripts/setup.py": DBT_SETUP.read_bytes(),
            "dbt/iceberg_dbt.py": b"# dbt from a terminal\n",
            ".agents/skills/dbt-platform/SKILL.md": b"---\nname: dbt-platform\n---\n",
            "ingestion/compose.yaml": b"name: iceberg-ingestion\n",
            "ingestion/scripts/setup.py": ING_SETUP.read_bytes(),
            ".agents/skills/ingestion/SKILL.md": b"---\nname: ingestion\n---\n",
            "replication/compose.yaml": b"name: iceberg-replication\n",
            "replication/scripts/setup.py": REP_SETUP.read_bytes(),
            ".agents/skills/replication/SKILL.md": b"---\nname: replication\n---\n",
            "maintenance/compose.yaml": b"name: iceberg-maintenance\n",
            "maintenance/scripts/setup.py": MNT_SETUP.read_bytes(),
            ".agents/skills/maintenance/SKILL.md": b"---\nname: maintenance\n---\n",
            "evaluations/compose.yaml": b"name: iceberg-evaluations\n",
            "evaluations/scripts/setup.py": EVAL_SETUP.read_bytes(),
            ".agents/skills/agent-evaluations/SKILL.md": b"---\nname: agent-evaluations\n---\n",
            "ml/compose.yaml": b"name: iceberg-ml\n",
            "ml/scripts/setup.py": ML_SETUP.read_bytes(),
            ".agents/skills/machine-learning/SKILL.md": b"---\nname: machine-learning\n---\n",
            "notebooks/compose.yaml": b"name: iceberg-notebooks\n",
            "notebooks/scripts/setup.py": NB_SETUP.read_bytes(),
            ".agents/skills/notebooks/SKILL.md": b"---\nname: notebooks\n---\n",
        }.items():
            info = tarfile.TarInfo("iceberg-data-platform-0.2.1-install/" + name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (release / "SHA256SUMS").write_text(f"{digest}  {archive_name}\n")
    fake_run = tmp_path / "fake_run.py"
    fake_run.write_text(FAKE_RUN)
    # Settings of the developer's own shell must not reach the installer.
    inherited = {k: v for k, v in os.environ.items()
                 if k not in CBI_VARIABLES and k not in ("ICEBERG_EXTENSIONS", "ML_ALLOW_TEST_MODEL")}
    env = inherited | {
        "ICEBERG_INSTALL_DIR": str(tmp_path / "install with spaces"),
        "TEST_RELEASE": str(release),
        "TEST_DOCKER_LOG": str(tmp_path / "docker.jsonl"),
        "TEST_DOWNLOAD_LOG": str(tmp_path / "downloads.txt"),
        "TEST_RELEASE_TAG": release_tag,
        "TEST_IMAGE_TAG": CHANNELS[release_tag],
        "TEST_PYTHON": sys.executable,
        "TEST_FAKE_RUN": str(fake_run),
        "TEST_FAIL": "",
    }
    return env


def calls(env):
    return [json.loads(line) for line in Path(env["TEST_DOCKER_LOG"]).read_text().splitlines()]


def assert_started(env, cbi=False, dbt=False, ingestion=False, maintenance=False, evaluations=False, replication=False,
                   ml=False, notebooks=False):
    commands = calls(env)
    tag = env["TEST_RELEASE_TAG"]
    setup_image = "ghcr.io/sanderdw/iceberg-data-platform-portal:" + env["TEST_IMAGE_TAG"]
    assert ["pull", setup_image] in commands
    assert any(args[0] == "run" and setup_image in args for args in commands)
    downloads = Path(env["TEST_DOWNLOAD_LOG"]).read_text().splitlines()
    base = "https://github.com/sanderdw/iceberg-data-platform/releases/"
    prefix = "latest/download/" if tag == "latest" else f"download/{tag}/"
    archive_prefix = "download/v0.2.1/" if tag == "latest" else prefix
    assert downloads == [base + prefix + "SHA256SUMS", base + archive_prefix + "iceberg-data-platform-0.2.1-install.tar.gz"]
    pulls = [i for i, args in enumerate(commands) if args[-1] == "pull"]
    starts = [(i, args) for i, args in enumerate(commands) if "up" in args]
    extensions = [name for name, wanted in (("conversationalbi", cbi), ("dbt", dbt), ("ingestion", ingestion),
                                            ("replication", replication), ("maintenance", maintenance),
                                            ("evaluations", evaluations), ("ml", ml), ("notebooks", notebooks)) if wanted]
    assert len(starts) == 2 + len(extensions)
    assert pulls and max(pulls) < starts[0][0]
    assert Path(starts[0][1][starts[0][1].index("-f") + 1]).name == "compose.yaml"
    assert Path(starts[1][1][starts[1][1].index("-f") + 1]).name == "compose.users.yaml"
    assert starts[1][1][-1] == "users"
    for (_, args), name in zip(starts[2:], extensions):
        assert Path(args[args.index("-f") + 1]).parts[-2:] == (name, "compose.yaml")
    if any((dbt, ingestion, replication, maintenance, ml, notebooks)):
        assert any("images" in args and args[-1] == "pull" for args in commands)
    assert all("--wait" in args and "--no-build" in args for _, args in starts)
    assert not any("down" in args for args in commands)
    target = Path(env["ICEBERG_INSTALL_DIR"])
    assert (target / ".env").read_text().startswith("PORTAL_PASSWORD=")
    assert "replace-with-generated" not in (target / ".env").read_text()
    assert (target / "pgadmin/servers.json").is_file()


@pytest.fixture
def shell_installer(installer_env, tmp_path):
    if sys.platform == "win32":
        pytest.skip("Use the native PowerShell installer on Windows")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    programs = {
        "curl": '''import os, pathlib, shutil, sys
args = sys.argv[1:]
url = next(arg for arg in args if arg.startswith('https:'))
with open(os.environ['TEST_DOWNLOAD_LOG'], 'a') as log:
    log.write(url + '\\n')
shutil.copyfile(pathlib.Path(os.environ['TEST_RELEASE']) / url.rsplit('/', 1)[1], args[args.index('-o') + 1])
''',
        "docker": '''import json, os, subprocess, sys
args = sys.argv[1:]
with open(os.environ['TEST_DOCKER_LOG'], 'a') as log:
    log.write(json.dumps(args) + '\\n')
if os.environ['TEST_FAIL'] and os.environ['TEST_FAIL'] in args:
    sys.exit(1)
if args[0] == 'info':
    print('linux')
if args[0] == 'run':
    sys.exit(subprocess.run([sys.executable, os.environ['TEST_FAKE_RUN'], *args]).returncode)
''',
    }
    for name, source in programs.items():
        path = bin_dir / name
        path.write_text(f"#!{sys.executable}\n" + source)
        path.chmod(0o755)
    env = installer_env | {"PATH": str(bin_dir) + os.pathsep + os.environ["PATH"]}

    def run():
        # Pipe source into sh, exactly as the documented curl command does. A new session has no
        # terminal, so /dev/tty cannot open: the run is unattended even under an interactive pytest.
        source = installer_source(ROOT, "install.sh", env["TEST_RELEASE_TAG"], env["TEST_IMAGE_TAG"]).decode()
        return subprocess.run(["sh"], input=source, env=env, text=True, capture_output=True, check=False,
                              start_new_session=True)

    return run, env


def assert_next_steps(output, target):
    # Success names the version, then the first sign-in with the temporary password from the new .env.
    password = next(line.split("=", 1)[1] for line in (target / ".env").read_text().splitlines()
                    if line.startswith("PLATFORM_ADMIN_PASSWORD="))
    assert "\nIceberg Data Platform 0.2.1 is running.\n" in output
    assert "1. Sign in to the administration portal\n   http://localhost:3000/#guide\n" in output
    assert "   Username  platform-admin\n" in output
    assert f"   Password  {password}  (temporary: you choose a new one at first sign-in)\n" in output
    assert "   http://localhost:3002/#guide\n   Or skip the setup: the demo-company skill below" in output
    # Keycloak needs no manual visit, so the output leaves it out.
    assert ":8080" not in output.split("is running.")[1]
    # The installation folder holds the helper and the commands to start and stop both stacks.
    assert (target / "iceberg_connect.py").read_bytes() == b"# helper\n"
    assert "docker compose -f compose.users.yaml down" in output
    assert "docker compose -f compose.users.yaml up -d --wait users" in output
    assert "uv run iceberg_connect.py login" in output
    assert f'"{target}"' in output
    # The installer points to the bundled agent skills and copies the dot-directory.
    assert (target / ".agents/skills/demo-company/SKILL.md").is_file()
    assert "quick-share    Share the portals for a class or demo over temporary HTTPS links" in output
    assert "demo-company   Create an Energy, Webshop or Retail demo company, one account per participant" in output
    assert output.rstrip().endswith('and ask, for example: "Set up a demo company for my class"')


def use_shared_origins(target):
    # A kept .env from a quick-share session: the rerun must show its addresses, not localhost.
    env = target / ".env"
    env.write_text(env.read_text()
                   .replace("PORTAL_ORIGIN=http://localhost:3000", "PORTAL_ORIGIN=https://admin.trycloudflare.com")
                   .replace("USER_ORIGIN=http://localhost:3002", "USER_ORIGIN=https://users.trycloudflare.com"))
    return env.read_bytes()


def assert_rerun_hides_password(output, target):
    assert "administration portal\n   https://admin.trycloudflare.com/#guide\n" in output
    assert "user portal\n   https://users.trycloudflare.com/#guide\n" in output
    assert "localhost:300" not in output.split("is running.")[1]
    # After the first sign-in the password in .env is stale, so a rerun only points to it.
    assert "Password  the one you chose at first sign-in (initial: PLATFORM_ADMIN_PASSWORD in " in output
    assert "/.env)\n" in output
    password = next(line.split("=", 1)[1] for line in (target / ".env").read_text().splitlines()
                    if line.startswith("PLATFORM_ADMIN_PASSWORD="))
    assert password not in output


@every_channel
def test_shell_install_and_rerun_preserve_configuration(shell_installer):
    run, env = shell_installer
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert_started(env)
    target = Path(env["ICEBERG_INSTALL_DIR"])
    assert_next_steps(result.stdout, target)
    original = use_shared_origins(target)
    assert (target / ".env").stat().st_mode & 0o777 == 0o600
    assert (target / "pgadmin" / "servers.json").stat().st_mode & 0o777 == 0o644
    (target / "compose.yaml").write_text("previous config")
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert_rerun_hides_password(result.stdout, target)
    assert (target / ".env").read_bytes() == original
    assert (target / "compose.yaml.bak").read_text() == "previous config"


def test_shell_shows_a_home_installation_with_tilde(shell_installer, tmp_path):
    run, env = shell_installer
    env["HOME"] = str(tmp_path)
    env["ICEBERG_INSTALL_DIR"] = str(tmp_path / "iceberg-data-platform")
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "iceberg-data-platform" / "iceberg_connect.py").is_file()
    assert "Installed in ~/iceberg-data-platform\n" in result.stdout
    # Unquoted, so the shell expands ~.
    assert "Stop     cd ~/iceberg-data-platform && " in result.stdout
    assert "Open your agent in ~/iceberg-data-platform and ask" in result.stdout
    assert str(tmp_path) not in result.stdout.split("is running.")[1]


def test_shell_checksum_failure_does_not_install(shell_installer):
    run, env = shell_installer
    archive = next(Path(env["TEST_RELEASE"]).glob("*.tar.gz"))
    archive.write_bytes(b"bad download")
    result = run()
    assert result.returncode != 0
    assert "checksum failed" in result.stdout + result.stderr
    assert not Path(env["ICEBERG_INSTALL_DIR"]).exists()
    assert not any("up" in args or "run" in args for args in calls(env))


def test_shell_pull_failure_does_not_start_stacks(shell_installer):
    run, env = shell_installer
    env["TEST_FAIL"] = "pull"
    assert run().returncode != 0
    assert any("pull" in args for args in calls(env))
    assert not any("up" in args for args in calls(env))


def profiles(env):
    return next(line.split("=", 1)[1] for line in (Path(env["ICEBERG_INSTALL_DIR"]) / ".env").read_text().splitlines()
                if line.startswith("COMPOSE_PROFILES="))


def test_shell_leaves_pgadmin_out_unless_asked(shell_installer):
    run, env = shell_installer
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert profiles(env) == ""
    assert "pgAdmin" not in result.stdout
    assert not any("--pgadmin" in args for args in calls(env))


def test_shell_installs_pgadmin_and_keeps_it_on_rerun(shell_installer):
    run, env = shell_installer
    env["ICEBERG_EXTENSIONS"] = "pgadmin"
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert_started(env)
    assert profiles(env) == "pgadmin"
    assert "pgAdmin, to look inside the Polaris metadata database:\n     http://localhost:5050  " in result.stdout
    del env["ICEBERG_EXTENSIONS"]
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert profiles(env) == "pgadmin"
    assert "http://localhost:5050" in result.stdout


def assert_cbi_installed(result, env, model):
    assert result.returncode == 0, result.stdout + result.stderr
    assert_started(env, cbi=True)
    target = Path(env["ICEBERG_INSTALL_DIR"])
    cbi = target / "conversationalbi"
    commands = calls(env)
    registrations = [i for i, args in enumerate(commands) if "--extension" in args]
    first_up = next(i for i, args in enumerate(commands) if "up" in args)
    assert len(registrations) == 1 and registrations[0] < first_up
    assert "PLATFORM_EXTENSIONS=conversationalbi=http://localhost:3007" in (target / ".env").read_text()
    for name in (".env", ".env.bridge", "llm.env"):
        assert (cbi / name).is_file()
        # Windows has no POSIX modes; the real setup runs in a Linux container.
        if sys.platform != "win32":
            assert (cbi / name).stat().st_mode & 0o777 == 0o600
    setup = next(args for args in commands if args[0] == "run" and args[-1].endswith("conversationalbi/scripts/setup.py"))
    assert [setup[i + 1] for i, arg in enumerate(setup) if arg == "-e"] == list(CBI_VARIABLES)
    output = result.stdout.split("is running.")[1]
    assert "3. Ask questions in Conversational BI\n   http://localhost:3007\n" in output
    assert f"   Model    {model}\n" in output
    assert "docker compose -f conversationalbi/compose.yaml up -d --wait" in output
    assert "docker compose -f conversationalbi/compose.yaml down" in output.split("Stop")[1].split("\n")[0]
    return cbi


def test_shell_installs_conversational_bi_only_when_asked(shell_installer):
    run, env = shell_installer
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Conversational BI" not in result.stdout
    assert not (Path(env["ICEBERG_INSTALL_DIR"]) / "conversationalbi/.env").exists()
    assert not any("conversationalbi" in " ".join(args) for args in calls(env))


def test_shell_conversational_bi_takes_the_model_from_the_environment(shell_installer):
    run, env = shell_installer
    key = "sk-ant-" + "k" * 40
    env.update(LLM_MODEL="anthropic:claude-sonnet-5-5", ANTHROPIC_API_KEY=key, OPENAI_API_KEY="o" * 20)
    result = run()
    cbi = assert_cbi_installed(result, env, "anthropic:claude-sonnet-5-5")
    llm = (cbi / "llm.env").read_text()
    assert f"LLM_MODEL=anthropic:claude-sonnet-5-5\nANTHROPIC_API_KEY={key}\n" in llm
    assert "OPENAI_API_KEY=" not in llm
    assert key not in Path(env["TEST_DOCKER_LOG"]).read_text() + result.stdout + result.stderr

    # A rerun without settings keeps the extension, its credentials and the model.
    for name in ("LLM_MODEL", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        del env[name]
    kept = {name: (cbi / name).read_bytes() for name in ("llm.env", ".env.bridge")}
    for log in ("TEST_DOCKER_LOG", "TEST_DOWNLOAD_LOG"):
        Path(env[log]).unlink()
    result = run()
    assert_started(env, cbi=True)
    assert not any("--extension" in args for args in calls(env))
    assert {name: (cbi / name).read_bytes() for name in kept} == kept
    assert "   Model    anthropic:claude-sonnet-5-5\n" in result.stdout

    # Another model replaces the previous provider's key.
    env.update(LLM_MODEL="openai:gpt-5.5", OPENAI_API_KEY="o" * 20)
    assert run().returncode == 0
    assert (cbi / "llm.env").read_text().endswith("LLM_MODEL=openai:gpt-5.5\nOPENAI_API_KEY=" + "o" * 20 + "\n")


def test_shell_conversational_bi_without_a_model(shell_installer):
    run, env = shell_installer
    env["ICEBERG_EXTENSIONS"] = "conversationalbi"
    cbi = assert_cbi_installed(run(), env, "not set: add LLM_MODEL and its key to conversationalbi/llm.env")
    assert "LLM_MODEL" not in re.sub(r"(?m)^#.*\n", "", (cbi / "llm.env").read_text())


def assert_dbt_installed(result, env, cbi=False, ingestion=False, maintenance=False):
    assert result.returncode == 0, result.stdout + result.stderr
    assert_started(env, cbi=cbi, dbt=True, ingestion=ingestion, maintenance=maintenance)
    target = Path(env["ICEBERG_INSTALL_DIR"])
    commands = calls(env)
    registration = next(i for i, args in enumerate(commands) if "--extension" in args and "dbt" in args)
    assert registration < next(i for i, args in enumerate(commands) if "up" in args)
    assert re.search(r"(?m)^PLATFORM_EXTENSIONS=(.*,)?dbt=http://localhost:3004", (target / ".env").read_text())
    for name in (".env", ".env.bridge"):
        assert (target / "dbt" / name).is_file()
        if sys.platform != "win32":
            assert (target / "dbt" / name).stat().st_mode & 0o777 == 0o600
    assert "LAUNCHER_TOKEN=" in (target / "dbt/.env").read_text()
    # The runner image comes with the images profile, before anything starts.
    dbt_pull = next(i for i, args in enumerate(commands)
                    if args[-1] == "pull" and "images" in args and any(a.endswith("compose.yaml") and "dbt" in a for a in args))
    assert dbt_pull < next(i for i, args in enumerate(commands) if "up" in args)
    output = result.stdout.split("is running.")[1]
    step = 4 if cbi else 3
    assert f"{step}. Build pipelines with dbt\n   http://localhost:3004\n" in output
    assert "MCP      http://localhost:3004/mcp, client ID iceberg-dbt-mcp" in output
    assert "docker compose -f dbt/compose.yaml up -d --wait" in output
    assert (target / "iceberg_dbt.py").read_bytes() == b"# dbt from a terminal\n"
    assert "uv run iceberg_dbt.py login" in output
    stop = output.split("Stop")[1].split("\n")[0]
    assert stop.index("docker compose -f dbt/compose.yaml down") < stop.index("docker compose -f compose.users.yaml down")
    return target / "dbt"


def test_shell_installs_dbt_only_when_asked(shell_installer):
    run, env = shell_installer
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Build pipelines with dbt" not in result.stdout and "iceberg_dbt.py" not in result.stdout
    assert not (Path(env["ICEBERG_INSTALL_DIR"]) / "dbt/.env").exists()
    assert not (Path(env["ICEBERG_INSTALL_DIR"]) / "iceberg_dbt.py").exists()
    assert not any("dbt/compose.yaml" in " ".join(args) or "dbt" in args for args in calls(env))


def test_shell_installs_dbt_and_keeps_it_on_rerun(shell_installer):
    run, env = shell_installer
    env["ICEBERG_EXTENSIONS"] = "dbt"
    dbt = assert_dbt_installed(run(), env)
    kept = {name: (dbt / name).read_bytes() for name in (".env", ".env.bridge")}
    del env["ICEBERG_EXTENSIONS"]
    for log in ("TEST_DOCKER_LOG", "TEST_DOWNLOAD_LOG"):
        Path(env[log]).unlink()
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert_started(env, dbt=True)
    assert not any("--extension" in args for args in calls(env))
    assert {name: (dbt / name).read_bytes() for name in kept} == kept


def test_shell_installs_both_extensions(shell_installer):
    run, env = shell_installer
    env["ICEBERG_EXTENSIONS"] = "conversationalbi,dbt"
    result = run()
    assert_dbt_installed(result, env, cbi=True)
    assert "3. Ask questions in Conversational BI" in result.stdout
    text = (Path(env["ICEBERG_INSTALL_DIR"]) / ".env").read_text()
    assert "conversationalbi=http://localhost:3007" in text and "dbt=http://localhost:3004" in text


def assert_ingestion_installed(result, env, cbi=False, dbt=False, maintenance=False):
    assert result.returncode == 0, result.stdout + result.stderr
    assert_started(env, cbi=cbi, dbt=dbt, ingestion=True, maintenance=maintenance)
    target = Path(env["ICEBERG_INSTALL_DIR"])
    commands = calls(env)
    registration = next(i for i, args in enumerate(commands) if "--extension" in args and "ingestion" in args)
    assert registration < next(i for i, args in enumerate(commands) if "up" in args)
    assert re.search(r"(?m)^PLATFORM_EXTENSIONS=(.*,)?ingestion=http://localhost:3008", (target / ".env").read_text())
    for name in (".env", ".env.bridge"):
        assert (target / "ingestion" / name).is_file()
        if sys.platform != "win32":
            assert (target / "ingestion" / name).stat().st_mode & 0o777 == 0o600
    config = (target / "ingestion/.env").read_text()
    assert "LAUNCHER_TOKEN=" in config and "ING_SECRET_KEY=" in config and "ING_PORT=3008" in config
    # The runner image comes with the images profile, before anything starts.
    pull = next(i for i, args in enumerate(commands) if args[-1] == "pull" and "images" in args
                and any(a.endswith("compose.yaml") and "ingestion" in a for a in args))
    assert pull < next(i for i, args in enumerate(commands) if "up" in args)
    output = result.stdout.split("is running.")[1]
    step = 3 + cbi + dbt
    assert f"{step}. Load data with Ingestion (dlt)\n   http://localhost:3008\n" in output
    assert "MCP      http://localhost:3008/mcp, client ID iceberg-ingestion-mcp" in output
    assert "docker compose -f ingestion/compose.yaml up -d --wait" in output
    stop = output.split("Stop")[1].split("\n")[0]
    assert stop.index("docker compose -f ingestion/compose.yaml down") < stop.index("docker compose -f compose.users.yaml down")
    return target / "ingestion"


def test_shell_installs_ingestion_only_when_asked(shell_installer):
    run, env = shell_installer
    env["ICEBERG_EXTENSIONS"] = "dbt"
    result = run()
    assert_dbt_installed(result, env)
    assert "Ingestion (dlt)" not in result.stdout
    assert not (Path(env["ICEBERG_INSTALL_DIR"]) / "ingestion/.env").exists()
    assert not any("ingestion/compose.yaml" in " ".join(args) or "ingestion" in args for args in calls(env))


def test_shell_installs_ingestion_and_keeps_it_on_rerun(shell_installer):
    run, env = shell_installer
    env["ICEBERG_EXTENSIONS"] = "ingestion"
    ingestion = assert_ingestion_installed(run(), env)
    kept = {name: (ingestion / name).read_bytes() for name in (".env", ".env.bridge")}
    del env["ICEBERG_EXTENSIONS"]
    for log in ("TEST_DOCKER_LOG", "TEST_DOWNLOAD_LOG"):
        Path(env[log]).unlink()
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert_started(env, ingestion=True)
    assert not any("--extension" in args for args in calls(env))
    # The secret key decrypts the ingestions' secrets, so a rerun keeps it.
    assert {name: (ingestion / name).read_bytes() for name in kept} == kept


def assert_replication_installed(result, env):
    assert result.returncode == 0, result.stdout + result.stderr
    assert_started(env, replication=True)
    target = Path(env["ICEBERG_INSTALL_DIR"])
    commands = calls(env)
    registration = next(i for i, args in enumerate(commands) if "--extension" in args and "replication" in args)
    assert registration < next(i for i, args in enumerate(commands) if "up" in args)
    assert re.search(r"(?m)^PLATFORM_EXTENSIONS=(.*,)?replication=http://localhost:3014", (target / ".env").read_text())
    for name in (".env", ".env.bridge"):
        assert (target / "replication" / name).is_file()
        if sys.platform != "win32":
            assert (target / "replication" / name).stat().st_mode & 0o777 == 0o600
    config = (target / "replication/.env").read_text()
    assert "LAUNCHER_TOKEN=" in config and "REP_SECRET_KEY=" in config and "REP_PORT=3014" in config
    # The runner image comes with the images profile, before anything starts.
    pull = next(i for i, args in enumerate(commands) if args[-1] == "pull" and "images" in args
                and any(a.endswith("compose.yaml") and "replication" in a for a in args))
    assert pull < next(i for i, args in enumerate(commands) if "up" in args)
    output = result.stdout.split("is running.")[1]
    assert "3. Keep databases in step with Replication (OLake, beta)\n   http://localhost:3014\n" in output
    assert "MCP      http://localhost:3014/mcp, client ID iceberg-replication-mcp" in output
    assert "Skill    replication:" in output
    assert "docker compose -f replication/compose.yaml up -d --wait" in output
    return target / "replication"


def test_shell_installs_replication_and_keeps_it_on_rerun(shell_installer):
    run, env = shell_installer
    env["ICEBERG_EXTENSIONS"] = "replication"
    replication = assert_replication_installed(run(), env)
    kept = {name: (replication / name).read_bytes() for name in (".env", ".env.bridge")}
    del env["ICEBERG_EXTENSIONS"]
    for log in ("TEST_DOCKER_LOG", "TEST_DOWNLOAD_LOG"):
        Path(env[log]).unlink()
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert_started(env, replication=True)
    assert not any("--extension" in args for args in calls(env))
    # The secret key decrypts the stored passwords, so a rerun keeps it.
    assert {name: (replication / name).read_bytes() for name in kept} == kept


def assert_maintenance_installed(result, env, cbi=False, dbt=False, ingestion=False):
    assert result.returncode == 0, result.stdout + result.stderr
    assert_started(env, cbi=cbi, dbt=dbt, ingestion=ingestion, maintenance=True)
    target = Path(env["ICEBERG_INSTALL_DIR"])
    commands = calls(env)
    registration = next(i for i, args in enumerate(commands) if "--extension" in args and "maintenance" in args)
    assert registration < next(i for i, args in enumerate(commands) if "up" in args)
    assert re.search(r"(?m)^PLATFORM_EXTENSIONS=(.*,)?maintenance=http://localhost:3013", (target / ".env").read_text())
    for name in (".env", ".env.bridge"):
        assert (target / "maintenance" / name).is_file()
        if sys.platform != "win32":
            assert (target / "maintenance" / name).stat().st_mode & 0o777 == 0o600
    config = (target / "maintenance/.env").read_text()
    assert "LAUNCHER_TOKEN=" in config and "MNT_PORT=3013" in config
    # The runner image comes with the images profile, before anything starts.
    pull = next(i for i, args in enumerate(commands) if args[-1] == "pull" and "images" in args
                and any(a.endswith("compose.yaml") and "maintenance" in a for a in args))
    assert pull < next(i for i, args in enumerate(commands) if "up" in args)
    output = result.stdout.split("is running.")[1]
    step = 3 + cbi + dbt + ingestion
    assert f"{step}. Keep tables healthy with Maintenance (beta)\n   http://localhost:3013\n" in output
    assert "MCP      http://localhost:3013/mcp, client ID iceberg-maintenance-mcp" in output
    assert "Skill    maintenance:" in output
    assert "docker compose -f maintenance/compose.yaml up -d --wait" in output
    stop = output.split("Stop")[1].split("\n")[0]
    assert stop.index("docker compose -f maintenance/compose.yaml down") < stop.index("docker compose -f compose.users.yaml down")
    return target / "maintenance"


def test_shell_installs_maintenance_only_when_asked(shell_installer):
    run, env = shell_installer
    env["ICEBERG_EXTENSIONS"] = "ingestion"
    result = run()
    assert_ingestion_installed(result, env)
    assert "Maintenance" not in result.stdout
    assert not (Path(env["ICEBERG_INSTALL_DIR"]) / "maintenance/.env").exists()
    assert not any("maintenance/compose.yaml" in " ".join(args) or "maintenance" in args for args in calls(env))


def test_shell_installs_maintenance_and_keeps_it_on_rerun(shell_installer):
    run, env = shell_installer
    env["ICEBERG_EXTENSIONS"] = "maintenance"
    maintenance = assert_maintenance_installed(run(), env)
    kept = {name: (maintenance / name).read_bytes() for name in (".env", ".env.bridge")}
    del env["ICEBERG_EXTENSIONS"]
    for log in ("TEST_DOCKER_LOG", "TEST_DOWNLOAD_LOG"):
        Path(env[log]).unlink()
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert_started(env, maintenance=True)
    assert not any("--extension" in args for args in calls(env))
    assert {name: (maintenance / name).read_bytes() for name in kept} == kept


def test_shell_installs_all_extensions(shell_installer):
    run, env = shell_installer
    env["ICEBERG_EXTENSIONS"] = "conversationalbi,dbt,ingestion,maintenance"
    result = run()
    assert_dbt_installed(result, env, cbi=True, ingestion=True, maintenance=True)
    assert_ingestion_installed(result, env, cbi=True, dbt=True, maintenance=True)
    assert_maintenance_installed(result, env, cbi=True, dbt=True, ingestion=True)
    stop = result.stdout.split("Stop")[-1].split("\n")[0]
    assert stop.index("maintenance/compose.yaml down") < stop.index("ingestion/compose.yaml down")
    assert stop.index("ingestion/compose.yaml down") < stop.index("dbt/compose.yaml down")


def test_shell_installs_evaluations_with_conversational_bi(shell_installer):
    run, env = shell_installer
    env["ICEBERG_EXTENSIONS"] = "conversationalbi,evaluations"
    env["LLM_MODEL"] = "test:flights"
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert_started(env, cbi=True, evaluations=True)
    target = Path(env["ICEBERG_INSTALL_DIR"])
    assert re.search(r"(?m)^PLATFORM_EXTENSIONS=(.*,)?evaluations=http://localhost:3012", (target / ".env").read_text())
    assert "EVAL_PORT=3012" in (target / "evaluations/.env").read_text()
    output = result.stdout.split("is running.")[1]
    assert "4. Check the agent's answers with Evaluations\n   http://localhost:3012\n" in output
    assert "MCP      http://localhost:3012/mcp, client ID iceberg-evaluations-mcp" in output
    stop = output.split("Stop")[1].split("\n")[0]
    assert stop.index("evaluations/compose.yaml down") < stop.index("conversationalbi/compose.yaml down")


def test_shell_refuses_evaluations_without_conversational_bi(shell_installer):
    run, env = shell_installer
    env["ICEBERG_EXTENSIONS"] = "evaluations"
    result = run()
    assert result.returncode != 0 and "add conversationalbi" in result.stderr
    assert not any("up" in args for args in calls(env))


def test_installers_pass_the_variables_conversational_bi_reads():
    shell = re.search(r"^cbi_variables='([^']*)'", (ROOT / "install.sh").read_text(), re.MULTILINE).group(1).split()
    powershell = re.findall(r"'([A-Z_]+)'", re.search(r"\$CbiVariables = @\(([^)]*)\)",
                                                       (ROOT / "install.ps1").read_text()).group(1))
    assert shell == powershell == list(CBI_VARIABLES)


@pytest.fixture
def powershell_installer(installer_env, tmp_path):
    if not POWERSHELL:
        pytest.skip("PowerShell is not available")
    harness = tmp_path / "harness.ps1"
    harness.write_text(r'''
$ErrorActionPreference = 'Stop'
function docker {
    ConvertTo-Json -InputObject @($args) -Compress | Add-Content $env:TEST_DOCKER_LOG
    $global:LASTEXITCODE = 0
    if ($env:TEST_FAIL -and $args -contains $env:TEST_FAIL) { $global:LASTEXITCODE = 1; return }
    if ($args[0] -eq 'info') { 'linux' }
    if ($args[0] -eq 'run') { & $env:TEST_PYTHON $env:TEST_FAKE_RUN @args }
}
function Invoke-WebRequest {
    param([switch]$UseBasicParsing, [string]$Uri, [string]$OutFile)
    Add-Content $env:TEST_DOWNLOAD_LOG $Uri
    Copy-Item (Join-Path $env:TEST_RELEASE ($Uri.Split('/')[-1])) $OutFile
}
try {
    # Exercise the documented Invoke-Expression entrypoint, including scope.
    Get-Content -Raw $env:TEST_INSTALLER | Invoke-Expression
} catch {
    Write-Output $_
    exit 1
}
''')
    script = tmp_path / "install.ps1"
    script.write_bytes(installer_source(ROOT, "install.ps1", installer_env["TEST_RELEASE_TAG"],
                                        installer_env["TEST_IMAGE_TAG"]))
    env = installer_env | {"TEST_INSTALLER": str(script)}

    def run():
        return subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(harness)],
                              env=env, text=True, capture_output=True, check=False, stdin=subprocess.DEVNULL)

    return run, env


@every_channel
def test_powershell_install_and_rerun_preserve_configuration(powershell_installer):
    run, env = powershell_installer
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert_started(env)
    target = Path(env["ICEBERG_INSTALL_DIR"])
    assert_next_steps(result.stdout, target)
    original = use_shared_origins(target)
    (target / "compose.yaml").write_text("previous config")
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert_rerun_hides_password(result.stdout, target)
    assert (target / ".env").read_bytes() == original
    assert (target / "compose.yaml.bak").read_text() == "previous config"


def test_powershell_checksum_failure_does_not_install(powershell_installer):
    run, env = powershell_installer
    archive = next(Path(env["TEST_RELEASE"]).glob("*.tar.gz"))
    archive.write_bytes(b"bad download")
    result = run()
    assert result.returncode != 0
    assert "checksum failed" in result.stdout + result.stderr
    assert not Path(env["ICEBERG_INSTALL_DIR"]).exists()
    assert not any("up" in args or "run" in args for args in calls(env))


def test_powershell_pull_failure_does_not_start_stacks(powershell_installer):
    run, env = powershell_installer
    env["TEST_FAIL"] = "pull"
    assert run().returncode != 0
    assert any("pull" in args for args in calls(env))
    assert not any("up" in args for args in calls(env))


def test_powershell_installs_all_extensions(powershell_installer):
    run, env = powershell_installer
    env["ICEBERG_EXTENSIONS"] = "conversationalbi,dbt,ingestion,maintenance"
    result = run()
    assert_dbt_installed(result, env, cbi=True, ingestion=True, maintenance=True)
    assert_ingestion_installed(result, env, cbi=True, dbt=True, maintenance=True)
    assert_maintenance_installed(result, env, cbi=True, dbt=True, ingestion=True)
    for log in ("TEST_DOCKER_LOG", "TEST_DOWNLOAD_LOG"):
        Path(env[log]).unlink()
    assert profiles(env) == ""
    del env["ICEBERG_EXTENSIONS"]
    assert run().returncode == 0
    assert_started(env, cbi=True, dbt=True, ingestion=True, maintenance=True)
    assert not any("--extension" in args for args in calls(env))


def test_powershell_installs_replication(powershell_installer):
    run, env = powershell_installer
    env["ICEBERG_EXTENSIONS"] = "replication"
    assert_replication_installed(run(), env)


def test_powershell_installs_pgadmin_and_keeps_it_on_rerun(powershell_installer):
    run, env = powershell_installer
    env["ICEBERG_EXTENSIONS"] = "pgadmin"
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert profiles(env) == "pgadmin"
    assert "http://localhost:5050" in result.stdout
    del env["ICEBERG_EXTENSIONS"]
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert profiles(env) == "pgadmin"


def test_powershell_conversational_bi_takes_the_model_from_the_environment(powershell_installer):
    run, env = powershell_installer
    env.update(LLM_MODEL="anthropic:claude-sonnet-5-5", ANTHROPIC_API_KEY="a" * 20)
    cbi = assert_cbi_installed(run(), env, "anthropic:claude-sonnet-5-5")
    assert "ANTHROPIC_API_KEY=" + "a" * 20 in (cbi / "llm.env").read_text()
    del env["LLM_MODEL"], env["ANTHROPIC_API_KEY"]
    kept = (cbi / "llm.env").read_bytes()
    for log in ("TEST_DOCKER_LOG", "TEST_DOWNLOAD_LOG"):
        Path(env[log]).unlink()
    assert run().returncode == 0
    assert_started(env, cbi=True)
    assert not any("--extension" in args for args in calls(env))
    assert (cbi / "llm.env").read_bytes() == kept


def check_machine_learning_install(run, env):
    env["ICEBERG_EXTENSIONS"] = "ml"
    env["LLM_MODEL"] = "anthropic:claude-sonnet-5-5"
    env["ANTHROPIC_API_KEY"] = "sk-ant-test-key"
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    # LLM_MODEL alone means Conversational BI; with ICEBERG_EXTENSIONS=ml it is Machine Learning's only.
    assert_started(env, ml=True)
    assert not (Path(env["ICEBERG_INSTALL_DIR"]) / "conversationalbi/.env").exists()
    target = Path(env["ICEBERG_INSTALL_DIR"])
    commands = calls(env)
    registration = next(i for i, args in enumerate(commands) if "--extension" in args and "ml" in args)
    assert registration < next(i for i, args in enumerate(commands) if "up" in args)
    assert re.search(r"(?m)^PLATFORM_EXTENSIONS=(.*,)?ml=http://localhost:3015", (target / ".env").read_text())
    config = (target / "ml/.env").read_text()
    assert "LAUNCHER_TOKEN=" in config and "RUNTIME_KEY=" in config and "ML_PORT=3015" in config
    llm = (target / "ml/llm.env").read_text()
    assert "LLM_MODEL=anthropic:claude-sonnet-5-5" in llm and "ANTHROPIC_API_KEY=sk-ant-test-key" in llm
    # The key never reaches a command line: the installer passes the variable's name only.
    assert not any("sk-ant-test-key" in " ".join(map(str, args)) for args in commands)
    pull = next(i for i, args in enumerate(commands) if args[-1] == "pull" and "images" in args
                and any(a.endswith("compose.yaml") and "/ml/" in a for a in args))
    assert pull < next(i for i, args in enumerate(commands) if "up" in args)
    output = result.stdout.split("is running.")[1]
    assert "Train and explain models with Machine Learning\n   http://localhost:3015\n" in output
    assert "Model    anthropic:claude-sonnet-5-5" in output
    assert "MCP      http://localhost:3015/mcp, client ID iceberg-ml-mcp" in output
    kept = {name: (target / "ml" / name).read_bytes() for name in (".env", ".env.bridge", "llm.env")}
    for name in ("ICEBERG_EXTENSIONS", "LLM_MODEL", "ANTHROPIC_API_KEY"):
        del env[name]
    for log in ("TEST_DOCKER_LOG", "TEST_DOWNLOAD_LOG"):
        Path(env[log]).unlink()
    rerun = run()
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert_started(env, ml=True)
    assert {name: (target / "ml" / name).read_bytes() for name in kept} == kept


def test_shell_installs_machine_learning_with_its_llm_and_keeps_it(shell_installer):
    check_machine_learning_install(*shell_installer)


def test_powershell_installs_machine_learning_with_its_llm_and_keeps_it(powershell_installer):
    check_machine_learning_install(*powershell_installer)


def test_shell_installs_machine_learning_only_when_asked(shell_installer):
    run, env = shell_installer
    env["ICEBERG_EXTENSIONS"] = "ingestion"
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Machine Learning" not in result.stdout
    assert not (Path(env["ICEBERG_INSTALL_DIR"]) / "ml/.env").exists()


def check_notebooks_install(run, env):
    env["ICEBERG_EXTENSIONS"] = "notebooks"
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert_started(env, notebooks=True)
    target = Path(env["ICEBERG_INSTALL_DIR"])
    commands = calls(env)
    registration = next(i for i, args in enumerate(commands) if "--extension" in args and "notebooks" in args)
    assert registration < next(i for i, args in enumerate(commands) if "up" in args)
    assert re.search(r"(?m)^PLATFORM_EXTENSIONS=(.*,)?notebooks=http://localhost:3016", (target / ".env").read_text())
    config = (target / "notebooks/.env").read_text()
    assert "LAUNCHER_TOKEN=" in config and "NOTEBOOKS_PORT=3016" in config
    pull = next(i for i, args in enumerate(commands) if args[-1] == "pull" and "images" in args
                and any(a.endswith("compose.yaml") and "/notebooks/" in a for a in args))
    assert pull < next(i for i, args in enumerate(commands) if "up" in args)
    output = result.stdout.split("is running.")[1]
    assert "Explore data in marimo Notebooks\n   http://localhost:3016\n" in output
    assert "MCP      http://localhost:3016/mcp, client ID iceberg-notebooks-mcp" in output
    kept = {name: (target / "notebooks" / name).read_bytes() for name in (".env", ".env.bridge")}
    del env["ICEBERG_EXTENSIONS"]
    for log in ("TEST_DOCKER_LOG", "TEST_DOWNLOAD_LOG"):
        Path(env[log]).unlink()
    rerun = run()
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert_started(env, notebooks=True)
    assert {name: (target / "notebooks" / name).read_bytes() for name in kept} == kept


def test_shell_installs_notebooks_and_keeps_it(shell_installer):
    check_notebooks_install(*shell_installer)


def test_powershell_installs_notebooks_and_keeps_it(powershell_installer):
    check_notebooks_install(*powershell_installer)

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

MODULE = Path(__file__).parents[2] / "scripts" / "lib" / "dbmap_compose.py"
SHELL = Path(__file__).parents[2] / "scripts" / "dbmap-compose.sh"


def write_executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def install_fakes(root: Path) -> Path:
    bindir = root / "bin"
    bindir.mkdir(exist_ok=True)
    write_executable(
        bindir / "docker",
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
log = Path(os.environ["DOCKER_LOG"])
fixture = json.loads(Path(os.environ["DOCKER_FIXTURE"]).read_text())
entry = {
    "argv": sys.argv[1:],
    "compose_project": os.environ.get("COMPOSE_PROJECT_NAME"),
    "profiles": os.environ.get("COMPOSE_PROFILES"),
    "deployment_project": os.environ.get("DBMAP_DEPLOYMENT_PROJECT"),
    "deployment_role": os.environ.get("DBMAP_DEPLOYMENT_ROLE"),
    "has_admin_token": "DBMAP_ADMIN_TOKEN" in os.environ,
    "has_compose_file": "COMPOSE_FILE" in os.environ,
}
with log.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(entry) + "\\n")
args = sys.argv[1:]
if args[:2] == ["compose", "--project-name"] and "config" in args:
    json.dump(fixture.get("config", {"name": args[2], "services": {}}), sys.stdout)
    raise SystemExit(0)
if args[:2] == ["ps", "-aq"]:
    project = ""
    if len(args) >= 4 and args[2] == "--filter" and args[3].startswith("label=com.docker.compose.project="):
        project = args[3].rsplit("=", 1)[1]
    ids = [
        item["Id"] for item in fixture.get("containers", [])
        if not project or item["Config"]["Labels"].get("com.docker.compose.project") == project
    ]
    print("\\n".join(ids))
    raise SystemExit(0)
if args[:1] == ["inspect"]:
    wanted = set(args[1:])
    json.dump([item for item in fixture.get("containers", []) if item["Id"] in wanted], sys.stdout)
    raise SystemExit(0)
if args[:2] == ["volume", "ls"]:
    project = args[-1].rsplit("=", 1)[1] if "--filter" in args else ""
    names = [
        item["Name"] for item in fixture.get("volumes", [])
        if not project or (item.get("Labels") or {}).get("com.docker.compose.project") == project
    ]
    print("\\n".join(names))
    raise SystemExit(0)
if args[:2] == ["volume", "inspect"]:
    wanted = set(args[2:])
    json.dump([item for item in fixture.get("volumes", []) if item["Name"] in wanted], sys.stdout)
    raise SystemExit(0)
if args[:2] == ["network", "ls"]:
    project = args[-1].rsplit("=", 1)[1] if "--filter" in args else ""
    names = [
        item["Name"] for item in fixture.get("networks", [])
        if not project or (item.get("Labels") or {}).get("com.docker.compose.project") == project
    ]
    print("\\n".join(names))
    raise SystemExit(0)
if args[:2] == ["network", "inspect"]:
    wanted = set(args[2:])
    json.dump([item for item in fixture.get("networks", []) if item["Name"] in wanted], sys.stdout)
    raise SystemExit(0)
if args[:1] == ["compose"] and "--dry-run" in args:
    sys.stdout.write(fixture.get("dry_run", ""))
    raise SystemExit(0)
if args[:1] == ["compose"]:
    raise SystemExit(0)
raise SystemExit(f"unexpected docker args: {args}")
""",
    )
    write_executable(
        bindir / "ss",
        """#!/usr/bin/env python3
import json, os
from pathlib import Path
fixture = json.loads(Path(os.environ["DOCKER_FIXTURE"]).read_text())
for listener in fixture.get("listeners", []):
    print(f"LISTEN 0 128 {listener} 0.0.0.0:*")
""",
    )
    return bindir


def container(identifier, project, config_file, service="hub", hub_variable=None, hub_id=None, labels=None, ports=None, image="dbmap-web:local"):
    merged = {
        "com.docker.compose.project": project,
        "com.docker.compose.project.config_files": config_file,
        "com.docker.compose.service": service,
    }
    if labels:
        merged.update(labels)
    environment = []
    if hub_variable and hub_id:
        environment.append(f"{hub_variable}={hub_id}")
    port_map = {}
    for host_ip, host_port in ports or []:
        port_map[f"{host_port}/tcp"] = [{"HostIp": host_ip, "HostPort": host_port}]
    return {
        "Id": identifier,
        "Name": f"/{project}-{service}-1",
        "Config": {"Labels": merged, "Env": environment, "Image": image},
        "NetworkSettings": {"Ports": port_map},
    }


def layout(tmp_path: Path, *, regional_project="dbmap-regional", local_project="dbmap-local-01", local_hub="hub-a", regional_hub="regional", local_profiles="operations,firmware-build", extra_targets=None, local_port="8443"):
    root = tmp_path / "dBmap"
    (root / "deploy" / "regional").mkdir(parents=True, exist_ok=True)
    template = Path(__file__).parents[2] / "deploy" / "regional" / "sp-security.json"
    (root / "deploy" / "regional" / "sp-security.json").write_text(
        template.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (root / "regional").mkdir(exist_ok=True)
    (root / "compose.yaml").write_text("name: test\nservices: {}\n", encoding="utf-8")
    (root / "regional" / "compose.yaml").write_text("name: test\nservices: {}\n", encoding="utf-8")
    (root / ".env").write_text(
        "\n".join([
            f"COMPOSE_PROJECT_NAME={local_project}",
            f"DBMAP_HUB_ID={local_hub}",
            f"COMPOSE_PROFILES={local_profiles}",
            "DBMAP_ADMIN_TOKEN=local-secret-token",
            f"DBMAP_HTTPS_PORT={local_port}",
        ]) + "\n",
        encoding="utf-8",
    )
    (root / "regional" / ".env").write_text(
        "\n".join([
            f"COMPOSE_PROJECT_NAME={regional_project}",
            f"REGIONAL_HUB_ID={regional_hub}",
            "REGIONAL_BOOTSTRAP_ADMIN_PASSWORD=regional-secret-token",
            "DBMAP_HTTPS_PORT=8444",
        ]) + "\n",
        encoding="utf-8",
    )
    targets = {
        "local-01": {
            "role": "local",
            "env_file": ".env",
            "compose_file": "compose.yaml",
            "hub_id_variable": "DBMAP_HUB_ID",
        },
        "regional": {
            "role": "regional",
            "env_file": "regional/.env",
            "compose_file": "regional/compose.yaml",
            "hub_id_variable": "REGIONAL_HUB_ID",
        },
    }
    if extra_targets:
        targets.update(extra_targets)
    (root / "deploy" / "compose-targets.json").write_text(json.dumps(targets), encoding="utf-8")
    return root


def config_for(project, ports):
    return {
        "name": project,
        "services": {
            "hub": {"image": "dbmap-hub:test", "build": {"context": "."}, "ports": ports},
            "web": {"image": "dbmap-web:local", "build": {"context": "."}},
            "mosquitto": {"image": "eclipse-mosquitto:latest"},
        },
    }


def run_compose(root: Path, args: list[str], fixture: dict, cwd: Path | None = None, parent_env: dict | None = None):
    bindir = install_fakes(root)
    log = root / "docker-log.jsonl"
    log.write_text("", encoding="utf-8")
    fixture_path = root / "fixture.json"
    fixture_path.write_text(json.dumps(fixture), encoding="utf-8")
    environment = os.environ.copy()
    environment.update(parent_env or {})
    environment["PATH"] = f"{bindir}{os.pathsep}{environment.get('PATH', '')}"
    environment["DBMAP_COMPOSE_ROOT"] = str(root)
    environment["DOCKER_LOG"] = str(log)
    environment["DOCKER_FIXTURE"] = str(fixture_path)
    completed = subprocess.run(
        [sys.executable, str(MODULE), *args],
        cwd=cwd or root,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
        stdin=subprocess.DEVNULL,
    )
    entries = []
    if log.exists():
        entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
    return completed, entries


def mutating(entries: list[dict]) -> list[list[str]]:
    commands = []
    for entry in entries:
        argv = entry["argv"]
        if "--dry-run" in argv:
            continue
        if argv[:1] == ["compose"] and any(
            part in {"up", "down", "start", "stop", "restart", "build", "create", "rm", "run", "exec", "pull"}
            for part in argv
        ):
            commands.append(argv)
    return commands


def test_regional_deployment_is_independent_of_directory_and_inherited_environment(tmp_path):
    root = layout(tmp_path)
    fixture = {
        "config": config_for("dbmap-regional", [{"published": "8444", "host_ip": "127.0.0.1"}]),
        "containers": [],
        "volumes": [],
        "networks": [],
    }
    parent = {
        "COMPOSE_PROJECT_NAME": "dbmap-local-01",
        "COMPOSE_PROFILES": "operations,firmware-build",
        "COMPOSE_FILE": str(root / "compose.yaml"),
        "COMPOSE_ENV_FILES": str(root / ".env"),
        "DBMAP_HUB_ID": "hub-a",
        "DBMAP_ADMIN_TOKEN": "inherited-secret-token",
        "REGIONAL_BOOTSTRAP_ADMIN_PASSWORD": "inherited-regional-secret",
    }
    for cwd in (root, root / "regional", tmp_path):
        completed, entries = run_compose(
            root,
            ["regional", "--dry-run", "up", "-d", "--build", "hub", "web"],
            fixture,
            cwd=cwd,
            parent_env=parent,
        )
        assert completed.returncode == 0, completed.stderr
        assert "Preflight: PASSED" in completed.stdout
        assert "Target:       regional" in completed.stdout
        assert "Project:      dbmap-regional" in completed.stdout
        assert "inherited-secret-token" not in completed.stdout
        assert "inherited-secret-token" not in completed.stderr
        assert "regional-secret-token" not in completed.stdout
        assert "local-secret-token" not in completed.stdout
        assert "Dry run:" in completed.stdout
        assert "--project-name dbmap-regional" in completed.stdout
        assert str(root / "regional" / "compose.yaml") in completed.stdout
        assert str(root / "regional" / ".env") in completed.stdout
        assert mutating(entries) == []
        assert entries
        assert all(entry["compose_project"] is None for entry in entries)
        assert all(entry["profiles"] is None for entry in entries)
        assert all(entry["deployment_project"] == "dbmap-regional" for entry in entries)
        assert all(entry["deployment_role"] == "regional" for entry in entries)
        assert all(entry["has_admin_token"] is False for entry in entries)
        assert all(entry["has_compose_file"] is False for entry in entries)


def test_local_targets_keep_their_own_project_profiles_and_ports(tmp_path):
    root = layout(tmp_path)
    local_env = root / ".env.local-02"
    local_env.write_text(
        "COMPOSE_PROJECT_NAME=dbmap-local-02\nDBMAP_HUB_ID=hub-b\nCOMPOSE_PROFILES=firmware-build\nDBMAP_ADMIN_TOKEN=second-secret\n",
        encoding="utf-8",
    )
    (root / "compose.local-02.yaml").write_text("name: test\nservices: {}\n", encoding="utf-8")
    extra = {
        "local-02": {
            "role": "local",
            "env_file": ".env.local-02",
            "compose_file": "compose.local-02.yaml",
            "hub_id_variable": "DBMAP_HUB_ID",
        }
    }
    root = layout(tmp_path, extra_targets=extra)
    local_env = root / ".env.local-02"
    local_env.write_text(
        "COMPOSE_PROJECT_NAME=dbmap-local-02\nDBMAP_HUB_ID=hub-b\nCOMPOSE_PROFILES=firmware-build\nDBMAP_ADMIN_TOKEN=second-secret\n",
        encoding="utf-8",
    )
    (root / "compose.local-02.yaml").write_text("name: test\nservices: {}\n", encoding="utf-8")
    parent = {"COMPOSE_PROFILES": "operations,firmware-build", "DBMAP_ADMIN_TOKEN": "inherited-secret-token"}
    first, first_log = run_compose(
        root,
        ["local-01", "--dry-run", "up", "-d", "hub"],
        {"config": config_for("dbmap-local-01", [{"published": "8443", "host_ip": "127.0.0.1"}])},
        parent_env=parent,
    )
    second, second_log = run_compose(
        root,
        ["local-02", "--dry-run", "up", "-d", "hub"],
        {"config": config_for("dbmap-local-02", [{"published": "8445", "host_ip": "127.0.0.1"}])},
        parent_env=parent,
    )
    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert "Project:      dbmap-local-01" in first.stdout
    assert "Hub ID:       hub-a" in first.stdout
    assert "Project:      dbmap-local-02" in second.stdout
    assert "Hub ID:       hub-b" in second.stdout
    assert first_log[0]["profiles"] == "operations,firmware-build"
    assert second_log[0]["profiles"] == "firmware-build"
    assert all(entry["has_admin_token"] is False for entry in [*first_log, *second_log])
    assert "second-secret" not in second.stdout


def test_missing_environment_and_unknown_target_fail(tmp_path):
    root = layout(tmp_path)
    (root / "regional" / ".env").unlink()
    missing, _ = run_compose(root, ["regional", "check"], {})
    unknown, _ = run_compose(root, ["no-such-hub", "check"], {})
    assert missing.returncode == 1
    assert "Environment file is missing" in missing.stderr
    assert unknown.returncode == 1
    assert "Unknown deployment target" in unknown.stderr
    bare = subprocess.run([sys.executable, str(MODULE)], text=True, capture_output=True, check=False)
    assert bare.returncode == 2


def test_existing_local_project_rejects_regional_request(tmp_path):
    root = layout(tmp_path, regional_project="dbmap-local-01")
    local_file = str(root / "compose.yaml")
    fixture = {
        "containers": [
            container("local", "dbmap-local-01", local_file, hub_variable="DBMAP_HUB_ID", hub_id="hub-a")
        ]
    }
    completed, entries = run_compose(root, ["regional", "up", "-d", "--build", "hub", "web"], fixture)
    assert completed.returncode == 1
    assert "COMPOSE_PROJECT_NAME dbmap-local-01 is used by local-01 and regional." in completed.stderr
    assert mutating(entries) == []


def test_existing_regional_project_rejects_local_request(tmp_path):
    root = layout(tmp_path, local_project="dbmap-regional", local_hub="regional")
    regional_file = str(root / "regional" / "compose.yaml")
    fixture = {
        "containers": [
            container(
                "regional",
                "dbmap-regional",
                regional_file,
                hub_variable="REGIONAL_HUB_ID",
                hub_id="regional",
                image="dbmap-regional-web",
            )
        ]
    }
    completed, entries = run_compose(root, ["local-01", "up", "-d", "hub"], fixture)
    assert completed.returncode == 1
    assert "COMPOSE_PROJECT_NAME dbmap-regional is used by local-01 and regional." in completed.stderr
    assert mutating(entries) == []


def test_conflicting_hub_id_volume_ownership_and_unlabeled_adoption(tmp_path):
    root = layout(tmp_path)
    local_file = str(root / "compose.yaml")
    conflict, conflict_log = run_compose(
        root,
        ["local-01", "up", "-d", "hub"],
        {
            "containers": [
                container("local", "dbmap-local-01", local_file, hub_variable="DBMAP_HUB_ID", hub_id="other-hub")
            ]
        },
    )
    assert conflict.returncode == 1
    assert "DBMAP_HUB_ID does not match" in conflict.stderr
    assert "other-hub" not in conflict.stderr
    assert mutating(conflict_log) == []

    volume, volume_log = run_compose(
        root,
        ["local-01", "up", "-d", "hub"],
        {
            "containers": [
                container("local", "dbmap-local-01", local_file, hub_variable="DBMAP_HUB_ID", hub_id="hub-a")
            ],
            "volumes": [
                {
                    "Name": "dbmap-local-01_bootstrap-data",
                    "Labels": {
                        "com.docker.compose.project": "dbmap-local-01",
                        "com.docker.compose.volume": "bootstrap-data",
                        "io.dbmap.deployment.role": "regional",
                        "io.dbmap.deployment.instance": "regional",
                        "io.dbmap.deployment.project": "dbmap-local-01",
                        "io.dbmap.deployment.hub_id": "regional",
                    },
                }
            ],
        },
    )
    assert volume.returncode == 1
    assert "bootstrap-data" in volume.stderr
    assert mutating(volume_log) == []

    adopted, adopted_log = run_compose(
        root,
        ["local-01", "--dry-run", "up", "-d", "hub"],
        {
            "config": config_for("dbmap-local-01", [{"published": "8443", "host_ip": "127.0.0.1"}]),
            "containers": [
                container(
                    "local",
                    "dbmap-local-01",
                    local_file,
                    hub_variable="DBMAP_HUB_ID",
                    hub_id="hub-a",
                    ports=[("127.0.0.1", "8443")],
                )
            ],
            "volumes": [
                {
                    "Name": "dbmap-local-01_bootstrap-data",
                    "Labels": {
                        "com.docker.compose.project": "dbmap-local-01",
                        "com.docker.compose.volume": "bootstrap-data",
                    },
                }
            ],
            "listeners": ["127.0.0.1:8443"],
        },
    )
    assert adopted.returncode == 0, adopted.stderr
    assert "Preflight: PASSED" in adopted.stdout
    assert mutating(adopted_log) == []


def test_port_conflicts_ignore_the_same_project(tmp_path):
    root = layout(tmp_path)
    foreign = container(
        "other",
        "another-project",
        "/elsewhere/compose.yaml",
        ports=[("127.0.0.1", "8444")],
        image="example:latest",
    )
    blocked, blocked_log = run_compose(
        root,
        ["regional", "up", "-d", "nginx"],
        {
            "config": config_for("dbmap-regional", [{"published": "8444", "host_ip": "127.0.0.1"}]),
            "containers": [foreign],
        },
    )
    assert blocked.returncode == 1
    assert "Port 8444" in blocked.stderr
    assert mutating(blocked_log) == []

    owned = container(
        "regional",
        "dbmap-regional",
        str(root / "regional" / "compose.yaml"),
        hub_variable="REGIONAL_HUB_ID",
        hub_id="regional",
        ports=[("127.0.0.1", "8444")],
        image="dbmap-regional-web",
    )
    allowed, _ = run_compose(
        root,
        ["regional", "--dry-run", "up", "-d", "nginx"],
        {
            "config": config_for("dbmap-regional", [{"published": "8444", "host_ip": "127.0.0.1"}]),
            "containers": [owned],
            "listeners": ["127.0.0.1:8444"],
        },
    )
    assert allowed.returncode == 0, allowed.stderr

    collision, collision_log = run_compose(
        root,
        ["regional", "up", "-d", "web"],
        {
            "config": config_for("dbmap-regional", [{"published": "8446", "host_ip": "127.0.0.1"}]),
            "containers": [
                container("local", "dbmap-local-01", str(root / "compose.yaml"), image="dbmap-web:local")
            ],
        },
    )
    assert collision.returncode == 1
    assert "dbmap-web:local" in collision.stderr
    assert mutating(collision_log) == []


def test_cli_overrides_and_volume_deletion_are_rejected(tmp_path):
    root = layout(tmp_path)
    override, override_log = run_compose(
        root,
        ["regional", "up", "-d", "--project-name", "dbmap-local-01", "hub"],
        {},
    )
    assert override.returncode == 1
    assert "cannot override" in override.stderr
    assert override_log == []

    deleted, deleted_log = run_compose(root, ["regional", "down", "-v"], {})
    assert deleted.returncode == 1
    assert "Refusing to delete volumes" in deleted.stderr
    assert mutating(deleted_log) == []

    shell = subprocess.run(
        [str(SHELL), "regional", "down", "-v"],
        cwd=tmp_path,
        env={**os.environ, "DBMAP_COMPOSE_ROOT": str(root), "PATH": os.environ["PATH"]},
        text=True,
        capture_output=True,
        check=False,
    )
    assert shell.returncode == 1
    assert "Refusing to delete volumes" in shell.stderr


def test_failed_preflight_and_dry_run_do_not_change_docker_resources(tmp_path):
    root = layout(tmp_path, regional_project="dbmap-local-01")
    fixture = {
        "containers": [
            container("local", "dbmap-local-01", str(root / "compose.yaml"), hub_variable="DBMAP_HUB_ID", hub_id="hub-a")
        ]
    }
    failed, failed_log = run_compose(root, ["regional", "up", "-d", "--build", "hub", "web"], fixture)
    clean = layout(tmp_path / "clean")
    dry, dry_log = run_compose(clean, ["local-01", "--dry-run", "up", "-d", "hub"], {"config": config_for("dbmap-local-01", [])})
    assert failed.returncode == 1
    assert mutating(failed_log) == []
    assert dry.returncode == 0, dry.stderr
    assert "No Docker resources were modified." in dry.stdout
    assert mutating(dry_log) == []


def test_compose_files_do_not_add_deployment_labels():
    root = Path(__file__).parents[2]
    for relative in ("compose.yaml", "regional/compose.yaml"):
        text = (root / relative).read_text(encoding="utf-8")
        assert "io.dbmap.deployment" not in text
        assert "x-deployment-labels" not in text
        assert "DBMAP_DEPLOYMENT_PROJECT" in text


def test_up_rejects_network_replacement_and_dependency_recreation(tmp_path):
    root = layout(tmp_path)
    network, network_log = run_compose(
        root,
        ["regional", "up", "-d", "hub"],
        {
            "config": config_for("dbmap-regional", []),
            "dry_run": " DRY-RUN MODE -  Network dbmap-regional_default  Removed\n",
        },
    )
    assert network.returncode == 1
    assert "dbmap-regional_default" in network.stderr
    assert "No containers, images, networks or volumes were modified." in network.stderr
    assert mutating(network_log) == []

    dependency, dependency_log = run_compose(
        root,
        ["local-01", "up", "-d", "--build", "hub"],
        {
            "config": config_for("dbmap-local-01", []),
            "dry_run": " DRY-RUN MODE -  Container dbmap-local-01-mosquitto-1  Recreate\n",
        },
    )
    assert dependency.returncode == 1
    assert "dbmap-local-01-mosquitto-1" in dependency.stderr
    assert mutating(dependency_log) == []


def _check_fixture(project):
    return {
        "config": config_for(project, []),
        "containers": [],
        "volumes": [],
        "networks": [],
    }


def test_one_enabled_installation_selects_local_01(tmp_path):
    root = layout(tmp_path)
    completed, _entries = run_compose(root, ["check"], _check_fixture("dbmap-local-01"))
    assert completed.returncode == 0, completed.stderr
    assert "Target:       local-01" in completed.stdout
    assert "Project:      dbmap-local-01" in completed.stdout
    assert "Compose file: " + str(root / "compose.yaml") in completed.stdout


def test_local_alias_and_explicit_disabled_target_keep_project_identity(tmp_path):
    root = layout(tmp_path, extra_targets={
        "local-02": {
            "role": "local",
            "env_file": ".env.local-02",
            "compose_file": "compose.yaml",
            "hub_id_variable": "DBMAP_HUB_ID",
        }
    })
    (root / ".env.local-02").write_text(
        "COMPOSE_PROJECT_NAME=dbmap-local-02\nDBMAP_HUB_ID=hub-b\n",
        encoding="utf-8",
    )
    aliased, _entries = run_compose(root, ["local", "check"], _check_fixture("dbmap-local-01"))
    assert aliased.returncode == 0, aliased.stderr
    assert "Project:      dbmap-local-01" in aliased.stdout
    disabled, _entries = run_compose(root, ["local-02", "check"], _check_fixture("dbmap-local-02"))
    assert disabled.returncode == 0, disabled.stderr
    assert "Target:       local-02" in disabled.stdout
    assert "Project:      dbmap-local-02" in disabled.stdout
    (root / ".env").write_text(
        (root / ".env").read_text(encoding="utf-8") + "LOCAL_02_ENABLED=true\n",
        encoding="utf-8",
    )
    ambiguous, _entries = run_compose(root, ["local", "check"], _check_fixture("dbmap-local-01"))
    assert ambiguous.returncode == 1
    assert "only enabled Local" in ambiguous.stderr


def test_multiple_enabled_installations_do_not_guess_a_compose_target(tmp_path):
    root = layout(tmp_path)
    (root / ".env").write_text(
        (root / ".env").read_text(encoding="utf-8") + "REGIONAL_ENABLED=true\n",
        encoding="utf-8",
    )
    missing, _entries = run_compose(root, ["check"], _check_fixture("dbmap-local-01"))
    assert missing.returncode == 1
    assert "Pass an explicit target" in missing.stderr
    explicit, _entries = run_compose(root, ["regional", "check"], _check_fixture("dbmap-regional"))
    assert explicit.returncode == 0, explicit.stderr
    assert "Project:      dbmap-regional" in explicit.stdout


def test_regional_check_creates_a_missing_security_file_and_stops_before_docker_when_invalid(tmp_path):
    root = layout(tmp_path)
    created, entries = run_compose(root, ["regional", "check"], _check_fixture("dbmap-regional"))
    assert created.returncode == 0, created.stderr
    destination = root / "deployments" / "regional" / "sp-security.json"
    assert destination.is_file()
    assert "Created deployments/regional/sp-security.json" in created.stdout
    assert entries
    again, _entries = run_compose(root, ["regional", "check"], _check_fixture("dbmap-regional"))
    assert again.returncode == 0, again.stderr
    assert "matches the generated configuration" in again.stdout
    (root / ".env").write_text("COMPOSE_PROJECT_NAME=dbmap-local-01\n", encoding="utf-8")
    rejected, rejected_log = run_compose(root, ["regional", "check"], _check_fixture("dbmap-regional"))
    assert rejected.returncode == 1
    assert "DBMAP_HUB_ID" in rejected.stderr
    assert rejected_log == []


def test_current_catalog_preserves_local_and_regional_identity() -> None:
    root = Path(__file__).resolve().parents[2]
    catalog = json.loads((root / "deploy" / "compose-targets.json").read_text(encoding="utf-8"))
    assert catalog["local-01"] == {
        "role": "local",
        "env_file": "deployments/local-01/.env",
        "compose_file": "compose.yaml",
        "hub_id_variable": "DBMAP_HUB_ID",
    }
    assert catalog["regional"]["env_file"] == "deployments/regional/.env"
    assert catalog["regional"]["compose_file"] == "regional/compose.yaml"
    assert catalog["local-02"]["compose_file"] == "compose.yaml"
    assert catalog["local-02"]["env_file"] == "deployments/local-02/.env"
    local_compose = (root / "compose.yaml").read_text(encoding="utf-8")
    assert "image: ${DBMAP_DEPLOYMENT_PROJECT}-web:local" in local_compose
    assert "./${DBMAP_INSTALL_DIR:-.}/shared/hub/certs" in local_compose
    assert "${DBMAP_DEPLOYMENT_PROJECT}-mosquitto:local" in local_compose
    for name in (
        "mosquitto-data:",
        "mqtt-telemetry:",
        "bootstrap-data:",
        "operations-data:",
        "firmware-catalog:",
        "firmware-artifacts:",
        "observations-data:",
        "opa-private:",
        "firmware-private:",
    ):
        assert name in local_compose
    regional_compose = (root / "regional" / "compose.yaml").read_text(encoding="utf-8")
    assert "regional-data:" in regional_compose
    assert "regional-firmware:" in regional_compose

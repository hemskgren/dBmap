"""Deployment safety tests that run real Docker Compose in disposable projects."""

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

MODULE = Path(__file__).parents[2] / "scripts" / "lib" / "dbmap_compose.py"
PROTECTED_PROJECTS = {"dbmap-local-01", "dbmap-regional"}

OLD_COMPOSE = """
services:
  broker:
    image: busybox:1.36
    command: ["sh", "-c", "touch /data/marker && sleep 3600"]
    restart: "no"
    volumes: ["data:/data"]
  hub:
    image: busybox:1.36
    command: ["sleep", "3600"]
    depends_on:
      broker:
        condition: service_started
    restart: "no"
  web:
    image: busybox:1.36
    command: ["sleep", "3600"]
    restart: "no"
networks:
  default: {}
volumes:
  data: {}
"""

ADOPTED_COMPOSE = (
    "name: ${DBMAP_DEPLOYMENT_PROJECT:?Set DBMAP_DEPLOYMENT_PROJECT "
    "with scripts/dbmap-compose.sh}\n"
    + OLD_COMPOSE
)

HUB_UPDATE = ADOPTED_COMPOSE.replace(
    '  hub:\n    image: busybox:1.36\n    command: ["sleep", "3600"]\n',
    '  hub:\n    image: busybox:1.36\n    command: ["sleep", "3601"]\n',
    1,
)

WEB_UPDATE = HUB_UPDATE.replace(
    '  web:\n    image: busybox:1.36\n    command: ["sleep", "3600"]\n',
    '  web:\n    image: busybox:1.36\n    command: ["sleep", "3601"]\n',
    1,
)

LABELED_NETWORK_COMPOSE = ADOPTED_COMPOSE.replace(
    "networks:\n  default: {}",
    "networks:\n  default:\n    labels:\n      io.dbmap.deployment.role: local\n",
)


def docker_available() -> bool:
    result = subprocess.run(["docker", "info"], text=True, capture_output=True, check=False)
    return result.returncode == 0


pytestmark = pytest.mark.skipif(not docker_available(), reason="Docker is not available")


def assert_disposable(project: str) -> None:
    if project in PROTECTED_PROJECTS or not project.startswith("dbmap-adopt-"):
        raise RuntimeError(f"Refusing to operate on {project}")


def compose(project: str, compose_file: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    assert_disposable(project)
    return subprocess.run(
        ["docker", "compose", "--project-name", project, "--file", str(compose_file), *arguments],
        text=True,
        capture_output=True,
        check=False,
    )


def write_target(
    root: Path,
    target: str,
    role: str,
    project: str,
    env_name: str,
    compose_name: str,
    hub_variable: str,
    hub_id: str,
    compose_text: str,
) -> Path:
    (root / "deploy").mkdir(parents=True, exist_ok=True)
    compose_file = root / compose_name
    compose_file.write_text(compose_text, encoding="utf-8")
    (root / env_name).write_text(
        f"COMPOSE_PROJECT_NAME={project}\n{hub_variable}={hub_id}\nDBMAP_ADMIN_TOKEN=local-secret-token\n",
        encoding="utf-8",
    )
    catalog = {
        target: {
            "role": role,
            "env_file": env_name,
            "compose_file": compose_name,
            "hub_id_variable": hub_variable,
        }
    }
    (root / "deploy" / "compose-targets.json").write_text(json.dumps(catalog), encoding="utf-8")
    return compose_file


def inspect_created(project: str, service: str) -> str:
    result = subprocess.run(
        ["docker", "inspect", "--format", "{{.Id}} {{.Created}}", f"{project}-{service}-1"],
        text=True,
        capture_output=True,
        check=True,
    )
    return result.stdout.strip()


def network_identity(project: str) -> str:
    result = subprocess.run(
        ["docker", "network", "inspect", "--format", "{{.Id}} {{.Created}}", f"{project}_default"],
        text=True,
        capture_output=True,
        check=True,
    )
    return result.stdout.strip()


def marker_exists(project: str) -> bool:
    result = subprocess.run(
        ["docker", "exec", f"{project}-broker-1", "test", "-f", "/data/marker"],
        text=True,
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


def run_wrapper(root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment.update(
        {
            "COMPOSE_PROJECT_NAME": "dbmap-local-01",
            "COMPOSE_PROFILES": "operations,firmware-build",
            "COMPOSE_FILE": "/tmp/wrong-compose.yaml",
            "DBMAP_HUB_ID": "inherited-hub",
            "DBMAP_ADMIN_TOKEN": "inherited-secret-token",
            "DBMAP_COMPOSE_ROOT": str(root),
        }
    )
    return subprocess.run(
        [sys.executable, str(MODULE), *arguments],
        cwd=Path("/tmp"),
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )


def remove_project(project: str, compose_file: Path) -> None:
    assert_disposable(project)
    subprocess.run(
        ["docker", "compose", "--project-name", project, "--file", str(compose_file), "down", "-v", "--remove-orphans"],
        env={
            "PATH": os.environ.get("PATH", ""),
            "HOME": os.environ.get("HOME", ""),
            "DBMAP_DEPLOYMENT_PROJECT": project,
        },
        text=True,
        capture_output=True,
        check=False,
    )


def test_adoption_keeps_networks_volumes_and_unrequested_services(tmp_path: Path):
    project = f"dbmap-adopt-{uuid.uuid4().hex[:8]}"
    root = tmp_path / "adopt"
    compose_file = write_target(
        root,
        "stack",
        "local",
        project,
        ".env",
        "compose.yaml",
        "DBMAP_HUB_ID",
        "se-sth-01",
        OLD_COMPOSE,
    )
    try:
        started = compose(project, compose_file, "up", "-d")
        assert started.returncode == 0, started.stderr
        before = {
            "broker": inspect_created(project, "broker"),
            "hub": inspect_created(project, "hub"),
            "web": inspect_created(project, "web"),
            "network": network_identity(project),
        }
        assert marker_exists(project)

        compose_file.write_text(ADOPTED_COMPOSE, encoding="utf-8")
        adopted = run_wrapper(root, "stack", "up", "-d", "hub")
        assert adopted.returncode == 0, adopted.stderr
        assert "inherited-secret-token" not in adopted.stdout + adopted.stderr
        assert project in adopted.stdout
        assert inspect_created(project, "broker") == before["broker"]
        assert inspect_created(project, "hub") == before["hub"]
        assert inspect_created(project, "web") == before["web"]
        assert network_identity(project) == before["network"]
        assert marker_exists(project)

        compose_file.write_text(HUB_UPDATE, encoding="utf-8")
        hub_update = run_wrapper(root, "stack", "up", "-d", "hub")
        assert hub_update.returncode == 0, hub_update.stderr
        assert inspect_created(project, "hub") != before["hub"]
        assert inspect_created(project, "broker") == before["broker"]
        assert inspect_created(project, "web") == before["web"]
        assert network_identity(project) == before["network"]
        assert marker_exists(project)
        hub_after = inspect_created(project, "hub")

        compose_file.write_text(WEB_UPDATE, encoding="utf-8")
        web_update = run_wrapper(root, "stack", "up", "-d", "web")
        assert web_update.returncode == 0, web_update.stderr
        assert inspect_created(project, "web") != before["web"]
        assert inspect_created(project, "hub") == hub_after
        assert inspect_created(project, "broker") == before["broker"]
        assert network_identity(project) == before["network"]
        assert marker_exists(project)
    finally:
        remove_project(project, compose_file)


def test_labeled_network_plan_stops_before_any_container_changes(tmp_path: Path):
    project = f"dbmap-adopt-{uuid.uuid4().hex[:8]}"
    root = tmp_path / "labeled"
    compose_file = write_target(
        root,
        "stack",
        "local",
        project,
        ".env",
        "compose.yaml",
        "DBMAP_HUB_ID",
        "se-sth-01",
        OLD_COMPOSE,
    )
    try:
        started = compose(project, compose_file, "up", "-d")
        assert started.returncode == 0, started.stderr
        before = {
            "broker": inspect_created(project, "broker"),
            "hub": inspect_created(project, "hub"),
            "web": inspect_created(project, "web"),
            "network": network_identity(project),
        }
        compose_file.write_text(LABELED_NETWORK_COMPOSE, encoding="utf-8")
        rejected = run_wrapper(root, "stack", "up", "-d", "hub")
        assert rejected.returncode == 1, rejected.stdout
        assert "replace network" in rejected.stderr
        assert inspect_created(project, "broker") == before["broker"]
        assert inspect_created(project, "hub") == before["hub"]
        assert inspect_created(project, "web") == before["web"]
        assert network_identity(project) == before["network"]
        assert marker_exists(project)
    finally:
        remove_project(project, compose_file)


def test_local_and_regional_targets_update_independently(tmp_path: Path):
    created: list[tuple[str, Path]] = []
    try:
        for target, role, variable, hub_id, env_name, compose_name in (
            ("local-01", "local", "DBMAP_HUB_ID", "se-sth-01", ".env", "compose.yaml"),
            ("regional", "regional", "REGIONAL_HUB_ID", "regional", "regional.env", "regional-compose.yaml"),
        ):
            project = f"dbmap-adopt-{uuid.uuid4().hex[:8]}"
            root = tmp_path / target
            compose_file = write_target(
                root,
                target,
                role,
                project,
                env_name,
                compose_name,
                variable,
                hub_id,
                OLD_COMPOSE,
            )
            created.append((project, compose_file))
            started = compose(project, compose_file, "up", "-d")
            assert started.returncode == 0, started.stderr
            before_web = inspect_created(project, "web")
            before_broker = inspect_created(project, "broker")
            before_network = network_identity(project)
            compose_file.write_text(HUB_UPDATE, encoding="utf-8")
            updated = run_wrapper(root, target, "up", "-d", "hub")
            assert updated.returncode == 0, updated.stderr
            assert f"Project:      {project}" in updated.stdout
            assert "inherited-secret-token" not in updated.stdout + updated.stderr
            assert inspect_created(project, "web") == before_web
            assert inspect_created(project, "broker") == before_broker
            assert network_identity(project) == before_network
            assert marker_exists(project)
    finally:
        for project, compose_file in created:
            remove_project(project, compose_file)

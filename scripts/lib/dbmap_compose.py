#!/usr/bin/env python3
"""Run Docker Compose for one dBmap deployment with an isolated environment.

The target name selects the role, Compose file, and environment file. Project
name and Hub ID are read from that environment file. Inherited shell variables
are not passed through.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import installation
import regional_security

IDENTITY_LABEL = "io.dbmap.deployment."
PROJECT_LABEL = "com.docker.compose.project"
CONFIG_LABEL = "com.docker.compose.project.config_files"
SERVICE_LABEL = "com.docker.compose.service"
VOLUME_LABEL = "com.docker.compose.volume"
NETWORK_LABEL = "com.docker.compose.network"
PROJECT_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
READ_ONLY = {"ps", "logs", "images", "top", "port", "events", "version", "help"}
COMPOSE_COMMANDS = READ_ONLY | {
    "build",
    "check",
    "config",
    "convert",
    "cp",
    "create",
    "down",
    "exec",
    "kill",
    "pause",
    "pull",
    "push",
    "restart",
    "rm",
    "run",
    "scale",
    "start",
    "stop",
    "unpause",
    "up",
    "wait",
}
VALUE_FLAGS = {"--timeout", "-t", "--scale", "--wait-timeout"}
PASSTHROUGH = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TERM",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TMP",
    "TEMP",
    "XDG_RUNTIME_DIR",
    "XDG_CONFIG_HOME",
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_CERT_PATH",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CONFIG",
    "DOCKER_CONTENT_TRUST",
    "BUILDKIT_HOST",
    "BUILDKIT_PROGRESS",
    "SSH_AUTH_SOCK",
    "SSH_AGENT_PID",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "DOCKER_FIXTURE",
    "DOCKER_LOG",
)
FORBIDDEN_ARGS = {
    "-p",
    "--project-name",
    "--env-file",
    "-f",
    "--file",
    "--project-directory",
    "--profile",
    "--profiles",
}
PUBLIC_IMAGES = {
    "eclipse-mosquitto",
    "openpolicyagent/opa",
    "alpine",
}


class DeploymentError(Exception):
    """The deployment must stop before Docker resources are changed."""


@dataclass(frozen=True)
class Target:
    name: str
    role: str
    env_file: Path
    compose_file: Path
    hub_id_variable: str
    project: str
    hub_id: str
    profiles: str


def repo_root() -> Path:
    override = os.environ.get("DBMAP_COMPOSE_ROOT")
    if override:
        return Path(override).resolve()
    return Path(__file__).resolve().parents[2]


def parse_env_file(path: Path) -> dict[str, str]:
    return installation.parse_env_file(path)


def target_from_installation(selected: installation.Installation) -> Target:
    if not selected.env_file.is_file():
        raise DeploymentError(f"Environment file is missing: {selected.env_file}")
    if not selected.compose_file.is_file():
        raise DeploymentError(f"Compose file is missing: {selected.compose_file}")
    values = parse_env_file(selected.env_file)
    project = values.get("COMPOSE_PROJECT_NAME", "").strip().lower()
    hub_id = values.get(selected.hub_id_variable, "").strip()
    if not PROJECT_NAME.fullmatch(project):
        raise DeploymentError(
            f"COMPOSE_PROJECT_NAME in {selected.env_file} must be an explicit project name."
        )
    if not hub_id:
        raise DeploymentError(f"{selected.hub_id_variable} in {selected.env_file} must be set.")
    return Target(
        name=selected.name,
        role=selected.role,
        env_file=selected.env_file,
        compose_file=selected.compose_file,
        hub_id_variable=selected.hub_id_variable,
        project=project,
        hub_id=hub_id,
        profiles=values.get("COMPOSE_PROFILES", "").strip(),
    )


def load_target(root: Path, name: str) -> Target:
    try:
        selected = installation.resolve_installation(root, explicit=name, interactive=False)
    except installation.InstallationError as exc:
        raise DeploymentError(str(exc)) from exc
    return target_from_installation(selected)


def split_invocation(arguments: list[str]) -> tuple[str | None, list[str]]:
    """Separate an explicit target from Compose arguments.

    A catalog name, the ``local`` alias, or any other non-command token is an
    explicit target. Compose commands and flags leave the target implicit.
    """
    if not arguments:
        return None, []
    token = arguments[0]
    if token.startswith("-") or token in COMPOSE_COMMANDS:
        return None, arguments
    return token, arguments[1:]


def application_source_revision(start: Path) -> str:
    """Git commit of the application being built. Empty when git cannot answer."""
    supplied = os.environ.get("SP_APPLICATION_REVISION", "")
    if re.fullmatch(r"[0-9a-f]{40}", supplied):
        return supplied
    try:
        result = subprocess.run(
            ["git", "-C", str(start), "rev-parse", "HEAD"],
            check=False, capture_output=True, text=True,
        )
    except OSError:
        return ""
    revision = result.stdout.strip()
    if result.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", revision):
        return revision
    return ""


def isolated_environment(target: Target) -> dict[str, str]:
    """Environment for Docker. Parent deployment variables are not copied."""
    environment = {key: os.environ[key] for key in PASSTHROUGH if os.environ.get(key)}
    environment["SP_APPLICATION_REVISION"] = application_source_revision(target.compose_file.parent)
    environment["DBMAP_DEPLOYMENT_ROLE"] = target.role
    environment["DBMAP_DEPLOYMENT_INSTANCE"] = target.name
    environment["DBMAP_DEPLOYMENT_PROJECT"] = target.project
    environment["DBMAP_DEPLOYMENT_HUB_ID"] = target.hub_id
    if target.profiles:
        environment["COMPOSE_PROFILES"] = target.profiles
    return environment


def compose_command(target: Target, arguments: list[str]) -> list[str]:
    return [
        "docker",
        "compose",
        "--project-name",
        target.project,
        "--project-directory",
        str(target.compose_file.parent),
        "--env-file",
        str(target.env_file),
        "--file",
        str(target.compose_file),
        *arguments,
    ]


def run_command(command: list[str], environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        env=environment,
        text=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        check=False,
    )


def docker_inspect(ids: list[str], environment: dict[str, str]) -> list[dict]:
    if not ids:
        return []
    result = run_command(["docker", "inspect", *ids], environment)
    if result.returncode != 0:
        raise DeploymentError("Could not inspect Docker containers.")
    payload = json.loads(result.stdout or "[]")
    if not isinstance(payload, list):
        raise DeploymentError("Docker inspect returned an unexpected response.")
    return payload


def project_containers(target: Target, environment: dict[str, str]) -> list[dict]:
    listed = run_command(
        ["docker", "ps", "-aq", "--filter", f"label={PROJECT_LABEL}={target.project}"],
        environment,
    )
    if listed.returncode != 0:
        raise DeploymentError("Could not list containers for the Compose project.")
    ids = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    return docker_inspect(ids, environment)


def all_containers(environment: dict[str, str]) -> list[dict]:
    listed = run_command(["docker", "ps", "-aq"], environment)
    if listed.returncode != 0:
        raise DeploymentError("Could not list Docker containers.")
    ids = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    return docker_inspect(ids, environment)


def labeled_resources(kind: str, target: Target, environment: dict[str, str]) -> list[dict]:
    listed = run_command(
        ["docker", kind, "ls", "-q", "--filter", f"label={PROJECT_LABEL}={target.project}"],
        environment,
    )
    if listed.returncode != 0:
        raise DeploymentError(f"Could not list Docker {kind} resources.")
    names = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    if not names:
        return []
    inspected = run_command(["docker", kind, "inspect", *names], environment)
    if inspected.returncode != 0:
        raise DeploymentError(f"Could not inspect Docker {kind} resources.")
    payload = json.loads(inspected.stdout or "[]")
    if not isinstance(payload, list):
        raise DeploymentError(f"Docker {kind} inspect returned an unexpected response.")
    return payload


def same_path(left: str, right: Path) -> bool:
    candidates = [part.strip() for part in left.split(",") if part.strip()]
    expected = right.resolve()
    return any(Path(candidate).resolve() == expected for candidate in candidates)


def env_value(container: dict, key: str) -> str | None:
    for item in container.get("Config", {}).get("Env") or []:
        if isinstance(item, str) and item.startswith(f"{key}="):
            return item.split("=", 1)[1]
    return None


def custom_labels(labels: dict) -> dict[str, str]:
    return {key: value for key, value in labels.items() if key.startswith(IDENTITY_LABEL)}


def check_labels(labels: dict, target: Target, resource: str) -> None:
    present = custom_labels(labels)
    if not present:
        return
    expected = {
        f"{IDENTITY_LABEL}role": target.role,
        f"{IDENTITY_LABEL}instance": target.name,
        f"{IDENTITY_LABEL}project": target.project,
        f"{IDENTITY_LABEL}hub_id": target.hub_id,
    }
    for key, value in expected.items():
        current = present.get(key)
        if current is not None and current != value:
            raise DeploymentError(
                "Deployment identity mismatch\n"
                f"Requested target: {target.name}\n"
                f"Requested role:   {target.role}\n"
                f"Effective project: {target.project}\n"
                f"Conflicting resource: {resource}\n"
                "Deployment aborted.\n"
                "No containers, images, networks or volumes were modified."
            )


def check_containers(target: Target, containers: list[dict]) -> None:
    for container in containers:
        labels = container.get("Config", {}).get("Labels") or {}
        name = container.get("Name", "container")
        config_files = labels.get(CONFIG_LABEL, "")
        if config_files and not same_path(config_files, target.compose_file):
            raise DeploymentError(
                "Deployment identity mismatch\n"
                f"Requested target: {target.name}\n"
                f"Requested role:   {target.role}\n"
                f"Effective project: {target.project}\n"
                "Existing project uses a different Compose file.\n"
                "Deployment aborted.\n"
                "No containers, images, networks or volumes were modified."
            )
        check_labels(labels, target, name)
        current_hub = env_value(container, target.hub_id_variable)
        if current_hub is not None and current_hub != target.hub_id:
            raise DeploymentError(
                "Deployment identity mismatch\n"
                f"Requested target: {target.name}\n"
                f"Requested role:   {target.role}\n"
                f"Effective project: {target.project}\n"
                f"Existing {target.hub_id_variable} does not match the environment file.\n"
                "Deployment aborted.\n"
                "No containers, images, networks or volumes were modified."
            )


def compose_config(target: Target, environment: dict[str, str]) -> dict:
    result = run_command([*compose_command(target, ["config", "--format", "json"])], environment)
    if result.returncode != 0:
        detail = result.stderr.strip().splitlines()
        message = detail[-1] if detail else "Compose configuration is invalid."
        raise DeploymentError(message)
    try:
        payload = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise DeploymentError("Compose configuration could not be read.") from exc
    if payload.get("name") != target.project:
        raise DeploymentError(
            "Deployment identity mismatch\n"
            f"Requested target: {target.name}\n"
            f"Requested role:   {target.role}\n"
            f"Effective project: {payload.get('name')}\n"
            f"Expected project: {target.project}\n"
            "Deployment aborted.\n"
            "No containers, images, networks or volumes were modified."
        )
    return payload


def published_ports(config: dict) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for service in (config.get("services") or {}).values():
        for port in service.get("ports") or []:
            if isinstance(port, dict):
                published = str(port.get("published") or "")
                host_ip = str(port.get("host_ip") or "0.0.0.0")
            elif isinstance(port, str):
                published, host_ip = _split_port(port)
            else:
                continue
            if published:
                found.add((host_ip, published))
    return found


def _split_port(value: str) -> tuple[str, str]:
    parts = value.split(":")
    if len(parts) == 3:
        return parts[1], parts[0] or "0.0.0.0"
    if len(parts) == 2:
        return parts[0], "0.0.0.0"
    return "", "0.0.0.0"


def addresses_overlap(left: str, right: str) -> bool:
    wildcard = {"", "0.0.0.0", "::", "[::]", "*", "[::0]"}
    return left in wildcard or right in wildcard or left == right


def container_ports(container: dict) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    ports = (container.get("NetworkSettings") or {}).get("Ports") or {}
    for bindings in ports.values():
        for binding in bindings or []:
            host_port = str(binding.get("HostPort") or "")
            host_ip = str(binding.get("HostIp") or "0.0.0.0")
            if host_port:
                found.add((host_ip, host_port))
    return found


def project_of(container: dict) -> str:
    labels = container.get("Config", {}).get("Labels") or {}
    return str(labels.get(PROJECT_LABEL) or "")


def check_ports(target: Target, wanted: set[tuple[str, str]], containers: list[dict]) -> set[tuple[str, str]]:
    owned: set[tuple[str, str]] = set()
    for container in containers:
        ports = container_ports(container)
        if project_of(container) == target.project:
            owned.update(ports)
            continue
        for host_ip, host_port in wanted:
            for other_ip, other_port in ports:
                if host_port == other_port and addresses_overlap(host_ip, other_ip):
                    raise DeploymentError(
                        "Published port conflict\n"
                        f"Requested target: {target.name}\n"
                        f"Effective project: {target.project}\n"
                        f"Port {host_port} is already published by another Docker project.\n"
                        "Deployment aborted.\n"
                        "No containers, images, networks or volumes were modified."
                    )
    return owned


def host_listeners() -> set[tuple[str, str]]:
    result = run_command(["ss", "-ltnH"], isolated_ss_environment())
    if result.returncode != 0:
        return set()
    found: set[tuple[str, str]] = set()
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        address = parts[3]
        if address.startswith("["):
            host, _, port = address.rpartition("]:")
            host = host + "]"
        elif ":" in address:
            host, port = address.rsplit(":", 1)
        else:
            continue
        if port.isdigit():
            found.add((host, port))
    return found


def isolated_ss_environment() -> dict[str, str]:
    return {
        key: os.environ[key]
        for key in ("PATH", "HOME", "DOCKER_FIXTURE")
        if os.environ.get(key)
    }


def check_host_listeners(target: Target, wanted: set[tuple[str, str]], owned: set[tuple[str, str]]) -> None:
    for host_ip, host_port in host_listeners():
        if any(host_port == port and addresses_overlap(host_ip, owned_ip) for owned_ip, port in owned):
            continue
        for wanted_ip, wanted_port in wanted:
            if host_port == wanted_port and addresses_overlap(host_ip, wanted_ip):
                if any(host_port == port and addresses_overlap(host_ip, owned_ip) for owned_ip, port in owned):
                    continue
                raise DeploymentError(
                    "Published port conflict\n"
                    f"Requested target: {target.name}\n"
                    f"Effective project: {target.project}\n"
                    f"Port {host_port} is already in use on this host.\n"
                    "Deployment aborted.\n"
                    "No containers, images, networks or volumes were modified."
                )


def built_images(config: dict) -> set[str]:
    images: set[str] = set()
    for service in (config.get("services") or {}).values():
        image = str(service.get("image") or "")
        if not image or image.split(":")[0] in PUBLIC_IMAGES or image.split("@")[0] in PUBLIC_IMAGES:
            continue
        if service.get("build") or image.startswith("dbmap-"):
            images.add(image.split("@", 1)[0])
    return images


def check_images(target: Target, images: set[str], containers: list[dict]) -> None:
    for container in containers:
        if project_of(container) == target.project:
            continue
        image = str((container.get("Config") or {}).get("Image") or "")
        if image in images:
            raise DeploymentError(
                "Image ownership conflict\n"
                f"Requested target: {target.name}\n"
                f"Effective project: {target.project}\n"
                f"Image {image} is used by another Compose project.\n"
                "Deployment aborted.\n"
                "No containers, images, networks or volumes were modified."
            )


def check_resources(kind: str, target: Target, resources: list[dict]) -> None:
    label_name = VOLUME_LABEL if kind == "volume" else NETWORK_LABEL
    for resource in resources:
        labels = resource.get("Labels") or {}
        name = str(resource.get("Name") or labels.get(label_name) or kind)
        if labels.get(PROJECT_LABEL) not in {None, target.project}:
            raise DeploymentError(
                "Deployment identity mismatch\n"
                f"Requested target: {target.name}\n"
                f"Conflicting resource: {name}\n"
                "Deployment aborted.\n"
                "No containers, images, networks or volumes were modified."
            )
        check_labels(labels, target, name)


def preflight(target: Target, environment: dict[str, str]) -> dict:
    containers = project_containers(target, environment)
    check_containers(target, containers)
    check_resources("volume", target, labeled_resources("volume", target, environment))
    check_resources("network", target, labeled_resources("network", target, environment))
    config = compose_config(target, environment)
    ports = published_ports(config)
    others = [item for item in all_containers(environment) if project_of(item) != target.project]
    owned = check_ports(target, ports, [*containers, *others])
    check_host_listeners(target, ports, owned)
    check_images(target, built_images(config), [*containers, *others])
    return config


def service_arguments(arguments: list[str]) -> list[str]:
    services: list[str] = []
    skip_next = False
    for argument in arguments[1:]:
        if skip_next:
            skip_next = False
            continue
        if argument in VALUE_FLAGS:
            skip_next = True
            continue
        if argument.startswith("-"):
            continue
        services.append(argument)
    return services


CONTAINER_PLAN = re.compile(
    r"Container\s+(?P<name>\S+)\s+(?P<action>Stopping|Stopped|Recreate|Recreated|Removing|Removed)"
)
RESOURCE_PLAN = re.compile(
    r"(?P<kind>Network|Volume)\s+(?P<name>\S+)\s+(?P<action>Removing|Removed|Recreate|Recreated)"
)
UNSAFE_PLAN_TEXT = ("doesn't match configuration", "data will be lost", "active endpoints")


def convergence_arguments(arguments: list[str]) -> list[str] | None:
    if not arguments or arguments[0] != "up":
        return None
    if "--dry-run" in arguments:
        return arguments
    return ["up", "--dry-run", *arguments[1:]]


def service_from_container_name(project: str, container_name: str) -> str:
    name = re.sub(r"^[0-9a-f]{12}_", "", container_name)
    name = name.removeprefix(f"{project}-")
    service, separator, replica = name.rpartition("-")
    if separator and replica.isdigit():
        return service
    return name


def safe_plan_detail(text: str) -> str:
    for line in reversed(text.splitlines()):
        lowered = line.lower()
        if not line.strip():
            continue
        if any(word in lowered for word in ("token", "password", "secret", "authorization")):
            continue
        return line.strip()
    return "Compose rejected the deployment plan."


def check_convergence(target: Target, arguments: list[str], environment: dict[str, str]) -> None:
    planned = convergence_arguments(arguments)
    if planned is None:
        return
    result = run_command(compose_command(target, planned), environment)
    text = f"{result.stdout}\n{result.stderr}"
    requested = set(service_arguments(arguments))
    problems: list[str] = []
    if result.returncode != 0 or any(snippet in text for snippet in UNSAFE_PLAN_TEXT):
        problems.append(safe_plan_detail(text))
    for match in RESOURCE_PLAN.finditer(text):
        kind = match.group("kind").lower()
        problems.append(f"Compose would replace {kind} {match.group('name')}.")
    for match in CONTAINER_PLAN.finditer(text):
        service = service_from_container_name(target.project, match.group("name"))
        if requested and service not in requested:
            problems.append(
                f"Compose would {match.group('action').lower()} {match.group('name')} "
                f"while updating {', '.join(sorted(requested))}."
            )
    if not problems:
        return
    detail = "\n".join(dict.fromkeys(problems))
    raise DeploymentError(
        "Deployment plan rejected\n"
        f"Requested target: {target.name}\n"
        f"Effective project: {target.project}\n"
        f"{detail}\n"
        "Deployment aborted.\n"
        "No containers, images, networks or volumes were modified."
    )


def removes_volumes(arguments: list[str]) -> bool:
    if not arguments:
        return False
    if arguments[0] == "down" and any(
        argument in {"-v", "--volumes"} or argument.startswith("--volumes=") for argument in arguments
    ):
        return True
    return arguments[0] == "volume" and any(argument in {"rm", "prune"} for argument in arguments)


def reject_identity_overrides(arguments: list[str]) -> None:
    for argument in arguments:
        name = argument.split("=", 1)[0]
        if name in FORBIDDEN_ARGS:
            raise DeploymentError(
                "Command arguments cannot override the validated project, Compose file, "
                "environment file, or profiles."
            )


def summary(target: Target, arguments: list[str], status: str) -> str:
    services = service_arguments(arguments)
    service_text = ", ".join(services) if services else "(command default)"
    return (
        "dBmap deployment\n"
        "\n"
        f"Target:       {target.name}\n"
        f"Role:         {target.role}\n"
        f"Project:      {target.project}\n"
        f"Hub ID:       {target.hub_id}\n"
        f"Compose file: {target.compose_file}\n"
        f"Environment:  {target.env_file}\n"
        f"Services:     {service_text}\n"
        "\n"
        f"Preflight: {status}\n"
    )


def usage() -> str:
    return (
        "Usage: scripts/dbmap-compose.sh [target] [--dry-run] <compose arguments>\n"
        "       scripts/dbmap-compose.sh [target] check\n"
        "Omit the target when one installation is enabled. "
        "Volume deletion is rejected; use "
        "scripts/maintenance/reset-deployment.sh for that maintenance workflow."
    )


def hold_lock(project: str):
    path = Path(tempfile.gettempdir()) / f"dbmap-compose-{project}.lock"
    handle = path.open("a", encoding="utf-8")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        handle.close()
        raise DeploymentError(
            f"Another deployment operation holds the lock for {project}."
        ) from exc
    return handle


def execute(target: Target, arguments: list[str], environment: dict[str, str]) -> int:
    result = subprocess.run(compose_command(target, arguments), env=environment, check=False)
    return result.returncode


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    allow_volume_reset = False
    if arguments and arguments[0] == "--allow-volume-reset":
        allow_volume_reset = True
        arguments = arguments[1:]
    if not arguments or arguments[0] in {"-h", "--help"}:
        print(usage())
        return 0 if arguments and arguments[0] in {"-h", "--help"} else 2
    explicit, rest = split_invocation(arguments)
    dry_run = False
    if rest and rest[0] == "--dry-run":
        dry_run = True
        rest = rest[1:]
    if not rest:
        print(usage(), file=sys.stderr)
        return 2
    try:
        reject_identity_overrides(rest)
        if explicit is None:
            selected = installation.resolve_installation(
                repo_root(), explicit=None, interactive=sys.stdin.isatty(),
            )
            target = target_from_installation(selected)
        else:
            target = load_target(repo_root(), explicit)
        environment = isolated_environment(target)
        if target.role == "regional":
            regional_security.ensure_regional_security(repo_root())
        if rest == ["check"]:
            preflight(target, environment)
            print(summary(target, ["check"], "PASSED"))
            return 0
        if rest[0] == "config":
            raise DeploymentError(
                "Refusing to print Compose configuration. It includes environment values. "
                "Use check for a deployment summary."
            )
        mutating = rest[0] not in READ_ONLY
        if removes_volumes(rest) and not allow_volume_reset:
            raise DeploymentError(
                "Refusing to delete volumes. Use scripts/maintenance/reset-deployment.sh "
                "for an explicit maintenance reset."
            )
        if mutating:
            preflight(target, environment)
            check_convergence(target, rest, environment)
            print(summary(target, rest, "PASSED"))
            if dry_run:
                command = compose_command(target, rest)
                print("Dry run: " + " ".join(shlex.quote(part) for part in command))
                print("No Docker resources were modified.")
                return 0
            lock = hold_lock(target.project)
            try:
                return execute(target, rest, environment)
            finally:
                lock.close()
        return execute(target, rest, environment)
    except (DeploymentError, installation.InstallationError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

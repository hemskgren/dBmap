from __future__ import annotations

import hashlib
import hmac
import io
import ipaddress
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from collections import deque
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import dbmap_config

ARTIFACTS = Path(os.environ.get("DBMAP_FIRMWARE_ARTIFACTS", "/artifacts"))
JOBS = ARTIFACTS / ".jobs"
FIRMWARE_ROOT = Path(os.environ.get("DBMAP_FIRMWARE_ROOT", "/firmware"))
FIRMWARE_SOURCE = Path(
    os.environ.get("DBMAP_FIRMWARE_SOURCE", str(FIRMWARE_ROOT / "esp-output"))
)
HUB_CA_FILE = Path(os.environ.get("DBMAP_HUB_CA_FILE", "/certs/ca.crt"))
ADMIN_TOKEN = os.environ.get("DBMAP_ADMIN_TOKEN", "")
AUTHORIZATION_URL = os.environ.get("SP_FIRMWARE_AUTHORIZATION_URL", "")
# Platform NTP overlay for reusable images (not a DBMAP_* product env).
NTP_SERVER = (os.environ.get("NTP_SERVER") or "se.pool.ntp.org").strip()
BUILD_TIMEOUT_SECONDS = 1800
FIRMWARE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
FIRMWARE_VERSION_PATTERN = re.compile(
    r"(?P<major>0|[1-9][0-9]*)\.(?P<minor>0|[1-9][0-9]*)\.(?P<patch>0|[1-9][0-9]*)(?:[-+][0-9A-Za-z.-]+)?\Z"
)
TARGET_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _build_targets() -> dict:
    firmware_map = dbmap_config.FIRMWARE_MAP
    targets = {}
    for target, selection in firmware_map["targets"].items():
        node_type = selection["product"]
        product = firmware_map["products"][node_type]
        series = selection["series"]
        toolchain = (
            selection.get("toolchain") or firmware_map["firmware_series"][series]
        )
        extra = product["extra_components"]
        targets[target] = {
            "project": FIRMWARE_SOURCE
            if node_type == "output"
            else FIRMWARE_ROOT / product["project"],
            "components": FIRMWARE_ROOT / "platform",
            "extra_component_trees": [{"src": FIRMWARE_ROOT / extra, "dest": extra}],
            "node_type": node_type,
            "chip": product["chip"],
            "hardware_revision": product["hardware_revision"],
            "flash_components": product["flash_components"],
            "idf_version": firmware_map["toolchains"][toolchain]["version"],
            "toolchain": toolchain,
            "series": series,
            "profiles": firmware_map["diagnostic_profiles"].get(node_type, {}),
        }
    return targets


TARGETS = _build_targets()

SECRET_CONFIG = (
    "CONFIG_DBMAP_WIFI_SSID",
    "CONFIG_DBMAP_WIFI_PASSWORD",
    "CONFIG_DBMAP_BOOTSTRAP_TOKEN",
)

lock = threading.Lock()
active_build: str | None = None


def _persist(job: dict) -> None:
    JOBS.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination = JOBS / f"{job['id']}.json"
    temporary = destination.with_suffix(".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as state_file:
        state_file.write(json.dumps(job))
    temporary.replace(destination)


def _load_jobs(recover_interrupted: bool = False) -> list[dict]:
    JOBS.mkdir(mode=0o700, parents=True, exist_ok=True)
    jobs = []
    for path in sorted(
        JOBS.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True
    ):
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if recover_interrupted and job.get("status") in {"queued", "running"}:
            job.update(
                status="failed",
                stage="failed",
                error="Builder restarted before this build completed; retry Step 4.",
                finished_at=time.time(),
            )
            _persist(job)
        jobs.append(job)
    return jobs


def _tail_log(path: Path, line_count: int = 40) -> str:
    try:
        with path.open(encoding="utf-8", errors="replace") as log_file:
            return "".join(deque(log_file, maxlen=line_count))
    except OSError:
        return ""


def _append_log(path: Path, message: str) -> None:
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as log_file:
            log_file.write(f"\n{message}\n")
    except OSError:
        pass


def _short_error(error: BaseException | str, limit: int = 160) -> str:
    text = str(error).strip().splitlines()[0] if str(error).strip() else "Build failed."
    if len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


def _run_stage(
    command: list[str],
    cwd: Path,
    log_path: Path,
    env: dict[str, str] | None = None,
) -> tuple[int, str]:
    log_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as log_file:
        log_file.write(f"\n$ {' '.join(command)}\n")
        log_file.flush()
        result = subprocess.run(
            command,
            cwd=cwd,
            check=False,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=BUILD_TIMEOUT_SECONDS,
            env=env if env is not None else os.environ.copy(),
        )
    return result.returncode, _tail_log(log_path)


def _artifact_entries(
    build_dir: Path, expected_components: dict[str, str]
) -> list[dict]:
    args_file = build_dir / "flasher_args.json"
    args = json.loads(args_file.read_text(encoding="utf-8"))
    flash_files = args.get("flash_files")
    if not isinstance(flash_files, dict) or not flash_files:
        raise RuntimeError("ESP-IDF did not provide a flash manifest.")
    expected = expected_components
    entries = []
    for offset, source in flash_files.items():
        if expected.get(offset) is None:
            raise RuntimeError(f"Unexpected ESP-IDF flash offset: {offset}")
        source_path = Path(source)
        if not source_path.is_absolute():
            source_path = build_dir / source_path
        source_path = source_path.resolve(strict=True)
        if build_dir.resolve() not in source_path.parents:
            raise RuntimeError(
                "ESP-IDF flash manifest references a file outside the build directory."
            )
        if source_path.name != expected[offset]:
            raise RuntimeError(
                f"Unsupported flash component in ESP-IDF output: {source_path.name}"
            )
        if not isinstance(offset, str) or not offset.startswith("0x"):
            raise RuntimeError("ESP-IDF returned an invalid flash offset.")
        data = source_path.read_bytes()
        entries.append(
            {
                "name": source_path.name,
                "offset": offset,
                "size_bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "path": source_path,
            }
        )
    if len(entries) != len(expected) or {entry["name"] for entry in entries} != set(
        expected.values()
    ):
        raise RuntimeError(
            "ESP-IDF output is missing one or more required flash components."
        )
    return sorted(entries, key=lambda entry: int(entry["offset"], 16))


def _clear_device_secrets(sdkconfig: Path) -> None:
    existing = sdkconfig.read_text(encoding="utf-8").splitlines()
    values = {name: f'{name}=""' for name in SECRET_CONFIG}
    output = []
    seen = set()
    for line in existing:
        key = line.split("=", 1)[0] if "=" in line else ""
        if key in values:
            output.append(values[key])
            seen.add(key)
        elif any(line == f"# {name} is not set" for name in SECRET_CONFIG):
            key = line[2:].removesuffix(" is not set")
            output.append(values[key])
            seen.add(key)
        else:
            output.append(line)
    for name, value in values.items():
        if name not in seen:
            output.append(value)
    sdkconfig.write_text("\n".join(output) + "\n", encoding="utf-8")


def _install_hub_ca(project_dir: Path) -> None:
    if not HUB_CA_FILE.is_file() or HUB_CA_FILE.stat().st_size == 0:
        raise RuntimeError(
            f"Hub CA certificate is missing or empty at {HUB_CA_FILE}; "
            "mount shared/trust/ca.crt into firmware-builder."
        )
    destination = project_dir / "main" / "root_ca.pem"
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(HUB_CA_FILE, destination)


def _sdkconfig_string(sdkconfig: Path, name: str) -> str:
    prefix = f"{name}="
    for line in sdkconfig.read_text(encoding="utf-8").splitlines():
        if line.startswith(prefix):
            value = json.loads(line[len(prefix) :])
            if isinstance(value, str):
                return value
    raise RuntimeError(f"Missing firmware version setting {name}.")


def _set_sdkconfig_string(sdkconfig: Path, name: str, value: str) -> None:
    prefix = f"{name}="
    lines = sdkconfig.read_text(encoding="utf-8").splitlines()
    matches = 0
    for index, line in enumerate(lines):
        if line.startswith(prefix) or line == f"# {name} is not set":
            lines[index] = f"{name}={json.dumps(value)}"
            matches += 1
    if matches == 0:
        lines.append(f"{name}={json.dumps(value)}")
    elif matches > 1:
        raise RuntimeError(f"Expected one firmware setting {name}; found {matches}.")
    sdkconfig.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _ensure_sdkconfig_flag(sdkconfig: Path, name: str) -> None:
    """Force a bool Kconfig option on (e.g. CONFIG_APP_PROJECT_VER_FROM_CONFIG)."""
    lines = sdkconfig.read_text(encoding="utf-8").splitlines()
    enabled = f"{name}=y"
    disabled = f"# {name} is not set"
    found = False
    for index, line in enumerate(lines):
        if line == enabled or line == disabled or line.startswith(f"{name}="):
            lines[index] = enabled
            found = True
            break
    if not found:
        lines.append(enabled)
    sdkconfig.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _version_tuple(version: str) -> tuple[int, int, int] | None:
    match = FIRMWARE_VERSION_PATTERN.fullmatch(version)
    if match is None:
        return None
    return tuple(int(match.group(part)) for part in ("major", "minor", "patch"))


def _next_firmware_version(base_version: str) -> str:
    base = _version_tuple(base_version)
    if base is None or "-" in base_version or "+" in base_version:
        raise RuntimeError(
            "Configured firmware version must be a numeric MAJOR.MINOR.PATCH version."
        )

    used_versions = []
    for job_path in JOBS.glob("*.json"):
        try:
            job = json.loads(job_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        version = job.get("firmware_version")
        if isinstance(version, str):
            parsed = _version_tuple(version)
            if parsed is not None and parsed[:2] == base[:2]:
                used_versions.append(parsed)

    if not used_versions or base > max(used_versions):
        next_version = base
    else:
        major, minor, patch = max(used_versions)
        next_version = (major, minor, patch + 1)
    return ".".join(str(part) for part in next_version)


def _release_firmware_id(manifest: dict, artifact_sha256: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", artifact_sha256):
        raise ValueError("Build artifact SHA-256 is invalid.")
    # Use node_type + hardware_revision (not builder target id). Target ids like
    # ear-esp32-s3 already embed the chip, which duplicated esp32-s3 in names such as
    # dbmap-ear-esp32-s3-esp32-s3-n16r8-… → dbmap-ear-esp32-s3-n16r8-…
    node_type = (
        manifest.get("node_type")
        or str(manifest.get("target", "unknown")).split("-", 1)[0]
    )
    hardware_revision = manifest.get("hardware_revision", "unknown")
    firmware_id = (
        f"dbmap-{node_type}-{hardware_revision}-{manifest['firmware_version']}-"
        f"{artifact_sha256[:8]}"
    )
    if not FIRMWARE_ID_PATTERN.fullmatch(firmware_id):
        raise ValueError(
            "Build node type, hardware revision, and version do not form a safe firmware ID."
        )
    return firmware_id


def _release_manifest(data: bytes, job: dict) -> dict:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    for field in ("target", "firmware_version", "esp_idf_version"):
        if job.get(field) and job[field] != manifest.get(field):
            raise ValueError(f"Build artifact {field} does not match the job.")
    return manifest


def _sdk_command(toolchain: str, *command: str) -> list[str]:
    if toolchain == "candidate":
        return ["dbmap-run-sdk6", *command]
    return list(command)


def _check_toolchain(target: str, work_dir: Path, log_path: Path) -> None:
    config = TARGETS[target]
    code, output = _run_stage(
        _sdk_command(config["toolchain"], "idf.py", "--version"), work_dir, log_path
    )
    if code != 0 or not output.strip().endswith(f"ESP-IDF {config['idf_version']}"):
        raise RuntimeError("The pinned ESP-IDF toolchain check failed.")


def _run_ear_fast_gate(
    log_path: Path, *, source: Path | None = None, toolchain: str = "baseline"
) -> None:
    """Mandatory Ear fast gate before configure/build. Non-zero exit aborts the job."""
    source = FIRMWARE_ROOT if source is None else source
    gate = source / "scripts" / "run_firmware_fast_gate.sh"
    if not gate.is_file():
        raise RuntimeError(f"Ear fast test gate script is missing at {gate}.")
    # Isolated modularity builds write under esp-ear/.gate-builds (gitignored).
    # The firmware tree is mounted read-only in Compose — use artifacts workspace.
    gate_root = ARTIFACTS / ".gate-builds" / f"builder-{os.getpid()}"
    gate_root.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["FIRMWARE_GATE_ROOT"] = str(gate_root)
    _append_log(log_path, "Running Ear firmware fast test gate…")
    code, output = _run_stage(
        _sdk_command(toolchain, "bash", str(gate)),
        source,
        log_path,
        env=env,
    )
    shutil.rmtree(gate_root, ignore_errors=True)
    if code != 0:
        raise RuntimeError(
            "Ear firmware fast test gate failed; refusing to build."
            + (f"\n{output[-2000:]}" if output else "")
        )


def _extra_component_srcs(target_config: dict) -> list[Path]:
    """Source trees used for Kconfig resolution (ignore work-dir dest names)."""
    out: list[Path] = []
    for tree in target_config.get("extra_component_trees", []):
        if isinstance(tree, dict):
            out.append(Path(tree["src"]))
        else:
            out.append(Path(tree))
    return out


def _validate_profile(target: str, profile: object) -> str:
    if not isinstance(profile, str) or profile not in TARGETS[target]["profiles"]:
        raise ValueError("Select a supported diagnostic profile for this target.")
    return profile


def _target_dbmap_config(
    target: str, profile: str | None = None, *, project: Path | None = None
) -> dict:
    target_config = TARGETS.get(target)
    if target_config is None:
        raise KeyError(target)
    resolved = dbmap_config.resolve_effective_dbmap_config(
        node_type=target_config["node_type"],
        chip=target_config["chip"],
        project=project if project is not None else target_config["project"],
        profile=profile,
        components=target_config["components"],
        extra_component_trees=_extra_component_srcs(target_config),
        ntp_server=NTP_SERVER,
    )
    return {
        "target": target,
        "chip": target_config["chip"],
        "node_type": target_config["node_type"],
        "hardware_revision": target_config["hardware_revision"],
        "esp_idf_version": target_config["idf_version"],
        "firmware_series": target_config["series"],
        "build_container": target_config["toolchain"],
        **({"profile": profile} if profile is not None else {}),
        **resolved,
    }


def _record_diagnostic_config(
    job: dict, sdkconfig_text: str, phase: str, log_path: Path
) -> None:
    diagnostics = job["diagnostics"]
    generated = dbmap_config.generated_diagnostic_settings(sdkconfig_text)
    mismatches = dbmap_config.diagnostic_mismatches(diagnostics["requested"], generated)
    record = {"settings": generated, "mismatches": mismatches}
    diagnostics.setdefault("generated", {})[phase] = record
    _persist(job)
    _append_log(
        log_path,
        f"Generated diagnostic config ({phase}): {json.dumps(record, sort_keys=True)}",
    )
    if mismatches:
        raise RuntimeError(
            f"Diagnostic profile {job['profile']} mismatch after {phase}: "
            + "; ".join(mismatches)
        )


def _build(job_id: str, target: str) -> None:
    global active_build
    job_path = JOBS / f"{job_id}.json"
    work_root = ARTIFACTS / f".work-{job_id}"
    target_config = TARGETS.get(target)
    work_dir = work_root / (target_config["project"].name if target_config else target)
    artifact_dir = ARTIFACTS / job_id
    log_path = JOBS / f"{job_id}.log"
    job = json.loads(job_path.read_text(encoding="utf-8"))
    profile = job.get("profile")
    try:
        descriptor = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.close(descriptor)
        log_path.chmod(0o600)
        log_path.write_text("dBmap generic firmware build log\n", encoding="utf-8")
        job.update(status="running", stage="validating", started_at=time.time())
        _persist(job)
        if target_config is None:
            raise RuntimeError("Unsupported firmware target.")
        if not target_config["project"].is_dir():
            raise RuntimeError(
                "The firmware source directory is not mounted into the builder."
            )

        toolchain = target_config["toolchain"]
        ignored = ["build", "sdkconfig", "sdkconfig.old"]
        if toolchain == "candidate":
            ignored.extend(["dependencies.lock", "managed_components"])
        shutil.copytree(
            target_config["project"],
            work_dir,
            ignore=shutil.ignore_patterns(*ignored),
        )
        components_name = target_config.get("components_work_name", "platform")
        shutil.copytree(target_config["components"], work_root / components_name)
        for tree in target_config.get("extra_component_trees", []):
            if isinstance(tree, dict):
                src = Path(tree["src"])
                dest = work_root / str(tree["dest"])
            else:
                src = Path(tree)
                dest = work_root / src.name
            if not src.is_dir():
                raise RuntimeError(
                    f"Missing component tree for this target: {src.name}"
                )
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src, dest)
        if toolchain == "candidate":
            for name in ("mqtt", "json"):
                shutil.copytree(
                    Path("/opt/dbmap-components") / name, work_dir / "components" / name
                )
        _install_hub_ca(work_dir)
        for defaults in work_dir.glob("sdkconfig.defaults*"):
            _clear_device_secrets(defaults)

        job.update(stage="checking_toolchain")
        _persist(job)
        _check_toolchain(target, work_dir, log_path)

        if target_config["node_type"] == "ear":
            job.update(stage="testing")
            _persist(job)
            gate = work_root / "scripts" / "run_firmware_fast_gate.sh"
            gate.parent.mkdir()
            shutil.copyfile(FIRMWARE_ROOT / "scripts" / gate.name, gate)
            _run_ear_fast_gate(log_path, source=work_root, toolchain=toolchain)

        defaults_args = []
        if profile is not None:
            overlay = dbmap_config.diagnostic_overlay(
                _validate_profile(target, profile)
            )
            defaults_args = ["-D", f"SDKCONFIG_DEFAULTS=sdkconfig.defaults;{overlay}"]
        pre_build_config = _target_dbmap_config(target, profile, project=work_dir)
        if "diagnostics" in pre_build_config:
            job["diagnostics"] = pre_build_config["diagnostics"]
        _append_log(log_path, dbmap_config.format_log_block(pre_build_config).rstrip())

        job.update(stage="configuring")
        _persist(job)
        code, _output = _run_stage(
            _sdk_command(
                toolchain, "idf.py", *defaults_args, "set-target", target_config["chip"]
            ),
            work_dir,
            log_path,
        )
        if code != 0:
            raise RuntimeError("ESP-IDF target configuration failed.")
        _clear_device_secrets(work_dir / "sdkconfig")
        sdkconfig = work_dir / "sdkconfig"
        if "diagnostics" in job:
            _record_diagnostic_config(
                job, sdkconfig.read_text(encoding="utf-8"), "configuration", log_path
            )
        if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", NTP_SERVER):
            raise RuntimeError("NTP_SERVER must be a valid DNS name or IPv4 address.")
        _set_sdkconfig_string(sdkconfig, "CONFIG_DBMAP_NTP_SERVER", NTP_SERVER)
        base_version = _sdkconfig_string(sdkconfig, "CONFIG_DBMAP_FIRMWARE_VERSION")
        if base_version.rsplit(".", 1)[0] != target_config["series"]:
            base_version = f"{target_config['series']}.0"
        firmware_version = _next_firmware_version(base_version)
        _set_sdkconfig_string(
            sdkconfig, "CONFIG_DBMAP_FIRMWARE_VERSION", firmware_version
        )
        # Keep esp_app_desc.version in sync (builder workdir is not a git repo, so git describe is "1").
        _ensure_sdkconfig_flag(sdkconfig, "CONFIG_APP_PROJECT_VER_FROM_CONFIG")
        _set_sdkconfig_string(sdkconfig, "CONFIG_APP_PROJECT_VER", firmware_version)
        if _sdkconfig_string(sdkconfig, "CONFIG_APP_PROJECT_VER") != firmware_version:
            raise RuntimeError(
                "Failed to sync CONFIG_APP_PROJECT_VER with the release firmware version."
            )
        job.update(firmware_version=firmware_version)
        _persist(job)

        job.update(stage="building")
        _persist(job)
        code, _output = _run_stage(
            _sdk_command(toolchain, "idf.py", *defaults_args, "build"),
            work_dir,
            log_path,
        )
        if code != 0:
            raise RuntimeError("ESP-IDF firmware build failed.")

        generated_config = sdkconfig.read_text(encoding="utf-8")
        if "diagnostics" in job:
            _record_diagnostic_config(job, generated_config, "build", log_path)
        if any(f'{name}=""' not in generated_config for name in SECRET_CONFIG):
            raise RuntimeError(
                "Generated firmware configuration includes device-specific credentials."
            )
        # Keep existing catalog grouping and defaults-layer semantics.
        config_tree = dbmap_config.resolve_defaults_file_dbmap_config(
            node_type=target_config["node_type"],
            chip=target_config["chip"],
            project=target_config["project"],
            profile=profile,
            platform_dir=target_config["components"],
        )
        job.update(stage="finalizing")
        _persist(job)
        build_dir = work_dir / "build"
        description = json.loads(
            (build_dir / "project_description.json").read_text(encoding="utf-8")
        )
        if (
            description.get("target") != target_config["chip"]
            or description.get("project_version") != firmware_version
            or description.get("git_revision") != target_config["idf_version"]
            or _sdkconfig_string(sdkconfig, "CONFIG_DBMAP_FIRMWARE_VERSION")
            != firmware_version
        ):
            raise RuntimeError(
                "Built firmware identity does not match the selected target and version."
            )
        entries = _artifact_entries(build_dir, target_config["flash_components"])
        artifact_dir.mkdir(mode=0o700)
        bundle_path = artifact_dir / "firmware.zip"
        manifest_entries = []
        with zipfile.ZipFile(
            bundle_path, "w", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            for entry in entries:
                archive.write(entry["path"], entry["name"])
                manifest_entries.append(
                    {key: value for key, value in entry.items() if key != "path"}
                )
            manifest = {
                "build_id": job_id,
                "target": target,
                "chip": target_config["chip"],
                "node_type": target_config["node_type"],
                "hardware_revision": target_config["hardware_revision"],
                "esp_idf_version": description["git_revision"],
                "firmware_version": description["project_version"],
                "configuration_version": 0,
                "nvs_preserved": True,
                "flash_components": manifest_entries,
                "config": config_tree,
            }
            archive.writestr("manifest.json", json.dumps(manifest, indent=2))
        bundle_path.chmod(0o600)
        digest = hashlib.sha256(bundle_path.read_bytes()).hexdigest()
        job.update(
            status="succeeded",
            stage="complete",
            firmware_version=manifest["firmware_version"],
            esp_idf_version=manifest["esp_idf_version"],
            artifact={"sha256": digest, "size_bytes": bundle_path.stat().st_size},
            config=config_tree,
            finished_at=time.time(),
        )
        _persist(job)
    except subprocess.TimeoutExpired:
        _append_log(log_path, "ESP-IDF build exceeded the 30-minute limit.")
        job.update(
            status="failed",
            stage="failed",
            error="ESP-IDF build exceeded the 30-minute limit; retry Step 4.",
            finished_at=time.time(),
        )
        _persist(job)
        shutil.rmtree(artifact_dir, ignore_errors=True)
    except (
        OSError,
        RuntimeError,
        ValueError,
        json.JSONDecodeError,
        zipfile.BadZipFile,
    ) as error:
        summary = _short_error(error)
        _append_log(log_path, f"Build failed: {summary}")
        job.update(
            status="failed", stage="failed", error=summary, finished_at=time.time()
        )
        _persist(job)
        shutil.rmtree(artifact_dir, ignore_errors=True)
    finally:
        shutil.rmtree(work_root, ignore_errors=True)
        with lock:
            active_build = None


def _logged_client_ip(headers, fallback: str) -> str:
    """Use the client address nginx recorded when it is a single IP."""
    forwarded = ""
    if headers is not None:
        raw = headers.get("X-Forwarded-For") or headers.get("X-Real-IP") or ""
        forwarded = raw.split(",", 1)[0].strip()
    if forwarded:
        try:
            return str(ipaddress.ip_address(forwarded))
        except ValueError:
            return fallback
    return fallback


def _collection_parameters(path, statuses, current_snapshot):
    query = parse_qs(urlsplit(path).query, keep_blank_values=True)
    if set(query) - {"page", "page_size", "order", "snapshot_id", "status"} or any(
        len(values) != 1 for values in query.values()
    ):
        raise ValueError("Invalid collection parameters")
    page = int(query.get("page", ["1"])[0])
    size = int(query.get("page_size", ["200"])[0])
    order = query.get("order", ["newest"])[0]
    snapshot = int(query.get("snapshot_id", [str(current_snapshot)])[0])
    status = query.get("status", ["all"])[0]
    if not (page >= 1 and 1 <= size <= 500 and snapshot >= 1):
        raise ValueError("Invalid pagination")
    if order not in ("newest", "oldest") or status not in statuses:
        raise ValueError("Invalid order or filter")
    return page, size, order, min(snapshot, current_snapshot), status


def _collection_page(items, page, size, order, snapshot):
    total = len(items)
    offset = (page - 1) * size
    return {
        "items": items[offset:offset + size],
        "pagination": {
            "page": page, "page_size": size, "order": order,
            "snapshot_id": snapshot if total else None, "total_count": total,
            "total_pages": (total + size - 1) // size,
        },
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "dBmapFirmwareBuilder/1.0"

    def address_string(self) -> str:
        return _logged_client_ip(getattr(self, "headers", None), self.client_address[0])

    def log_message(self, format: str, *args: object) -> None:
        sys.stderr.write(
            f"{self.address_string()} - - [{self.log_date_time_string()}] {format % args}\n"
        )
        sys.stderr.flush()

    def _authorized(self) -> bool:
        scheme, separator, token = self.headers.get("Authorization", "").partition(" ")
        if AUTHORIZATION_URL:
            if not separator or scheme.lower() != "bearer":
                self._json(401, {"detail": "Bearer token required."})
                return False
            request = urllib.request.Request(
                AUTHORIZATION_URL, headers={"Authorization": self.headers["Authorization"]},
            )
            try:
                context = ssl.create_default_context(cafile=str(HUB_CA_FILE))
                with urllib.request.urlopen(request, context=context, timeout=5) as response:
                    if response.status == 204:
                        return True
            except urllib.error.HTTPError as error:
                if error.code in (401, 403):
                    self._json(error.code, {"detail": "Firmware builds require administrator access."})
                    return False
            except (OSError, ValueError):
                pass
            self._json(503, {"detail": "Firmware build authorization unavailable."})
            return False
        if not ADMIN_TOKEN:
            self.send_error(
                503, "Firmware builder admin authorization is not configured."
            )
            return False
        if not separator or scheme.lower() != "bearer":
            self.send_error(401, "Admin bearer token required.")
            return False
        if not hmac.compare_digest(token.encode(), ADMIN_TOKEN.encode()):
            self.send_error(403, "Firmware builds require local administrator access.")
            return False
        return True

    def send_error(self, code, message=None, explain=None):
        self._json(code, {"detail": message or self.responses.get(code, ("Request failed",))[0]})

    def _json(self, status: int, body: dict | list) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/health":
            self._json(200, {"status": "ok", "service": "firmware-builder"})
            return
        if not self._authorized():
            return
        if path == "/api/v1/firmware/targets":
            targets = [
                    {
                        "id": target_id,
                        "chip": target["chip"],
                        "node_type": target["node_type"],
                        "hardware_revision": target["hardware_revision"],
                        "esp_idf_version": target["idf_version"],
                        "firmware_series": target["series"],
                        "build_container": target["toolchain"],
                        **(
                            {
                                "diagnostic_profiles": [
                                    {"id": key, "label": label}
                                    for key, label in target["profiles"].items()
                                ]
                            }
                            if target["profiles"]
                            else {}
                        ),
                    }
                    for target_id, target in TARGETS.items()
                ]
            try:
                page, size, order, snapshot, _ = _collection_parameters(self.path, ("all",), len(targets) or 1)
            except ValueError:
                self._json(422, {"detail": "Invalid firmware target pagination."})
                return
            # Configuration order is stable for the lifetime of the builder.
            if order == "oldest":
                targets.reverse()
            targets = targets[:snapshot]
            self._json(200, _collection_page(targets, page, size, order, snapshot))
            return
        parts = path.strip("/").split("/")
        if (
            len(parts) == 6
            and parts[:4] == ["api", "v1", "firmware", "targets"]
            and parts[5] == "dbmap-config"
        ):
            target_id = parts[4]
            if not TARGET_ID_PATTERN.fullmatch(target_id) or target_id not in TARGETS:
                self.send_error(404, "Firmware target not found.")
                return
            profiles = parse_qs(urlsplit(self.path).query, keep_blank_values=True).get(
                "profile"
            )
            try:
                profile = None
                if profiles is not None:
                    profile = _validate_profile(
                        target_id, profiles[0] if len(profiles) == 1 else None
                    )
            except ValueError as error:
                self._json(422, {"detail": str(error)})
                return
            try:
                self._json(200, _target_dbmap_config(target_id, profile))
            except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
                self.send_error(
                    500,
                    f"Could not resolve CONFIG_DBMAP_* for target: {_short_error(error)}",
                )
            return
        if path == "/api/v1/firmware/builds":
            jobs = _load_jobs()
            try:
                page, size, order, snapshot, status = _collection_parameters(
                    self.path, ("all", "not_deleted", "queued", "running", "succeeded", "failed", "deleted"),
                    time.time_ns() // 1000,
                )
            except ValueError:
                self._json(422, {"detail": "Invalid firmware build pagination or filter."})
                return
            active_count = sum(job["status"] in ("queued", "running") for job in jobs)
            jobs = [job for job in jobs if int(job.get("created_at", 0) * 1000000) <= snapshot]
            jobs.sort(key=lambda job: (job.get("created_at", 0), job["id"]), reverse=order == "newest")
            deleted_count = sum(job["status"] == "deleted" for job in jobs)
            if status == "not_deleted":
                jobs = [job for job in jobs if job["status"] != "deleted"]
            elif status != "all":
                jobs = [job for job in jobs if job["status"] == status]
            result = _collection_page(jobs, page, size, order, snapshot)
            result["items"] = [_public_job(job) for job in result["items"]]
            result.update(deleted_count=deleted_count, active_count=active_count)
            self._json(200, result)
            return
        if (
            len(parts) == 6
            and parts[:4] == ["api", "v1", "firmware", "builds"]
            and parts[5] == "log"
        ):
            job_id = parts[4]
            if not _valid_id(job_id):
                self.send_error(404, "Build not found.")
                return
            if _get_job(job_id) is None:
                self.send_error(404, "Build not found.")
                return
            log_path = JOBS / f"{job_id}.log"
            if not log_path.is_file():
                self.send_error(404, "Build log is not available.")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            remaining = log_path.stat().st_size
            self.send_header("Content-Length", str(remaining))
            self.end_headers()
            with log_path.open("rb") as log_file:
                while remaining > 0:
                    chunk = log_file.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            return
        if (
            len(parts) == 6
            and parts[:4] == ["api", "v1", "firmware", "builds"]
            and parts[5] == "artifact"
        ):
            job_id = parts[4]
            if not _valid_id(job_id):
                self.send_error(404, "Build not found.")
                return
            job = _get_job(job_id)
            bundle = ARTIFACTS / job_id / "firmware.zip"
            if not job or job.get("status") != "succeeded" or not bundle.is_file():
                self.send_error(404, "Build artifact not found.")
                return
            data = bundle.read_bytes()
            if hashlib.sha256(data).hexdigest() != job["artifact"]["sha256"]:
                self.send_error(500, "Build artifact integrity check failed.")
                return
            try:
                manifest = _release_manifest(data, job)
                firmware_id = _release_firmware_id(manifest, job["artifact"]["sha256"])
            except (
                KeyError,
                OSError,
                ValueError,
                zipfile.BadZipFile,
                json.JSONDecodeError,
            ):
                self.send_error(500, "Could not read build metadata from artifact.")
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header(
                "Content-Disposition", f'attachment; filename="{firmware_id}.zip"'
            )
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if (
            len(parts) == 6
            and parts[:4] == ["api", "v1", "firmware", "builds"]
            and parts[5] == "metadata"
        ):
            job_id = parts[4]
            if not _valid_id(job_id):
                self.send_error(404, "Build not found.")
                return
            job = _get_job(job_id)
            bundle = ARTIFACTS / job_id / "firmware.zip"
            if not job or job.get("status") != "succeeded" or not bundle.is_file():
                self.send_error(404, "Build artifact not found.")
                return
            data = bundle.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if digest != job.get("artifact", {}).get("sha256"):
                self.send_error(500, "Build artifact integrity check failed.")
                return
            try:
                manifest = _release_manifest(data, job)
                started_at = datetime.fromtimestamp(job["started_at"], UTC)
                firmware_id = _release_firmware_id(manifest, digest)
                metadata = {
                    "firmware_id": firmware_id,
                    "build_date_utc": started_at.isoformat().replace("+00:00", "Z"),
                    "target": manifest["target"],
                    "node_type": manifest["node_type"],
                    "platform": manifest["chip"],
                    "hardware_revision": manifest["hardware_revision"],
                    "firmware_version": manifest["firmware_version"],
                    "esp_idf_version": manifest["esp_idf_version"],
                    "configuration_version": manifest["configuration_version"],
                    "artifact_sha256": digest,
                }
                if isinstance(manifest.get("config"), dict):
                    metadata["config"] = manifest["config"]
                elif isinstance(job.get("config"), dict):
                    metadata["config"] = job["config"]
                metadata_bytes = (json.dumps(metadata, indent=2) + "\n").encode()
            except (
                KeyError,
                OSError,
                ValueError,
                zipfile.BadZipFile,
                json.JSONDecodeError,
            ):
                self.send_error(500, "Could not generate metadata from build artifact.")
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header(
                "Content-Disposition", f'attachment; filename="{firmware_id}.json"'
            )
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(metadata_bytes)))
            self.end_headers()
            self.wfile.write(metadata_bytes)
            return
        if len(parts) == 5 and parts[:4] == ["api", "v1", "firmware", "builds"]:
            if not _valid_id(parts[4]):
                self.send_error(404, "Build not found.")
                return
            job = _get_job(parts[4])
            self._json(
                200 if job else 404,
                _public_job(job) if job else {"detail": "Build not found."},
            )
            return
        self.send_error(404, "Not found.")

    def do_POST(self) -> None:
        if urlsplit(self.path).path != "/api/v1/firmware/builds":
            self.send_error(404, "Not found.")
            return
        if not self._authorized():
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 4096:
                raise ValueError
            body = json.loads(self.rfile.read(length))
        except (ValueError, json.JSONDecodeError):
            self._json(422, {"detail": "A valid JSON build request is required."})
            return
        if (
            not isinstance(body, dict)
            or not set(body) <= {"target", "profile"}
            or not isinstance(body.get("target"), str)
            or body["target"] not in TARGETS
        ):
            self._json(422, {"detail": "Select a supported firmware target."})
            return
        try:
            profile = (
                _validate_profile(body["target"], body["profile"])
                if "profile" in body
                else None
            )
        except ValueError as error:
            self._json(422, {"detail": str(error)})
            return
        key_header = self.headers.get("Idempotency-Key", "")
        try:
            idempotency_key = str(uuid.UUID(key_header))
        except ValueError:
            self._json(422, {"detail": "A valid Idempotency-Key UUID is required."})
            return
        global active_build
        with lock:
            existing = _find_idempotent_job(idempotency_key)
            if existing:
                if (
                    existing["target"] != body["target"]
                    or existing.get("profile") != profile
                ):
                    self._json(
                        409,
                        {
                            "detail": "Idempotency key was already used for a different target or profile."
                        },
                    )
                    return
                self._json(
                    202 if existing["status"] in {"queued", "running"} else 200,
                    _public_job(existing),
                )
                return
            if active_build is not None:
                self._json(
                    409,
                    {
                        "detail": "A firmware build is already running. Retry after it finishes."
                    },
                )
                return
            job_id = str(uuid.uuid4())
            active_build = job_id
            job = {
                "id": job_id,
                "target": body["target"],
                **({"profile": profile} if profile is not None else {}),
                "hardware_revision": TARGETS[body["target"]]["hardware_revision"],
                "esp_idf_version": TARGETS[body["target"]]["idf_version"],
                "status": "queued",
                "stage": "queued",
                "created_at": time.time(),
                "idempotency_key": idempotency_key,
            }
            _persist(job)
            threading.Thread(
                target=_build, args=(job_id, body["target"]), daemon=True
            ).start()
        self._json(202, _public_job(job))

    def do_DELETE(self) -> None:
        parts = urlsplit(self.path).path.strip("/").split("/")
        if len(parts) != 5 or parts[:4] != ["api", "v1", "firmware", "builds"]:
            self.send_error(404, "Not found.")
            return
        if not self._authorized():
            return
        job_id = parts[4]
        if not _valid_id(job_id):
            self.send_error(404, "Build not found.")
            return
        job = _get_job(job_id)
        if not job or job.get("status") not in {"succeeded", "failed"}:
            self.send_error(404, "Completed build not found.")
            return
        if job.get("status") == "succeeded":
            shutil.rmtree(ARTIFACTS / job_id, ignore_errors=False)
            (JOBS / f"{job_id}.log").unlink(missing_ok=True)
            job.update(status="deleted", stage="deleted", artifact=None)
            _persist(job)
        else:
            shutil.rmtree(ARTIFACTS / job_id, ignore_errors=True)
            (JOBS / f"{job_id}.log").unlink(missing_ok=True)
            (JOBS / f"{job_id}.json").unlink(missing_ok=True)
        self._json(200, _public_job(job))


def _valid_id(value: str) -> bool:
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _get_job(job_id: str) -> dict | None:
    try:
        return json.loads((JOBS / f"{job_id}.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _public_job(job: dict) -> dict:
    public = {key: value for key, value in job.items() if key != "idempotency_key"}
    target = TARGETS.get(str(job.get("target", "")))
    if not public.get("hardware_revision") and target:
        public["hardware_revision"] = target["hardware_revision"]
    identity_fields = ("firmware_version", "esp_idf_version")
    if job.get("status") == "succeeded" and any(
        not public.get(field) for field in identity_fields
    ):
        bundle = ARTIFACTS / str(job.get("id", "")) / "firmware.zip"
        try:
            with zipfile.ZipFile(bundle) as archive:
                manifest = json.loads(archive.read("manifest.json"))
            for field in identity_fields:
                if not public.get(field):
                    public[field] = manifest.get(field)
        except (
            OSError,
            KeyError,
            ValueError,
            zipfile.BadZipFile,
            json.JSONDecodeError,
        ):
            pass
    return public


def _find_idempotent_job(key: str) -> dict | None:
    for path in JOBS.glob("*.json"):
        job = _get_job(path.stem)
        if job and job.get("idempotency_key") == key:
            return job
    return None


if __name__ == "__main__":
    ARTIFACTS.mkdir(mode=0o700, parents=True, exist_ok=True)
    JOBS.mkdir(mode=0o700, parents=True, exist_ok=True)
    ARTIFACTS.chmod(0o700)
    JOBS.chmod(0o700)
    _load_jobs(recover_interrupted=True)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(
        certfile="/certs/firmware-builder.crt",
        keyfile="/certs/firmware-builder.key",
    )
    server = ThreadingHTTPServer(("0.0.0.0", 8443), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    sys.stderr.write("Firmware builder listening on https://0.0.0.0:8443\n")
    sys.stderr.flush()
    server.serve_forever()

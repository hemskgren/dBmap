"""Build disposable Local and Regional images and run the audit acceptance phases.

This does not start the running installation. Each database is a temporary file.
The previous image is origin/main. The current image is this worktree.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = Path(os.environ.get("AUDIT_BASE_WORKTREE", "/tmp/dbmap-audit-base"))
ARTIFACTS = Path(tempfile.mkdtemp(prefix="audit-accept-"))
ADMIN = "acceptance-admin-token-32chars-min"
VIEWER = "acceptance-viewer-token-32chars"
REGIONAL_PASSWORDS = {
    "REGIONAL_BOOTSTRAP_ADMIN_USERNAME": "acceptance-admin",
    "REGIONAL_BOOTSTRAP_ADMIN_PASSWORD": "acceptance-admin-password",
    "REGIONAL_BOOTSTRAP_MEMBER_1_USERNAME": "acceptance-member-one",
    "REGIONAL_BOOTSTRAP_MEMBER_1_PASSWORD": "acceptance-member-one-password",
    "REGIONAL_BOOTSTRAP_MEMBER_2_USERNAME": "acceptance-member-two",
    "REGIONAL_BOOTSTRAP_MEMBER_2_PASSWORD": "acceptance-member-two-password",
}


def run(command: list[str], *, cwd: Path | None = None, env: dict | None = None) -> None:
    completed = subprocess.run(command, cwd=cwd, env=env, text=True, check=False)
    if completed.returncode != 0:
        raise SystemExit(completed.returncode)


def build(source: Path, tag: str, profile: str) -> None:
    wheel_dir = ARTIFACTS / tag
    wheel_dir.mkdir(parents=True)
    run(["uv", "build", "--wheel", "--out-dir", str(wheel_dir), "packages/sp-security"], cwd=source)
    context = ARTIFACTS / f"{tag}-context"
    (context / "sp-security" / "wheels").mkdir(parents=True)
    for wheel in wheel_dir.glob("*.whl"):
        shutil.copy(wheel, context / "sp-security" / "wheels" / wheel.name)
    run([
        "docker", "buildx", "build", "--load", "--tag", tag,
        "--build-context", f"sp_packages={context}", profile,
    ], cwd=source)


def certificate(directory: Path) -> None:
    run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-subj", "/CN=acceptance", "-addext", "subjectAltName=IP:127.0.0.1",
        "-keyout", str(directory / "hub.key"), "-out", str(directory / "hub.crt"),
    ])


def execute(tag: str, phase: str, generation: str, work: Path, profile: str) -> dict:
    database = "bootstrap.db" if profile == "local" else "regional.db"
    env = [
        "-e", f"AUDIT_PHASE={phase}",
        "-e", f"AUDIT_GENERATION={generation}",
        "-e", f"PROFILE={profile}",
        "-e", f"AUDIT_DATABASE=/data/{database}",
        "-e", "AUDIT_CERT=/fixture/hub.crt",
        "-e", "AUDIT_KEY=/fixture/hub.key",
        "-e", "AUDIT_RESULT=/data/result.json",
        "-e", "SP_SECURITY_CAPTURE_SOCKET_PEER=1",
        "-e", "SP_SECURITY_TRUSTED_PROXY_IPS=127.0.0.1",
        "-e", "DBMAP_MQTT_ENABLED=false",
        "-e", "DBMAP_DEVICE_MONITOR_ENABLED=false",
        "-e", "DBMAP_WEATHER_ENABLED=false",
        "-e", f"DBMAP_ADMIN_TOKEN={ADMIN}",
        "-e", f"DBMAP_VIEWER_TOKEN={VIEWER}",
        "-e", "DBMAP_DATABASE_URL=sqlite:////data/bootstrap.db",
    ]
    for name, value in REGIONAL_PASSWORDS.items():
        env.extend(["-e", f"{name}={value}"])
    if profile == "regional":
        env.extend(["-e", "REGIONAL_DATABASE_URL=sqlite:////data/regional.db"])
    completed = subprocess.run([
        "docker", "run", "--rm", "--network", "none",
        "-v", f"{work / 'data'}:/data",
        "-v", f"{work / 'fixture'}:/fixture:ro",
        *env, tag, "python", "/fixture/audit_drive.py",
    ], text=True, capture_output=True, check=False)
    result_path = work / "data" / "result.json"
    if completed.returncode != 0 or not result_path.exists():
        sys.stderr.write(completed.stdout)
        sys.stderr.write(completed.stderr)
        raise SystemExit(f"{tag} {phase} failed")
    return json.loads(result_path.read_text())


def prepare(work: Path) -> None:
    if work.exists():
        shutil.rmtree(work)
    (work / "fixture").mkdir(parents=True)
    (work / "data").mkdir()
    certificate(work / "fixture")
    shutil.copy(ROOT / "tests/sp_security/audit_drive.py", work / "fixture" / "audit_drive.py")


def main() -> None:
    if not BASE.exists():
        run(["git", "worktree", "add", "--detach", str(BASE), "origin/main"], cwd=ROOT)
    build(ROOT, "audit-accept:local-new", "hub")
    build(ROOT, "audit-accept:regional-new", "regional/hub")
    build(BASE, "audit-accept:local-old", "hub")
    build(BASE, "audit-accept:regional-old", "regional/hub")
    summary = {}
    root = Path(tempfile.mkdtemp(prefix="audit-accept-run-"))
    for profile, new, old in (
        ("local", "audit-accept:local-new", "audit-accept:local-old"),
        ("regional", "audit-accept:regional-new", "audit-accept:regional-old"),
    ):
        cap = root / profile / "cap"
        prepare(cap)
        current = execute(new, "cap", "new", cap, profile)
        previous = execute(old, "rollback", "old", cap, profile)
        forward = execute(new, "rollback", "new", cap, profile)
        compared_new = root / profile / "new"
        compared_old = root / profile / "old"
        prepare(compared_new)
        prepare(compared_old)
        summary[profile] = {
            "cap": current,
            "rollback_previous": previous,
            "rollback_forward": forward,
            "workload_new": execute(new, "workload", "new", compared_new, profile),
            "workload_previous": execute(old, "workload", "old", compared_old, profile),
        }
        print(profile, "complete", flush=True)
    destination = root / "summary.json"
    destination.write_text(json.dumps(summary, indent=2, sort_keys=True))
    print(destination)


if __name__ == "__main__":
    main()

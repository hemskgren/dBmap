import os
import shutil
import stat
import subprocess
from pathlib import Path

REGIONAL_DIR = Path(__file__).resolve().parents[2]
SERVICES = ("nginx", "hub", "opa", "web")


def test_certificate_script_uses_regional_shared_layout(tmp_path: Path) -> None:
    regional_dir = tmp_path / "regional"
    regional_dir.mkdir()
    script = regional_dir / "gen-certs.sh"
    shutil.copy2(REGIONAL_DIR / "gen-certs.sh", script)
    (regional_dir / ".env").write_text(
        "REGIONAL_BOOTSTRAP_ADMIN_DISPLAY_NAME=Community Admin\n"
        "DBMAP_INSTALLATION_HOSTNAME=regional.test  # comment\n",
        encoding="utf-8",
    )

    ca_dir = tmp_path / "issuer"
    ca_dir.mkdir()
    ca_key = ca_dir / "ca.key"
    ca_cert = ca_dir / "ca.crt"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-keyout",
            str(ca_key),
            "-out",
            str(ca_cert),
            "-subj",
            "/CN=regional-test-ca",
            "-addext",
            "basicConstraints=critical,CA:TRUE",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
        ],
        check=True,
        capture_output=True,
    )

    environment = os.environ.copy()
    for key in tuple(environment):
        if key.startswith("REGIONAL_") or key in {"DBMAP_LAN_IP", "DBMAP_INSTALLATION_HOSTNAME"}:
            del environment[key]
    environment.update(
        {
            "REGIONAL_CA_SOURCE_CERT_PATH": str(ca_cert),
            "REGIONAL_CA_SIGNING_KEY_PATH": str(ca_key),
            "REGIONAL_CA_SERIAL_PATH": str(ca_dir / "ca.srl"),
            "DBMAP_INSTALLATION_HOSTNAME": "regional.test",
            "DBMAP_LAN_IP": "127.0.0.1",
        }
    )
    subprocess.run(
        [str(script)],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
    )

    install_shared = tmp_path / "deployments" / "regional" / "shared"
    regional_ca = install_shared / "trust" / "ca.crt"
    assert regional_ca.read_bytes() == ca_cert.read_bytes()
    for service in SERVICES:
        service_dir = install_shared / service / "certs"
        certificate = service_dir / f"{service}.crt"
        private_key = service_dir / f"{service}.key"
        assert certificate.is_file()
        assert private_key.is_file()
        assert stat.S_IMODE(private_key.stat().st_mode) == 0o600
        assert (service_dir / "ca.crt").read_bytes() == ca_cert.read_bytes()
        subprocess.run(
            ["openssl", "verify", "-CAfile", str(regional_ca), str(certificate)],
            check=True,
            capture_output=True,
            text=True,
        )

    custom_dir = tmp_path / "custom-certs"
    overrides = {"REGIONAL_CA_CERT_PATH": str(custom_dir / "trust" / "regional-ca.crt")}
    for service in SERVICES:
        overrides[f"REGIONAL_{service.upper()}_CERT_PATH"] = str(
            custom_dir / service / f"{service}.crt"
        )
        overrides[f"REGIONAL_{service.upper()}_KEY_PATH"] = str(
            custom_dir / service / f"{service}.key"
        )
    environment.update(overrides)
    subprocess.run(
        [str(script)],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert Path(overrides["REGIONAL_CA_CERT_PATH"]).is_file()
    for service in SERVICES:
        assert Path(overrides[f"REGIONAL_{service.upper()}_CERT_PATH"]).is_file()
        assert Path(overrides[f"REGIONAL_{service.upper()}_KEY_PATH"]).is_file()

    assert not list((regional_dir / "shared").rglob("ca.key"))
    compose = (REGIONAL_DIR / "compose.yaml").read_text(encoding="utf-8")
    assert "REGIONAL_CA_SIGNING_KEY_PATH" not in compose
    assert "../shared/ca/ca.key" not in compose

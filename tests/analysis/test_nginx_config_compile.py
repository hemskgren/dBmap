"""Compile the rendered Nginx configuration with the image's PCRE2."""

import re
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_PATH = ROOT / "nginx" / "default.conf.template"
NAME = re.compile(r"\(\?<([A-Za-z0-9_]+)>")
NGINX_IMAGE = "nginx:1.27-alpine"
PCRE2_NAME_MAX = 32


def named_groups(template: str) -> list[str]:
    return NAME.findall(template)


def render(template: str, base_path: str = "") -> str:
    """Apply the same two substitutions as the Nginx image envsubst filter."""
    return template.replace("${DBMAP_HTTPS_PORT}", "8443").replace(
        "${DBMAP_PUBLIC_BASE_PATH}", base_path
    )


def compile_config(config: str) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory(prefix="dbmap-nginx-config-") as temporary:
        directory = Path(temporary)
        (directory / "default.conf").write_text(config, encoding="utf-8")
        certs = directory / "certs"
        certs.mkdir()
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", str(certs / "nginx.key"),
                "-out", str(certs / "nginx.crt"),
                "-days", "1", "-subj", "/CN=nginx-config-test",
            ],
            check=True, capture_output=True, text=True,
        )
        (certs / "ca.crt").write_text((certs / "nginx.crt").read_text(encoding="utf-8"), encoding="utf-8")
        return subprocess.run(
            [
                "docker", "run", "--rm", "--network", "none",
                "-v", f"{directory / 'default.conf'}:/etc/nginx/conf.d/default.conf:ro",
                "-v", f"{certs}:/certs:ro",
                NGINX_IMAGE,
                "sh", "-c", "mkdir -p /var/log/nginx/dbmap && nginx -t",
            ],
            capture_output=True, text=True, check=False,
        )


def test_every_named_capture_fits_the_pcre2_limit() -> None:
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    names = named_groups(template)
    too_long = [name for name in names if len(name) > PCRE2_NAME_MAX]
    assert too_long == []
    assert "obs_sec_base" in names
    assert "obs_sec_uri" in names
    assert "observations_security_request_base" not in template
    assert "observations_security_uri" not in template


@pytest.mark.parametrize("base_path", ["", "/dbmap"])
def test_rendered_configuration_passes_nginx_test(base_path: str) -> None:
    result = compile_config(
        render(TEMPLATE_PATH.read_text(encoding="utf-8"), base_path)
    )
    assert result.returncode == 0, result.stderr


def test_previous_capture_names_fail_nginx_test() -> None:
    broken = TEMPLATE_PATH.read_text(encoding="utf-8")
    broken = broken.replace("obs_sec_base", "observations_security_request_base")
    broken = broken.replace("obs_sec_uri", "observations_security_uri")
    result = compile_config(render(broken))
    assert result.returncode != 0
    assert "subpattern name is too long" in result.stderr

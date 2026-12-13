import argparse
import subprocess
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

SCRIPT_DIRECTORY = Path(__file__).parents[2] / "scripts"
HUB_SCRIPTS = (
    "ear_audio_compare.py",
    "hub_admin.py",
    "hub_event_track.py",
    "hub_firmware.py",
    "hub_summary.py",
)

_hub_cli_spec = spec_from_file_location(
    "dbmap_hub_cli",
    SCRIPT_DIRECTORY / "lib" / "hub_cli.py",
)
assert _hub_cli_spec is not None and _hub_cli_spec.loader is not None
hub_cli = module_from_spec(_hub_cli_spec)
_hub_cli_spec.loader.exec_module(hub_cli)


def test_format_hub_http_error_keeps_html_gateway_pages_to_one_line() -> None:
    html = (
        "<!doctype html>\n<html lang=\"en\"><head><title>Hub temporarily unavailable"
        " · dBmap</title></head><body><h1>The Hub is taking a short listening break."
        "</h1></body></html>"
    )
    message = hub_cli.format_hub_http_error(502, html, path="/api/v1/nodes")
    assert message == (
        "hub API /api/v1/nodes returned HTTP 502: Hub temporarily unavailable"
    )
    assert "<" not in message


def test_format_hub_http_error_prefers_json_detail() -> None:
    message = hub_cli.format_hub_http_error(
        401, b'{"detail":"valid local access token required"}'
    )
    assert message == "hub API returned HTTP 401: valid local access token required"


@pytest.mark.parametrize("script_name", HUB_SCRIPTS)
def test_hub_script_without_arguments_prints_help(script_name):
    result = subprocess.run(
        [sys.executable, str(SCRIPT_DIRECTORY / script_name)],
        capture_output=True,
        check=False,
        text=True,
    )

    assert result.returncode == 0
    assert result.stdout.startswith("usage:")
    assert result.stderr == ""


@pytest.mark.parametrize(
    "script_name,commands",
    (
        ("ear_audio_compare.py", "{list,watch}"),
        ("hub_summary.py", "{list,watch}"),
        ("hub_event_track.py", "{list,brief,watch,summary}"),
    ),
)
def test_report_tools_show_list_and_watch_positional_commands(script_name, commands):
    result = subprocess.run(
        [sys.executable, str(SCRIPT_DIRECTORY / script_name), "--help"],
        capture_output=True,
        check=False,
        text=True,
    )

    assert result.returncode == 0
    assert "positional arguments:" in result.stdout
    assert commands in result.stdout


def test_read_commands_use_the_viewer_token(monkeypatch, tmp_path: Path) -> None:
    certificate = tmp_path / "ca.crt"
    certificate.write_text("certificate", encoding="utf-8")
    monkeypatch.setenv("DBMAP_VIEWER_TOKEN", "v" * 32)
    monkeypatch.setenv("DBMAP_ADMIN_TOKEN", "a" * 32)
    parser = argparse.ArgumentParser()
    args = argparse.Namespace(hub_host="192.0.2.10", hub_port=8443, base_path="", ca=str(certificate))
    _url, token = hub_cli.validate_hub_connection(args, parser, privilege="read")
    assert token == "v" * 32
    monkeypatch.delenv("DBMAP_VIEWER_TOKEN")
    with pytest.raises(SystemExit):
        hub_cli.validate_hub_connection(args, parser, privilege="read")

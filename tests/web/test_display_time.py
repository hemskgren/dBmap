"""Web presentation datetime: runtime config + shared formatter contract."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
from pathlib import Path

import pytest

WEB_ROOT = Path(__file__).resolve().parents[2] / "web"


def _load_serve():
    spec = importlib.util.spec_from_file_location(
        "dbmap_web_serve",
        WEB_ROOT / "serve.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_display_config_js_default_stockholm(monkeypatch) -> None:
    serve = _load_serve()
    monkeypatch.delenv("DBMAP_DISPLAY_TIMEZONE", raising=False)
    monkeypatch.delenv("SP_MAP_ENABLED", raising=False)
    body = serve.build_display_config_js().decode("utf-8")
    assert 'window.DBMAP_DISPLAY_TIMEZONE = "Europe/Stockholm";' in body
    assert "window.SP_MAP_ENABLED = false;" in body


def test_display_config_js_uses_env_and_rejects_unsafe(monkeypatch) -> None:
    serve = _load_serve()
    monkeypatch.setenv("DBMAP_DISPLAY_TIMEZONE", "UTC")
    assert '"UTC"' in serve.build_display_config_js().decode("utf-8")
    monkeypatch.setenv("DBMAP_DISPLAY_TIMEZONE", 'Evil"; alert(1);//')
    assert (
        'window.DBMAP_DISPLAY_TIMEZONE = "Europe/Stockholm";'
        in serve.build_display_config_js().decode("utf-8")
    )


def test_display_time_js_is_shared_contract() -> None:
    text = (WEB_ROOT / "display-time.js").read_text(encoding="utf-8")
    assert "Europe/Stockholm" in text
    assert "formatDisplayDateTime" in text
    assert "YYYY-MM-DD" in text or "${year}-${month}-${day}" in text
    index_html = (WEB_ROOT / "index.html").read_text(encoding="utf-8")
    map_client = (WEB_ROOT / "map" / "dbmap-map.mjs").read_text(encoding="utf-8")
    assert "/display-config.js" in index_html
    assert "/display-time.js" in index_html
    assert "formatDisplayDateTime" in index_html
    assert "EU_DATE_TIME_FORMATTER" not in index_html
    assert "/display-config.js" in map_client
    assert "/display-time.js" in map_client
    assert "formatDisplayDateTime" in map_client
    assert "typeof formatDisplayDateTime === 'function'" in index_html
    assert "typeof globalThis.formatDisplayDateTime === 'function'" in map_client


def test_compose_passes_display_timezone_without_rebuild_requirement() -> None:
    root = Path(__file__).resolve().parents[2]
    compose = (root / "compose.yaml").read_text(encoding="utf-8")
    regional = (root / "regional" / "compose.yaml").read_text(encoding="utf-8")
    assert "DBMAP_DISPLAY_TIMEZONE: ${DBMAP_DISPLAY_TIMEZONE:-Europe/Stockholm}" in compose
    assert "SP_MAP_ENABLED: ${SP_MAP_ENABLED:-false}" in compose
    assert "SP_MAP_ENABLED: ${SP_MAP_ENABLED:-false}" in regional


def test_nginx_allows_display_time_js_when_base_path_empty() -> None:
    template = (
        Path(__file__).resolve().parents[2] / "nginx" / "default.conf.template"
    ).read_text(encoding="utf-8")
    assert "display-time\\.js" in template
    assert "display-config\\.js" in template
    asset_route = template.index("display-time\\.js")
    only_base = template.index("(?<only_base>")
    assert asset_route < only_base


def test_observation_timeline_uses_stockholm_24_hour_clock_across_dst() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for JavaScript formatting tests")
    html = (WEB_ROOT / "index.html").read_text()
    slot = html.split("      function formatSlotLabel(", 1)[1].split(
        "      function observationAdmission(", 1
    )[0]
    script = (
        (WEB_ROOT / "display-time.js").read_text()
        + f"\nfunction formatSlotLabel({slot}\n"
        + """
        const assert = require('node:assert/strict');
        const label = (utc) => formatSlotLabel(Date.parse(utc));
        assert.equal(label('2026-01-12T15:07:05Z'), '16:07');
        assert.equal(label('2026-07-12T15:07:05Z'), '17:07');
        assert.equal(label('2026-03-29T00:59:59Z'), '01:59');
        assert.equal(label('2026-03-29T01:00:00Z'), '03:00');
        assert.equal(label('2026-10-25T00:59:59Z'), '02:59');
        assert.equal(label('2026-10-25T01:00:00Z'), '02:00');
        assert.equal(label('2026-01-12T23:00:00Z'), '00:00');
        assert.equal(label('invalid'), 'Unknown');
        delete globalThis.formatDisplayDateTime;
        assert.equal(label('2026-07-12T15:07:05Z'), '17:07');
        """
    )
    subprocess.run([node, "-e", script], check=True, timeout=10)

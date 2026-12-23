"""Map capability gate shared by the Local and Regional shells."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _serve(path: Path):
    spec = importlib.util.spec_from_file_location("map_serve", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_map_flag_accepts_only_true(monkeypatch) -> None:
    local = _serve(ROOT / "web" / "serve.py")
    regional = _serve(ROOT / "regional" / "web" / "serve.py")
    monkeypatch.delenv("SP_MAP_ENABLED", raising=False)
    assert local.map_capability_enabled() is False
    assert regional.map_capability_enabled() is False
    for raw in ("false", "TRUE", "1", "yes", ""):
        monkeypatch.setenv("SP_MAP_ENABLED", raw)
        assert b"window.SP_MAP_ENABLED = false;\n" in local.build_display_config_js()
        assert b"window.SP_MAP_ENABLED = false;\n" in regional.build_display_config_js()
    monkeypatch.setenv("SP_MAP_ENABLED", " true ")
    assert b"window.SP_MAP_ENABLED = true;\n" in local.build_display_config_js()
    assert b"window.SP_MAP_ENABLED = true;\n" in regional.build_display_config_js()
    assert b"observations: true, mapObjects: true" in local.build_display_config_js()
    assert b"observations: false, mapObjects: false" in regional.build_display_config_js()


def test_regional_display_config_exposes_only_public_hub_address_settings(monkeypatch) -> None:
    regional = _serve(ROOT / "regional" / "web" / "serve.py")
    values = {
        "REGIONAL_HUB_ID": "regional-id",
        "DBMAP_LAN_IP": "192.0.2.10",
        "DBMAP_HTTPS_PORT": "443",
        "DBMAP_INSTALLATION_HOSTNAME": "regional.example",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)

    body = regional.build_display_config_js().decode("utf-8")
    assert 'window.DBMAP_REGIONAL_HUB_ID = "regional-id";' in body
    assert 'window.DBMAP_LAN_IP = "192.0.2.10";' in body
    assert 'window.DBMAP_HTTPS_PORT = "443";' in body
    assert 'window.DBMAP_INSTALLATION_HOSTNAME = "regional.example";' in body


def test_shells_hide_the_map_until_enabled() -> None:
    local = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    regional = (ROOT / "regional" / "web" / "index.html").read_text(encoding="utf-8")
    assert 'id="open-map"' in local
    assert "window.SP_MAP_ENABLED !== true) mapButton.hidden = true" in local
    assert 'id="open-map" type="button" hidden' in regional
    assert "window.SP_MAP_ENABLED === true) mapButton.hidden = false" in regional
    assert "openSPMapWindow" in local
    assert "openSPMapWindow" in regional
    launcher = (ROOT / "packages/sp-map-web/src/open-window.js").read_text()
    for feature in ("dbmap-map", "popup=yes", "location=no", "toolbar=no", "menubar=no",
                    "directories=no", "resizable=yes", "scrollbars=yes"):
        assert feature in launcher
    assert "dbmapGetMapSession" in regional
    assert "COPY --from=dbmap_web map /web/map" in (ROOT / "regional/web/Dockerfile").read_text()
    nginx = (ROOT / "nginx" / "default.conf.template").read_text(encoding="utf-8")
    assert "sp-map\\.js" in nginx
    for dockerfile in (ROOT / "web" / "Dockerfile", ROOT / "regional" / "web" / "Dockerfile"):
        text = dockerfile.read_text(encoding="utf-8")
        assert "sp-map-web/src/map.js" in text
        assert "sp-map-web/vendor/leaflet" in text
        assert "sp-map-web/stamp.py" in text

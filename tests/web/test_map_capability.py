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
        assert local.build_display_config_js().decode().endswith(
            "window.SP_MAP_ENABLED = false;\n"
        )
        assert regional.build_display_config_js() == b"window.SP_MAP_ENABLED = false;\n"
    monkeypatch.setenv("SP_MAP_ENABLED", " true ")
    assert b"window.SP_MAP_ENABLED = true;\n" in local.build_display_config_js()
    assert regional.build_display_config_js() == b"window.SP_MAP_ENABLED = true;\n"


def test_shells_hide_the_map_until_enabled() -> None:
    local = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    regional = (ROOT / "regional" / "web" / "index.html").read_text(encoding="utf-8")
    regional_map = (ROOT / "regional" / "web" / "map" / "index.html").read_text(
        encoding="utf-8"
    )
    assert 'id="open-map"' in local
    assert "window.SP_MAP_ENABLED !== true) mapButton.hidden = true" in local
    assert "'dbmap-map'" in local
    assert 'id="open-map" type="button" hidden' in regional
    assert "window.SP_MAP_ENABLED === true) mapButton.hidden = false" in regional
    assert "'dbmap-map'" in regional
    features = "'popup,location=no,width=1100,height=820,resizable=yes,scrollbars=yes'"
    assert features in local
    assert features in regional
    assert "Map is disabled" in regional_map
    assert "The Map capability is not enabled for this installation." in regional_map
    assert "loadDevices: async () => []" in regional_map
    assert "/api/v1/devices" not in regional_map
    nginx = (ROOT / "nginx" / "default.conf.template").read_text(encoding="utf-8")
    assert "sp-map\\.js" in nginx
    for dockerfile in (ROOT / "web" / "Dockerfile", ROOT / "regional" / "web" / "Dockerfile"):
        text = dockerfile.read_text(encoding="utf-8")
        assert "sp-map-web/src/map.js" in text
        assert "sp-map-web/vendor/leaflet" in text
        assert "sp-map-web/stamp.py" in text

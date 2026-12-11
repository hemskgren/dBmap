"""Nginx must route /api/v1/map-objects before the Hub API catch-all."""

from pathlib import Path

TEMPLATE = (
    Path(__file__).resolve().parents[2] / "nginx" / "default.conf.template"
).read_text(encoding="utf-8")


def test_map_objects_route_is_specific_and_has_unavailable_fallback() -> None:
    assert "/api/v1/map-objects" in TEMPLATE
    assert "$observations_upstream" in TEMPLATE
    assert "proxy_ssl_name observations;" in TEMPLATE
    assert "@map_objects_unavailable" in TEMPLATE
    assert "Observations service is unavailable" in TEMPLATE
    hub_catch_all = TEMPLATE.index("(?<api_uri>/api/.*)")
    map_objects_route = TEMPLATE.index("/api/v1/map-objects")
    assert map_objects_route < hub_catch_all
    security_route = TEMPLATE.index("/api/v1/security/observations")
    assert security_route < hub_catch_all
    assert security_route < TEMPLATE.index("proxy_pass https://$hub_upstream$api_uri")
    assert "/api/v1/observations/components/" not in TEMPLATE
    assert "/api/v1/observations/database" not in TEMPLATE

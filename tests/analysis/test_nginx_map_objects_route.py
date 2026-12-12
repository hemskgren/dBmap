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
    events_route = TEMPLATE.index("/api/v1/events")
    assert events_route < hub_catch_all
    weather_route = TEMPLATE.index("/api/v1/weather")
    assert weather_route < hub_catch_all
    assert weather_route < events_route
    weather_block = TEMPLATE[weather_route:TEMPLATE.index("\n    }", weather_route)]
    assert "proxy_set_header Authorization $http_authorization;" in weather_block
    assert "proxy_pass https://$observations_upstream$weather_api_uri" in weather_block
    events_block = TEMPLATE[events_route:TEMPLATE.index("\n    }", events_route)]
    assert "proxy_set_header Authorization $http_authorization;" in events_block
    assert "proxy_pass https://$observations_upstream$events_api_uri" in events_block
    security_route = TEMPLATE.index("/api/v1/security/observations")
    assert security_route < hub_catch_all
    assert security_route < TEMPLATE.index("proxy_pass https://$hub_upstream$api_uri")
    assert "/api/v1/observations/database" not in TEMPLATE


def test_admission_route_is_direct_tls_and_preserves_browser_authorization() -> None:
    route_start = TEMPLATE.index("/api/v1/observations/components/reports/")
    route_end = TEMPLATE.index("\n    }", route_start)
    route = TEMPLATE[route_start:route_end]

    assert "reports/[^/]+/admission" in route
    assert "proxy_pass https://$observations_upstream$admission_api_uri" in route
    assert "proxy_ssl_verify on;" in route
    assert "proxy_ssl_trusted_certificate /certs/ca.crt;" in route
    assert "proxy_set_header Authorization $http_authorization;" in route
    assert "error_page 502 503 504 = @observations_unavailable;" in route
    assert route_start < TEMPLATE.index("(?<api_uri>/api/.*)")

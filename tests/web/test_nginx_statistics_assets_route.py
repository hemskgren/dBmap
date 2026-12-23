from pathlib import Path

TEMPLATE = (
    Path(__file__).resolve().parents[2] / "nginx" / "default.conf.template"
).read_text(encoding="utf-8")


def test_observation_statistics_scripts_are_exposed_as_root_assets() -> None:
    route_start = TEMPLATE.index("(?<chip_uri>")
    route_end = TEMPLATE.index("\n    }", route_start)
    route = TEMPLATE[route_start:route_end]

    for asset in (
        "sp-device-counter-stats\\.js",
        "sp-observation-admission\\.js",
        "device-observation-statistics\\.js",
    ):
        assert asset in route

    assert "if ($chip_request_base != $dbmap_public_base_path) { return 404; }" in route
    assert "proxy_pass https://$web_upstream$chip_uri;" in route


def test_firmware_and_status_assets_are_exposed_as_root_assets() -> None:
    start = TEMPLATE.index("(?<chip_uri>")
    route = TEMPLATE[start:TEMPLATE.index("\n    }", start)]
    for asset in (
        r"sp-firmware\.js", r"sp-firmware-builder\.js", r"sp-firmware\.css",
        r"sp-status\.js", r"sp-status\.css",
    ):
        assert asset in route
    assert "if ($chip_request_base != $dbmap_public_base_path) { return 404; }" in route


def test_device_web_assets_are_exposed_as_root_assets() -> None:
    start = TEMPLATE.index("(?<chip_uri>")
    route = TEMPLATE[start:TEMPLATE.index("\n    }", start)]
    assert r"sp-device\.js" in route
    assert r"sp-device\.css" in route
    assert "if ($chip_request_base != $dbmap_public_base_path) { return 404; }" in route


def test_hub_web_assets_are_exposed_as_root_assets() -> None:
    start = TEMPLATE.index("(?<chip_uri>")
    route = TEMPLATE[start:TEMPLATE.index("\n    }", start)]
    assert r"sp-hub\.js" in route
    assert r"sp-hub\.css" in route


def test_device_id_pool_assets_are_exposed_as_root_assets() -> None:
    start = TEMPLATE.index("(?<chip_uri>")
    route = TEMPLATE[start:TEMPLATE.index("\n    }", start)]
    assert r"sp-device-pool\.js" in route
    assert r"sp-device-pool\.css" in route
    assert "if ($chip_request_base != $dbmap_public_base_path) { return 404; }" in route

"""SP Map stamp covers the module and the distributed Leaflet files."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2] / "packages" / "sp-map-web"
WEB = re.compile(r'export const SP_MAP_WEB_REVISION = "([0-9a-f]*)";')
VENDOR = re.compile(r'export const SP_MAP_VENDOR_REVISION = "([0-9a-f]*)";')


def stamp_module():
    spec = importlib.util.spec_from_file_location(
        "sp_map_stamp", PACKAGE / "stamp.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def revisions(text: str) -> tuple[str, str]:
    web = WEB.search(text)
    vendor = VENDOR.search(text)
    assert web is not None and vendor is not None
    return web.group(1), vendor.group(1)


def test_stamp_is_deterministic_and_covers_vendor_files() -> None:
    module = stamp_module()
    source = (PACKAGE / "src" / "map.js").read_text(encoding="utf-8")
    vendor = PACKAGE / "vendor" / "leaflet"
    first = module.stamp(source, vendor)
    second = module.stamp(first, vendor)
    assert first == second
    web, vendor_rev = revisions(first)
    assert len(web) == 64
    assert len(vendor_rev) == 64
    assert web != vendor_rev
    assert module.vendor_revision(vendor) == vendor_rev

    changed_source = source.replace("Loading map", "Loading the map", 1)
    changed_web, same_vendor = revisions(module.stamp(changed_source, vendor))
    assert changed_web != web
    assert same_vendor == vendor_rev


def test_vendor_revision_changes_when_a_distributed_file_changes(tmp_path) -> None:
    module = stamp_module()
    source = (PACKAGE / "src" / "map.js").read_text(encoding="utf-8")
    vendor = PACKAGE / "vendor" / "leaflet"
    original = revisions(module.stamp(source, vendor))[1]
    copied = tmp_path / "leaflet"
    copied.mkdir()
    for path in vendor.rglob("*"):
        if not path.is_file():
            continue
        target = copied / path.relative_to(vendor)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())
    css = copied / "leaflet.css"
    css.write_bytes(css.read_bytes() + b"\n")
    changed = revisions(module.stamp(source, copied))
    assert changed[0] == revisions(module.stamp(source, vendor))[0]
    assert changed[1] != original


def test_extracted_directory_must_match_the_declared_vendor_revision(tmp_path) -> None:
    module = stamp_module()
    source = (PACKAGE / "src" / "map.js").read_text(encoding="utf-8")
    vendor = tmp_path / "source"
    vendor.mkdir()
    (vendor / "leaflet.js").write_text("leaflet", encoding="utf-8")
    (vendor / "leaflet.css").write_text("css", encoding="utf-8")
    (vendor / "LICENSE").write_text("BSD", encoding="utf-8")
    stamped = module.stamp(source, vendor)
    extracted = tmp_path / "image"
    extracted.mkdir()
    for path in vendor.iterdir():
        (extracted / path.name).write_bytes(path.read_bytes())
    assert module.vendor_revision(extracted) == module.embedded_vendor_revision(stamped)
    (extracted / "leaflet.css").write_text("css\n", encoding="utf-8")
    assert module.vendor_revision(extracted) != module.embedded_vendor_revision(stamped)


def test_leaflet_assets_live_only_in_the_platform_package() -> None:
    root = PACKAGE.parents[1]
    assert (PACKAGE / "vendor" / "leaflet" / "leaflet.js").is_file()
    assert (PACKAGE / "vendor" / "leaflet" / "leaflet.css").is_file()
    assert "BSD" in (PACKAGE / "vendor" / "leaflet" / "LICENSE").read_text(
        encoding="utf-8"
    )
    assert "1.9.4" in (PACKAGE / "UPSTREAM.txt").read_text(encoding="utf-8")
    assert not (root / "web" / "map" / "vendor").exists()

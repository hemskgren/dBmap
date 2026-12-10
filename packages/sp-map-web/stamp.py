"""Write SP Map content revisions into a copy of the module.

SP_MAP_WEB_REVISION fingerprints map.js with both revision declarations
emptied. SP_MAP_VENDOR_REVISION fingerprints the distributed Leaflet files.
Stamping the same inputs again produces the same file. A JavaScript-only
revision does not cover the vendor files.
"""

import hashlib
import re
import sys
from pathlib import Path

WEB_DECLARATION = re.compile(r'export const SP_MAP_WEB_REVISION = "[0-9a-f]*";')
VENDOR_DECLARATION = re.compile(
    r'export const SP_MAP_VENDOR_REVISION = "[0-9a-f]*";'
)
EMPTY_WEB = 'export const SP_MAP_WEB_REVISION = "";'
EMPTY_VENDOR = 'export const SP_MAP_VENDOR_REVISION = "";'


def vendor_revision(vendor_dir: Path) -> str:
    files = sorted(path for path in vendor_dir.rglob("*") if path.is_file())
    if not files:
        raise ValueError(f"no vendor files in {vendor_dir}")
    digest = hashlib.sha256()
    for path in files:
        relative = path.relative_to(vendor_dir).as_posix().encode()
        digest.update(relative)
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def stamp(source: str, vendor_dir: Path) -> str:
    if len(WEB_DECLARATION.findall(source)) != 1:
        raise ValueError("map.js must declare SP_MAP_WEB_REVISION once")
    if len(VENDOR_DECLARATION.findall(source)) != 1:
        raise ValueError("map.js must declare SP_MAP_VENDOR_REVISION once")
    normalized = VENDOR_DECLARATION.sub(EMPTY_VENDOR, source, count=1)
    normalized = WEB_DECLARATION.sub(EMPTY_WEB, normalized, count=1)
    web = hashlib.sha256(normalized.encode()).hexdigest()
    vendor = vendor_revision(vendor_dir)
    stamped = WEB_DECLARATION.sub(
        f'export const SP_MAP_WEB_REVISION = "{web}";',
        normalized,
        count=1,
    )
    return VENDOR_DECLARATION.sub(
        f'export const SP_MAP_VENDOR_REVISION = "{vendor}";',
        stamped,
        count=1,
    )


def embedded_vendor_revision(stamped: str) -> str:
    found = VENDOR_DECLARATION.findall(stamped)
    if len(found) != 1:
        raise ValueError("stamped map.js must declare SP_MAP_VENDOR_REVISION once")
    digest = found[0].split('"')[1]
    if len(digest) != 64:
        raise ValueError("stamped map.js has no vendor revision")
    return digest


def main() -> None:
    if sys.argv[1] == "--check-vendor":
        vendor_dir = Path(sys.argv[2])
        stamped = Path(sys.argv[3]).read_text(encoding="utf-8")
        actual = vendor_revision(vendor_dir)
        expected = embedded_vendor_revision(stamped)
        if actual != expected:
            raise SystemExit(
                f"vendor digest mismatch: directory {actual} declared {expected}"
            )
        return
    source = Path(sys.argv[1])
    destination = Path(sys.argv[2])
    vendor_dir = Path(sys.argv[3])
    destination.write_text(
        stamp(source.read_text(encoding="utf-8"), vendor_dir),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()

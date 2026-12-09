"""Content fingerprint for the sp-security sources that a wheel installs.

The generated build_info module is excluded. Its text is a function of this
fingerprint, so two builds of the same sources embed the same revision.
"""

import hashlib
from pathlib import Path


def content_revision(package_dir: Path) -> str:
    rows: list[bytes] = []
    for path in sorted(package_dir.rglob("*.py")):
        if "__pycache__" in path.parts or path.name == "build_info.py":
            continue
        relative = path.relative_to(package_dir).as_posix().encode()
        rows.append(relative + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return hashlib.sha256(b"".join(rows)).hexdigest()

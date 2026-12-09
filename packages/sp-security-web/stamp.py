"""Write the SP Security Web content revision into a copy of the module.

The fingerprint covers the module with the revision declaration emptied.
Running the stamp again produces the same file.
"""

import hashlib
import re
import sys
from pathlib import Path

DECLARATION = re.compile(r'export const SP_SECURITY_WEB_REVISION = "[0-9a-f]*";')
EMPTY = 'export const SP_SECURITY_WEB_REVISION = "";'


def stamp(source: str) -> str:
    if len(DECLARATION.findall(source)) != 1:
        raise ValueError("security.js must declare SP_SECURITY_WEB_REVISION once")
    normalized = DECLARATION.sub(EMPTY, source, count=1)
    digest = hashlib.sha256(normalized.encode()).hexdigest()
    return DECLARATION.sub(
        f'export const SP_SECURITY_WEB_REVISION = "{digest}";',
        normalized,
        count=1,
    )


def main() -> None:
    source = Path(sys.argv[1]).read_text(encoding="utf-8")
    Path(sys.argv[2]).write_text(stamp(source), encoding="utf-8")


if __name__ == "__main__":
    main()

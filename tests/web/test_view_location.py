"""The Web view URL keeps only the parameters that belong to the current view."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_local_ingress_serves_the_view_helper() -> None:
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    nginx = (ROOT / "nginx" / "default.conf.template").read_text(encoding="utf-8")
    assert "/view-location.js" in html
    assert "view-location\\.js" in nginx


def test_event_query_belongs_to_the_events_view() -> None:
    subprocess.run(
        ["node", "--input-type=module", "-"],
        cwd=ROOT,
        check=True,
        input=r"""
import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';

await import(pathToFileURL('./web/view-location.js').href);
const locate = globalThis.dbmapViewLocation;
assert.equal(
  locate('https://dbmap.local/?event=e2ce9668-3d3b-456f-9e7b-58d1a86018c0&kept=1#events', 'observations', ''),
  '/?kept=1#observations',
);
assert.equal(
  locate('https://dbmap.local/?kept=1#observations', 'events', 'e2ce9668-3d3b-456f-9e7b-58d1a86018c0'),
  '/?kept=1&event=e2ce9668-3d3b-456f-9e7b-58d1a86018c0#events',
);
assert.equal(
  locate('https://dbmap.local/?event=e2ce9668-3d3b-456f-9e7b-58d1a86018c0#events', 'events', ''),
  '/#events',
);
""",
        text=True,
    )

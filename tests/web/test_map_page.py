"""Exercise the shared product adapter against complete paginated fixtures."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_shared_map_adapter_handles_pagination_and_product_layers() -> None:
    subprocess.run(["node", "--input-type=module", "-"], cwd=ROOT, check=True, input=r"""
import assert from 'node:assert/strict';
import {collectPages, decorateDevices, observationStats, layerObjects, mapCatalog}
  from './web/map/dbmap-map.mjs';

const records = Array.from({length: 537}, (_, i) => ({
  identity: {node_id: i < 500 ? 'EAR-1' : 'EAR-2', observation_id: i % 2 ? 'shared' : 'another'},
}));
const paths = [];
const get = async (path) => {
  paths.push(path);
  const query = new URL(path, 'https://test.invalid').searchParams;
  const page = Number(query.get('page'));
  return {
    reports: records.slice((page - 1) * 500, page * 500),
    pagination: {page, page_size: 500, order: 'newest', total_count: 537, total_pages: 2, snapshot_id: 540},
  };
};
const reports = await collectPages(get, '/api/v1/observations', 'reports', {received_from: 'recent'});
assert.equal(reports.length, 537);
assert.match(paths[1], /snapshot_id=540/);
assert.match(paths[1], /received_from=recent/);
await assert.rejects(collectPages(async path => {
  const page = await get(path);
  if (page.pagination.page === 2) page.pagination.snapshot_id = 541;
  return page;
}, '/api/v1/observations', 'reports'), /Incomplete/);
const devices = [{device_id:'EAR-1', node_type:'EAR'}, {device_id:'EAR-2', node_type:'EAR'}];
const group = {devices};
const decoration = decorateDevices(group, observationStats(reports), true);
assert.equal(decoration.badge, '4 (537)');
assert.match(decoration.details['EAR-2'], /2 \(37\)/);
assert.equal(decorateDevices(group, observationStats([]), true).badge, '0 (0)');
assert.equal(decorateDevices(group, undefined, true).badge, '—');
assert.equal(decorateDevices(group, undefined, false).badge, '');
const route = {points:[{lat:10,lon:20},{lat:11,lon:21}]};
const analysis = {observations:[{id:'one',lat:10,lon:20,signal_level_dbfs:-11}]};
assert.equal(layerObjects(route)[0].kind, 'polyline');
assert.equal(layerObjects(analysis)[0].kind, 'marker');
assert.doesNotMatch(JSON.stringify(layerObjects(analysis)), /dbfs|-11/i);
const rows = [
  {id:'route',namespace:'demo',metadata:{kind:'map-layer',dataset:'demo',layer:'route'},content:route},
  {id:'analysis',namespace:'demo',metadata:{kind:'map-layer',dataset:'demo',layer:'analysis'},content:analysis},
];
assert.equal(mapCatalog(rows).views[0].layerIds.length, 2);
assert.equal(mapCatalog(rows).layers.length, 2);
assert.equal(mapCatalog([]).views.length, 0);
""", text=True)

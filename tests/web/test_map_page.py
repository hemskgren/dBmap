"""Exercise the shared product adapter against complete paginated fixtures."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_shared_map_adapter_handles_pagination_and_product_layers() -> None:
    subprocess.run(["node", "--input-type=module", "-"], cwd=ROOT, check=True, input=r"""
import assert from 'node:assert/strict';
import {collectPages, decorateDevices, eventCounts, observationStats, layerObjects, mapCatalog, popupLines, publishedLayersForEvent}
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
assert.equal(decoration.badge, 'E: —, O: 4 (537)');
assert.equal(decoration.showBadgeInPopup, false);
assert.match(decoration.details['EAR-2'], /E: —, O: 2 \(37\) · 15 min/);
assert.equal(/\bear\b/i.test(decoration.details['EAR-2']), false);
assert.equal(decorateDevices(group, observationStats([]), true).badge, 'E: —, O: 0 (0)');
assert.match(decorateDevices(group, observationStats([]), true).details['EAR-1'], /Last seen:.*E: —, O: 0 \(0\) · 15 min/);
assert.match(decorateDevices(group, undefined, true).details['EAR-1'], /E: —, O: — · 15 min/);
assert.equal(decorateDevices(group, undefined, true).badge, 'E: —, O: —');
assert.equal(decorateDevices(group, undefined, false).badge, '');
assert.equal(decorateDevices(group, observationStats([]), false).details['EAR-1'].includes('E:'), false);
const output = decorateDevices({devices: [{device_id: 'OUT-1', node_type: 'Output'}]}, observationStats([]), true, new Map());
assert.match(output.details['OUT-1'], /Output · Last seen:/);
assert.equal(output.badge, 'E: 0, O: 0 (0)');
const membership = eventCounts([
  {event_id: 'one', members: [
    {device_id: 'EAR-1', observation_id: 'a'},
    {device_id: 'EAR-1', observation_id: 'b'},
  ]},
  {event_id: 'two', members: [
    {device_id: 'EAR-1', observation_id: 'c'},
    {device_id: 'EAR-2', observation_id: 'd'},
  ]},
  {event_id: 'two', members: [{device_id: 'EAR-2', observation_id: 'e'}]},
]);
assert.equal(membership.get('EAR-1').size, 2);
assert.equal(membership.get('EAR-2').size, 1);
const shared = decorateDevices(group, observationStats([]), true, membership);
assert.equal(shared.badge, 'E: 3, O: 0 (0)');
assert.match(shared.details['EAR-1'], /E: 2, O: 0 \(0\) · 15 min/);
assert.match(shared.details['EAR-2'], /E: 1, O: 0 \(0\) · 15 min/);
const route = {points:[{lat:10,lon:20},{lat:11,lon:21}]};
const analysis = {observations:[{id:'one',lat:10,lon:20,signal_level_dbfs:-11}]};
assert.equal(layerObjects(route)[0].kind, 'polyline');
assert.equal(layerObjects(analysis)[0].kind, 'marker');
assert.doesNotMatch(JSON.stringify(layerObjects(analysis)), /dbfs|-11/i);
const rich = {
  observations: [
    {id:'a', lat:59.35, lon:18.05, node_id:'SIM-A', event_id:'event-1'},
    {id:'b', lat:59.33, lon:18.12, node_id:'SIM-B', event_id:'event-1'},
    {id:'c', lat:59.32, lon:18.05, node_id:'SIM-C', event_id:'event-1'},
  ],
  localizations: [{
    id:'loc-1', lat:59.34, lon:18.08, status:'weak', event_id:'event-1', score:5,
    contributing_ears:['SIM-A','SIM-B'], membership_ear_ids:['SIM-A','SIM-B','SIM-C'],
    persistent_event_id:'be51fdbb-2929-4681-a5f8-c213aab259c4',
  }],
};
const drawn = layerObjects(rich, {eventBase: ''});
assert.equal(drawn.filter(item => item.kind === 'circle').length, 1);
assert.equal(drawn.find(item => item.kind === 'circle').radius, 800);
const lines = drawn.filter(item => item.kind === 'polyline');
assert.equal(lines.length, 3);
const byNode = Object.fromEntries(lines.map(item => [item.id.split(':').at(-1), item]));
assert.equal(byNode['SIM-A'].weight, 2.5);
assert.equal(byNode['SIM-B'].weight, 2.5);
assert.equal(byNode['SIM-C'].weight, 2);
assert.equal(byNode['SIM-C'].opacity, 0.8);
assert.equal(byNode['SIM-C'].color, '#ea580c');
assert.equal(drawn.filter(item => item.kind === 'marker' && item.color === '#ea580c').length, 1);
const sharedEvents = layerObjects({
  observations: [
    {id:'a1', lat:59.35, lon:18.05, node_id:'SIM-A', event_id:'event-1'},
    {id:'a2', lat:59.35, lon:18.05, node_id:'SIM-A', event_id:'event-2'},
    {id:'b', lat:59.33, lon:18.12, node_id:'SIM-B', event_id:'event-1'},
    {id:'c', lat:59.32, lon:18.05, node_id:'SIM-C', event_id:'event-2'},
  ],
  localizations: [
    {id:'loc-1', lat:59.34, lon:18.08, status:'useful', event_id:'event-1',
      contributing_ears:['SIM-A'], membership_ear_ids:['SIM-A','SIM-B']},
    {id:'loc-2', lat:59.36, lon:18.10, status:'weak', event_id:'event-2',
      contributing_ears:['SIM-C'], membership_ear_ids:['SIM-A','SIM-C']},
  ],
});
const sharedLines = sharedEvents.filter(item => item.kind === 'polyline');
assert.deepEqual(sharedLines.map(item => item.id).sort(), [
  'membership:loc-1:SIM-A', 'membership:loc-1:SIM-B',
  'membership:loc-2:SIM-A', 'membership:loc-2:SIM-C',
]);
assert.equal(sharedLines.find(item => item.id === 'membership:loc-1:SIM-A').weight, 2.5);
assert.equal(sharedLines.find(item => item.id === 'membership:loc-2:SIM-A').weight, 2);
assert.equal(sharedLines.find(item => item.id === 'membership:loc-2:SIM-A').opacity, 0.8);
assert.notDeepEqual(
  sharedLines.find(item => item.id === 'membership:loc-1:SIM-A').positions[1],
  sharedLines.find(item => item.id === 'membership:loc-2:SIM-A').positions[1],
);
const deviceMarkers = sharedEvents.filter(item => String(item.id).startsWith('observations:'));
assert.equal(deviceMarkers.length, 3);
assert.equal(deviceMarkers.filter(item => item.label.startsWith('SIM-A')).length, 1);
assert.equal(deviceMarkers.filter(item => item.label.startsWith('SIM-B')).length, 1);
assert.equal(deviceMarkers.filter(item => item.label.startsWith('SIM-C')).length, 1);
assert.equal(drawn.find(item => item.id === 'localizations:loc-1').bounds, 'focus');
assert.equal(drawn.find(item => item.id === 'quality:loc-1').focusKey, 'be51fdbb-2929-4681-a5f8-c213aab259c4');
assert.equal(drawn.find(item => item.id.startsWith('membership:')).bounds, 'focus');
assert.equal(drawn.find(item => item.id.startsWith('membership:')).focusKey, 'be51fdbb-2929-4681-a5f8-c213aab259c4');
assert.equal(drawn.find(item => item.id.startsWith('observations:')).bounds, 'context');
assert.match(drawn.find(item => item.id === 'localizations:loc-1').link, /event=be51fdbb/);
assert.equal(drawn.find(item => item.id === 'localizations:loc-1').lines.some(line => /dashed circle|epoch|be51fdbb/i.test(line.text)), false);
globalThis.formatDisplayDateTime = (value) => value.includes('11:53')
  ? '2026-12-12 12:53:18 CET' : '2026-12-12 12:57:33 CET';
const agreed = popupLines({
  state: 'promoted', score: 5, status: 'weak', membership_ear_count: 3,
  contributing_ears: ['A', 'B'],
  interval_start_utc: '2026-12-12T11:53:18.079784Z',
  interval_end_utc: '2026-12-12T11:57:33.079784Z',
  weather: [{condition: 'snow', temperature_c: -1.6, wind_speed_ms: 5.1}],
  assessment: {contributors: ['A', 'B', 'C'].map(device_id => ({
    device_id, path: [{id: 'AIRCRAFT'}, {id: 'Helicopter'}],
  }))},
});
assert.deepEqual(agreed.map(line => line.text), [
  'AIRCRAFT', '3 EARs · Assessment', '3× Aircraft · 3× Helicopter',
  '12:53:18–12:57:33 CET', 'Promoted · Score 5',
  'Localization: weak · 2 contributors', 'Snow · −1.6°C · Wind 5.1 m/s',
]);
assert.equal(agreed[2].emphasis, 'secondary');
assert.equal(agreed[3].emphasis, 'group');
assert.equal(agreed[5].emphasis, 'group');
const evolving = popupLines({membership_ear_count: 3, assessment: {contributors: [
  {device_id: 'A', path: [{id: 'AIRCRAFT'}, {id: 'Helicopter'}]},
  {device_id: 'B', path: [{id: 'AIRCRAFT'}, {id: 'Helicopter'}]},
  {device_id: 'C', label: 'AIRCRAFT'},
]}});
assert.equal(evolving[0].text, 'AIRCRAFT');
assert.equal(evolving[2].text, '3× Aircraft · 2× Helicopter');
const partial = popupLines({membership_ear_count: 3, assessment: {contributors: [
  {device_id: 'A', path: [{id: 'AIRCRAFT'}, {id: 'Helicopter'}]},
  {device_id: 'B', path: [{id: 'AIRCRAFT'}]},
]}});
assert.equal(partial[1].text, '2 of 3 EARs · Assessment');
const split = popupLines({membership_ear_count: 2, assessment: {contributors: [
  {device_id: 'A', path: [{id: 'AIRCRAFT'}, {id: 'Helicopter'}]},
  {device_id: 'B', path: [{id: 'VEHICLE'}, {id: 'Car'}]},
]}});
assert.notEqual(split[0].emphasis, 'heading');
assert.match(split.map(line => line.text).join(' '), /Aircraft/);
assert.match(split.map(line => line.text).join(' '), /Vehicle/);
const withheld = layerObjects({localizations:[{id:'x', lat:1, lon:2, status:'unavailable', contributing_ears:['SIM-A']}]});
assert.equal(withheld.length, 0);
const rows = [
  {id:'route',namespace:'demo',metadata:{kind:'map-layer',dataset:'demo',layer:'route'},content:route},
  {id:'analysis',namespace:'demo',metadata:{kind:'map-layer',dataset:'demo',layer:'analysis'},content:analysis},
];
assert.equal(mapCatalog(rows).views[0].layerIds.length, 2);
assert.equal(mapCatalog(rows).layers.length, 2);
assert.equal(mapCatalog([]).views.length, 0);
const eventId = 'be51fdbb-2929-4681-a5f8-c213aab259c4';
const published = publishedLayersForEvent([
  {id: 'older', namespace: 'demo', metadata: {kind: 'map-layer', dataset: 'demo', dataset_title: 'Demo', layer: 'old', title: 'Old'}, content: {localizations: [{persistent_event_id: eventId}]}},
  {id: 'newer', namespace: 'demo', metadata: {kind: 'map-layer', dataset: 'demo', dataset_title: 'Demo', layer: 'old', title: 'New'}, content: {localizations: [{persistent_event_id: eventId}]}},
  {id: 'other', namespace: 'demo', metadata: {kind: 'map-layer', dataset: 'other', dataset_title: 'Other', layer: 'layer', title: 'Layer'}, content: {localizations: [{persistent_event_id: eventId}]}},
  {id: 'unrelated', namespace: 'demo', metadata: {kind: 'map-layer', dataset: 'demo', layer: 'nope'}, content: {localizations: [{persistent_event_id: '00000000-0000-4000-8000-000000000001'}]}},
], eventId);
assert.equal(published.length, 2);
assert.equal(published[0].title, 'Demo · Old');
assert.equal(published[1].title, 'Other · Layer');
assert.equal(publishedLayersForEvent(published, 'not-an-event').length, 0);
""", text=True)

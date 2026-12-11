import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
import {resolve} from 'node:path';

await import(pathToFileURL(resolve(process.argv[2])));
const projected = globalThis.projectSPEvent({
  event_id: 'event-1',
  state: 'candidate',
  members: [{device_id: 'thermometer', observation_id: 'cooling-cycle'}],
  analysis: {reading: 'warm'},
});
assert.equal(projected.eventId, 'event-1');
assert.equal(projected.state, 'candidate');
assert.deepEqual(projected.members, [{deviceId: 'thermometer', observationId: 'cooling-cycle'}]);
assert.equal(projected.position, null);
const located = globalThis.projectSPEvent({
  event_id: 'event-1',
  state: 'promoted',
  members: [],
  analysis: {localization: {latitude: 59.3, longitude: 18.1, position_withheld: false}},
});
assert.deepEqual(located.position, {latitude: 59.3, longitude: 18.1});
assert.equal(typeof globalThis.createSPEventTab, 'function');

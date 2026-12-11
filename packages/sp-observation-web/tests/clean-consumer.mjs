import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
import {resolve} from 'node:path';

await import(pathToFileURL(resolve(process.argv[2])));
const lifecycle = globalThis.createSPObservationLifecycle(row => ({
  node_id: row.device,
  observation_id: row.episode,
  sequence_number: row.sequence,
  emission_kind: row.stage,
  episode_duration_ms: row.elapsed,
}));
const reports = [
  {device: 'thermometer', episode: 'cooling-cycle', sequence: 1, stage: 'start'},
  {device: 'thermometer', episode: 'cooling-cycle', sequence: 2, stage: 'end', elapsed: 3800},
];
const snapshot = lifecycle.finalizeObservationSnapshot({
  reports: [...reports, reports[1]],
  totalCount: 2,
  totalPages: 2,
  snapshotId: 2,
});
assert.equal(snapshot.meta.complete_snapshot, true);
assert.equal(snapshot.meta.duplicate_delivery_dropped, 1);
const result = lifecycle.summarizeObservationLifecycles(snapshot.reports);
assert.equal(result.combined.unique_observations, 1);
assert.equal(result.combined.completed_observations, 1);
assert.equal(result.combined.total_completed_ms, 3800);

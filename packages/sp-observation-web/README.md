# SP Observation Web

The lifecycle script exposes `createSPObservationLifecycle(projectReport)`.
The host projects its report into device and Observation identifiers, sequence
number, event time, emission kind, and episode duration. The shared component
computes browser report keys, guards paginated snapshots against duplicate
delivery, and summarizes retained lifecycles. Optional product-specific
report details remain with the host.

To exercise the component without product source, copy `src/lifecycle.js`
and `tests/clean-consumer.mjs` to an empty directory and run
`node clean-consumer.mjs lifecycle.js`.

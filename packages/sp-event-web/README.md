# SP Event Web

`createSPEventTab` lists Events and shows one Event's identity, state, interval,
and device plus Observation references. The host supplies time formatting,
product-specific analysis rendering, and navigation to an Observation.

`projectSPEvent` exposes the generic fields without interpreting analysis.
Position is present only when the stored localization includes coordinates.

Tracks are not part of this module.

To exercise the projection without product source, copy `src/events.js` and
`tests/clean-consumer.mjs` to an empty directory and run
`node clean-consumer.mjs events.js`.

/** dBmap projection for the Sensor Platform Observation lifecycle component. */
(function (global) {
  function observationFields(observation) {
    const identity = observation && observation.identity;
    const context = observation && observation.context;
    const acoustic = observation && observation.acoustic;
    const spatial = observation && observation.spatial;
    if (
      identity && typeof identity === 'object'
      && context && typeof context === 'object'
    ) {
      let classification = null;
      let bearing = null;
      let signal = null;
      if (acoustic && typeof acoustic === 'object') {
        classification = acoustic.classification;
        signal = acoustic.signal_level_dbfs;
      }
      if (spatial && typeof spatial === 'object') {
        bearing = spatial.bearing;
      }
      return {
        observation_id: identity.observation_id,
        node_id: identity.node_id,
        sequence_number: identity.sequence_number,
        event_time_utc: context.event_time_utc,
        duration_ms: context.interval_duration_ms,
        episode_duration_ms: context.episode_duration_ms,
        emission_kind: context.emission_kind,
        classification,
        bearing,
        signal_level_dbfs: signal,
      };
    }
    return observation && typeof observation === 'object' ? observation : {};
  }

  global.observationFields = observationFields;
  Object.assign(global, global.createSPObservationLifecycle(observationFields));
})(typeof window !== 'undefined' ? window : globalThis);

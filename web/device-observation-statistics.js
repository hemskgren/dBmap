/** dBmap-specific projection and explanatory text for device Observation stats. */
(function (global) {
  const DEVICE_LABELS = {
    created: "Created Observation episodes",
    published: "MQTT client-accepted publish calls",
    publish_failures: "Publish failures",
    saturated: "Counter saturation observed",
  };
  const ADMISSION_LABELS = {
    received: "Received",
    accepted: "Accepted",
    duplicates: "Duplicate",
    rejected: "Rejected",
  };

  function deviceAggregations(stats) {
    return (stats.aggregations || []).map((window) => ({
      resolution_seconds: window.resolution_seconds,
      retention_seconds: window.retention_seconds,
      buckets: (window.buckets || [])
        .filter((bucket) => bucket.device_reported !== null)
        .map((bucket) => ({
          start: bucket.start,
          counters: bucket.device_reported,
        })),
    }));
  }

  function mountDBMapDeviceObservationStatistics({root, deviceId, statistics, request}) {
    const panel = document.createElement("details");
    const body = document.createElement("div");
    const summary = document.createElement("summary");
    summary.textContent = "Observation statistics";
    panel.append(summary);

    const device = document.createElement("section");
    global.createSPCounterStats({
      root: device,
      title: "Device-reported counters",
      description: "Derived from cumulative device diagnostic counters received through MQTT health and keepalive messages.",
      deviceReported: true,
      additionalDescription: "Published reports represent MQTT client acceptance, not confirmed broker delivery.",
      counters: statistics.device_reported,
      startedAt: statistics.started_at,
      updatedAt: statistics.updated_at,
      aggregations: deviceAggregations(statistics),
      labels: DEVICE_LABELS,
      emptyMessage: "No valid device-counter snapshot has been received.",
    });

    const admission = document.createElement("section");
    const source = statistics.server_measured_source;
    const admissionOptions = {
      root: admission,
      nodeId: deviceId,
      request: source === "observations" ? request : undefined,
      labels: ADMISSION_LABELS,
      description: source === "hub"
        ? "Measured by the Hub report subscriber while Hub owns report intake."
        : "Measured independently by the Observations MQTT subscriber.",
    };
    if (source === "hub") {
      admissionOptions.statistics = {
        started_at: statistics.server_measured_started_at,
        updated_at: statistics.server_measured_updated_at,
        server_measured: statistics.server_measured,
        aggregations: (statistics.aggregations || []).map((window) => ({
          resolution_seconds: window.resolution_seconds,
          retention_seconds: window.retention_seconds,
          buckets: (window.buckets || []).map((bucket) => ({
            start: bucket.start,
            server_measured: bucket.server_measured,
          })),
        })),
      };
    } else if (source !== "observations") {
      throw new Error("The admission statistics source was invalid.");
    }
    const admissionStatistics = global.createSPObservationAdmissionStatistics({
      ...admissionOptions,
    });
    body.append(device, admission);
    panel.append(body);
    root.append(panel);
    return {panel, admissionStatistics};
  }

  global.mountDBMapDeviceObservationStatistics = mountDBMapDeviceObservationStatistics;
})(typeof window !== "undefined" ? window : globalThis);

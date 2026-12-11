import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.attributes = {};
    this.hidden = false;
    this.textContent = "";
    this.className = "";
    this.listeners = {};
  }

  append(...nodes) {
    this.children.push(...nodes);
  }

  replaceChildren(...nodes) {
    this.children = [...nodes];
  }

  setAttribute(name, value) {
    this.attributes[name] = value;
  }

  addEventListener(name, callback) {
    this.listeners[name] = callback;
  }

  text() {
    return [this.textContent, ...this.children.map(child => child.text())].join(" ");
  }
}

globalThis.document = {createElement: tag => new Element(tag)};
for (const path of process.argv.slice(2)) await import(pathToFileURL(path));

let resolveAdmission;
let requestPath;
const root = new Element("section");
const mounted = globalThis.mountDBMapDeviceObservationStatistics({
  root,
  deviceId: "EAR-001",
  statistics: {
    started_at: "2026-01-01T00:00:00+00:00",
    updated_at: "2026-01-01T00:01:00+00:00",
    server_measured_source: "observations",
    device_reported: {created: 4, published: 3, publish_failures: 1, saturated: false},
    aggregations: [{
      resolution_seconds: 3600,
      retention_seconds: 172800,
      buckets: [{
        start: "2026-01-01T00:00:00+00:00",
        hub_measured: {received: 99},
        device_reported: {created: 4, published: 3, publish_failures: 1},
      }],
    }],
  },
  request: path => {
    requestPath = path;
    return new Promise(resolve => { resolveAdmission = resolve; });
  },
});

assert.equal(
  requestPath,
  "/api/v1/observations/components/reports/EAR-001/admission",
);
assert.match(root.text(), /Created Observation episodes 4/);
assert.doesNotMatch(root.text(), /received 99/);
assert.match(root.text(), /Derived from cumulative device diagnostic counters/);
assert.match(root.text(), /Unreported increments may be lost on device restart/);
assert.match(root.text(), /Published reports represent MQTT client acceptance, not confirmed broker delivery/);
assert.match(root.text(), /Measured independently by the Observations MQTT subscriber/);
assert.match(root.text(), /Received reports are classified as accepted, duplicate or rejected/);
assert.match(root.text(), /Admission counters are independent of report retention/);

resolveAdmission({
  started_at: "2026-01-01T00:00:00+00:00",
  updated_at: "2026-01-01T00:01:00+00:00",
  server_measured: {received: 2, accepted: 2, duplicates: 0, rejected: 0},
  aggregations: [],
});
await mounted.admissionStatistics.initialLoad;
assert.match(root.text(), /Accepted 2/);

const unavailableRoot = new Element("section");
const unavailable = globalThis.mountDBMapDeviceObservationStatistics({
  root: unavailableRoot,
  deviceId: "EAR-002",
  statistics: {
    started_at: "2026-01-01T00:00:00+00:00",
    updated_at: "2026-01-01T00:01:00+00:00",
    server_measured_source: "observations",
    server_measured: {received: 99, accepted: 99, duplicates: 0, rejected: 0},
    device_reported: {created: 6, published: 4, publish_failures: 0, saturated: false},
    aggregations: [],
  },
  request: async () => {
    throw new Error("Request failed (503).");
  },
});
await unavailable.admissionStatistics.initialLoad;
assert.match(unavailableRoot.text(), /Created Observation episodes 6/);
assert.match(unavailableRoot.text(), /Admission statistics unavailable: Request failed \(503\)/);
assert.doesNotMatch(unavailableRoot.text(), /received 99/);

let hubAdmissionRequests = 0;
const hubOwnedRoot = new Element("section");
const hubOwned = globalThis.mountDBMapDeviceObservationStatistics({
  root: hubOwnedRoot,
  deviceId: "EAR-003",
  statistics: {
    started_at: "2026-01-01T00:00:00+00:00",
    updated_at: "2026-01-01T00:01:00+00:00",
    server_measured_started_at: "2026-01-01T00:00:30+00:00",
    server_measured_updated_at: "2026-01-01T00:00:55+00:00",
    server_measured_source: "hub",
    server_measured: {received: 5, accepted: 4, duplicates: 1, rejected: 0},
    device_reported: {created: 2, published: 5, publish_failures: 0, saturated: false},
    aggregations: [{
      resolution_seconds: 3600,
      retention_seconds: 172800,
      buckets: [{
        start: "2026-01-01T00:00:00+00:00",
        server_measured: {received: 5, accepted: 4, duplicates: 1, rejected: 0},
        device_reported: {created: 2, published: 5, publish_failures: 0},
      }],
    }],
  },
  request: async () => {
    hubAdmissionRequests += 1;
    throw new Error("Hub-owned counters must not request Observations.");
  },
});
await hubOwned.admissionStatistics.initialLoad;
assert.equal(hubAdmissionRequests, 0);
assert.match(hubOwnedRoot.text(), /Measured by the Hub report subscriber/);
assert.match(hubOwnedRoot.text(), /Received 5/);

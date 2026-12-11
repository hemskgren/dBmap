import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
import {resolve} from "node:path";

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
await import(pathToFileURL(resolve(process.argv[2])));
await import(pathToFileURL(resolve(process.argv[3])));

const root = new Element("div");
globalThis.createSPCounterStats({
  root,
  title: "Device counters",
  description: "Description supplied by the consumer.",
  counters: {created: 4, saturated: false},
  labels: {created: "Created"},
  aggregations: [],
  deviceReported: true,
  additionalDescription: "Product-specific publish outcome.",
});
assert.match(root.text(), /Created 4/);
assert.match(root.text(), /saturated false/);
assert.match(root.text(), /Unreported increments may be lost on device restart/);
assert.match(root.text(), /Product-specific publish outcome/);

const requests = [];
const component = globalThis.createSPObservationAdmissionStatistics({
  root,
  nodeId: "EAR-001",
  description: "Admission source supplied by the host.",
  request: async path => {
    requests.push(path);
    return {
      started_at: "2026-01-01T00:00:00+00:00",
      updated_at: "2026-01-01T00:01:00+00:00",
      server_measured: {received: 2, accepted: 1, duplicates: 1, rejected: 0},
      aggregations: [{
        resolution_seconds: 3600,
        retention_seconds: 172800,
        buckets: [{
          start: "2026-01-01T00:00:00+00:00",
          server_measured: {received: 2, accepted: 1, duplicates: 1, rejected: 0},
        }],
      }],
    };
  },
});
await component.initialLoad;
assert.deepEqual(requests, [
  "/api/v1/observations/components/reports/EAR-001/admission",
]);
assert.match(root.text(), /Server-measured admission/);
assert.match(root.text(), /received 2/);
assert.match(root.text(), /accepted 1/);
assert.match(root.text(), /Received reports are classified as accepted, duplicate or rejected/);
assert.match(root.text(), /independent of report retention/);
assert.doesNotMatch(root.text(), /MQTT/);
assert.doesNotMatch(root.text(), /unavailable/i);

const noDataRoot = new Element("div");
const noData = globalThis.createSPObservationAdmissionStatistics({
  root: noDataRoot,
  nodeId: "EAR-002",
  description: "",
  request: async () => ({
    started_at: null,
    updated_at: null,
    server_measured: null,
    aggregations: [],
  }),
});
await noData.initialLoad;
assert.match(noDataRoot.text(), /No admission reports have been recorded/);

const suppliedRoot = new Element("div");
let suppliedRequests = 0;
const supplied = globalThis.createSPObservationAdmissionStatistics({
  root: suppliedRoot,
  nodeId: "EAR-004",
  description: "Owner-provided admission source.",
  statistics: {
    started_at: "2026-01-01T00:00:00+00:00",
    updated_at: "2026-01-01T00:01:00+00:00",
    server_measured: {received: 3, accepted: 3, duplicates: 0, rejected: 0},
    aggregations: [],
  },
  request: async () => {
    suppliedRequests += 1;
    throw new Error("The supplied source must not fetch Observations.");
  },
});
await supplied.initialLoad;
assert.equal(suppliedRequests, 0);
assert.match(suppliedRoot.text(), /received 3/);

const unavailableRoot = new Element("div");
let attempts = 0;
const unavailable = globalThis.createSPObservationAdmissionStatistics({
  root: unavailableRoot,
  nodeId: "EAR-003",
  description: "",
  request: async () => {
    attempts += 1;
    if (attempts === 1) throw new Error("Request failed (503).");
    return {server_measured: null, aggregations: []};
  },
});
await unavailable.initialLoad;
assert.match(unavailableRoot.text(), /Admission statistics unavailable: Request failed \(503\)/);
assert.doesNotMatch(unavailableRoot.text(), /received 0/);
const retry = unavailableRoot.children.find(child => child.tag === "button");
assert.equal(retry.hidden, false);
await retry.listeners.click();
assert.equal(attempts, 2);

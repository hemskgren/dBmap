// Neutral SP Map checks. The only inputs are the stamped module and Leaflet
// directory. This file does not import dBmap.
import { pathToFileURL } from "node:url";
import { readFileSync } from "node:fs";

const artifact = process.argv[2];
const vendorDir = process.argv[3];
if (!artifact || !vendorDir) {
  console.error("usage: map_harness.mjs <map.js> <leaflet-dir>");
  process.exit(2);
}

const source = readFileSync(artifact, "utf8");
for (const forbidden of ["dBFS", "observation", "node_type", "map-objects", "/api/"]) {
  if (source.includes(forbidden)) fail(`product term in map artifact: ${forbidden}`);
}
const license = readFileSync(`${vendorDir}/LICENSE`, "utf8");
if (!license.includes("BSD")) fail("Leaflet license missing");
if (!readFileSync(`${vendorDir}/leaflet.js`, "utf8").includes("Leaflet")) {
  fail("Leaflet script missing");
}

const checks = [];
function check(name, ok, detail = "") {
  checks.push(name);
  if (!ok) fail(`${name}${detail ? `: ${detail}` : ""}`);
}
function fail(message) {
  console.error(message);
  process.exit(1);
}
function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

class TextNode {
  constructor(text) {
    this.textContent = String(text);
    this.childNodes = [];
    this.parentNode = null;
  }
}

class ClassList {
  constructor(element) { this.element = element; }
  parts() { return this.element.className.split(/\s+/).filter(Boolean); }
  write(parts) { this.element.className = parts.join(" "); }
  add(...names) {
    const next = new Set(this.parts());
    names.forEach((name) => next.add(name));
    this.write([...next]);
  }
  remove(...names) {
    const ban = new Set(names);
    this.write(this.parts().filter((name) => !ban.has(name)));
  }
  toggle(name, force) {
    const has = this.contains(name);
    const next = force === undefined ? !has : force;
    if (next) this.add(name);
    else this.remove(name);
    return next;
  }
  contains(name) { return this.parts().includes(name); }
}

class Element {
  constructor(tag, document) {
    this.tagName = String(tag).toUpperCase();
    this.document = document;
    this.childNodes = [];
    this.parentNode = null;
    this.attributes = new Map();
    this.dataset = {};
    this.className = "";
    this.classList = new ClassList(this);
    this.hidden = false;
    this.type = "";
    this.checked = false;
    this.value = "";
    this.innerHTML = "";
    this.style = {};
    this.listeners = new Map();
    this._id = "";
    this._text = "";
  }
  get innerHTML() { return this._html; }
  set innerHTML(value) {
    this._html = value;
    this.childNodes = value.startsWith("<svg") ? [new Element("svg", this.document)] : [];
  }
  get firstChild() { return this.childNodes[0] ?? null; }
  get id() { return this._id; }
  set id(value) {
    this._id = String(value);
    this.document.ids.set(this._id, this);
  }
  get textContent() { return this._text; }
  set textContent(value) {
    this._text = String(value);
    this.childNodes = [];
  }
  setAttribute(name, value) {
    this.attributes.set(name, String(value));
    if (name === "id") this.id = String(value);
  }
  append(...nodes) {
    for (const node of nodes) this.childNodes.push(node);
    if (this._text && this.childNodes.length) this._text = "";
  }
  replaceChildren(...nodes) {
    this.childNodes = [];
    this._text = "";
    this.append(...nodes);
  }
  addEventListener(type, fn) {
    const list = this.listeners.get(type) || [];
    list.push(fn);
    this.listeners.set(type, list);
  }
  dispatchEvent(event) {
    const type = typeof event === "string" ? event : event.type;
    for (const fn of this.listeners.get(type) || []) fn({ type, target: this });
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  querySelectorAll(selector) {
    const found = [];
    const visit = (node) => {
      if (node instanceof Element && node.matches(selector)) found.push(node);
      for (const child of node.childNodes || []) visit(child);
    };
    for (const child of this.childNodes) visit(child);
    return found;
  }
  matches(selector) {
    if (selector.startsWith("#")) return this.id === selector.slice(1);
    if (selector.startsWith(".")) return this.classList.contains(selector.slice(1));
    if (selector === 'input[type="checkbox"]') return this.tagName === "INPUT";
    return this.tagName === selector.toUpperCase();
  }
}

class DocumentStub {
  constructor() {
    this.ids = new Map();
    this.documentElement = new Element("html", this);
    this.head = new Element("head", this);
    this.body = new Element("body", this);
    this.documentElement.append(this.head, this.body);
  }
  createElement(tag) { return new Element(tag, this); }
  createTextNode(text) { return new TextNode(text); }
  getElementById(id) { return this.ids.get(id) || null; }
}

class Popup {
  constructor(html) { this.html = html; this.open = false; }
  setContent(html) { this.html = html; return this; }
  isOpen() { return this.open; }
}

class Marker {
  constructor(lat, lng, options) {
    this.lat = lat;
    this.lng = lng;
    this.options = options || {};
    this.popup = null;
    this.kind = "marker";
  }
  addTo(group) { group._layers.push(this); return this; }
  bindPopup(html) { this.popup = new Popup(html); return this; }
  getPopup() { return this.popup; }
  openPopup() { if (this.popup) this.popup.open = true; return this; }
  setIcon(icon) { this.options.icon = icon; return this; }
  setLatLng(value) {
    this.lat = value[0];
    this.lng = value[1];
    return this;
  }
  getLatLng() { return { lat: this.lat, lng: this.lng }; }
  setRadius(radius) { this.radius = radius; return this; }
  setLatLngs(positions) { this.positions = positions; return this; }
}

class LayerGroup {
  constructor() { this._layers = []; }
  addTo(map) { map._groups.push(this); return this; }
  removeLayer(layer) {
    this._layers = this._layers.filter((item) => item !== layer);
    return this;
  }
}

class MapView {
  constructor(element, options) {
    this.element = element;
    this.options = options;
    this._groups = [];
    this.tile = null;
    this.scale = null;
    this.viewCount = 0;
    this.fitCount = 0;
    this.removed = false;
    this.center = null;
    this.zoom = null;
  }
  setView(center, zoom) {
    this.center = center;
    this.zoom = zoom;
    this.viewCount += 1;
    return this;
  }
  fitBounds(bounds, options) {
    this.fitCount += 1;
    this.lastBounds = bounds;
    this.lastFitOptions = options;
    return this;
  }
  getSize() { return {x: 1000, y: 800}; }
  hasLayer(group) { return this._groups.includes(group); }
  removeLayer(group) {
    this._groups = this._groups.filter((item) => item !== group);
    return this;
  }
  remove() { this.removed = true; }
}

const maps = [];
globalThis.L = {
  map(element, options) {
    const map = new MapView(element, options);
    maps.push(map);
    return map;
  },
  tileLayer(url, options) {
    return { url, options, addTo(map) { map.tile = { url, options }; return this; } };
  },
  control: {
    scale(options) { return { options, addTo(map) { map.scale = options; return this; } }; },
  },
  layerGroup() { return new LayerGroup(); },
  marker(latlng, options) { return new Marker(latlng[0], latlng[1], options); },
  divIcon(options) { return options; },
  polyline(positions, options) {
    const line = new Marker(positions[0][0], positions[0][1], options);
    line.kind = "polyline";
    line.positions = positions;
    const latitudes = positions.map((pair) => pair[0]);
    const longitudes = positions.map((pair) => pair[1]);
    line.getBounds = () => ({
      isValid: () => true,
      getSouthWest: () => ({lat: Math.min(...latitudes), lng: Math.min(...longitudes)}),
      getNorthEast: () => ({lat: Math.max(...latitudes), lng: Math.max(...longitudes)}),
    });
    return line;
  },
  circle(latlng, options) {
    const circle = new Marker(latlng[0], latlng[1], options);
    circle.kind = "circle";
    circle.radius = options.radius;
    circle.getBounds = () => ({
      isValid: () => true,
      getSouthWest: () => ({lat: latlng[0] - 0.02, lng: latlng[1] - 0.02}),
      getNorthEast: () => ({lat: latlng[0] + 0.02, lng: latlng[1] + 0.02}),
    });
    return circle;
  },
};
globalThis.document = new DocumentStub();
globalThis.sessionStorage = { data: new Map(), getItem(key) { return this.data.get(key) ?? null; }, setItem(key, value) { this.data.set(key, String(value)); } };

const moduleUrl = pathToFileURL(artifact).href;
const mapModule = await import(moduleUrl);
check("web revision", /^[0-9a-f]{64}$/.test(mapModule.SP_MAP_WEB_REVISION));
check("vendor revision", /^[0-9a-f]{64}$/.test(mapModule.SP_MAP_VENDOR_REVISION));
check("distinct revisions", mapModule.SP_MAP_WEB_REVISION !== mapModule.SP_MAP_VENDOR_REVISION);
check("refresh interval", mapModule.SP_MAP_REFRESH_MS === 60000);

function root() {
  const element = globalThis.document.createElement("div");
  return element;
}
function deviceLayer(map) {
  return map._groups[0];
}
function pin(marker) {
  return marker.options.icon.html;
}

const records = [
  { device_id: "pump-a", latitude: 59.3, longitude: 18.1, status: "online", lifecycle_state: "active" },
  { device_id: "pump-b", latitude: 59.3, longitude: 18.1, status: "offline", lifecycle_state: "active" },
  { device_id: "origin-marker", latitude: 0, longitude: 0, status: "offline", lifecycle_state: "active" },
  { device_id: "unspecified-life", latitude: 10, longitude: 10, status: "online" },
  { device_id: "local-02/500", latitude: 12.5, longitude: -7.25, status: "online", lifecycle_state: "active" },
  { device_id: "retired-unit", latitude: 11, longitude: 11, status: "online", lifecycle_state: "retired" },
  { device_id: "no-lat", longitude: 5, status: "online", lifecycle_state: "active" },
  { device_id: "no-lon", latitude: 5, status: "online", lifecycle_state: "active" },
  { device_id: "out-lat", latitude: 91, longitude: 5, status: "online", lifecycle_state: "active" },
  { device_id: "out-lon", latitude: 5, longitude: 181, status: "online", lifecycle_state: "active" },
  { device_id: "nan-pos", latitude: Number.NaN, longitude: 5, status: "online", lifecycle_state: "active" },
  { device_id: "inf-pos", latitude: Number.POSITIVE_INFINITY, longitude: 5, status: "online", lifecycle_state: "active" },
  { device_id: "string-pos", latitude: "0", longitude: "0", status: "online", lifecycle_state: "active" },
  { device_id: "", latitude: 1, longitude: 1, status: "online", lifecycle_state: "active" },
];

let fenceLoads = 0;
const literalLabel = '<b>Yard fence</b>';
const seenGroups = [];
const host = root();
const view = mapModule.createMapView({
  root: host,
  tileUrl: null,
  refreshIntervalMs: 100000,
  loadDevices: async () => records,
  decorate(subject) {
    seenGroups.push(subject.devices.map((device) => device.device_id));
    if (subject.deviceCount > 1) {
        return {
          badge: "3 (37)",
          color: "#5b21b6",
          glyph: "plus",
          details: Object.fromEntries(subject.devices.map((device) => [device.device_id, `member ${device.device_id}`])),
        };
      }
      if (subject.devices[0].device_id === "local-02/500") {
        return { color: "#2457a7", glyph: "arc", badge: "", details: {} };
      }
      return { badge: "single", color: "red", glyph: "constructor", details: { [subject.devices[0].device_id]: "solo" } };
  },
  layers: [{
    id: "fence",
    load: async () => {
      fenceLoads += 1;
      return [{
        id: "yard",
        kind: "polyline",
        label: fenceLoads === 1 ? "Yard fence" : literalLabel,
        positions: [[59.3, 18.1], [59.31, 18.2]],
      }, {
        id: "pad",
        kind: "circle",
        label: "Service pad",
        latitude: 10,
        longitude: 10,
        radius: 25,
      }, {
        id: "bad-pad",
        kind: "circle",
        label: "Ignored",
        latitude: 95,
        longitude: 10,
        radius: 25,
      }];
    },
  }, {
    id: "event-layer",
    load: async () => [
      {id: "estimate", kind: "marker", bounds: "focus", focusKey: "event-a", latitude: 10, longitude: 10, label: "Estimate"},
      {id: "ring", kind: "circle", bounds: "focus", focusKey: "event-a", latitude: 10, longitude: 10, radius: 800, label: "Quality"},
      {id: "other", kind: "marker", bounds: "focus", focusKey: "event-b", latitude: 11, longitude: 11, label: "Other"},
      {id: "member", kind: "polyline", bounds: "focus", focusKey: "event-a", positions: [[10.3, 10.2], [10, 10]], label: "Member"},
      {id: "line", kind: "polyline", bounds: "omit", positions: [[10, 10], [70, 70]], label: "Unrelated"},
      {id: "context", kind: "marker", bounds: "context", latitude: 12, longitude: 12, label: "Context"},
    ],
  }, {
    id: "context-only",
    load: async () => [
      {id: "place", kind: "marker", bounds: "context", latitude: 40, longitude: 10, label: "Place"},
      {id: "span", kind: "polyline", bounds: "omit", positions: [[40, 10], [70, 70]], label: "Span"},
    ],
  }],
  views: [
    { id: "maintenance", title: "Maintenance", layerIds: ["fence"] },
    { id: "events", title: "Events", layerIds: ["event-layer"] },
    { id: "context-view", title: "Context", layerIds: ["context-only"] },
  ],
});
await view.ready;
const map = maps.at(-1);
const markers = deviceLayer(map)._layers;
check("default view", view.getView() === "devices" && host.querySelector("#sp-map-view").value === "devices");
check("auto refresh starts on", host.querySelector("#sp-map-auto-refresh").checked === true);
check("no tiles when skipped", map.tile === null);
check("scale", map.scale && map.scale.metric === true && map.scale.imperial === false && map.scale.position === "bottomleft");
check("legend", Boolean(host.querySelector("#sp-map-legend")));
check("four markers", markers.length === 4, String(markers.length));
check("hidden layer not loaded", fenceLoads === 0);
const grouped = markers.find((marker) => pin(marker).includes("pump-a") === false && pin(marker).includes("data-device-count=\"2\""));
check("grouped count", Boolean(grouped) && grouped.options.icon.html.includes('class="count">2</span>'));
check("grouped badge", grouped.options.icon.html.includes('class="consumer-badge">3 (37)</span>'));
check("needle geometry", grouped.options.icon.html.includes('viewBox="0 0 28 40"'));
check("consumer glyph", grouped.options.icon.html.includes('fill="#5b21b6"') && grouped.options.icon.html.includes(">+</text>"));
check("grouped membership", seenGroups.some((ids) => ids.join() === "pump-a,pump-b"));
check("grouped popup", grouped.getPopup().html.includes("pump-a") && grouped.getPopup().html.includes("member pump-a") && grouped.getPopup().html.includes("pump-b"));
check("group stays online", !grouped.options.icon.html.includes("is-offline"));
const origin = markers.find((marker) => marker.getPopup().html.includes("origin-marker"));
check("zero coordinates", origin.lat === 0 && origin.lng === 0);
check("offline marker", origin.options.icon.html.includes("is-offline"));
check("single decoration", origin.options.icon.html.includes("single") && !origin.options.icon.html.includes('class="count"'));
check("invalid color falls back to neutral", origin.options.icon.html.includes('fill="#475569"'));
check("invalid glyph falls back to dot", origin.options.icon.html.includes('<circle cx="14" cy="13" r="3.2"'));
const opaque = markers.find((marker) => marker.getPopup().html.includes("local-02/500"));
check("opaque id", Boolean(opaque) && !opaque.getPopup().html.includes("allocation"));
check("consumer color", opaque.options.icon.html.includes('fill="#2457a7"'));
check("title", host.querySelector("#sp-map-title").textContent === "Map");
check("excluded devices", !markers.some((marker) => /retired-unit|no-lat|no-lon|out-lat|out-lon|nan-pos|inf-pos|string-pos/.test(marker.getPopup().html)));
check("status counts shown devices", host.querySelector("#sp-map-status").textContent.startsWith("5 devices"));

const fitCount = map.fitCount;
const viewCount = map.viewCount;
const groupedMarker = grouped;
groupedMarker.openPopup();
await view.refresh();
check("same grouped marker", deviceLayer(map)._layers.includes(groupedMarker));
check("popup stays open", groupedMarker.getPopup().isOpen());
check("no refit on refresh", map.fitCount === fitCount && map.viewCount === viewCount);
map.setView([1, 2], 9);
await view.refresh();
check("pan preserved", map.center[0] === 1 && map.center[1] === 2 && map.zoom === 9);
check("view preserved", view.getView() === "devices");

host.querySelector("#sp-map-view").value = "maintenance";
host.querySelector("#sp-map-view").dispatchEvent("change");
await delay(0);
check("layer loaded for view", fenceLoads === 1 && view.getView() === "maintenance");
const fence = map._groups.find((group) => group._layers.some((item) => item.kind === "polyline"));
check("fence and pad", fence._layers.some((item) => item.kind === "polyline") && fence._layers.some((item) => item.kind === "circle" && item.radius === 25));
check("invalid pad excluded", fence._layers.length === 2);
const line = fence._layers.find((item) => item.kind === "polyline");
const visibleText = (node) => {
  const own = typeof node?.textContent === "string" ? node.textContent : "";
  return own + (node?.childNodes || []).map(visibleText).join("");
};
check("layer label is a text element", line.getPopup().html instanceof Element
  && visibleText(line.getPopup().html) === "Yard fence");
await view.refresh();
check("refreshed layer label is literal text", line.getPopup().html instanceof Element
  && visibleText(line.getPopup().html) === literalLabel);
check("layer object reused", fence._layers.includes(line) && fenceLoads === 2);
check("devices remain with layer", deviceLayer(map)._layers.length === 4);
check("view change fits the layer", map.fitCount === fitCount + 1 && map.zoom === 9);
host.querySelector("#sp-map-fit").dispatchEvent("click");
check("explicit fit", map.fitCount === fitCount + 2);

const live = new Set();
const originalSet = globalThis.setInterval;
const originalClear = globalThis.clearInterval;
globalThis.setInterval = (fn, ms) => {
  const id = originalSet(fn, ms);
  live.add(id);
  return id;
};
globalThis.clearInterval = (id) => {
  live.delete(id);
  originalClear(id);
};
let calls = 0;
let release = null;
const gated = [];
const overlapRoot = root();
const overlap = mapModule.createMapView({
  root: overlapRoot,
  tileUrl: "/tiles/{z}/{x}/{y}.png",
  refreshIntervalMs: 100000,
  loadDevices: () => new Promise((resolve) => {
    calls += 1;
    gated.push(resolve);
  }),
});
await delay(0);
check("one load while gated", calls === 1 && gated.length === 1);
overlap.refresh();
overlap.refresh();
check("no overlapping load", calls === 1);
gated[0]([{ device_id: "valve-1", latitude: 1, longitude: 2, status: "online", lifecycle_state: "active" }]);
await delay(0);
check("queued refresh runs once", calls === 2);
gated[1]([{ device_id: "valve-1", latitude: 1, longitude: 2, status: "online", lifecycle_state: "active" }]);
await overlap.ready;
const overlapMap = maps.at(-1);
check("default tiles", overlapMap.tile.url === "/tiles/{z}/{x}/{y}.png");
check("tile attribution", overlapMap.tile.options.attribution.includes("OpenStreetMap"));
const box = overlapRoot.querySelector("#sp-map-auto-refresh");
box.checked = false;
box.dispatchEvent("change");
const paused = calls;
await delay(20);
check("auto refresh can stop", calls === paused && live.size === 0);
overlapRoot.querySelector("#sp-map-refresh").dispatchEvent("click");
await delay(0);
check("manual refresh while auto is off", calls === paused + 1);
gated.at(-1)([{ device_id: "valve-1", latitude: 1, longitude: 2, status: "offline", lifecycle_state: "active" }]);
await delay(0);
box.checked = true;
box.dispatchEvent("change");
check("one timer after re-enable", live.size === 1);
overlap.destroy();
check("timer cleared on close", live.size === 0 && overlapMap.removed === true);
globalThis.setInterval = originalSet;
globalThis.clearInterval = originalClear;

let enabled = true;
let disabledNotice = 0;
let lateCalls = 0;
const late = mapModule.createMapView({
  root: root(),
  tileUrl: null,
  refreshIntervalMs: 100000,
  confirmEnabled: async () => enabled,
  onDisabled: () => { disabledNotice += 1; },
  loadDevices: async () => {
    lateCalls += 1;
    return [{ device_id: "meter-9", latitude: 3, longitude: 4, status: "online", lifecycle_state: "active" }];
  },
});
await late.ready;
enabled = false;
await late.refresh();
check("stops when disabled", disabledNotice === 1 && lateCalls === 1);

function latitudes(bounds) {
  return (bounds || []).map((point) => point[0]);
}
await view.showEvent({viewId: "events", layerId: "event-layer", focusKey: "event-a"});
const focused = latitudes(map.lastBounds);
check("selected item fit uses its quality ring", focused.some((lat) => Math.abs(lat - 10.02) < 1e-9));
check("selected item fit includes the member position", focused.some((lat) => Math.abs(lat - 10.3) < 1e-9));
check("selected item fit ignores other events and unrelated positions", focused.every((lat) => lat < 10.5));
check("event fit leaves side padding", map.lastFitOptions.padding[0] === 150 && map.lastFitOptions.padding[1] === 120);
const focusedCount = map.fitCount;
await view.refresh();
check("refresh keeps the viewport", map.fitCount === focusedCount && map.zoom === 9);
host.querySelector("#sp-map-fit").dispatchEvent("click");
const layerFit = latitudes(map.lastBounds);
check("zoom fit includes every positioned event and its members", layerFit.some((lat) => lat === 11) && layerFit.some((lat) => Math.abs(lat - 10.3) < 1e-9) && layerFit.some((lat) => Math.abs(lat - 10.02) < 1e-9));
check("zoom fit ignores unrelated markers, omitted lines, and devices", layerFit.every((lat) => lat < 20 && lat !== 12));
await view.showEvent({viewId: "context-view", layerId: "context-only", focusKey: "none"});
check("unpositioned layer uses its geographic object", map.center[0] === 40 && map.center[1] === 10 && map.zoom === 14);
check("missing position is explicit", host.querySelector("#sp-map-status").textContent.includes("no position"));
await view.showEvent({viewId: "missing", focusKey: "event-a"});
check("missing layer leaves the selection unchanged", host.querySelector("#sp-map-status").textContent.includes("no longer available"));
host.querySelector("#sp-map-view").value = "devices";
host.querySelector("#sp-map-view").dispatchEvent("change");
await delay(0);
const deviceFit = latitudes(map.lastBounds);
check("devices view fits device locations", deviceFit.includes(59.3) && deviceFit.every((lat) => lat !== 40 && lat !== 70));
check("devices view keeps its padding", map.lastFitOptions.padding[0] === 36 && map.lastFitOptions.padding[1] === 36);
view.destroy();

console.log(`sp-map harness passed (${checks.length} checks)`);

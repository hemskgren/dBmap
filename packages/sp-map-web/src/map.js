// Sensor Platform map window.
// The host supplies device records and optional geographic layers.
// This module does not call a Hub, read a token, or interpret measurements.
export const SP_MAP_WEB_REVISION = "";
export const SP_MAP_VENDOR_REVISION = "";
export const SP_MAP_REFRESH_MS = 60000;

const DEFAULT_TILE_PROVIDER = {
  url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
  attribution: "© OpenStreetMap contributors",
  attributionUrl: "https://www.openstreetmap.org/copyright",
  maxZoom: 19,
};

function tileProvider(options) {
  if (Object.hasOwn(options, "tileUrl")) {
    if (!options.tileUrl) return null;
    return {...DEFAULT_TILE_PROVIDER, url: options.tileUrl};
  }
  if (options.tileProvider == null) return DEFAULT_TILE_PROVIDER;
  const {url, attribution, attributionUrl, maxZoom = 19} = options.tileProvider;
  if (typeof url !== "string" || !["{z}", "{x}", "{y}"].every(token => url.includes(token))
      || typeof attribution !== "string" || !attribution.trim()
      || !Number.isInteger(maxZoom) || maxZoom < 1 || maxZoom > 24) {
    throw new Error("Invalid tile provider configuration.");
  }
  const endpoint = new URL(url, globalThis.location?.href);
  if (endpoint.username || endpoint.password
      || (endpoint.protocol !== "https:" && !/^\/(?![\\/])/.test(url))) {
    throw new Error("Invalid tile provider URL.");
  }
  if (attributionUrl) {
    const link = new URL(attributionUrl);
    if (link.protocol !== "https:" || link.username || link.password) {
      throw new Error("Invalid tile attribution URL.");
    }
  }
  return {url, attribution, attributionUrl, maxZoom};
}

function tileAttribution(provider) {
  const title = escapeHtml(provider.attribution);
  return provider.attributionUrl
    ? `<a href="${escapeHtml(provider.attributionUrl)}">${title}</a>`
    : title;
}
const LEGEND_KEY = "sp.map.legendOpen";
const NEUTRAL_COLOR = "#475569";
const PIN_PATH = "M14 1.8c-6.2 0-11.2 5-11.2 11.2 0 8.4 11.2 24.2 11.2 24.2S25.2 21.4 25.2 13C25.2 6.8 20.2 1.8 14 1.8z";
const GLYPHS = {
  dot: '<circle cx="14" cy="13" r="3.2" fill="#fff"/>',
  arc: '<circle cx="14" cy="13" r="4.2" fill="#fff"/><path d="M10.2 13.2c0-2.4 1.5-4.2 3.8-4.2" fill="none" stroke="#2457a7" stroke-width="1.6" stroke-linecap="round"/>',
  panel: '<rect x="10.2" y="9.4" width="4.2" height="7.2" rx="1" fill="#fff"/><path d="M15.2 11.2l3.2-1.6v8.8l-3.2-1.6" fill="#fff"/>',
  plus: '<text x="14" y="16.2" text-anchor="middle" fill="#fff" font-size="11" font-weight="700" font-family="system-ui,sans-serif">+</text>',
  unknown: '<text x="14" y="16.2" text-anchor="middle" fill="#fff" font-size="10" font-weight="700" font-family="system-ui,sans-serif">?</text>',
};
const STYLE = `
.sp-map-shell {
  --ink: #172033; --muted: #526078; --line: #d8e0eb; --panel: #fff;
  --online: #1f7a4d; --offline: #8a5a12;
  display: grid; grid-template-rows: auto 1fr; height: 100%; min-height: 0;
  color: var(--ink); background: #eef2f7; font: 15px/1.45 system-ui, sans-serif;
}
.sp-map-shell header {
  display: flex; flex-wrap: wrap; align-items: center; gap: 0.4rem 0.55rem;
  padding: 0.4rem 0.75rem; border-bottom: 1px solid var(--line);
  background: #14223b; color: #f8fafc;
}
.sp-map-shell header h1 {
  margin: 0; font-size: 0.98rem; font-weight: 700; letter-spacing: 0.02em; flex: 0 0 auto;
}
.sp-map-shell .view-cluster {
  display: flex; align-items: center; gap: 0.45rem; min-width: 0; flex: 1 1 auto;
}
.sp-map-shell .actions {
  margin-left: auto; display: flex; gap: 0.4rem; align-items: center;
  flex: 0 0 auto; flex-wrap: nowrap;
}
.sp-map-shell header button {
  border: 0; border-radius: 6px; padding: 0.28rem 0.55rem; cursor: pointer;
  color: #fff; background: #2457a7; font: inherit; font-size: 0.82rem; font-weight: 600;
}
.sp-map-shell header button.secondary { color: #183153; background: #e6edf7; }
.sp-map-shell #sp-map-view {
  border: 1px solid #334155; border-radius: 6px; padding: 0.22rem 0.4rem;
  background: #0f172a; color: #f8fafc; font: inherit; font-size: 0.8rem;
  max-width: 11rem; flex: 0 0 auto;
}
.sp-map-shell #sp-map-tile-status { color: #fecaca; font-size: 0.8rem; }
.sp-map-shell #sp-map-view-meta, .sp-map-shell #sp-map-status {
  color: #94a3b8; font-size: 0.8rem; white-space: nowrap; font-variant-numeric: tabular-nums;
}
.sp-map-shell #sp-map-view-meta { overflow: hidden; text-overflow: ellipsis; min-width: 0; }
.sp-map-shell .sp-map-auto {
  display: inline-flex; align-items: center; gap: 0.3rem;
  color: #94a3b8; font-size: 0.8rem; white-space: nowrap;
}
.sp-map-shell .sp-map-frame { position: relative; min-height: 16rem; }
.sp-map-shell .sp-map-canvas { width: 100%; height: 100%; min-height: 320px; }
.sp-map-shell .popup-meta { margin: 0.1rem 0 0; color: var(--muted); font-size: 0.88rem; font-variant-numeric: tabular-nums; }
.sp-map-shell .sp-map-popup-heading { margin: 0; font-size: 1.05rem; font-weight: 700; line-height: 1.15; }
.sp-map-shell .sp-map-popup-secondary { margin: 0; color: var(--muted); font-size: 0.78rem; font-weight: 400; line-height: 1.2; }
.sp-map-shell .sp-map-popup-group { margin: 0.32rem 0 0; font-size: 0.86rem; line-height: 1.25; }
.sp-map-shell .sp-map-popup-group + .sp-map-popup-group { margin-top: 0; }
.sp-map-shell .sp-map-popup-body { margin: 0.28rem 0 0; font-size: 0.86rem; line-height: 1.25; white-space: pre-line; }
.sp-map-shell .sp-map-popup-link { display: inline-block; margin-top: 0.4rem; font-weight: 650; }
.sp-map-shell .popup-row { margin: 0.06rem 0; font-size: 0.84rem; line-height: 1.3; }
.sp-map-shell .status-online { color: var(--online); font-weight: 650; }
.sp-map-shell .status-offline { color: var(--offline); font-weight: 650; }
.sp-map-shell .popup-list { margin: 0.25rem 0 0; padding-left: 1.05rem; }
.sp-map-shell .popup-list li { margin: 0.15rem 0; }
.sp-map-shell .leaflet-popup-content { min-width: 16rem; max-width: min(26rem, 86vw); margin: 0.4rem 0.65rem !important; }
.sp-map-shell .leaflet-popup-content-wrapper { border-radius: 10px; }
.sp-map-shell .legend {
  position: absolute; z-index: 500; left: 0.75rem; bottom: 2.6rem;
  max-width: min(18rem, calc(100% - 1.5rem));
  border-radius: 8px; background: rgb(255 255 255 / 94%);
  border: 1px solid var(--line); font-size: 0.82rem;
  box-shadow: 0 4px 12px rgb(15 23 42 / 10%); overflow: hidden;
}
.sp-map-shell .legend-toggle {
  display: flex; align-items: center; justify-content: space-between; gap: 0.6rem;
  width: 100%; margin: 0; border: 0; border-radius: 0; padding: 0.4rem 0.65rem;
  background: transparent; color: var(--ink); font: inherit; font-weight: 650;
  cursor: pointer; text-align: left;
}
.sp-map-shell .legend-toggle .chevron { color: var(--muted); font-size: 0.75rem; }
.sp-map-shell .legend-body { display: none; padding: 0 0.65rem 0.5rem; border-top: 1px solid var(--line); }
.sp-map-shell .legend.is-open .legend-body { display: block; }
.sp-map-shell .legend-body > div { display: flex; align-items: center; gap: 0.4rem; margin: 0.28rem 0; }
.sp-map-shell .legend-pin { width: 0.85rem; height: 1.15rem; display: inline-block; flex: 0 0 auto; }
.sp-map-shell .map-pin { position: relative; width: 28px; height: 40px; }
.sp-map-shell .map-pin svg { position: relative; z-index: 1; display: block; width: 28px; height: 40px; filter: drop-shadow(0 1px 2px rgb(15 23 42 / 35%)); }
.sp-map-shell .map-pin .count, .sp-map-shell .map-pin .consumer-badge {
  position: absolute; z-index: 2; top: -0.35rem; min-width: 1.15rem; height: 1.15rem;
  padding: 0 0.28rem; border-radius: 999px; background: #14223b; color: #fff;
  font: 700 0.72rem/1.15rem system-ui, sans-serif; text-align: center; border: 2px solid #fff;
  white-space: nowrap;
}
/* Keep the one-digit position and let larger counts grow away from the consumer badge. */
.sp-map-shell .map-pin .count { left: calc(100% - 1.26rem - 4px); }
.sp-map-shell .map-pin .consumer-badge { right: auto; left: -0.15rem; background: var(--sp-map-badge-color, #14223b); transform: translateX(-100%); }
.sp-map-shell .map-pin.is-offline svg .pin-body { opacity: 0.72; }
.sp-map-shell .map-pin.is-offline svg .pin-stroke { stroke: #8a5a12; }
.sp-map-shell .sp-map-object { width: 12px; height: 12px; border-radius: 50%; background: #334155; border: 2px solid #fff; }
`;

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function finiteInRange(value, minimum, maximum) {
  return typeof value === "number"
    && Number.isFinite(value)
    && value >= minimum
    && value <= maximum;
}

function validPosition(latitude, longitude) {
  return finiteInRange(latitude, -90, 90) && finiteInRange(longitude, -180, 180);
}

function acceptedDevice(device) {
  if (!device || typeof device !== "object") return false;
  if (device.device_id == null || device.device_id === "") return false;
  const lifecycle = device.lifecycle_state == null || device.lifecycle_state === ""
    ? "active"
    : String(device.lifecycle_state);
  if (lifecycle !== "active") return false;
  return validPosition(device.latitude, device.longitude);
}

function coordinateKey(latitude, longitude) {
  return `${latitude.toFixed(6)},${longitude.toFixed(6)}`;
}

function groupDevices(devices) {
  const groups = new Map();
  for (const device of devices) {
    if (!acceptedDevice(device)) continue;
    const key = coordinateKey(device.latitude, device.longitude);
    let group = groups.get(key);
    if (!group) {
      group = {
        key,
        latitude: device.latitude,
        longitude: device.longitude,
        devices: [],
      };
      groups.set(key, group);
    }
    group.devices.push(device);
  }
  for (const group of groups.values()) {
    group.devices.sort((left, right) => (
      String(left.device_id).localeCompare(String(right.device_id))
    ));
    group.online = group.devices.some((device) => device.status === "online");
    group.deviceCount = group.devices.length;
  }
  return [...groups.values()];
}

function markerColor(value) {
  return typeof value === "string" && /^#[0-9a-fA-F]{6}$/.test(value) ? value : NEUTRAL_COLOR;
}

function markerGlyph(value) {
  return typeof value === "string" && Object.hasOwn(GLYPHS, value) ? value : "dot";
}

function readDecoration(decorate, group) {
  const fallback = { badge: "", details: {}, color: NEUTRAL_COLOR, glyph: "dot" };
  if (typeof decorate !== "function") return fallback;
  let value;
  try {
    value = decorate({
      devices: group.devices,
      latitude: group.latitude,
      longitude: group.longitude,
      deviceCount: group.deviceCount,
      online: group.online,
    });
  } catch (_error) {
    return fallback;
  }
  if (!value || typeof value !== "object") return fallback;
  const details = {};
  if (value.details && typeof value.details === "object") {
    for (const device of group.devices) {
      const note = value.details[device.device_id];
      if (note != null && note !== "") details[String(device.device_id)] = String(note);
    }
  }
  const badge = value.badge == null || value.badge === "" ? "" : String(value.badge);
  return {
    badge,
    showBadgeInPopup: value.showBadgeInPopup !== false,
    details,
    color: markerColor(value.color),
    glyph: markerGlyph(value.glyph),
  };
}

function needleSvg(color, glyph, className) {
  const drawing = GLYPHS[markerGlyph(glyph)];
  const cls = className ? ` class="${className}"` : "";
  return `<svg${cls} viewBox="0 0 28 40" aria-hidden="true"><path class="pin-body" d="${PIN_PATH}" fill="${markerColor(color)}"/><path class="pin-stroke" d="${PIN_PATH}" fill="none" stroke="#fff" stroke-width="1.6"/>${drawing}</svg>`;
}

function pinHtml(group, decoration) {
  const offline = group.online ? "" : " is-offline";
  const count = group.deviceCount > 1
    ? `<span class="count">${group.deviceCount}</span>`
    : "";
  const badge = decoration.badge
    ? `<span class="consumer-badge">${escapeHtml(decoration.badge)}</span>`
    : "";
  return `<div class="map-pin${offline}" data-device-count="${group.deviceCount}">${needleSvg(decoration.color, decoration.glyph)}${count}${badge}</div>`;
}

function popupHtml(group, decoration) {
  const rows = group.devices.map((device) => {
    const status = device.status === "online" ? "online" : "offline";
    const note = decoration.details[String(device.device_id)];
    const extra = note ? `<br>${escapeHtml(note)}` : "";
    return `<li><strong>${escapeHtml(device.device_id)}</strong> · <span class="status-${status}">${status}</span>${extra}</li>`;
  }).join("");
  const badge = decoration.badge && decoration.showBadgeInPopup
    ? `<p class="popup-row">${escapeHtml(decoration.badge)}</p>`
    : "";
  const position = `${group.latitude.toFixed(5)}, ${group.longitude.toFixed(5)}`;
  return `<p class="popup-meta">${position}</p>${badge}<ul class="popup-list">${rows}</ul>`;
}

function formatUpdated(date) {
  const pad = (value) => String(value).padStart(2, "0");
  return `updated ${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}:${pad(date.getUTCSeconds())}Z`;
}

function ensureStyle() {
  const documentRef = globalThis.document;
  if (documentRef.getElementById("sp-map-style")) return;
  const style = documentRef.createElement("style");
  style.id = "sp-map-style";
  style.textContent = STYLE;
  (documentRef.head || documentRef.documentElement).append(style);
}

function storedLegendOpen() {
  try {
    return globalThis.sessionStorage.getItem(LEGEND_KEY) === "1";
  } catch (_error) {
    return false;
  }
}

function rememberLegend(open) {
  try {
    globalThis.sessionStorage.setItem(LEGEND_KEY, open ? "1" : "0");
  } catch (_error) {
    /* The map still works when storage is blocked. */
  }
}

export function createMapView(options) {
  if (!options || typeof options.loadDevices !== "function" || !options.root) {
    throw new Error("SP Map requires a root element and loadDevices.");
  }
  const Leaflet = globalThis.L;
  const document = globalThis.document;
  if (!Leaflet) throw new Error("Leaflet is not loaded.");
  const root = options.root;
  const interval = options.refreshIntervalMs || SP_MAP_REFRESH_MS;

  let views = [];
  const layerEntries = new Map();
  const viewVisibility = new Map();

  function configureCatalog(catalog) {
    const layers = new Map();
    for (const layer of catalog.layers || []) {
      if (typeof layer?.id === "string" && typeof layer.load === "function" && !layers.has(layer.id)) {
        layers.set(layer.id, layer);
      }
    }
    for (const [id, entry] of layerEntries) {
      if (layers.has(id)) continue;
      if (map.hasLayer(entry.group)) map.removeLayer(entry.group);
      layerEntries.delete(id);
    }
    for (const [id, layer] of layers) {
      if (!layerEntries.has(id)) {
        layerEntries.set(id, {group: Leaflet.layerGroup(), items: new Map(), signatures: new Map()});
      }
      Object.assign(layerEntries.get(id), {load: layer.load, title: layer.title || id});
    }
    const next = new Map([["devices", {id: "devices", title: "Devices", layerIds: []}]]);
    for (const view of catalog.views || []) {
      if (typeof view?.id !== "string" || !view.id || next.has(view.id)) continue;
      next.set(view.id, {
        id: view.id,
        title: String(view.title || view.id),
        layerIds: [...new Set(view.layerIds || [])].filter(id => layers.has(id)),
      });
    }
    for (const [id, hidden] of viewVisibility) {
      if (!next.has(id)) viewVisibility.delete(id);
      else for (const layerId of hidden) if (!layers.has(layerId)) hidden.delete(layerId);
    }
    if (!next.has(selectedViewId)) selectedViewId = "devices";
    if (JSON.stringify(views) !== JSON.stringify([...next.values()])) {
      views = [...next.values()];
      viewSelect.replaceChildren(...views.map(view => {
        const item = document.createElement("option");
        item.value = view.id;
        item.textContent = view.title;
        return item;
      }));
      viewSelect.value = selectedViewId;
    }
  }

  ensureStyle();
  root.replaceChildren();
  root.classList.add("sp-map-shell");
  const header = document.createElement("header");
  const title = document.createElement("h1");
  title.id = "sp-map-title";
  title.textContent = options.title ? String(options.title) : "Map";
  const viewCluster = document.createElement("div");
  viewCluster.className = "view-cluster";
  const viewSelect = document.createElement("select");
  viewSelect.id = "sp-map-view";
  viewSelect.setAttribute("aria-label", "Map view");
  const viewMeta = document.createElement("span");
  viewMeta.id = "sp-map-view-meta";
  const layerControls = document.createElement("span");
  layerControls.className = "sp-map-layer-controls";
  viewCluster.append(viewSelect, layerControls, viewMeta);
  const actions = document.createElement("div");
  actions.className = "actions";
  const status = document.createElement("span");
  status.id = "sp-map-status";
  status.setAttribute("role", "status");
  status.textContent = "Loading map";
  const autoLabel = document.createElement("label");
  autoLabel.className = "sp-map-auto";
  autoLabel.htmlFor = "sp-map-auto-refresh";
  const auto = document.createElement("input");
  auto.id = "sp-map-auto-refresh";
  auto.type = "checkbox";
  auto.checked = true;
  autoLabel.append(auto, document.createTextNode("Auto refresh"));
  const fitButton = document.createElement("button");
  fitButton.id = "sp-map-fit";
  fitButton.className = "secondary";
  fitButton.type = "button";
  fitButton.textContent = "Zoom Fit";
  const refreshButton = document.createElement("button");
  refreshButton.id = "sp-map-refresh";
  refreshButton.className = "secondary";
  refreshButton.type = "button";
  refreshButton.textContent = "Refresh";
  const tileStatus = document.createElement("span");
  tileStatus.id = "sp-map-tile-status";
  tileStatus.setAttribute("role", "status");
  tileStatus.hidden = true;
  actions.append(tileStatus, status, autoLabel, fitButton, refreshButton);
  header.append(title, viewCluster, actions);
  const frame = document.createElement("div");
  frame.className = "sp-map-frame";
  const canvas = document.createElement("div");
  canvas.className = "sp-map-canvas";
  frame.append(canvas);
  root.append(header, frame);

  const legend = document.createElement("div");
  legend.id = "sp-map-legend";
  legend.className = "legend";
  const legendButton = document.createElement("button");
  legendButton.type = "button";
  legendButton.className = "legend-toggle";
  legendButton.setAttribute("aria-controls", "sp-map-legend-body");
  const legendLabel = document.createElement("span");
  legendLabel.textContent = "Legend";
  const legendChevron = document.createElement("span");
  legendChevron.className = "chevron";
  legendChevron.setAttribute("aria-hidden", "true");
  legendButton.append(legendLabel, legendChevron);
  const legendBody = document.createElement("div");
  legendBody.id = "sp-map-legend-body";
  legendBody.className = "legend-body";
  const legendEntries = [{ color: NEUTRAL_COLOR, glyph: "dot", label: "Device" }];
  for (const entry of options.legend || []) {
    if (!entry || entry.label == null || entry.label === "") continue;
    legendEntries.push({
      color: entry.color ? markerColor(entry.color) : "",
      glyph: markerGlyph(entry.glyph),
      label: String(entry.label),
    });
  }
  for (const entry of legendEntries) {
    const row = document.createElement("div");
    if (entry.color) {
      const holder = document.createElement("span");
      holder.innerHTML = needleSvg(entry.color, entry.glyph, "legend-pin");
      row.append(holder.firstChild);
    }
    row.append(document.createTextNode(entry.label));
    legendBody.append(row);
  }
  for (const label of [
    "Dimmed pin = all offline",
    "Dark badge = devices at one position",
    "Separate badge = information supplied for this installation",
  ]) {
    const row = document.createElement("div");
    row.textContent = label;
    legendBody.append(row);
  }
  const setLegendOpen = (open) => {
    legend.classList.toggle("is-open", open);
    legendBody.hidden = !open;
    legendButton.setAttribute("aria-expanded", open ? "true" : "false");
    legendChevron.textContent = open ? "▾" : "▸";
    rememberLegend(open);
  };
  legendButton.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    setLegendOpen(!legend.classList.contains("is-open"));
  });
  setLegendOpen(storedLegendOpen());
  legend.append(legendButton, legendBody);
  frame.append(legend);

  const map = Leaflet.map(canvas, { worldCopyJump: true });
  function setTileStatus(message) {
    tileStatus.textContent = message;
    tileStatus.hidden = !message;
  }

  try {
    const provider = tileProvider(options);
    if (provider) {
      let failed = false;
      const tiles = Leaflet.tileLayer(provider.url, {
        maxZoom: provider.maxZoom,
        attribution: tileAttribution(provider),
      });
      if (typeof tiles.on === "function") {
        tiles.on("loading", () => { failed = false; });
        tiles.on("tileerror", () => {
          failed = true;
          setTileStatus("Basemap tiles unavailable. Devices and layers are still available.");
        });
        tiles.on("load", () => {
          if (!failed) setTileStatus("");
        });
      }
      tiles.addTo(map);
    }
  } catch (_error) {
    setTileStatus("Basemap provider configuration is invalid.");
  }
  Leaflet.control.scale({ metric: true, imperial: false, position: "bottomleft" }).addTo(map);
  const markerLayer = Leaflet.layerGroup().addTo(map);
  map.setView([20, 0], 2);
  const markers = new Map();
  const markerSignatures = new Map();
  let fitted = false;
  let selectedViewId = "devices";
  let timer = null;
  let current = null;
  let again = false;
  let closed = false;
  let focusKey = "";
  let needsFit = false;
  let pendingShow = null;
  configureCatalog(options);
  let catalogSettled = typeof options.loadCatalog !== "function";

  function selectedView() {
    return views.find((view) => view.id === selectedViewId) || views[0];
  }

  function geometryPoints(item) {
    if (typeof item.getBounds === "function") {
      const box = item.getBounds();
      if (box && typeof box.isValid === "function" && box.isValid()) {
        const southwest = box.getSouthWest();
        const northeast = box.getNorthEast();
        return [[southwest.lat, southwest.lng], [northeast.lat, northeast.lng]];
      }
    }
    if (typeof item.getLatLng === "function") {
      const point = item.getLatLng();
      return [[point.lat, point.lng]];
    }
    return [];
  }

  function visibleLayerItems() {
    const active = new Set(selectedView().layerIds);
    const items = [];
    for (const [id, entry] of layerEntries) {
      if (!active.has(id) || !map.hasLayer(entry.group)) continue;
      items.push(...entry.items.values());
    }
    return items;
  }

  function viewBounds() {
    if (selectedViewId === "devices") {
      return [...markers.values()].flatMap(geometryPoints);
    }
    const focus = [];
    const fallback = [];
    for (const item of visibleLayerItems()) {
      if (item.spMapBounds === "omit") continue;
      const points = geometryPoints(item);
      if (item.spMapBounds === "focus") focus.push(...points);
      else fallback.push(...points);
    }
    return focus.length ? focus : fallback;
  }

  function boundsForKey(key) {
    const bounds = [];
    for (const item of visibleLayerItems()) {
      if (item.spMapBounds === "focus" && item.spMapFocusKey === key) {
        bounds.push(...geometryPoints(item));
      }
    }
    return bounds;
  }

  function fitPadding() {
    if (selectedViewId === "devices" || !map || typeof map.getSize !== "function") return [36, 36];
    const size = map.getSize();
    const width = size && (size.x ?? size.width);
    const height = size && (size.y ?? size.height);
    if (!width || !height) return [36, 36];
    return [Math.round(width * 0.15), Math.round(height * 0.15)];
  }

  function fit(bounds) {
    const target = bounds || viewBounds();
    if (!map || !target.length) return;
    if (target.length === 1) map.setView(target[0], 14);
    else map.fitBounds(target, { padding: fitPadding(), maxZoom: 15 });
    fitted = true;
  }

  function renderDevices(devices) {
    const groups = groupDevices(Array.isArray(devices) ? devices : []);
    const seen = new Set();
    for (const group of groups) {
      seen.add(group.key);
      const decoration = readDecoration(options.decorate, group);
      const pin = pinHtml(group, decoration);
      const html = popupHtml(group, decoration);
      const signature = JSON.stringify([html, pin]);
      if (markerSignatures.get(group.key) === signature) continue;
      markerSignatures.set(group.key, signature);
      const icon = Leaflet.divIcon({
        className: "",
        iconSize: [28, 40],
        iconAnchor: [14, 40],
        popupAnchor: [0, -34],
        html: pin,
      });
      let marker = markers.get(group.key);
      if (!marker) {
        marker = Leaflet.marker([group.latitude, group.longitude], { icon });
        marker.bindPopup(html);
        marker.addTo(markerLayer);
        markers.set(group.key, marker);
      } else {
        const popup = marker.getPopup();
        marker.setIcon(icon);
        marker.setLatLng([group.latitude, group.longitude]);
        if (popup) updatePopup(popup, html);
        else marker.bindPopup(html);
      }
    }
    for (const [key, marker] of markers) {
      if (seen.has(key)) continue;
      markerLayer.removeLayer(marker);
      markers.delete(key);
      markerSignatures.delete(key);
    }
    const accepted = groups.reduce((sum, group) => sum + group.deviceCount, 0);
    const sites = groups.length;
    status.textContent = accepted
      ? `${accepted} device${accepted === 1 ? "" : "s"} · ${sites} site${sites === 1 ? "" : "s"}`
      : "No mapped devices";
    viewMeta.textContent = formatUpdated(new Date());
    if (!fitted && groups.length && selectedViewId === "devices") fit();
  }

  function updatePopup(popup, content) {
    // Leaflet normally pans when an already open popup gets new content.
    const options = popup.options;
    if (!options) return popup.setContent(content);
    const autoPan = options.autoPan;
    options.autoPan = false;
    try {
      popup.setContent(content);
    } finally {
      options.autoPan = autoPan;
    }
  }

  function rememberItem(entry, id, layer, label, link, lines, object) {
    const content = document.createElement("div");
    if (Array.isArray(lines) && lines.some((line) => line && line.text)) {
      for (const line of lines) {
        if (!line || line.text == null || line.text === "") continue;
        const row = document.createElement("p");
        const emphasis = line.emphasis === "heading" || line.emphasis === "secondary"
          || line.emphasis === "group"
          ? line.emphasis : "body";
        row.className = `sp-map-popup-${emphasis}`;
        row.textContent = String(line.text);
        content.append(row);
      }
    } else {
      const text = document.createElement("span");
      text.textContent = label;
      text.style.whiteSpace = "pre-line";
      content.append(text);
    }
    if (typeof link === "string" && link.startsWith("/") && !link.startsWith("//")) {
      const anchor = document.createElement("a");
      anchor.href = link;
      anchor.className = "sp-map-popup-link";
      anchor.textContent = "Event details";
      anchor.addEventListener("click", (event) => {
        const opener = globalThis.opener;
        if (!opener || opener.closed) return;
        event.preventDefault();
        let handled = false;
        try {
          handled = typeof opener.spMapOpenPath === "function"
            && opener.spMapOpenPath(anchor.href) === true;
        } catch (_error) {
          handled = false;
        }
        if (!handled) opener.location.href = anchor.href;
        try {
          opener.focus();
        } catch (_error) {
          /* The map stays usable when the opener cannot take focus. */
        }
      });
      content.append(anchor);
    }
    const popup = layer.getPopup && layer.getPopup();
    if (popup && popup.setContent) updatePopup(popup, content);
    else if (layer.bindPopup) layer.bindPopup(content);
    layer.spMapBounds = object && (object.bounds === "focus" || object.bounds === "context" || object.bounds === "omit")
      ? object.bounds : "";
    layer.spMapFocusKey = object && typeof object.focusKey === "string" ? object.focusKey : "";
    entry.items.set(id, layer);
    return layer;
  }

  function pathStyle(object) {
    const style = {color: object.color ? markerColor(object.color) : "#334155"};
    if (typeof object.weight === "number") style.weight = object.weight;
    if (typeof object.opacity === "number") style.opacity = object.opacity;
    if (typeof object.fillOpacity === "number") style.fillOpacity = object.fillOpacity;
    if (typeof object.dashArray === "string" && object.dashArray) style.dashArray = object.dashArray;
    return style;
  }

  function drawObject(entry, object) {
    if (!object || typeof object !== "object" || object.id == null || object.id === "") return;
    const id = String(object.id);
    const label = object.label == null ? "" : String(object.label);
    const signature = JSON.stringify(object);
    if (entry.signatures.get(id) === signature) return;
    entry.signatures.set(id, signature);
    let existing = entry.items.get(id);
    if (existing && existing.spMapKind !== object.kind) {
      entry.group.removeLayer(existing);
      entry.items.delete(id);
      existing = null;
    }
    const style = pathStyle(object);
    const link = object.link;
    const lines = object.lines;
    if (object.kind === "polyline" && Array.isArray(object.positions)) {
      const positions = object.positions.filter((pair) => (
        Array.isArray(pair) && validPosition(pair[0], pair[1])
      ));
      if (positions.length < 2) return;
      if (existing && existing.setLatLngs) {
        existing.setLatLngs(positions);
        if (existing.setStyle) existing.setStyle(style);
        rememberItem(entry, id, existing, label, link, lines, object);
        return;
      }
      const line = Leaflet.polyline(positions, style).addTo(entry.group);
      line.spMapKind = object.kind;
      rememberItem(entry, id, line, label, link, lines, object);
      return;
    }
    if (!validPosition(object.latitude, object.longitude)) return;
    if (object.kind === "circle") {
      if (typeof object.radius !== "number" || !Number.isFinite(object.radius) || object.radius <= 0) {
        return;
      }
      if (existing && existing.setLatLng) {
        existing.setLatLng([object.latitude, object.longitude]);
        if (existing.setRadius) existing.setRadius(object.radius);
        if (existing.setStyle) existing.setStyle(style);
        rememberItem(entry, id, existing, label, link, lines, object);
        return;
      }
      const circle = Leaflet.circle([object.latitude, object.longitude], {
        radius: object.radius,
        ...style,
      }).addTo(entry.group);
      circle.spMapKind = object.kind;
      rememberItem(entry, id, circle, label, link, lines, object);
      return;
    }
    if (object.kind !== "marker") return;
    if (existing && existing.setLatLng) {
      existing.setLatLng([object.latitude, object.longitude]);
      existing.setIcon && existing.setIcon(Leaflet.divIcon({
        className: "",
        html: `<div class="sp-map-object" style="background:${style.color}"></div>`,
      }));
      rememberItem(entry, id, existing, label, link, lines, object);
      return;
    }
    const marker = Leaflet.marker([object.latitude, object.longitude], {
      icon: Leaflet.divIcon({ className: "", html: `<div class="sp-map-object" style="background:${style.color}"></div>` }),
    }).addTo(entry.group);
    marker.spMapKind = object.kind;
    rememberItem(entry, id, marker, label, link, lines, object);
  }

  async function reloadLayer(entry) {
    let objects = [];
    try {
      objects = await entry.load();
    } catch (_error) {
      return;
    }
    if (closed || !Array.isArray(objects)) return;
    const seen = new Set();
    for (const object of objects) {
      if (!object || object.id == null || object.id === "") continue;
      seen.add(String(object.id));
      drawObject(entry, object);
    }
    for (const [id, layer] of entry.items) {
      if (seen.has(id)) continue;
      entry.group.removeLayer(layer);
      entry.items.delete(id);
      entry.signatures.delete(id);
    }
  }

  function showSelectedLayers() {
    const view = selectedView();
    if (!viewVisibility.has(view.id)) viewVisibility.set(view.id, new Set());
    const hidden = viewVisibility.get(view.id);
    const active = new Set(view.layerIds.filter(id => !hidden.has(id)));
    for (const [id, entry] of layerEntries) {
      const visible = active.has(id);
      if (visible && !map.hasLayer(entry.group)) entry.group.addTo(map);
      if (!visible && map.hasLayer(entry.group)) map.removeLayer(entry.group);
    }
    const showDevices = view.id === "devices" || options.showDevicesWithLayers !== false;
    if (showDevices && !map.hasLayer(markerLayer)) markerLayer.addTo(map);
    if (!showDevices && map.hasLayer(markerLayer)) map.removeLayer(markerLayer);
    const controlsKey = JSON.stringify([view.id, view.layerIds.map(id => [id, layerEntries.get(id).title])]);
    if (layerControls.dataset.catalog !== controlsKey) {
      layerControls.dataset.catalog = controlsKey;
      layerControls.replaceChildren(...view.layerIds.map(id => {
        const label = document.createElement("label");
        const input = document.createElement("input");
        input.type = "checkbox";
        input.checked = !hidden.has(id);
        input.addEventListener("change", () => {
          if (input.checked) hidden.delete(id);
          else hidden.add(id);
          showSelectedLayers();
        });
        label.append(input, document.createTextNode(layerEntries.get(id).title));
        return label;
      }));
    }
    return view.layerIds;
  }

  async function loadSelectedLayers() {
    const ids = showSelectedLayers();
    await Promise.all(ids.map(id => reloadLayer(layerEntries.get(id))));
    if (!needsFit || closed) return;
    needsFit = false;
    const selected = focusKey ? boundsForKey(focusKey) : [];
    if (focusKey && !selected.length) {
      status.textContent = "The selected item has no position in this layer.";
      fit(viewBounds());
      return;
    }
    fit(focusKey ? selected : viewBounds());
  }

  async function applyShow() {
    const request = pendingShow;
    if (!request) return;
    pendingShow = null;
    const viewId = typeof request.viewId === "string" ? request.viewId : "";
    const view = views.find((item) => item.id === viewId);
    if (!view) {
      status.textContent = "The selected layer is no longer available.";
      return;
    }
    selectedViewId = view.id;
    viewSelect.value = view.id;
    if (typeof request.layerId === "string" && view.layerIds.includes(request.layerId)) {
      const hidden = viewVisibility.get(view.id) || new Set();
      hidden.delete(request.layerId);
      viewVisibility.set(view.id, hidden);
    }
    focusKey = typeof request.focusKey === "string" ? request.focusKey : "";
    needsFit = true;
    await loadSelectedLayers();
  }

  let resolvePendingShow = null;

  function showEvent(request) {
    pendingShow = request && typeof request === "object" ? request : {};
    if (catalogSettled) return applyShow();
    return new Promise((resolve) => {
      const previous = resolvePendingShow;
      resolvePendingShow = () => {
        if (previous) previous();
        resolve();
      };
    });
  }

  async function doRefresh() {
    if (closed) return;
    if (typeof options.confirmEnabled === "function") {
      let enabled = true;
      try {
        enabled = await options.confirmEnabled();
      } catch (_error) {
        enabled = true;
      }
      if (!enabled) {
        destroy();
        if (typeof options.onDisabled === "function") options.onDisabled();
        return;
      }
    }
    try {
      const devices = await options.loadDevices();
      if (!Array.isArray(devices)) throw new Error("Device data is unavailable.");
      if (!closed) renderDevices(devices);
    } catch (error) {
      status.textContent = error && error.message
        ? error.message
        : "Device data is unavailable.";
    }
    if (closed) return;
    if (typeof options.loadCatalog === "function") {
      try {
        const catalog = await options.loadCatalog();
        if (closed) return;
        configureCatalog(catalog);
      } catch (_error) {
        status.textContent += " · Layers unavailable";
      }
      catalogSettled = true;
    }
    await loadSelectedLayers();
    if (pendingShow) await applyShow();
    if (resolvePendingShow) {
      const resolve = resolvePendingShow;
      resolvePendingShow = null;
      resolve();
    }
  }

  function refresh() {
    if (closed) return Promise.resolve();
    if (current) {
      again = true;
      return current;
    }
    current = doRefresh().finally(() => {
      current = null;
      if (again && !closed) {
        again = false;
        return refresh();
      }
      return undefined;
    });
    return current;
  }

  function startTimer() {
    if (timer !== null || closed) return;
    timer = setInterval(() => {
      refresh();
    }, interval);
  }

  function stopTimer() {
    if (timer === null) return;
    clearInterval(timer);
    timer = null;
  }

  function teardownMap() {
    if (map) map.remove();
    markers.clear();
  }

  function destroy() {
    if (closed) return;
    closed = true;
    stopTimer();
    unlisten();
    teardownMap();
    root.replaceChildren();
  }

  function onPageHide() {
    destroy();
  }

  const unlisten = listen(globalThis, "pagehide", onPageHide);
  viewSelect.addEventListener("change", () => {
    const next = views.some((view) => view.id === viewSelect.value)
      ? viewSelect.value
      : "devices";
    selectedViewId = next;
    viewSelect.value = next;
    focusKey = "";
    needsFit = true;
    showSelectedLayers();
    if (current) again = true;
    else {
      current = loadSelectedLayers().finally(() => {
        current = null;
        if (again && !closed) {
          again = false;
          return refresh();
        }
      });
    }
  });
  auto.addEventListener("change", () => {
    if (auto.checked) startTimer();
    else stopTimer();
  });
  refreshButton.addEventListener("click", () => {
    refresh();
  });
  fitButton.addEventListener("click", () => {
    focusKey = "";
    fit(viewBounds());
  });
  startTimer();
  const ready = refresh();

  return {
    refresh,
    fit,
    showEvent,
    destroy,
    ready,
    getView() {
      return selectedViewId;
    },
  };
}

function listen(target, type, listener) {
  if (!target || typeof target.addEventListener !== "function") return () => {};
  target.addEventListener(type, listener);
  return () => target.removeEventListener(type, listener);
}

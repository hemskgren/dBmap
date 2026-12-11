const COLLECT_PAGE_SIZE = 500;
const WINDOW_MS = 15 * 60 * 1000;

export async function collectPages(get, path, key, filters = {}) {
  const query = new URLSearchParams({ ...filters, page_size: COLLECT_PAGE_SIZE, order: 'newest' });
  const result = [];
  let first;
  for (let page = 1; ; page += 1) {
    query.set('page', page);
    const body = await get(`${path}?${query}`);
    const meta = body?.pagination;
    first ??= meta;
    if (!meta || meta.page !== page || meta.page_size !== COLLECT_PAGE_SIZE || meta.order !== 'newest'
        || !Number.isSafeInteger(meta.total_count) || meta.total_count < 0
        || meta.total_count !== first.total_count || meta.snapshot_id !== first.snapshot_id
        || meta.total_pages !== Math.ceil(meta.total_count / COLLECT_PAGE_SIZE)
        || (meta.total_pages > 1 && meta.snapshot_id == null)
        || !Array.isArray(body[key])
        || body[key].length !== Math.min(COLLECT_PAGE_SIZE, meta.total_count - result.length)) {
      throw new Error('Incomplete map data snapshot.');
    }
    result.push(...body[key]);
    if (page >= meta.total_pages) return result;
    query.set('snapshot_id', meta.snapshot_id);
  }
}

export function observationStats(reports) {
  const byDevice = new Map();
  for (const {identity} of reports) {
    const {node_id: node, observation_id: observation} = identity || {};
    if (!node) continue;
    if (!byDevice.has(node)) byDevice.set(node, {unique: new Set(), reports: 0});
    const stats = byDevice.get(node);
    stats.reports += 1;
    if (observation) stats.unique.add(observation);
  }
  return byDevice;
}

const badge = (unique, reports) => `${unique} (${reports})`;
const colors = {ear: '#2457a7', output: '#b45309', mixed: '#5b21b6', other: '#475569'};
const glyphs = {ear: 'arc', output: 'panel', mixed: 'plus', other: 'unknown'};

export function decorateDevices({devices}, stats, supportsObservations) {
  const details = Object.create(null);
  const types = new Set(devices.map(device => device.node_type?.toLowerCase()));
  const type = types.size > 1 ? 'mixed' : [...types][0];
  const kind = Object.hasOwn(colors, type) ? type : 'other';
  let unique = 0;
  let reports = 0;
  for (const device of devices) {
    const entry = stats?.get(device.device_id);
    const deviceUnique = entry?.unique.size || 0;
    const deviceReports = entry?.reports || 0;
    unique += deviceUnique;
    reports += deviceReports;
    const seen = typeof globalThis.formatDisplayDateTime === 'function'
      ? globalThis.formatDisplayDateTime(device.last_seen_at, {empty: 'never', invalid: 'Unknown'})
      : device.last_seen_at || 'never';
    const observations = stats ? badge(deviceUnique, deviceReports) : 'unavailable';
    details[device.device_id] = [
      device.display_name !== device.device_id ? device.display_name : '',
      device.node_type, device.installation?.label,
      `Last seen: ${seen}`, supportsObservations ? `Obs (15 min): ${observations}` : '',
    ].filter(Boolean).join(' · ');
  }
  return {color: colors[kind], glyph: glyphs[kind], details,
    badge: supportsObservations ? (stats ? badge(unique, reports) : '—') : ''};
}

function coordinates(value) {
  return [value?.lat, value?.lon];
}

export function layerObjects(content) {
  const objects = [];
  const position = entry => ({latitude: entry?.lat, longitude: entry?.lon});
  if (Array.isArray(content.points) && content.points.length > 1) {
    objects.push({id: 'route', kind: 'polyline', color: '#15803d',
      positions: content.points.map(coordinates),
      label: [content.title || 'Ground-truth route', content.description].filter(Boolean).join('\n')});
  }
  for (const [collection, title, color] of [
    ['observations', 'Observation', '#2457a7'],
    ['events', 'Event', '#ea580c'],
    ['localizations', 'Estimated localization', '#7c3aed'],
  ]) {
    if (!Array.isArray(content[collection])) continue;
    for (const [index, entry] of content[collection].entries()) {
      if (!entry || typeof entry !== 'object') continue;
      const fields = [entry.label || title, entry.node_id, entry.time_utc || entry.event_time_utc,
        entry.confidence == null ? '' : `Confidence: ${entry.confidence}`];
      objects.push({id: `${collection}:${entry.id ?? entry.observation_id ?? entry.event_id ?? index}`,
        kind: 'marker', color, ...position(entry), label: fields.filter(Boolean).join('\n')});
    }
  }
  return objects;
}

export function mapCatalog(objects) {
  const views = new Map();
  const layers = new Map();
  for (const object of objects) {
    const meta = object.metadata;
    if (meta?.kind !== 'map-layer' || !meta.dataset || !object.content) continue;
    const viewId = JSON.stringify([object.namespace, meta.dataset]);
    if (!views.has(viewId)) {
      views.set(viewId, {id: viewId, title: meta.dataset_title || meta.dataset, layerIds: []});
    }
    const id = JSON.stringify([viewId, meta.layer || object.id]);
    // The API orders newest publications first.
    if (layers.has(id)) continue;
    layers.set(id, {id, title: meta.title || meta.layer, load: () => layerObjects(object.content)});
    views.get(viewId).layerIds.push(id);
  }
  return {views: [...views.values()].sort((a, b) => a.title.localeCompare(b.title)), layers: [...layers.values()]};
}

async function start(root) {
  const base = document.querySelector('meta[name="dbmap-base-path"]')?.content || '';
  const attachScript = (src) => new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = src;
    script.onload = resolve;
    script.onerror = reject;
    document.head.append(script);
  });
  const disabled = () => { root.textContent = 'Map is disabled. The Map capability is not enabled for this installation.'; };
  await attachScript(`${base}/display-config.js`);
  if (window.SP_MAP_ENABLED !== true) return disabled();
  const capabilities = window.DBMAP_MAP_CAPABILITIES || {};
  const css = document.createElement('link');
  css.rel = 'stylesheet';
  css.href = './vendor/leaflet/leaflet.css';
  document.head.append(css);
  await Promise.all([attachScript('./vendor/leaflet/leaflet.js'),
    attachScript(`${base}/display-time.js`).catch(() => undefined)]);
  const {createMapView} = await import(`${base}/sp-map.js`);
  async function get(path) {
    const session = window.opener?.dbmapGetMapSession?.();
    if (!session?.token) throw new Error('Open the Map from a signed-in dBmap window.');
    const response = await fetch(`${base}${path}`, {headers: {Authorization: `Bearer ${session.token}`}, cache: 'no-store'});
    if (!response.ok) throw new Error(`Map request failed (HTTP ${response.status}).`);
    return response.json();
  }
  let stats;
  createMapView({
    root,
    get tileProvider() {
      return JSON.parse(window.DBMAP_MAP_TILE_PROVIDER || 'null');
    },
    showDevicesWithLayers: false,
    async loadDevices() {
      const now = Date.now();
      const reports = capabilities.observations ? collectPages(get, '/api/v1/observations', 'reports', {
        received_from: new Date(now - WINDOW_MS).toISOString(),
        received_before: new Date(now).toISOString(),
      }).then(observationStats, () => undefined) : undefined;
      const devices = await collectPages(get, '/api/v1/devices/', 'items');
      stats = await reports;
      if (devices.some(device => typeof device?.device_id !== 'string' || !device.device_id)
          || new Set(devices.map(device => device.device_id)).size !== devices.length) {
        throw new Error('Invalid map device inventory.');
      }
      return devices.map(device => ({...device,
        latitude: device.installation?.latitude, longitude: device.installation?.longitude}));
    },
    decorate: group => decorateDevices(group, stats, capabilities.observations),
    loadCatalog: capabilities.mapObjects ? async () => {
      const result = await get('/api/v1/map-objects');
      if (!Array.isArray(result?.objects)) throw new Error('Map Objects unavailable.');
      return mapCatalog(result.objects);
    } : undefined,
    async confirmEnabled() {
      const response = await fetch(`${base}/display-config.js`, {cache: 'no-store'});
      return !response.ok || /window\.SP_MAP_ENABLED\s*=\s*true\s*;/.test(await response.text());
    },
    onDisabled: disabled,
  });
}

if (typeof document !== 'undefined') {
  const root = document.querySelector('#map-root');
  if (root) start(root).catch(() => { root.textContent = 'Map could not be loaded.'; });
}

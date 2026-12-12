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

export function eventCounts(events) {
  const byDevice = new Map();
  for (const event of events) {
    const id = event?.event_id;
    if (typeof id !== 'string' || !id) continue;
    const members = new Set();
    for (const member of event.members || []) {
      if (typeof member?.device_id === 'string' && member.device_id) members.add(member.device_id);
    }
    for (const device of members) {
      if (!byDevice.has(device)) byDevice.set(device, new Set());
      byDevice.get(device).add(id);
    }
  }
  return byDevice;
}

const badge = (unique, reports) => `${unique} (${reports})`;
const activityText = (events, observations) => {
  const eventLabel = events == null ? '—' : String(events);
  const observationLabel = observations == null ? '—' : observations;
  return `E: ${eventLabel}, O: ${observationLabel}`;
};
const colors = {ear: '#2457a7', output: '#b45309', mixed: '#5b21b6', other: '#475569'};
const glyphs = {ear: 'arc', output: 'panel', mixed: 'plus', other: 'unknown'};

export function decorateDevices({devices}, stats, supportsObservations, events) {
  const details = Object.create(null);
  const types = new Set(devices.map(device => device.node_type?.toLowerCase()));
  const type = types.size > 1 ? 'mixed' : [...types][0];
  const kind = Object.hasOwn(colors, type) ? type : 'other';
  const showType = kind !== 'ear';
  let unique = 0;
  let reports = 0;
  let membershipTotal = events ? 0 : null;
  for (const device of devices) {
    const entry = stats?.get(device.device_id);
    const deviceUnique = entry?.unique.size || 0;
    const deviceReports = entry?.reports || 0;
    unique += deviceUnique;
    reports += deviceReports;
    const seen = typeof globalThis.formatDisplayDateTime === 'function'
      ? globalThis.formatDisplayDateTime(device.last_seen_at, {empty: 'never', invalid: 'Unknown'})
      : device.last_seen_at || 'never';
    const observations = stats ? badge(deviceUnique, deviceReports) : null;
    const membership = events ? events.get(device.device_id)?.size || 0 : null;
    if (events) membershipTotal += membership;
    details[device.device_id] = [
      device.display_name !== device.device_id ? device.display_name : '',
      showType ? device.node_type : '',
      `Last seen: ${seen}`,
      supportsObservations ? `${activityText(membership, observations)} · 15 min` : '',
    ].filter(Boolean).join(' · ');
  }
  const observations = stats ? badge(unique, reports) : null;
  return {color: colors[kind], glyph: glyphs[kind], details, showBadgeInPopup: false,
    badge: supportsObservations ? activityText(membershipTotal, observations) : ''};
}

function coordinates(value) {
  return [value?.lat, value?.lon];
}

export const LOCALIZATION_QUALITY_RADIUS_M = {weak: 800, useful: 250};
const ESTIMATE_COLOR = '#6d28d9';
const CONTRIBUTOR_COLOR = '#7c3aed';
const MEMBER_COLOR = '#ea580c';
const EVENT_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function finitePair(entry) {
  const latitude = Number(entry?.lat);
  const longitude = Number(entry?.lon);
  return Number.isFinite(latitude) && Number.isFinite(longitude) ? [latitude, longitude] : null;
}

function eventLink(entry, base) {
  const id = entry?.persistent_event_id;
  return typeof id === 'string' && EVENT_ID.test(id) ? `${base || ''}/?event=${id}#events` : '';
}

function classificationName(id) {
  if (typeof id !== 'string' || !id) return '';
  return id === id.toUpperCase() ? `${id.charAt(0)}${id.slice(1).toLowerCase()}` : id;
}

function assessmentPaths(assessment) {
  const paths = new Map();
  for (const row of assessment?.contributors || []) {
    if (!row || typeof row.device_id !== 'string' || !row.device_id || paths.has(row.device_id)) continue;
    const path = Array.isArray(row.path)
      ? row.path.map(node => (typeof node === 'string' ? node : node?.id)).filter(id => typeof id === 'string' && id)
      : typeof row.label === 'string'
        ? row.label.split('>').map(part => part.trim()).filter(Boolean)
        : typeof row.primary === 'string' && row.primary ? [row.primary] : [];
    if (path.length) paths.set(row.device_id, path);
  }
  return paths;
}

function sharedPrefix(paths) {
  const lists = [...paths.values()];
  const prefix = [];
  if (!lists.length) return prefix;
  for (let index = 0; ; index += 1) {
    const id = lists[0][index];
    if (!id || lists.some(path => path[index] !== id)) return prefix;
    prefix.push(id);
  }
}

function headingClassification(prefix) {
  if (prefix.length >= 2) return prefix[prefix.length - 2];
  return prefix[0] || '';
}

function distributionText(paths) {
  const order = [];
  const maxDepth = Math.max(0, ...[...paths.values()].map(path => path.length));
  for (let depth = 0; depth < maxDepth; depth += 1) {
    for (const path of paths.values()) {
      const id = path[depth];
      if (id && !order.includes(id)) order.push(id);
    }
  }
  return order.map(id => {
    let count = 0;
    for (const path of paths.values()) if (path.includes(id)) count += 1;
    return `${count}× ${classificationName(id)}`;
  }).join(' · ');
}

function clockRange(entry) {
  if (!entry.interval_start_utc && !entry.interval_end_utc) return '';
  const format = globalThis.formatDisplayDateTime;
  if (typeof format !== 'function') {
    return `${entry.interval_start_utc || '?'}–${entry.interval_end_utc || '?'}`;
  }
  const start = format(entry.interval_start_utc, {invalid: '?'});
  const end = format(entry.interval_end_utc, {invalid: '?'});
  const clock = value => (String(value).match(/(\d{2}:\d{2}:\d{2})/) || [])[1] || String(value);
  const zone = (String(start).match(/\s([A-Za-z]{2,5})$/) || [])[1] || '';
  return `${clock(start)}–${clock(end)}${zone ? ` ${zone}` : ''}`;
}

function weatherText(entry) {
  const records = Array.isArray(entry.weather) ? entry.weather : entry.weather ? [entry.weather] : [];
  if (!records.length) return typeof entry.weather_summary === 'string' ? entry.weather_summary : '';
  return records.map(record => {
    const condition = typeof record.condition === 'string' && record.condition
      ? `${record.condition.charAt(0).toUpperCase()}${record.condition.slice(1)}` : '';
    const temperature = typeof record.temperature_c === 'number' && Number.isFinite(record.temperature_c)
      ? `${String(record.temperature_c).replace('-', '−')}°C` : '';
    const wind = typeof record.wind_speed_ms === 'number' && Number.isFinite(record.wind_speed_ms)
      ? `Wind ${record.wind_speed_ms} m/s` : '';
    return [condition, temperature, wind].filter(Boolean).join(' · ');
  }).filter(Boolean).join('\n');
}

export function popupLines(entry) {
  const paths = assessmentPaths(entry.assessment);
  const members = entry.membership_ear_count
    ?? (Array.isArray(entry.membership_ear_ids) ? entry.membership_ear_ids.length : 0);
  const lines = [];
  if (paths.size) {
    const heading = headingClassification(sharedPrefix(paths));
    if (heading) lines.push({text: heading, emphasis: 'heading'});
    const assessed = paths.size === members || !members
      ? `${paths.size} EARs · Assessment`
      : `${paths.size} of ${members} EARs · Assessment`;
    lines.push({text: assessed, emphasis: 'secondary'});
    const distribution = distributionText(paths);
    if (distribution) lines.push({text: distribution, emphasis: 'secondary'});
  }
  const interval = clockRange(entry);
  if (interval) lines.push({text: interval, emphasis: 'group'});
  const state = typeof entry.state === 'string' && entry.state
    ? `${entry.state.charAt(0).toUpperCase()}${entry.state.slice(1)}` : '';
  const score = entry.score == null || entry.score === '' ? '' : `Score ${entry.score}`;
  const stateLine = [state, score].filter(Boolean).join(' · ');
  if (stateLine) lines.push({text: stateLine, emphasis: 'group'});
  const contributors = entry.contributing_ears || entry.localization_contributing_ears || [];
  const status = entry.localization_status || (entry.status === 'weak' || entry.status === 'useful' ? entry.status : '');
  if (status) lines.push({text: `Localization: ${status} · ${contributors.length} contributors`, emphasis: 'group'});
  const weather = weatherText(entry);
  if (weather) lines.push({text: weather});
  return lines;
}

export async function applyPersistedEvents(content, get) {
  if (!content || typeof get !== 'function') return content;
  const localizations = (content.localizations || []).map(item => ({...item}));
  const ids = [...new Set(localizations.map(item => item.persistent_event_id).filter(id => EVENT_ID.test(id || '')))];
  await Promise.all(ids.map(async (id) => {
    let event;
    try {
      event = await get(`/api/v1/events/${id}`);
    } catch {
      return;
    }
    if (!event || typeof event !== 'object') return;
    const analysis = event.analysis || {};
    const localization = analysis.localization || {};
    const weather = [];
    for (const recordId of event.weather_record_ids || []) {
      try {
        const record = await get(`/api/v1/weather?record_id=${encodeURIComponent(recordId)}`);
        if (record && record.availability !== 'unavailable') weather.push(record);
      } catch {
        /* The popup omits a record that cannot be read. It does not retrieve a new one. */
      }
    }
    for (const marker of localizations) {
      if (marker.persistent_event_id !== id) continue;
      if (event.state) marker.state = event.state;
      if (event.interval_start_utc) marker.interval_start_utc = event.interval_start_utc;
      if (event.interval_end_utc) marker.interval_end_utc = event.interval_end_utc;
      if (Number.isFinite(analysis.score)) marker.score = analysis.score;
      if (analysis.assessment) marker.assessment = analysis.assessment;
      if (Array.isArray(event.members)) marker.membership_ear_count = event.members.length;
      if (localization.status) marker.status = localization.status;
      if (Array.isArray(localization.contributing_ears)) marker.contributing_ears = localization.contributing_ears;
      if (weather.length) marker.weather = weather.map(record => ({
        condition: record.condition,
        temperature_c: record.temperature_c,
        wind_speed_ms: record.wind_speed_ms,
      }));
    }
  }));
  return {...content, localizations};
}

export function layerObjects(content, options = {}) {
  const objects = [];
  const base = options.eventBase || '';
  if (Array.isArray(content.points) && content.points.length > 1) {
    objects.push({id: 'route', kind: 'polyline', color: '#15803d',
      positions: content.points.map(coordinates),
      label: [content.title || 'Ground-truth route', content.description].filter(Boolean).join('\n')});
  }
  const localizations = Array.isArray(content.localizations) ? content.localizations : [];
  const contributors = new Set(localizations.flatMap(entry => entry?.contributing_ears || []));
  const observations = Array.isArray(content.observations) ? content.observations : [];
  const seenDevices = new Set();
  for (const [index, entry] of observations.entries()) {
    const position = finitePair(entry);
    if (!entry || !position) continue;
    const deviceId = typeof entry.node_id === 'string' ? entry.node_id : '';
    if (deviceId && seenDevices.has(deviceId)) continue;
    if (deviceId) seenDevices.add(deviceId);
    const contributor = contributors.has(deviceId);
    const member = Boolean(entry.event_id);
    objects.push({
      id: `observations:${entry.id ?? index}`,
      kind: 'marker',
      bounds: 'context',
      color: contributor ? CONTRIBUTOR_COLOR : member ? MEMBER_COLOR : '#2457a7',
      latitude: position[0], longitude: position[1],
      label: [entry.label || deviceId || 'Observation',
        contributor ? 'Localization contributor' : member ? 'Event member' : 'Observation',
      ].filter(Boolean).join('\n'),
    });
  }
  for (const [index, entry] of localizations.entries()) {
    const position = finitePair(entry);
    if (!entry || !position) continue;
    const status = entry.status;
    if (status !== 'weak' && status !== 'useful') continue;
    const lines = popupLines(entry);
    const label = lines.map(line => line.text).join('\n');
    const link = eventLink(entry, base);
    const focusKey = typeof entry.persistent_event_id === 'string' && EVENT_ID.test(entry.persistent_event_id)
      ? entry.persistent_event_id : '';
    objects.push({
      id: `localizations:${entry.id ?? index}`, kind: 'marker', color: ESTIMATE_COLOR,
      bounds: 'focus', focusKey,
      latitude: position[0], longitude: position[1], label, lines, link,
    });
    objects.push({
      id: `quality:${entry.id ?? index}`, kind: 'circle', color: ESTIMATE_COLOR,
      bounds: 'focus', focusKey,
      latitude: position[0], longitude: position[1],
      radius: LOCALIZATION_QUALITY_RADIUS_M[status],
      dashArray: '6 8', weight: 1.5, opacity: 0.75, fillOpacity: 0.12,
      label, lines, link,
    });
    const eventContributors = new Set(entry.contributing_ears || []);
    const listedMembers = Array.isArray(entry.membership_ear_ids) ? entry.membership_ear_ids : [];
    const memberIds = [...new Set(listedMembers.length
      ? listedMembers.filter(id => typeof id === 'string' && id)
      : observations.filter(item => item?.event_id === entry.event_id).map(item => item?.node_id))];
    for (const nodeId of memberIds) {
      const matched = observations.find(item => item?.node_id === nodeId && item?.event_id === entry.event_id)
        || observations.find(item => item?.node_id === nodeId);
      const origin = finitePair(matched);
      if (!origin) continue;
      const contributor = eventContributors.has(nodeId);
      objects.push({
        id: `membership:${entry.id}:${nodeId}`,
        kind: 'polyline',
        bounds: 'focus',
        focusKey,
        color: contributor ? CONTRIBUTOR_COLOR : MEMBER_COLOR,
        dashArray: '2 6',
        weight: contributor ? 2.5 : 2,
        opacity: contributor ? 0.9 : 0.8,
        positions: [origin, position],
        label: `${nodeId} · ${contributor ? 'contributor' : 'member'}`,
      });
    }
  }
  return objects;
}

export function mapCatalog(objects, options = {}) {
  const base = options.eventBase || '';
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
    layers.set(id, {id, title: meta.title || meta.layer,
      load: async () => layerObjects(
        await applyPersistedEvents(object.content, options.get),
        {eventBase: base},
      )});
    views.get(viewId).layerIds.push(id);
  }
  return {views: [...views.values()].sort((a, b) => a.title.localeCompare(b.title)), layers: [...layers.values()]};
}

export function publishedLayersForEvent(objects, eventId) {
  if (typeof eventId !== 'string' || !EVENT_ID.test(eventId)) return [];
  const layers = [];
  const seen = new Set();
  for (const object of objects || []) {
    const meta = object?.metadata;
    if (meta?.kind !== 'map-layer' || !meta.dataset || !object.content) continue;
    const localizations = Array.isArray(object.content.localizations) ? object.content.localizations : [];
    if (!localizations.some(entry => entry?.persistent_event_id === eventId)) continue;
    const viewId = JSON.stringify([object.namespace, meta.dataset]);
    const layerId = JSON.stringify([viewId, meta.layer || object.id]);
    if (seen.has(layerId)) continue;
    seen.add(layerId);
    layers.push({
      viewId,
      layerId,
      title: [meta.dataset_title || meta.dataset, meta.title || meta.layer].filter(Boolean).join(' · '),
    });
  }
  return layers;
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
  let eventStats;
  const view = createMapView({
    root,
    get tileProvider() {
      return JSON.parse(window.DBMAP_MAP_TILE_PROVIDER || 'null');
    },
    showDevicesWithLayers: true,
    legend: [
      {color: '#6d28d9', glyph: 'dot', label: 'Estimated position'},
      {color: '#7c3aed', glyph: 'dot', label: 'Localization contributor'},
      {color: '#ea580c', glyph: 'dot', label: 'Event member, not a contributor'},
      {color: '#2457a7', glyph: 'dot', label: 'Other device'},
      {label: 'Dashed circle: weak (larger) or useful (smaller) localization quality. Not a calibrated uncertainty or detection range.'},
      {label: 'Purple dotted line: localization contributor connected to the estimate.'},
      {label: 'Orange dotted line: Event member that did not contribute to the estimate.'},
      ...(capabilities.observations ? [{
        label: 'E: distinct Events that include this device. O: distinct Observations (report count). Both cover the last 15 minutes. An em dash means that count is unavailable.',
      }] : []),
    ],
    async loadDevices() {
      const now = Date.now();
      const windowStart = new Date(now - WINDOW_MS).toISOString();
      const windowEnd = new Date(now).toISOString();
      const reports = capabilities.observations ? collectPages(get, '/api/v1/observations', 'reports', {
        received_from: windowStart,
        received_before: windowEnd,
      }).then(observationStats, () => undefined) : undefined;
      const events = capabilities.observations ? collectPages(get, '/api/v1/events', 'events', {
        interval_from: windowStart,
        interval_until: windowEnd,
      }).then(eventCounts, () => undefined) : undefined;
      const devices = await collectPages(get, '/api/v1/devices/', 'items');
      stats = await reports;
      eventStats = await events;
      if (devices.some(device => typeof device?.device_id !== 'string' || !device.device_id)
          || new Set(devices.map(device => device.device_id)).size !== devices.length) {
        throw new Error('Invalid map device inventory.');
      }
      return devices.map(device => ({...device,
        latitude: device.installation?.latitude, longitude: device.installation?.longitude}));
    },
    decorate: group => decorateDevices(group, stats, capabilities.observations, eventStats),
    loadCatalog: capabilities.mapObjects ? async () => {
      const result = await get('/api/v1/map-objects');
      if (!Array.isArray(result?.objects)) throw new Error('Map Objects unavailable.');
      return mapCatalog(result.objects, {eventBase: base, get});
    } : undefined,
    async confirmEnabled() {
      const response = await fetch(`${base}/display-config.js`, {cache: 'no-store'});
      return !response.ok || /window\.SP_MAP_ENABLED\s*=\s*true\s*;/.test(await response.text());
    },
    onDisabled: disabled,
  });
  window.spMapShowEvent = (request) => view.showEvent(request);
}

if (typeof document !== 'undefined') {
  const root = document.querySelector('#map-root');
  if (root) start(root).catch(() => { root.textContent = 'Map could not be loaded.'; });
}

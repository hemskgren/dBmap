// Sensor Platform Security view integration.
export const SP_SECURITY_WEB_REVISION = "";
const TIME_FIELDS = new Set([
  'last_flush', 'created_at', 'rotated_at', 'expires_at', 'rotation_due_at',
  'last_success', 'first_seen', 'last_seen', 'last_used', 'occurred_at', 'established_at',
  'last_observed_source_ip_at',
  'collection_started_at', 'broker_last_beacon_at',
]);
const TONE_FIELDS = new Set([
  'status', 'tracking', 'enforcement', 'outcome', 'collection_status',
  'usage_state', 'policy_description_status', 'binding_state', 'correlation',
  'participant_state', 'configuration_status', 'source_attribution',
  'source_state', 'context', 'broker_status', 'session_state', 'broker_tracking', 'broker_cache',
]);
const LABELS = {
  collection_status: 'Collection status',
  last_flush: 'Last flush',
  binding_state: 'Binding',
  correlation: 'Secret alignment',
  generation: 'Generation',
  epoch: 'Generation epoch',
  configuration_status: 'Configuration',
  service_id: 'Service',
  domain: 'Security domain',
  contract_version: 'Contract',
  sp_security_version: 'SP Security version',
  sp_security_revision: 'SP Security revision',
  sp_security_web_revision: 'SP Security Web revision',
  application_revision: 'Application revision',
  policy_unavailable_since_start: 'Policy unavailable',
  credential_count: 'Credentials',
  principal_count: 'Principals',
  policy_description_status: 'Policy description status',
  active_policy_revision: 'Active policy revision',
  described_policy_revision: 'Described policy revision',
  principal_id: 'Principal ID',
  role_id: 'Role ID',
  created_at: 'Created',
  created_by: 'Created by',
  established_at: 'Established',
  rotated_at: 'Rotated',
  expires_at: 'Expires',
  rotation_due_at: 'Rotation due',
  last_success: 'Last success',
  usage_state: 'Usage state',
  source_attribution: 'Source attribution',
  source: 'Source',
  source_state: 'Source detail',
  context: 'Context',
  operation: 'Operation',
  reason: 'Reason',
  protocol: 'Protocol',
  first_seen: 'First seen',
  last_seen: 'Last seen',
  mechanism: 'Mechanism',
  last_observed_source_ip: 'Last observed source IP',
  last_observed_source_ip_at: 'Last observed from that address',
  first_seen: 'First seen',
  last_used: 'Last used',
  request_count: 'Request count',
  participant_state: 'Participant',
  participant_count: 'Participants',
  occurred_at: 'Occurred',
  broker_status: 'Broker status',
  session_state: 'Session',
  broker_tracking: 'Broker tracking',
  broker_instance_id: 'Broker instance',
  broker_last_beacon_at: 'Broker beacon',
  broker_dropped_connects: 'Dropped connects',
  broker_unattributed_connects: 'Unattributed connects',
  broker_excluded_connects: 'Excluded connects',
  broker_cache: 'Broker cache',
};

const STYLE = `
.sp-security-heading { display: flex; align-items: baseline; flex-wrap: wrap; gap: 0.15rem 0.5rem; margin: 0 0 0.65rem; }
.sp-security-heading h2 { margin: 0; }
.sp-security-heading time { font-size: 0.8rem; font-weight: 400; color: #526078; }
.sp-security-tabs { display: flex; flex-wrap: nowrap; gap: 0.45rem; overflow-x: auto; margin: 0 0 0.6rem; padding: 0 0 0.2rem; }
.sp-security-tabs button, .sp-security-action, .sp-security-pager button {
  flex: 0 0 auto; border: 0; border-radius: 7px; padding: 0.48rem 0.72rem; cursor: pointer;
  color: #183153; background: #e6edf7; font: inherit; font-size: 0.94rem; font-weight: 600;
}
.sp-security-tabs button[aria-selected="true"] { color: #fff; background: #2457a7; }
.sp-security button:focus-visible { outline: 2px solid #2457a7; outline-offset: 2px; }
.sp-security-panel h3 { margin: 0 0 0.45rem; }
.sp-security-panel h4 { margin: 0.85rem 0 0.35rem; }
.sp-security-participant + .sp-security-participant { margin-top: 0.9rem; padding-top: 0.7rem; border-top: 1px solid #e3e9f1; }
.sp-security-summary { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 0.55rem; margin: 0; }
.sp-security-card { min-width: 0; padding: 0.55rem 0.7rem; border: 1px solid #d8e0eb; border-radius: 10px; background: #fff; }
.sp-security-card span { display: block; color: #526078; font-size: 0.82rem; }
.sp-security-card strong { display: block; margin-top: 0.15rem; font-size: 1.05rem; overflow-wrap: anywhere; }
.sp-security-meta { display: grid; grid-template-columns: minmax(9rem, 14rem) minmax(0, 1fr); gap: 0.35rem 0.75rem; margin: 0; }
.sp-security-meta dt { color: #526078; }
.sp-security-meta dd { margin: 0; overflow-wrap: anywhere; }
.sp-security-groups { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0.75rem 1rem; }
.sp-security-group h4 { margin-top: 0; }
.sp-security-wrap { overflow-x: auto; }
.sp-security table { width: 100%; border-collapse: collapse; display: table; text-align: left; }
.sp-security :is(th, td) { padding: 0.45rem 0.55rem; border-bottom: 1px solid #e3e9f1; vertical-align: middle; text-align: left; }
.sp-security th { color: #526078; font-size: 0.88rem; font-weight: 600; }
.sp-security tbody tr:last-child td { border-bottom: 0; }
.sp-security-clip { display: inline-block; max-width: min(32rem, 42vw); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; vertical-align: bottom; }
.sp-security-actions { width: 1%; white-space: nowrap; }
.sp-security-action { padding: 0.2rem 0.5rem; font-size: 0.85rem; }
.sp-security-filters { display: flex; flex-wrap: wrap; gap: 0.5rem 0.75rem; margin: 0.5rem 0 0.75rem; }
.sp-security-filters label { display: flex; flex-direction: column; gap: 0.15rem; color: #526078; font-size: 0.75rem; }
.sp-security-filters select { font: inherit; color: #1c2430; }
.sp-security-legacy { background: #f6f7f9; }
.sp-security-pager { display: flex; align-items: center; gap: 0.5rem; margin-top: 0.75rem; }
.sp-security-pager span { color: #526078; font-size: 0.88rem; }
.sp-security-empty { margin: 0.35rem 0 0; color: #526078; }
.sp-security-ok { color: #157347; font-weight: 700; }
.sp-security-bad { color: #a83232; font-weight: 700; }
.sp-security-warn { color: #9a6700; font-weight: 700; }
.sp-security-muted { color: #526078; font-weight: 700; }
@media (max-width: 900px) {
  .sp-security-summary, .sp-security-groups { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 560px) {
  .sp-security-summary, .sp-security-groups, .sp-security-meta { grid-template-columns: 1fr; }
}
`;

export function createSecurityView({root, request, formatTime, timeZone}) {
  let generation = 0;
  let updated;
  const sections = [
    ['Overview', 'overview', ['collection_status', 'last_flush', 'principal_count', 'credential_count']],
    ['Principals', 'principals', ['label', 'kind', 'status']],
    ['Credentials', 'credentials', [
      'purpose', 'method', 'direction', 'status', 'tracking',
      'source_attribution', 'last_observed_source_ip',
    ]],
    ['Roles', 'roles', ['id', 'description']],
    ['Role bindings', 'role-bindings', ['principal_id', 'role_id']],
    ['Access conditions', 'access-conditions', ['action', 'predicate', 'enforcement']],
    ['Active policy source', 'policy-revision', ['policy_description_status', 'active_policy_revision', 'described_policy_revision']],
    ['Policies', 'policies', ['layer', 'action', 'predicate', 'enforcement', 'revision']],
    ['Audit', 'audit', [
      'service_id', 'protocol', 'kind', 'outcome', 'operation', 'reason', 'source', 'count',
    ]],
  ];

  function clear() {
    generation += 1;
    discovered = null;
    participantViews = null;
    participants = [];
    root.replaceChildren();
    root.classList?.remove('sp-security');
  }

  function add(parent, tag, value, className) {
    const element = parent.ownerDocument.createElement(tag);
    if (value !== undefined) element.textContent = value;
    if (className) element.className = className;
    parent.append(element);
    return element;
  }

  function ensureStyles() {
    const doc = root.ownerDocument;
    if (!doc?.head || doc.getElementById('sp-security-styles')) return;
    const style = doc.createElement('style');
    style.id = 'sp-security-styles';
    style.textContent = STYLE;
    doc.head.append(style);
  }

  function pad2(value) {
    return String(value).padStart(2, '0');
  }

  function formatZonedDateTime(date, zone) {
    const format = (resolved) => new Intl.DateTimeFormat('en-GB', {
      timeZone: resolved,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hourCycle: 'h23',
      timeZoneName: 'short',
    }).formatToParts(date);
    let parts;
    try {
      parts = format(zone);
    } catch (_err) {
      parts = format('UTC');
    }
    const byType = {};
    for (const part of parts) {
      if (part.type !== 'literal') byType[part.type] = part.value;
    }
    if (!byType.year || !byType.month || !byType.day) return 'Unknown';
    const zoneName = byType.timeZoneName || zone || 'UTC';
    return `${byType.year}-${byType.month}-${byType.day} ${pad2(byType.hour)}:${pad2(byType.minute)}:${pad2(byType.second)} ${zoneName}`;
  }

  function presentInstant(date) {
    if (typeof formatTime === 'function') return formatTime(date);
    if (typeof timeZone === 'string' && timeZone.trim()) return formatZonedDateTime(date, timeZone.trim());
    if (typeof globalThis.formatDisplayDateTime === 'function') {
      return globalThis.formatDisplayDateTime(date, {empty: 'Unknown', invalid: 'Unknown'});
    }
    return formatZonedDateTime(date, 'UTC');
  }

  function presentTime(value) {
    if (value === null || value === undefined || value === '') return 'Unknown';
    if (typeof value === 'string' && /^(unknown|unavailable)$/i.test(value.trim())) return value.trim();
    const date = value instanceof Date ? value : new Date(value);
    if (Number.isNaN(date.getTime())) return 'Unknown';
    return presentInstant(date);
  }

  function presentValue(field, value) {
    if (TIME_FIELDS.has(field)) return presentTime(value);
    if (value === null || value === undefined || value === '') return 'Unknown';
    return String(value);
  }

  function presentField(record, field) {
    const value = record[field];
    const missing = value === null || value === undefined || value === '';
    if (missing && (field === 'last_observed_source_ip' || field === 'last_observed_source_ip_at')) {
      if (record.source_attribution === 'unavailable') return 'Unavailable';
      if (record.source_attribution === 'not_observed') return 'None recorded';
    }
    if (missing && (
      field === 'sp_security_version' || field === 'sp_security_revision'
      || field === 'sp_security_web_revision' || field === 'application_revision'
    )) return 'Unavailable';
    return presentValue(field, value);
  }

  function labelFor(field) {
    if (LABELS[field]) return LABELS[field];
    return field.split('_').map((word) => word.charAt(0).toUpperCase() + word.slice(1)).join(' ');
  }

  function toneFor(field, value) {
    if (!TONE_FIELDS.has(field) || value === null || value === undefined || value === '') return '';
    const text = String(value).toLowerCase();
    if (['active', 'collecting', 'enforced', 'available', 'recorded', 'success', 'ready'].includes(text)) return 'sp-security-ok';
    if (text.includes('unavailable') || ['denied', 'unreachable', 'disabled', 'unauthorized'].includes(text)) return 'sp-security-bad';
    if (text.includes('partial') || ['unsupported', 'degraded', 'stale', 'initialized'].includes(text)) return 'sp-security-warn';
    if (field === 'binding_state' && text === 'mismatch') return 'sp-security-bad';
    if (field === 'binding_state' && text === 'initialized') return 'sp-security-warn';
    if (field === 'binding_state' || field === 'correlation' || text === 'unverified') return 'sp-security-muted';
    if (text.includes('unknown') || text === 'not_observed') return 'sp-security-muted';
    return '';
  }

  function paint(element, field, value) {
    const tone = toneFor(field, value);
    if (tone) element.classList.add(tone);
  }

  function renderMeta(parent, record, fields) {
    const list = add(parent, 'dl', undefined, 'sp-security-meta');
    for (const field of fields) {
      add(list, 'dt', labelFor(field));
      const dd = add(list, 'dd', presentField(record, field));
      paint(dd, field, record[field]);
    }
  }

  function renderSummary(parent, record, fields) {
    const grid = add(parent, 'div', undefined, 'sp-security-summary');
    for (const field of fields) {
      const card = add(grid, 'div', undefined, 'sp-security-card');
      add(card, 'span', labelFor(field));
      const strong = add(card, 'strong', presentValue(field, record[field]));
      paint(strong, field, record[field]);
    }
  }

  function renderTable(parent, records, fields, onCredential) {
    const wrap = add(parent, 'div', undefined, 'sp-security-wrap');
    const table = add(wrap, 'table');
    const head = add(add(table, 'thead'), 'tr');
    for (const field of fields) add(head, 'th', labelFor(field));
    if (onCredential) add(head, 'th', 'Actions', 'sp-security-actions');
    const body = add(table, 'tbody');
    for (const record of records) {
      const row = add(body, 'tr');
      for (const field of fields) {
        const text = presentField(record, field);
        const cell = add(row, 'td');
        const clip = add(cell, 'span', text, 'sp-security-clip');
        clip.title = text;
        paint(clip, field, record[field]);
      }
      if (onCredential) {
        const cell = add(row, 'td', undefined, 'sp-security-actions');
        const button = add(cell, 'button', 'View credential', 'sp-security-action');
        button.type = 'button';
        button.addEventListener('click', () => onCredential(record.id));
      }
    }
  }

  function noteRefresh() {
    if (!updated) return;
    const now = new Date();
    updated.dateTime = now.toISOString();
    updated.textContent = `– Updated ${presentInstant(now)}`;
    updated.hidden = false;
  }

  async function render(content, path, show) {
    const current = ++generation;
    content.replaceChildren();
    try {
      const data = await request(`/api/v1/security/${path}`);
      if (current !== generation) return;
      noteRefresh();
      show(data);
    } catch {
      if (current === generation) {
        root.replaceChildren();
        add(root, 'p', 'Security information is unavailable.');
      }
    }
  }

  function credentialDetail(content, id) {
    return render(content, `credentials/${encodeURIComponent(id)}`, (record) => {
      add(content, 'h3', 'Credential details');
      const groups = add(content, 'div', undefined, 'sp-security-groups');
      for (const [title, fields] of [
        ['Credential', ['purpose', 'method', 'direction', 'status']],
        ['Lifecycle', ['created_at', 'created_by', 'established_at', 'rotated_at', 'expires_at', 'rotation_due_at']],
        ['Usage', [
          'last_success', 'tracking', 'usage_state', 'source_attribution',
          'last_observed_source_ip', 'last_observed_source_ip_at',
          ...['generation', 'epoch', 'binding_state', 'correlation'].filter((field) => (
            record[field] !== null && record[field] !== undefined && record[field] !== ''
          )),
        ]],
      ]) {
        const group = add(groups, 'div', undefined, 'sp-security-group');
        add(group, 'h4', title);
        renderMeta(group, record, fields);
      }
      if (Object.prototype.hasOwnProperty.call(record, 'broker_status')) {
        const broker = add(groups, 'div', undefined, 'sp-security-group');
        add(broker, 'h4', 'Broker');
        renderMeta(broker, record, ['broker_status', 'session_state']);
      }
      add(content, 'h4', 'Recent source IP addresses');
      const addresses = Array.isArray(record.recent_source_ips) ? record.recent_source_ips : [];
      if (addresses.length) {
        renderTable(content, addresses, ['address', 'first_seen', 'last_used', 'request_count']);
      } else if (record.last_success) {
        add(content, 'p', 'Source attribution is unavailable. Successful use was recorded without a trusted source address.', 'sp-security-empty');
      } else {
        add(content, 'p', 'No usage recorded for this credential.', 'sp-security-empty');
      }
    });
  }

  const auditFilters = {
    kind: '', outcome: '', protocol: '', operation: '', reason: '',
    source_state: '', context: '',
  };
  const auditChoices = {
    kind: ['', 'authentication', 'authorization', 'policy', 'credential'],
    outcome: ['', 'denied', 'unavailable', 'success'],
    protocol: ['', 'https', 'mqtt'],
    source_state: ['', 'recorded', 'unavailable', 'suppressed'],
    context: ['', 'recorded', 'legacy'],
    operation: ['', 'hub.api', 'device.desired_firmware.read', 'device.ota_image.read',
      'session.login', 'session.access', 'peer.access', 'regional.api',
      'credential.create', 'credential.rotate', 'policy.evaluate', 'operation.other'],
    reason: ['', 'credential_missing', 'credential_unrecognized', 'credential_rejected',
      'not_authorized', 'policy_unavailable', 'credential_created', 'credential_rotated',
      'credential_revoked'],
  };

  function sourceText(record) {
    if (record.context === 'legacy') return 'Historical';
    if (record.source_state === 'suppressed') return 'Additional sources';
    if (record.source_state === 'unavailable') return 'Unavailable';
    return record.source || 'Unknown';
  }

  function renderAudit(content, section, page = 1, snapshot = null) {
    const current = ++generation;
    content.replaceChildren();
    add(content, 'h3', 'Audit');
    const filters = add(content, 'div', undefined, 'sp-security-filters');
    for (const [name, choices] of Object.entries(auditChoices)) {
      const label = add(filters, 'label', labelFor(name));
      const select = add(label, 'select');
      select.name = name;
      for (const choice of choices) {
        const option = add(select, 'option', choice || 'Any');
        option.value = choice;
      }
      select.value = auditFilters[name] || '';
      select.addEventListener('change', () => {
        auditFilters[name] = select.value;
        renderAudit(content, section, 1, null);
      });
    }
    const query = new URLSearchParams({page: String(page)});
    if (snapshot) query.set('snapshot_id', snapshot);
    for (const [key, value] of Object.entries(auditFilters)) {
      if (value) query.set(key, value);
    }
    request(`/api/v1/security/audit?${query}`).then((data) => {
      if (current !== generation) return;
      noteRefresh();
      const items = Array.isArray(data.items) ? data.items : [];
      if (!items.length) {
        add(content, 'p', 'No entries.', 'sp-security-empty');
      } else {
        const wrap = add(content, 'div', undefined, 'sp-security-wrap');
        const table = add(wrap, 'table');
        const head = add(add(table, 'thead'), 'tr');
        for (const field of ['service_id', 'protocol', 'kind', 'outcome', 'operation', 'reason', 'source', 'count']) {
          add(head, 'th', labelFor(field === 'source' ? 'source' : field));
        }
        add(head, 'th', '');
        const body = add(table, 'tbody');
        for (const record of items) {
          const row = add(body, 'tr');
          if (record.context === 'legacy') row.className = 'sp-security-legacy';
          for (const field of ['service_id', 'protocol', 'kind', 'outcome', 'operation', 'reason']) {
            const text = presentField(record, field);
            const clip = add(add(row, 'td'), 'span', text, 'sp-security-clip');
            clip.title = text;
            paint(clip, field, record[field]);
          }
          const source = sourceText(record);
          const sourceCell = add(add(row, 'td'), 'span', source, 'sp-security-clip');
          sourceCell.title = source;
          paint(sourceCell, 'source_state', record.source_state);
          add(add(row, 'td'), 'span', presentField(record, 'count'), 'sp-security-clip');
          const toggle = add(add(row, 'td'), 'button', 'Details', 'sp-security-action');
          toggle.type = 'button';
          const detail = add(body, 'tr');
          detail.hidden = true;
          const cell = add(detail, 'td');
          cell.colSpan = 9;
          renderMeta(cell, record, [
            'first_seen', 'last_seen', 'mechanism', 'context', 'source_state',
            'principal_id', 'credential_id',
          ]);
          toggle.addEventListener('click', () => {
            detail.hidden = !detail.hidden;
          });
        }
      }
      const pagination = data.pagination || {};
      if (!(pagination.total_pages > 1)) return;
      const pager = add(content, 'div', undefined, 'sp-security-pager');
      if (page > 1) {
        const previous = add(pager, 'button', 'Previous');
        previous.type = 'button';
        previous.addEventListener('click', () => renderAudit(content, section, page - 1, pagination.snapshot_id));
      }
      add(pager, 'span', `Page ${page} of ${pagination.total_pages}`);
      if (page < pagination.total_pages) {
        const next = add(pager, 'button', 'Next');
        next.type = 'button';
        next.addEventListener('click', () => renderAudit(content, section, page + 1, pagination.snapshot_id));
      }
    }).catch(() => {
      if (current === generation) {
        root.replaceChildren();
        add(root, 'p', 'Security information is unavailable.');
      }
    });
  }

  function showSection(content, section, page = 1, snapshot = null) {
    if (section[1] === 'audit') return renderAudit(content, section, page, snapshot);
    const [label, path, fields] = section;
    if (path === 'policies' && participants.length > 1) return renderPolicies(content, fields);
    if (path === 'overview' || path === 'services') {
      const current = ++generation;
      content.replaceChildren();
      const loading = path === 'overview' ? renderOverview(content) : renderServices(content);
      return loading.then(() => {
        if (current === generation) noteRefresh();
      }).catch(() => {
        if (current === generation) add(content, 'p', 'Security information is unavailable.');
      });
    }
    const query = new URLSearchParams({page: String(page)});
    if (snapshot) query.set('snapshot_id', snapshot);
    const endpoint = path === 'overview' || path === 'policy-revision' ? path : `${path}?${query}`;
    return render(content, endpoint, (data) => {
      add(content, 'h3', label);
      if (!Array.isArray(data.items)) {
        renderMeta(content, data, fields);
        return;
      }
      if (data.items.length === 0) {
        add(content, 'p', 'No entries.', 'sp-security-empty');
      } else {
        renderTable(
          content,
          data.items,
          fields,
          path === 'credentials' ? (id) => credentialDetail(content, id) : null,
        );
      }
      renderPager(content, data.pagination, page, (next, snapshotId) => (
        showSection(content, section, next, snapshotId)
      ));
    });
  }

  function renderPager(content, pagination, page, navigate) {
    const totalPages = pagination?.total_pages;
    if (!(totalPages > 1)) return;
    const pager = add(content, 'div', undefined, 'sp-security-pager');
    if (page > 1) {
      const previous = add(pager, 'button', 'Previous');
      previous.type = 'button';
      previous.addEventListener('click', () => navigate(page - 1, pagination.snapshot_id));
    }
    add(pager, 'span', `Page ${page} of ${totalPages}`);
    if (page < totalPages) {
      const next = add(pager, 'button', 'Next');
      next.type = 'button';
      next.addEventListener('click', () => navigate(page + 1, pagination.snapshot_id));
    }
  }

  function participantState(error) {
    const status = error && error.status;
    if (status === 401 || status === 403) return 'unauthorized';
    if (status === 404 || status === 501) return 'unsupported';
    return 'unavailable';
  }

  function servicePath(participant, suffix) {
    const base = typeof participant?.base_path === 'string' ? participant.base_path : '';
    if (!base.startsWith('/api/v1/') || base.includes('://') || base.includes('..') || base.endsWith('/')) return null;
    return `${base}/${suffix}`;
  }

  const DISCOVERY_OVERVIEW = '/api/v1/security/overview';
  let discovered = null;
  let participants = [];
  let participantViews = null;

  function configuredParticipants(data) {
    if (Array.isArray(data?.participants) && data.participants.length) return data.participants;
    return [{service: data?.service_id || 'Service', base_path: '/api/v1/security'}];
  }

  function classifyParticipant(participant, data) {
    const unsupported = data?.contract_version !== 1 || data?.configuration_status === 'unsupported';
    return {participant, state: unsupported ? 'unsupported' : 'ready', data};
  }

  async function ensureParticipants() {
    if (participantViews) return participantViews;
    const views = [];
    for (const participant of participants) {
      const path = servicePath(participant, 'overview');
      if (!path) {
        views.push({participant, state: 'unsupported', data: null});
        continue;
      }
      if (path === DISCOVERY_OVERVIEW) {
        views.push(classifyParticipant(participant, discovered));
        continue;
      }
      try {
        views.push(classifyParticipant(participant, await request(path)));
      } catch (error) {
        views.push({participant, state: participantState(error), data: null});
      }
    }
    participantViews = views;
    return views;
  }

  function participantSection(parent, view) {
    const section = add(parent, 'section', undefined, 'sp-security-participant');
    section.dataset.spParticipant = view.participant.service || 'service';
    section.dataset.spState = view.state;
    return section;
  }

  function participantTitle(view) {
    return view.data?.service_id || view.participant.service || 'Service';
  }

  function stateClass(state) {
    return state === 'unauthorized' || state === 'unsupported' ? 'sp-security-bad' : 'sp-security-warn';
  }

  async function renderPolicies(content, fields) {
    const current = ++generation;
    content.replaceChildren();
    add(content, 'h3', 'Policies');
    const views = await ensureParticipants();
    if (current !== generation) return;
    await Promise.all(views.map(async (view) => {
      const section = participantSection(content, view);
      add(section, 'h4', participantTitle(view));
      if (view.state !== 'ready') {
        add(section, 'p', view.state, stateClass(view.state));
        return;
      }
      const entries = add(section, 'div');
      async function load(page, snapshotId) {
        const query = new URLSearchParams({page: String(page)});
        if (snapshotId) query.set('snapshot_id', snapshotId);
        entries.replaceChildren();
        try {
          const data = await request(servicePath(view.participant, `policies?${query}`));
          if (current !== generation) return;
          section.dataset.spState = 'ready';
          if (data.items.length) renderTable(entries, data.items, fields);
          else add(entries, 'p', 'No entries.', 'sp-security-empty');
          renderPager(entries, data.pagination, page, load);
          noteRefresh();
        } catch (error) {
          if (current !== generation) return;
          const state = participantState(error);
          section.dataset.spState = state;
          add(entries, 'p', state, stateClass(state));
        }
      }
      await load(1);
    }));
  }

  function renderParticipantStatus(section, view) {
    const data = {
      ...view.data,
      sp_security_version: view.data?.sp_security_version ?? null,
      sp_security_revision: view.data?.sp_security_revision ?? null,
      application_revision: view.data?.application_revision ?? null,
    };
    renderSummary(section, data, ['collection_status', 'last_flush', 'principal_count', 'credential_count']);
    const fields = [
      'service_id', 'contract_version', 'configuration_status',
      'sp_security_version', 'sp_security_revision', 'application_revision',
    ];
    if (Object.prototype.hasOwnProperty.call(view.data, 'correlation')) fields.push('correlation');
    renderMeta(section, data, fields);
    if (data.policy_unavailable_since_start > 0) {
      add(section, 'p', `Policy evaluation unavailable: ${data.policy_unavailable_since_start}`, 'sp-security-warn');
    }
    if (data.denial_dropped_since_start > 0 || data.protected_dropped_since_start > 0) {
      add(section, 'p', `Audit loss: ${data.denial_dropped_since_start || 0} denials, ${data.protected_dropped_since_start || 0} protected events`, 'sp-security-warn');
    }
    if (data.future_rejected_since_start > 0) {
      add(section, 'p', `Future authentication times rejected: ${data.future_rejected_since_start}`, 'sp-security-warn');
    }
    if (Object.prototype.hasOwnProperty.call(view.data, 'broker_tracking')) {
      renderMeta(section, data, [
        'broker_tracking', 'broker_instance_id', 'broker_last_beacon_at',
        'broker_dropped_connects', 'broker_unattributed_connects', 'broker_excluded_connects', 'broker_cache',
      ]);
    }
  }

  async function renderOverview(content) {
    add(content, 'h3', 'Overview');
    const views = await ensureParticipants();
    renderMeta(content, {
      domain: discovered?.domain ?? null,
      participant_count: views.length,
      sp_security_web_revision: SP_SECURITY_WEB_REVISION || null,
    }, ['domain', 'participant_count', 'sp_security_web_revision']);
    for (const view of views) {
      const section = participantSection(content, view);
      add(section, 'h4', participantTitle(view));
      if (!view.data) {
        add(section, 'p', view.state, stateClass(view.state));
        continue;
      }
      if (view.state !== 'ready') add(section, 'p', view.state, stateClass(view.state));
      renderParticipantStatus(section, view);
    }
  }

  async function usageFor(view) {
    if (view.usage) return view.usage;
    const path = servicePath(view.participant, 'telemetry?page=1&page_size=20');
    if (!path) {
      view.usage = {state: 'unsupported', items: []};
      return view.usage;
    }
    try {
      const telemetry = await request(path);
      view.usage = {state: 'ready', items: Array.isArray(telemetry.items) ? telemetry.items : []};
    } catch (error) {
      view.usage = {state: participantState(error), items: []};
    }
    return view.usage;
  }

  async function renderServices(content) {
    add(content, 'h3', 'Services');
    add(content, 'p', 'Secret alignment is unverified. Matching credential ids, generations and epochs are not proof that the secrets are the same.', 'sp-security-empty');
    for (const view of await ensureParticipants()) {
      const section = participantSection(content, view);
      add(section, 'h4', participantTitle(view));
      if (view.state !== 'ready' || !view.data) {
        add(section, 'p', view.state, stateClass(view.state));
        continue;
      }
      const stale = view.data.collection_status === 'collector relay unavailable';
      renderSummary(section, {
        participant_state: stale ? 'stale' : 'ready',
        collection_status: view.data.collection_status,
        last_flush: view.data.last_flush,
        policy_unavailable_since_start: view.data.policy_unavailable_since_start,
      }, ['participant_state', 'collection_status', 'last_flush', 'policy_unavailable_since_start']);
      const usage = await usageFor(view);
      if (usage.state !== 'ready') {
        add(section, 'p', `Usage ${usage.state}.`, 'sp-security-warn');
        continue;
      }
      if (!usage.items.length) add(section, 'p', 'No usage recorded for this service.', 'sp-security-empty');
      else renderTable(section, usage.items, [
        'credential_id', 'generation', 'epoch', 'binding_state', 'correlation',
        'last_success', 'source_attribution', 'last_observed_source_ip',
      ]);
    }
  }

  async function open() {
    clear();
    ensureStyles();
    root.classList?.add('sp-security');
    const heading = add(root, 'div', undefined, 'sp-security-heading');
    add(heading, 'h2', 'Security & Access');
    updated = add(heading, 'time');
    updated.hidden = true;
    try {
      discovered = await request(DISCOVERY_OVERVIEW);
    } catch {
      root.replaceChildren();
      add(root, 'p', 'Security information is unavailable.');
      return;
    }
    participants = configuredParticipants(discovered);
    const visibleSections = participants.length > 1
      ? [sections[0], ['Services', 'services', []], ...sections.slice(1)]
      : sections;
    const nav = add(root, 'nav', undefined, 'sp-security-tabs');
    nav.setAttribute('role', 'tablist');
    nav.setAttribute('aria-label', 'Security & Access');
    const content = add(root, 'div', undefined, 'sp-security-panel');
    content.setAttribute('role', 'tabpanel');
    const tabs = [];
    for (const section of visibleSections) {
      const button = add(nav, 'button', section[0]);
      button.type = 'button';
      button.setAttribute('role', 'tab');
      button.setAttribute('aria-selected', 'false');
      button.tabIndex = -1;
      button.addEventListener('click', () => selectTab(button, section));
      button.addEventListener('keydown', (event) => {
        const index = tabs.indexOf(button);
        let next = index;
        if (event.key === 'ArrowRight') next = (index + 1) % tabs.length;
        else if (event.key === 'ArrowLeft') next = (index - 1 + tabs.length) % tabs.length;
        else if (event.key === 'Home') next = 0;
        else if (event.key === 'End') next = tabs.length - 1;
        else return;
        event.preventDefault();
        tabs[next].focus();
        tabs[next].click();
      });
      tabs.push(button);
    }
    function selectTab(button, section) {
      for (const tab of tabs) {
        const selected = tab === button;
        tab.setAttribute('aria-selected', String(selected));
        tab.tabIndex = selected ? 0 : -1;
      }
      return showSection(content, section);
    }
    tabs[0].tabIndex = 0;
    await selectTab(tabs[0], visibleSections[0]);
  }

  return {clear, open};
}

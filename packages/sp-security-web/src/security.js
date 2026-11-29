// Sensor Platform Security view integration.
export function createSecurityView({root, request}) {
  let generation = 0;
  const sections = [
    ['Overview', 'overview', ['collection_status', 'last_flush', 'credential_count', 'principal_count']],
    ['Principals', 'principals', ['label', 'kind', 'status']],
    ['Credentials', 'credentials', ['purpose', 'method', 'direction', 'status', 'tracking']],
    ['Roles', 'roles', ['id', 'description']],
    ['Role bindings', 'role-bindings', ['principal_id', 'role_id']],
    ['Access conditions', 'access-conditions', ['action', 'predicate', 'enforcement']],
    ['Active policy source', 'policy-revision', ['policy_description_status', 'active_policy_revision', 'described_policy_revision']],
    ['Policies', 'policies', ['layer', 'action', 'predicate', 'enforcement', 'revision']],
    ['Audit', 'audit', ['occurred_at', 'kind', 'outcome', 'count']],
  ];

  function clear() {
    generation += 1;
    root.replaceChildren();
  }

  function add(parent, tag, value) {
    const element = parent.ownerDocument.createElement(tag);
    if (value !== undefined) element.textContent = value;
    parent.append(element);
    return element;
  }

  function showFields(parent, record, fields) {
    const list = add(parent, 'dl');
    for (const field of fields) {
      add(list, 'dt', field.replaceAll('_', ' '));
      add(list, 'dd', record[field] ?? 'Unknown');
    }
  }

  async function render(content, path, show) {
    const current = ++generation;
    content.replaceChildren();
    try {
      const data = await request(`/api/v1/security/${path}`);
      if (current === generation) show(data);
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
      showFields(content, record, [
        'purpose', 'method', 'direction', 'status', 'created_at', 'created_by',
        'rotated_at', 'expires_at', 'rotation_due_at', 'last_success', 'tracking', 'usage_state',
      ]);
      add(content, 'h4', 'Recent source IP addresses');
      if (!record.recent_source_ips.length) {
        add(content, 'p', 'No trusted source addresses recorded.');
      }
      for (const address of record.recent_source_ips) {
        showFields(content, address, ['address', 'first_seen', 'last_used', 'request_count']);
      }
    });
  }

  function showSection(content, section, page = 1, snapshot = null) {
    const [label, path, fields] = section;
    const query = new URLSearchParams({page: String(page)});
    if (snapshot) query.set('snapshot_id', snapshot);
    const endpoint = path === 'overview' ? path : `${path}?${query}`;
    return render(content, endpoint, (data) => {
      add(content, 'h3', label);
      if (!Array.isArray(data.items)) {
        showFields(content, data, fields);
        return;
      }
      if (data.items.length === 0) add(content, 'p', 'No entries.');
      for (const record of data.items) {
        const row = add(content, 'section');
        showFields(row, record, fields);
        if (path === 'credentials') {
          const button = add(row, 'button', 'View credential');
          button.type = 'button';
          button.addEventListener('click', () => credentialDetail(content, record.id));
        }
      }
      const {total_pages, snapshot_id} = data.pagination;
      if (page > 1) {
        const previous = add(content, 'button', 'Previous');
        previous.type = 'button';
        previous.addEventListener('click', () => showSection(content, section, page - 1, snapshot_id));
      }
      if (page < total_pages) {
        const next = add(content, 'button', 'Next');
        next.type = 'button';
        next.addEventListener('click', () => showSection(content, section, page + 1, snapshot_id));
      }
    });
  }

  async function open() {
    clear();
    add(root, 'h2', 'Security & Access');
    const nav = add(root, 'nav');
    nav.setAttribute('aria-label', 'Security & Access');
    const content = add(root, 'section');
    for (const section of sections) {
      const button = add(nav, 'button', section[0]);
      button.type = 'button';
      button.addEventListener('click', () => showSection(content, section));
    }
    await showSection(content, sections[0]);
  }

  return {clear, open};
}

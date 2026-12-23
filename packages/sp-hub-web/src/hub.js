const CONTENT = `
  <div class="toolbar">
    <div>
      <div class="refresh-heading"><h2>Hub overview</h2><time id="hub-updated" hidden></time></div>
      <p id="hub-refresh-status" class="notice" aria-live="polite">Loading Hub status…</p>
    </div>
    <button id="refresh-hub" class="secondary" type="button">Refresh</button>
  </div>
  <div class="sp-hub-subtabs" role="tablist" aria-label="Hub">
    <button id="hub-subtab-overview" type="button" role="tab" aria-selected="true" aria-controls="hub-overview-panel">Overview</button>
    <button id="hub-subtab-integration" type="button" role="tab" aria-selected="false" aria-controls="hub-integration-panel">Integration</button>
  </div>
  <div class="sp-hub-identity" aria-live="polite">
    <article class="sp-hub-identity-card"><span>Mode</span><strong id="hub-mode">Loading…</strong></article>
    <article class="sp-hub-identity-card"><span>Hub ID</span><strong id="hub-id">—</strong></article>
  </div>
  <section id="hub-overview-panel" class="sp-hub-panel" role="tabpanel" aria-labelledby="hub-subtab-overview">
    <h3>Device call-home addresses</h3>
    <div id="hub-addresses" class="sp-hub-call-home" aria-live="polite"></div>
  </section>
  <section id="hub-integration-panel" class="sp-hub-panel" role="tabpanel" aria-labelledby="hub-subtab-integration" hidden>
    <div id="hub-integration-content"></div>
  </section>
`;

function add(parent, tag, text, className) {
  const node = parent.ownerDocument.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  parent.append(node);
  return node;
}

export function createHubView({root, request, formatTime, getIdentity, renderOverview, onHubStatus, onHubStatusError}) {
  if (!root || typeof request !== 'function') {
    throw new TypeError('Hub Web requires a root element and authenticated request function.');
  }
  root.innerHTML = CONTENT;

  const statusLine = root.querySelector('#hub-refresh-status');
  const updated = root.querySelector('#hub-updated');
  const mode = root.querySelector('#hub-mode');
  const hubId = root.querySelector('#hub-id');
  const identityLabels = [...root.querySelectorAll('.sp-hub-identity-card span')];
  const identity = root.querySelector('.sp-hub-identity');
  const addressList = root.querySelector('#hub-addresses');
  const overviewHeading = root.querySelector('#hub-overview-panel h3');
  const integrationContent = root.querySelector('#hub-integration-content');
  const tabs = [...root.querySelectorAll('[role="tab"]')];

  function selectTab(name, focus = false) {
    const selected = name === 'integration' ? 'integration' : 'overview';
    for (const [tabName, panelName] of [['overview', 'overview'], ['integration', 'integration']]) {
      const active = selected === tabName;
      const button = root.querySelector(`#hub-subtab-${tabName}`);
      button.setAttribute('aria-selected', String(active));
      button.tabIndex = active ? 0 : -1;
      root.querySelector(`#hub-${panelName}-panel`).hidden = !active;
      identity.hidden = selected !== 'overview';
      if (active && focus) button.focus();
    }
  }

  tabs.forEach((button, index) => {
    button.addEventListener('click', () => selectTab(button.id.endsWith('integration') ? 'integration' : 'overview'));
    button.addEventListener('keydown', (event) => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 :
        (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
      selectTab(next === 1 ? 'integration' : 'overview', true);
    });
  });

  function callHomeGroup(title, httpsUrl, mqtt) {
    const group = add(addressList, 'div', undefined, 'sp-hub-call-home-route');
    add(group, 'strong', title);
    const meta = add(group, 'dl', undefined, 'meta');
    add(meta, 'dt', 'HTTPS');
    add(meta, 'dd', httpsUrl || 'Not configured');
    add(meta, 'dt', 'MQTT');
    add(meta, 'dd', mqtt?.host ? `${mqtt.host}:${mqtt.port}` : 'Not configured');
  }

  function render(status) {
    const addresses = status.addresses || {};
    const identity = getIdentity?.(status) || [
      {label: 'Mode', value: status.mode || 'Unknown'},
      {label: 'Hub ID', value: status.hub_id || 'Not set'},
    ];
    for (const [index, item] of identity.entries()) {
      if (identityLabels[index]) identityLabels[index].textContent = item.label;
      if (index === 0) mode.textContent = item.value;
      if (index === 1) hubId.textContent = item.value;
    }
    if (renderOverview) {
      renderOverview({status, heading: overviewHeading, content: addressList});
    } else {
      addressList.replaceChildren();
      callHomeGroup('Local:', addresses.local_hub_url, addresses.local_mqtt);
      callHomeGroup('External:', addresses.external_hub_url, addresses.external_mqtt);
    }
    updated.dateTime = new Date().toISOString();
    updated.textContent = `– Updated ${formatTime ? formatTime(new Date()) : 'now'}`;
    updated.hidden = false;
    statusLine.textContent = '';
    statusLine.className = 'notice';
    onHubStatus?.(status, integrationContent);
  }

  async function refresh() {
    statusLine.textContent = 'Loading Hub status…';
    statusLine.className = 'notice';
    try {
      render(await request('/api/v1/hub/status'));
    } catch (error) {
      mode.textContent = 'Unavailable';
      hubId.textContent = '—';
      addressList.replaceChildren();
      statusLine.textContent = 'Could not load Hub status.';
      statusLine.className = 'notice error';
      onHubStatusError?.(error);
    }
  }

  root.querySelector('#refresh-hub').addEventListener('click', refresh);
  selectTab('overview');
  return {refresh, selectTab};
}

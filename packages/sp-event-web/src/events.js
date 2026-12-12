/**
 * Shared Event list and Details.
 * The host formats time, renders product analysis, and opens Observation references.
 */
(function (global) {
  function createSPEventTab({
    root, requestEvents, formatTime, renderAnalysis, onOpenMember, onSelect,
  }) {
    const state = {
      autoRefresh: true,
      page: 1,
      snapshotId: null,
      pagination: null,
      events: [],
      selectedId: null,
      requestId: 0,
      filters: { state: '', deviceId: '', observationId: '' },
    };

    function el(tag, text, className) {
      const node = document.createElement(tag);
      if (className) node.className = className;
      if (text != null) node.textContent = text;
      return node;
    }

    root.innerHTML = `
      <div class="refresh-heading"><h2>Events &amp; Tracks</h2><time id="event-updated" hidden></time></div>
      <div class="event-subtabs" role="tablist" aria-label="Events and Tracks">
        <button id="event-subtab-events" class="secondary" type="button" role="tab" aria-selected="true" aria-controls="event-panel">Events</button>
      </div>
      <div id="event-panel" role="tabpanel" aria-labelledby="event-subtab-events">
        <div class="toolbar">
          <div>
            <p id="event-refresh-status" class="notice" aria-live="polite"></p>
          </div>
          <div class="toolbar-actions">
            <label for="event-auto-refresh"><input id="event-auto-refresh" type="checkbox" checked> Auto-refresh</label>
            <button id="refresh-events" class="secondary" type="button">Refresh</button>
          </div>
        </div>
        <div class="overview-grid obs-stats" aria-live="polite">
          <article class="overview-card"><span>Events</span><strong id="event-total">—</strong></article>
          <article class="overview-card"><span>Candidates</span><strong id="event-candidates">—</strong></article>
          <article class="overview-card"><span>Promoted</span><strong id="event-promoted">—</strong></article>
          <article class="overview-card"><span>Latest update</span><strong id="event-latest">—</strong></article>
        </div>
        <div id="event-filters" aria-label="Filter events">
          <label>State
            <select id="event-filter-state">
              <option value="">Any</option>
              <option value="candidate">Candidate</option>
              <option value="promoted">Promoted</option>
            </select>
          </label>
          <label>Device ID <input id="event-filter-device" type="text" spellcheck="false" autocomplete="off"></label>
          <label>Observation ID <input id="event-filter-observation" type="text" spellcheck="false" autocomplete="off"></label>
          <button id="event-filter-apply" class="secondary" type="button">Apply</button>
          <button id="event-filter-clear" class="secondary" type="button">Clear filters</button>
        </div>
        <p id="event-filter-status" class="notice" aria-live="polite"></p>
        <div id="event-list" class="observation-list" aria-live="polite"><p class="notice">Loading events…</p></div>
        <div class="event-pager">
          <button id="event-prev" class="secondary" type="button" hidden>Previous</button>
          <span id="event-page"></span>
          <button id="event-next" class="secondary" type="button" hidden>Next</button>
        </div>
        <section>
          <h3>Event details</h3>
          <div id="event-details"><p class="notice">Select an Event.</p></div>
        </section>
      </div>`;

    function setStatus(message, isError) {
      const node = document.getElementById('event-refresh-status');
      node.textContent = message || '';
      node.className = isError ? 'notice error' : 'notice';
    }

    function query(extra) {
      const params = new URLSearchParams();
      params.set('page', String(extra.page || state.page));
      params.set('page_size', '200');
      params.set('order', 'newest');
      if (state.snapshotId && extra.page && extra.page !== 1) {
        params.set('snapshot_id', String(state.snapshotId));
      }
      if (extra.state) params.set('state', extra.state);
      if (extra.deviceId) params.set('device_id', extra.deviceId);
      if (extra.observationId) params.set('observation_id', extra.observationId);
      return params.toString();
    }

    function memberLabel(event) {
      const devices = [...new Set((event.members || []).map((member) => member.device_id))];
      return devices.join(', ') || '—';
    }

    function renderList() {
      const list = document.getElementById('event-list');
      list.replaceChildren();
      if (!state.events.length) {
        list.append(el('p', state.filters.state || state.filters.deviceId || state.filters.observationId
          ? 'No events match the current filters.'
          : 'No events have been published yet.', 'notice'));
        return;
      }
      const table = el('table', undefined, 'observation-table');
      table.setAttribute('aria-label', 'Events');
      const header = table.createTHead().insertRow();
      for (const label of ['Updated', 'State', 'Devices', 'Observations', 'Position']) {
        const cell = el('th', label);
        cell.scope = 'col';
        header.append(cell);
      }
      const body = table.createTBody();
      for (const event of state.events) {
        const row = body.insertRow();
        const open = el('button', formatTime(event.updated_at), 'timeline-entry');
        open.type = 'button';
        open.setAttribute('aria-pressed', String(event.event_id === state.selectedId));
        open.addEventListener('click', () => {
          state.selectedId = event.event_id;
          state.autoRefresh = false;
          document.getElementById('event-auto-refresh').checked = false;
          if (typeof onSelect === 'function') onSelect(state.selectedId);
          renderList();
          renderDetails();
        });
        row.insertCell().append(open);
        row.insertCell().textContent = event.state;
        row.insertCell().textContent = memberLabel(event);
        row.insertCell().textContent = String((event.members || []).length);
        const position = eventPosition(event);
        row.insertCell().textContent = position || '—';
      }
      list.append(table);
    }

    function eventPosition(event) {
      const localization = event.analysis && event.analysis.localization;
      if (!localization || localization.position_withheld) return '';
      if (typeof localization.latitude !== 'number' || typeof localization.longitude !== 'number') return '';
      return `${localization.latitude.toFixed(5)}, ${localization.longitude.toFixed(5)}`;
    }

    function renderDetails() {
      const panel = document.getElementById('event-details');
      const event = state.events.find((item) => item.event_id === state.selectedId);
      panel.replaceChildren();
      if (!event) {
        panel.append(el('p', 'Select an Event.', 'notice'));
        return;
      }
      const facts = el('dl', undefined, 'event-facts');
      const add = (term, value) => {
        facts.append(el('dt', term));
        facts.append(el('dd', value));
      };
      add('Event', event.event_id);
      add('State', event.state);
      add('Interval', `${formatTime(event.interval_start_utc)} – ${formatTime(event.interval_end_utc)}`);
      add('Updated', formatTime(event.updated_at));
      if (event.promoted_at) add('Promoted', formatTime(event.promoted_at));
      if (typeof renderAnalysis !== 'function'
          && Array.isArray(event.weather_record_ids) && event.weather_record_ids.length) {
        add('Weather', event.weather_record_ids.join(', '));
      }
      panel.append(facts);
      const members = el('ul');
      for (const member of event.members || []) {
        const item = el('li');
        const button = el('button', `${member.device_id} · ${member.observation_id}`, 'secondary');
        button.type = 'button';
        button.addEventListener('click', () => {
          if (typeof onOpenMember === 'function') onOpenMember(member.device_id, member.observation_id);
        });
        item.append(button);
        members.append(item);
      }
      panel.append(el('h4', 'Observation members'));
      panel.append(members);
      const analysis = el('div');
      if (typeof renderAnalysis === 'function') renderAnalysis(event, analysis);
      panel.append(analysis);
    }

    function renderPager() {
      const pagination = state.pagination || {};
      const page = pagination.page || 1;
      const pages = pagination.total_pages || 0;
      document.getElementById('event-page').textContent = pages
        ? `Page ${page} of ${pages}` : '';
      document.getElementById('event-prev').hidden = page <= 1;
      document.getElementById('event-next').hidden = !pages || page >= pages;
    }

    async function loadCounts() {
      const filters = {
        page: 1,
        deviceId: state.filters.deviceId,
        observationId: state.filters.observationId,
      };
      const [all, candidates, promoted] = await Promise.all([
        requestEvents(query({ ...filters, state: state.filters.state })),
        requestEvents(query({ ...filters, state: 'candidate' })),
        requestEvents(query({ ...filters, state: 'promoted' })),
      ]);
      const total = state.filters.state === 'candidate'
        ? candidates.pagination.total_count
        : state.filters.state === 'promoted'
          ? promoted.pagination.total_count
          : all.pagination.total_count;
      document.getElementById('event-total').textContent = String(total);
      document.getElementById('event-candidates').textContent = String(
        state.filters.state === 'promoted' ? 0 : candidates.pagination.total_count,
      );
      document.getElementById('event-promoted').textContent = String(
        state.filters.state === 'candidate' ? 0 : promoted.pagination.total_count,
      );
    }

    async function refresh(options = {}) {
      if (!options.force && !state.autoRefresh) return;
      const requestId = ++state.requestId;
      setStatus(options.force ? 'Loading events…' : '');
      try {
        if (options.force || state.page === 1) {
          if (options.resetPage) state.page = 1;
        }
        const body = await requestEvents(query({
          page: state.page,
          state: state.filters.state,
          deviceId: state.filters.deviceId,
          observationId: state.filters.observationId,
        }));
        if (requestId !== state.requestId) return;
        state.events = Array.isArray(body.events) ? body.events : [];
        state.pagination = body.pagination || null;
        state.snapshotId = state.page === 1 ? body.pagination && body.pagination.snapshot_id : state.snapshotId;
        if (state.selectedId && !state.events.some((event) => event.event_id === state.selectedId)) {
          state.selectedId = null;
        }
        const latest = state.events[0];
        document.getElementById('event-latest').textContent = latest
          ? formatTime(latest.updated_at) : '—';
        const updated = document.getElementById('event-updated');
        const now = new Date();
        updated.dateTime = now.toISOString();
        updated.textContent = `– Updated ${formatTime(now)}`;
        updated.hidden = false;
        await loadCounts();
        if (requestId !== state.requestId) return;
        const filterBits = [
          state.filters.state && `state ${state.filters.state}`,
          state.filters.deviceId && `device ${state.filters.deviceId}`,
          state.filters.observationId && `observation ${state.filters.observationId}`,
        ].filter(Boolean);
        document.getElementById('event-filter-status').textContent = filterBits.length
          ? `Filters: ${filterBits.join('; ')}.` : '';
        renderList();
        renderDetails();
        renderPager();
        setStatus(state.autoRefresh ? '' : 'Auto-refresh off.');
      } catch (_error) {
        if (requestId !== state.requestId) return;
        document.getElementById('event-list').replaceChildren(
          el('p', 'Events are unavailable.', 'notice error'),
        );
        setStatus('Events are unavailable.', true);
      }
    }

    document.getElementById('refresh-events').addEventListener('click', () => {
      state.autoRefresh = false;
      document.getElementById('event-auto-refresh').checked = false;
      refresh({ force: true });
    });
    document.getElementById('event-auto-refresh').addEventListener('change', (event) => {
      state.autoRefresh = event.target.checked;
      if (state.autoRefresh) refresh({ force: true, resetPage: false });
      else setStatus('Auto-refresh off.');
    });
    document.getElementById('event-filter-apply').addEventListener('click', () => {
      state.filters = {
        state: document.getElementById('event-filter-state').value,
        deviceId: document.getElementById('event-filter-device').value.trim(),
        observationId: document.getElementById('event-filter-observation').value.trim(),
      };
      state.page = 1;
      state.snapshotId = null;
      state.autoRefresh = false;
      document.getElementById('event-auto-refresh').checked = false;
      refresh({ force: true });
    });
    document.getElementById('event-filter-clear').addEventListener('click', () => {
      state.filters = { state: '', deviceId: '', observationId: '' };
      document.getElementById('event-filter-state').value = '';
      document.getElementById('event-filter-device').value = '';
      document.getElementById('event-filter-observation').value = '';
      state.page = 1;
      state.snapshotId = null;
      refresh({ force: true });
    });
    document.getElementById('event-prev').addEventListener('click', () => {
      if (state.page > 1) {
        state.page -= 1;
        refresh({ force: true });
      }
    });
    document.getElementById('event-next').addEventListener('click', () => {
      const pages = state.pagination && state.pagination.total_pages;
      if (pages && state.page < pages) {
        state.page += 1;
        refresh({ force: true });
      }
    });

    return {
      refresh,
      select() {
        document.getElementById('event-auto-refresh').checked = state.autoRefresh;
        refresh({ force: state.autoRefresh || !state.pagination });
      },
      focus(eventId) {
        state.selectedId = eventId || null;
        state.page = 1;
        if (typeof onSelect === 'function') onSelect(state.selectedId || '');
        refresh({ force: true });
      },
      getSelected() {
        return state.selectedId || '';
      },
      start() {
        state.autoRefresh = true;
        const box = document.getElementById('event-auto-refresh');
        if (box) box.checked = true;
      },
      clear() {
        state.requestId += 1;
        state.events = [];
        state.pagination = null;
      },
    };
  }

  function projectSPEvent(event) {
    const localization = event && event.analysis && event.analysis.localization;
    const positioned = localization
      && localization.position_withheld !== true
      && typeof localization.latitude === 'number'
      && typeof localization.longitude === 'number';
    return {
      eventId: event.event_id,
      state: event.state,
      members: (event.members || []).map((member) => ({
        deviceId: member.device_id,
        observationId: member.observation_id,
      })),
      position: positioned
        ? { latitude: localization.latitude, longitude: localization.longitude }
        : null,
    };
  }

  global.createSPEventTab = createSPEventTab;
  global.projectSPEvent = projectSPEvent;
})(typeof window !== 'undefined' ? window : globalThis);

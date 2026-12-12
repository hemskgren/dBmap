/** Shared Observation tab. Report-specific rendering is supplied by the host. */
(function (global) {
  function createSPObservationTab({
    root, requestCount, requestReports, requestSnapshot, observationIdentity,
    observationContext, observationSamples, observationAssessmentLabel,
    renderObservationTime, renderAssessment, formatSeen, formatSlotLabel,
    earlierIntervalLabel = "Earlier event interval",
    summarizeObservationLifecycles, observationLifecycleDurationCell, formatObservationDurationMs,
  }) {
      root.innerHTML = `          <div class="refresh-heading"><h2>Observations</h2><time id="observation-updated" hidden></time></div>
          <div class="observation-subtabs" role="tablist" aria-label="Observations">
            <button id="observation-subtab-reports" class="secondary" type="button" role="tab" aria-selected="true" aria-controls="observation-panel">Observations</button>
            <button id="observation-subtab-statistics" class="secondary" type="button" role="tab" aria-selected="false" aria-controls="observation-statistics-panel" tabindex="-1">Statistics</button>
          </div>
          <div id="observation-panel" role="tabpanel" aria-labelledby="observation-subtab-reports">
          <div class="toolbar">
            <div><p id="observation-refresh-status" class="notice" aria-live="polite"></p></div>
            <div class="toolbar-actions">
              <label for="observation-auto-refresh">
                <input id="observation-auto-refresh" type="checkbox" checked>
                Auto-refresh
              </label>
              <button id="refresh-observations" class="secondary" type="button">Refresh</button>
            </div>
          </div>
          <div class="overview-grid obs-stats" aria-live="polite">
            <article class="overview-card"><span>Unique observations</span><strong id="hub-observation-unique-total">—</strong></article>
            <article class="overview-card"><span>Observation reports</span><strong id="hub-observation-db-total">—</strong></article>
            <article class="overview-card"><span>Loaded reports</span><strong id="hub-observation-count">—</strong></article>
            <article class="overview-card"><span>Latest</span><strong id="latest-observation-card">—</strong></article>
          </div>
          <section>
            <h3>Observation timeline</h3>
            <p class="notice">Initially shows the newest 200 reports. Load older reports as needed, or search retained history by reception time (UTC). Node, Observation ID and emission filters apply to loaded reports. Click a timeline slot to highlight its reports and pause Auto-refresh.</p>
            <div id="observation-filters" aria-label="Filter observation reports">
              <label class="observation-node-filter" for="observation-filter-node">Node ID
                <select id="observation-filter-node" multiple size="4"></select>
              </label>
              <div class="observation-id-filter">
                <form id="observation-id-form">
                  <label for="observation-id-input">Add Observation UUID</label>
                  <div class="obs-filter-actions">
                    <input id="observation-id-input" type="text" spellcheck="false"
                      autocomplete="off" aria-describedby="observation-id-error">
                    <button class="secondary" type="submit">Add</button>
                  </div>
                  <span id="observation-id-error" class="error" role="status"></span>
                </form>
                <label for="observation-filter-observation">Observation IDs</label>
                <select id="observation-filter-observation" multiple size="4"></select>
              </div>
              <div class="observation-period-filter">
                <form id="observation-date-form">
                  <div class="observation-time-bound">
                    <label>Start date <input id="observation-date-start" type="date"></label>
                    <label>Start UTC <input id="observation-clock-start" class="observation-clock"
                      type="text" value="00:00" placeholder="HH:MM" aria-label="Start time (UTC, 24-hour HH:MM)"
                      pattern="([01][0-9]|2[0-3]):[0-5][0-9]" required></label>
                  </div>
                  <div class="observation-time-bound">
                    <label>End date <input id="observation-date-end" type="date"></label>
                    <label>End UTC <input id="observation-clock-end" class="observation-clock"
                      type="text" value="23:59" placeholder="HH:MM" aria-label="End time (UTC, 24-hour HH:MM)"
                      pattern="([01][0-9]|2[0-3]):[0-5][0-9]" required></label>
                  </div>
                  <button class="secondary" type="submit">Apply</button>
                </form>
                <div class="obs-filter-actions observation-period-actions">
                  <fieldset class="observation-emissions">
                    <legend>Emission</legend>
                    <label><input type="checkbox" value="start" checked> Start</label>
                    <label><input type="checkbox" value="periodic" checked> Periodic</label>
                    <label><input type="checkbox" value="end" checked> End</label>
                    <label><input type="checkbox" value="complete" checked> Complete</label>
                  </fieldset>
                  <button id="observation-filter-clear" class="secondary" type="button">Clear filters</button>
                </div>
              </div>
            </div>
            <p id="observation-filter-status" class="notice" aria-live="polite"></p>
            <div id="observation-chart" class="obs-slot-chart" aria-live="polite"></div>
            <span id="observation-copy-status" role="status"></span>
            <div id="observation-list" class="observation-list" aria-live="polite"><p class="notice">Loading observations…</p></div>
            <button id="load-older-observations" class="secondary" type="button" hidden>Load older reports</button>
          </section>
          <section>
            <details id="latest-observation-details">
              <summary id="latest-observation-summary">Latest observation report JSON</summary>
              <div id="observation-assessment-history" hidden></div>
              <pre id="latest-observation-json">Loading latest observation report…</pre>
            </details>
          </section>
          </div>
          <div id="observation-statistics-panel" role="tabpanel" aria-labelledby="observation-subtab-statistics" hidden>
            <div class="obs-stats-body">
              <p class="notice">Complete retained Observation history under a frozen snapshot. Loads only when you open Statistics (can be slow on large history).</p>
              <div class="obs-stats-actions">
                <button id="refresh-observation-stats" class="secondary" type="button">Refresh statistics</button>
              </div>
              <p id="observation-stats-status" class="notice" aria-live="polite">Open Statistics to load complete retained-history statistics.</p>
              <div id="observation-stats-table-wrap" class="table-wrap"></div>
              <p id="observation-stats-legend" class="notice" hidden>
                Unique = distinct (node_id, observation_id); Completed = retained END or COMPLETE; Open = no retained END/COMPLETE (may be uncertain after prune); durations from END/COMPLETE episode_duration_ms.
              </p>
              <ul id="observation-stats-notes" aria-live="polite"></ul>
            </div>
          </div>
        `;
      const document = root.ownerDocument;
      function el(tag, text, className) {
        const node = document.createElement(tag);
        if (text !== undefined) node.textContent = text;
        if (className) node.className = className;
        return node;
      }

      function markUpdated(key) {
        const time = document.getElementById(`${key}-updated`);
        const now = new Date();
        time.dateTime = now.toISOString();
        time.textContent = `– Updated ${formatSeen(now)}`;
        time.hidden = false;
      }

      function observationIdValue(observation) {
        const identity = observationIdentity(observation);
        const value = identity?.observation_id;
        return typeof value === 'string' && value ? value : null;
      }

      function observationNodeId(observation) {
        const identity = observationIdentity(observation);
        const value = identity?.node_id;
        return typeof value === 'string' && value ? value : null;
      }

      function observationReportKey(observation) {
        const identity = observationIdentity(observation);
        if (!identity) return null;
        const nodeId = identity.node_id;
        const sequence = identity.sequence_number;
        if (typeof nodeId !== 'string' || !nodeId) return null;
        if (typeof sequence !== 'number' || !Number.isFinite(sequence)) return null;
        return `${nodeId}:${sequence}`;
      }

      function countUniqueObservationIds(observations) {
        const ids = new Set();
        for (const observation of observations) {
          const id = observationIdValue(observation);
          if (id) ids.add(id);
        }
        return ids.size;
      }

      function selectedMultiValues(select) {
        return [...select.selectedOptions].map((option) => option.value).filter(Boolean);
      }

      function syncMultiSelect(select, choices, selected) {
        const scrollTop = select.scrollTop;
        select.replaceChildren();
        for (const { value, label, group } of choices) {
          const option = el('option', label);
          option.value = value;
          option.selected = selected.has(value);
          if (group) {
            let parent = [...select.children].find((child) => child.label === group);
            if (!parent) {
              parent = el('optgroup');
              parent.label = group;
              select.append(parent);
            }
            parent.append(option);
          } else {
            select.append(option);
          }
        }
        for (const value of selected) {
          if (choices.some((choice) => choice.value === value)) continue;
          const option = el('option', `${value} (outside loaded reports)`);
          option.value = value;
          option.selected = true;
          select.append(option);
        }
        select.scrollTop = scrollTop;
      }

      function observationEventMs(observation) {
        const start = Date.parse(observationContext(observation)?.event_time_utc || '');
        return Number.isFinite(start) ? start : null;
      }

      function chooseObservationSlotMs(spanMs) {
        /* Adaptive buckets from the span of the loaded reports. */
        if (spanMs <= 2 * 60 * 1000) return 5 * 1000;
        if (spanMs <= 10 * 60 * 1000) return 15 * 1000;
        if (spanMs <= 20 * 60 * 1000) return 20 * 1000;
        if (spanMs <= 60 * 60 * 1000) return 60 * 1000;
        if (spanMs <= 3 * 60 * 60 * 1000) return 5 * 60 * 1000;
        if (spanMs <= 12 * 60 * 60 * 1000) return 15 * 60 * 1000;
        const hourMs = 60 * 60 * 1000;
        return Math.max(1, Math.ceil(spanMs / (96 * hourMs))) * hourMs;
      }

      function formatSlotDuration(slotMs) {
        if (slotMs < 1000) return `${slotMs} ms`;
        if (slotMs < 60 * 1000) return `${Math.round(slotMs / 1000)} s`;
        if (slotMs < 60 * 60 * 1000) return `${Math.round(slotMs / 60000)} min`;
        return `${Math.round(slotMs / 3600000)} h`;
      }

      function buildObservationSlots(observations) {
        const timed = observations
          .map((observation) => ({ observation, at: observationEventMs(observation) }))
          .filter((item) => item.at != null)
          .sort((a, b) => a.at - b.at);
        if (!timed.length) return { slots: [], slotMs: 0, rangeStart: 0, rangeEnd: 0 };

        const samples = timed.flatMap(({ observation, at }) => observationSamples(observation, at));
        const rangeStart = samples.reduce((start, sample) => Math.min(start, sample.start), timed[0].at);
        const rangeEnd = timed[timed.length - 1].at;
        const spanMs = Math.max(1000, rangeEnd - rangeStart);
        const slotMs = chooseObservationSlotMs(spanMs);
        const axisStart = Math.floor(rangeStart / slotMs) * slotMs;
        const axisEnd = Math.floor(rangeEnd / slotMs) * slotMs + slotMs;
        const slotCount = Math.max(1, Math.round((axisEnd - axisStart) / slotMs));
        const slots = Array.from({ length: slotCount }, (_, index) => {
          const start = axisStart + index * slotMs;
          return { index, start, end: start + slotMs, items: [] };
        });
        for (const item of timed) {
          let idx = Math.floor((item.at - axisStart) / slotMs);
          if (idx < 0) idx = 0;
          if (idx >= slots.length) idx = slots.length - 1;
          slots[idx].items.push(item.observation);
        }
        return { slots, slotMs, rangeStart: axisStart, rangeEnd: axisEnd, samples };
      }

      function renderObservationSlotChart(chart, slots, slotMs, samples, onSlotSelect) {
        chart.replaceChildren();
        if (!slots.length) {
          chart.append(el('p', 'No timed observations to chart.', 'notice'));
          return;
        }
        const maxCount = Math.max(1, ...slots.map((slot) => slot.items.length));
        const filled = slots.filter((slot) => slot.items.length > 0).length;
        const meta = el('p', '', 'obs-slot-meta');
        meta.textContent = `Slot size ${formatSlotDuration(slotMs)} · ${filled} occupied of ${slots.length} · height = observation report count`;
        chart.append(meta);

        const plot = document.createElement('div');
        plot.className = 'obs-slot-plot';
        plot.setAttribute('role', 'list');

        for (const slot of slots) {
          const count = slot.items.length;
          const bar = document.createElement('button');
          bar.type = 'button';
          bar.className = count ? 'obs-slot-bar' : 'obs-slot-bar is-empty';
          bar.dataset.slotIndex = String(slot.index);
          bar.setAttribute('aria-pressed', 'false');
          const heightPx = count ? Math.max(8, Math.round((count / maxCount) * 112)) : 3;
          bar.style.height = `${heightPx}px`;
          bar.title = `${formatSeen(new Date(slot.start))} – ${formatSeen(new Date(slot.end))}\n${count} report${count === 1 ? '' : 's'}`;
          if (count >= 2 && heightPx >= 18) bar.textContent = String(count);
          if (!count) {
            bar.disabled = true;
          } else {
            bar.addEventListener('click', () => {
              plot.querySelectorAll('.obs-slot-bar').forEach((entry) => {
                entry.setAttribute('aria-pressed', String(entry === bar));
              });
              onSlotSelect(slot);
            });
          }
          plot.append(bar);
        }
        chart.append(plot);
        if (samples?.length) {
          chart.append(el('div', 'Retained Candidate level samples', 'obs-slot-meta'));
          const track = el('div', undefined, 'obs-candidate-track');
          const start = slots[0].start;
          const span = slots[slots.length - 1].end - start;
          for (const sample of samples) {
            const mark = el('span', undefined, 'obs-candidate-sample');
            mark.style.left = `${100 * (sample.start - start) / span}%`;
            mark.style.width = `${100 * (sample.end - sample.start) / span}%`;
            mark.title = `${formatSeen(new Date(sample.start))} · ${sample.label}`;
            track.append(mark);
          }
          chart.append(track);
        }

        const axis = document.createElement('div');
        axis.className = 'obs-slot-axis';
        axis.append(el('span', formatSlotLabel(slots[0].start)));
        if (slots.length > 1) {
          axis.append(el('span', formatSlotLabel(slots[slots.length - 1].start)));
        }
        chart.append(axis);
      }

      const observationEmissionKinds = ['start', 'periodic', 'end', 'complete'];
      let observationViewState = {
        selectedId: null,
        slotStartMs: null,
        slotIds: null,
        latestId: null,
        autoRefresh: true,
        items: [],
        pagination: null,
        requestId: 0,
        receivedFrom: '',
        receivedBefore: '',
        filterNodeIds: new Set(),
        filterObservationIds: new Set(),
        filterEmissionKinds: new Set(observationEmissionKinds),
        detailsOpen: false,
      };

      /* Retained-history statistics (CLI summary semantics). Separate from the paginated timeline. */
      let observationStatsState = {
        status: 'idle', // idle | loading | ready | incomplete | error | empty
        summary: null,
        fetchMeta: null,
        error: null,
        fetchedAt: null,
      };

      function syncObservationAutoRefreshCheckbox() {
        const box = document.getElementById('observation-auto-refresh');
        if (box) box.checked = observationViewState.autoRefresh;
      }

      function clearObservationDigDown() {
        observationViewState.selectedId = null;
        observationViewState.slotStartMs = null;
        observationViewState.slotIds = null;
      }

      const observationPausedStatus = 'Auto-refresh off. Re-check Auto-refresh to return to the live latest view.';

      function pauseObservationAutoRefresh() {
        if (!observationViewState.autoRefresh) return;
        observationViewState.autoRefresh = false;
        syncObservationAutoRefreshCheckbox();
        const status = document.getElementById('observation-refresh-status');
        if (!status.classList.contains('error')) status.textContent = observationPausedStatus;
      }

      function setObservationAutoRefresh(enabled) {
        if (!enabled) {
          pauseObservationAutoRefresh();
          return;
        }
        observationViewState.autoRefresh = true;
        syncObservationAutoRefreshCheckbox();
        clearObservationDigDown();
        refreshObservations({ force: true });
      }

      function readObservationFiltersFromDom() {
        const nodeSelect = document.getElementById('observation-filter-node');
        const observationSelect = document.getElementById('observation-filter-observation');
        if (nodeSelect) {
          observationViewState.filterNodeIds = new Set(selectedMultiValues(nodeSelect));
        }
        if (observationSelect) {
          observationViewState.filterObservationIds = new Set(selectedMultiValues(observationSelect));
        }
      }

      function applyObservationFilters() {
        pauseObservationAutoRefresh();
        observationViewState.slotStartMs = null;
        observationViewState.slotIds = null;
        renderObservationView({ preserveDetails: true });
      }

      function setObservationIdError(message) {
        const input = document.getElementById('observation-id-input');
        input.setAttribute('aria-invalid', String(Boolean(message)));
        document.getElementById('observation-id-error').textContent = message;
      }

      function addObservationId(value) {
        const uuid = value.trim().toLowerCase();
        if (!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(uuid)) {
          setObservationIdError('Enter a complete Observation UUID.');
          return false;
        }
        observationViewState.filterObservationIds.add(uuid);
        setObservationIdError('');
        updateObservationFilterOptions(observationViewState.items);
        applyObservationFilters();
        return true;
      }

      function clearObservationFilters() {
        observationViewState.filterNodeIds.clear();
        observationViewState.filterObservationIds.clear();
        observationViewState.filterEmissionKinds = new Set(observationEmissionKinds);
        observationViewState.slotStartMs = null;
        observationViewState.slotIds = null;
        const hadDates = observationViewState.receivedFrom || observationViewState.receivedBefore;
        observationViewState.receivedFrom = '';
        observationViewState.receivedBefore = '';
        document.getElementById('observation-date-form').reset();
        document.getElementById('observation-date-end').setCustomValidity('');
        document.getElementById('observation-id-input').value = '';
        setObservationIdError('');
        for (const checkbox of document.querySelectorAll('.observation-emissions input')) {
          checkbox.checked = true;
        }
        updateObservationFilterOptions(observationViewState.items);
        renderObservationView({ preserveDetails: true });
        if (hadDates) refreshObservations({ force: true });
      }

      function filteredObservationReports(observations) {
        const { filterNodeIds, filterObservationIds, filterEmissionKinds } = observationViewState;
        return observations.filter((report) =>
          (!filterNodeIds.size || filterNodeIds.has(observationNodeId(report)))
          && (!filterObservationIds.size || filterObservationIds.has(observationIdValue(report)))
          && filterEmissionKinds.has(observationContext(report)?.emission_kind));
      }

      function observationFilterNotes(observations) {
        const { filterNodeIds, filterObservationIds } = observationViewState;
        const absent = [];
        const otherNodes = [];
        for (const id of filterObservationIds) {
          const reports = observations.filter((report) => observationIdValue(report) === id);
          if (!reports.length) absent.push(id);
          else if (filterNodeIds.size && !reports.some((report) =>
            filterNodeIds.has(observationNodeId(report)))) otherNodes.push(id);
        }
        return [
          absent.length ? `Outside the loaded reports: ${absent.join(', ')}.` : '',
          otherNodes.length ? `Outside the selected nodes: ${otherNodes.join(', ')}. Change the Node filter to include these reports.` : '',
        ].filter(Boolean).join(' ');
      }

      function updateObservationFilterOptions(observations) {
        const nodeCounts = new Map();
        const ids = new Map();
        const { filterNodeIds, filterObservationIds } = observationViewState;
        for (const report of observations) {
          const node = observationNodeId(report);
          const id = observationIdValue(report);
          if (node) nodeCounts.set(node, (nodeCounts.get(node) || 0) + 1);
          if (!id) continue;
          if (!ids.has(id)) ids.set(id, { count: 0, nodes: new Set() });
          const entry = ids.get(id);
          entry.count += 1;
          if (node) entry.nodes.add(node);
        }
        const byValue = ([a], [b]) => a.localeCompare(b);
        const nodeChoices = [...nodeCounts].sort(byValue).map(([value, count]) => ({
          value, label: `${value} (${count})`,
        }));
        const idChoices = [...ids].sort(byValue).map(([value, { count, nodes }]) => ({
          value,
          label: `${value} (${count})`,
          group: filterNodeIds.size
            ? ([...nodes].some((node) => filterNodeIds.has(node)) ? 'Selected nodes' : 'Other nodes')
            : '',
        }));
        syncMultiSelect(document.getElementById('observation-filter-node'), nodeChoices, filterNodeIds);
        syncMultiSelect(document.getElementById('observation-filter-observation'), idChoices, filterObservationIds);
      }

      function applyObservationListSelection(list, selectedId) {
        list.querySelectorAll('.timeline-entry').forEach((entry) => {
          const id = entry.dataset.reportKey;
          entry.setAttribute('aria-pressed', String(id === selectedId));
          const inSlot = Boolean(observationViewState.slotIds?.has(id));
          const row = entry.closest('tr');
          row.classList.toggle('selected', id === selectedId);
          row.classList.toggle('in-slot-focus', inSlot);
        });
      }

      async function copyObservationId(id) {
        const status = document.getElementById('observation-copy-status');
        try {
          await navigator.clipboard.writeText(id);
          status.textContent = 'Observation ID copied.';
        } catch (_error) {
          status.textContent = 'Could not copy. Select the UUID to copy it manually.';
        }
      }

      function filterToObservationId(id) {
        observationViewState.filterObservationIds = new Set([id]);
        updateObservationFilterOptions(observationViewState.items);
        applyObservationFilters();
        document.getElementById('observation-filter-observation').focus();
      }

      function latestPeriodicTimes(reports) {
        const times = new Map();
        for (const report of reports) {
          if (observationContext(report)?.emission_kind !== 'periodic') continue;
          const time = observationEventMs(report);
          if (time == null) continue;
          const key = JSON.stringify([observationNodeId(report), observationIdValue(report)]);
          times.set(key, Math.max(time, times.get(key) ?? time));
        }
        return times;
      }

      function renderObservationList(list, observations, onSelect) {
        list.replaceChildren();
        if (!observations.length) {
          const hasSource = observationViewState.items.length > 0;
          list.append(el('p', hasSource
            ? 'No observation reports match the current filters.'
            : 'No observation reports have been received yet.', 'notice'));
          return;
        }
        const periodicTimes = latestPeriodicTimes(observations);
        const columns = ['Time', 'Device', 'Observation ID', 'Emission / Sequence', 'Assessment'];
        const table = el('table', undefined, 'observation-table');
        table.setAttribute('role', 'table');
        table.setAttribute('aria-label', 'Observation reports in reception order');
        const header = table.createTHead().insertRow();
        for (const label of columns) {
          const heading = el('th', label);
          heading.scope = 'col';
          header.append(heading);
        }
        const body = table.createTBody();
        body.setAttribute('role', 'rowgroup');
        for (const report of observations) {
          const context = observationContext(report) || {};
          const uuid = observationIdValue(report);
          const reportKey = observationReportKey(report);
          const row = body.insertRow();
          row.setAttribute('role', 'row');
          const cells = columns.map((label) => {
            const cell = row.insertCell();
            cell.dataset.label = label;
            cell.setAttribute('role', 'cell');
            return cell;
          });
          const item = el('button', formatSeen(context.event_time_utc), 'timeline-entry');
          item.type = 'button';
          item.setAttribute('aria-label',
            `View report JSON for ${observationNodeId(report) || 'unknown node'} at ${item.textContent}`);
          if (reportKey) item.dataset.reportKey = reportKey;
          item.setAttribute('aria-pressed', 'false');
          item.addEventListener('click', () => {
            if (!observationViewState.slotIds?.has(reportKey)) {
              observationViewState.slotStartMs = null;
              observationViewState.slotIds = null;
              document.querySelectorAll('#observation-chart .obs-slot-bar').forEach((bar) => {
                bar.setAttribute('aria-pressed', 'false');
              });
            }
            if (reportKey !== observationViewState.latestId) pauseObservationAutoRefresh();
            observationViewState.selectedId = reportKey;
            applyObservationListSelection(list, reportKey);
            onSelect(report, { openDetails: true });
          });
          row.addEventListener('click', (event) => {
            if (!event.target.closest('button') && !window.getSelection()?.toString()) item.click();
          });
          renderObservationTime(report, item, cells[0]);
          cells[1].append(el('span', observationNodeId(report) || 'Unknown'));
          cells[2].append(el('code', uuid || 'Unknown'));
          if (uuid) {
            const actions = el('div', undefined, 'observation-row-actions');
            for (const [label, action] of [['Copy', copyObservationId], ['Filter', filterToObservationId]]) {
              const button = el('button', label, 'secondary');
              button.type = 'button';
              button.setAttribute('aria-label', `${label} Observation ID ${uuid}`);
              button.addEventListener('click', () => action(uuid));
              actions.append(button);
            }
            cells[2].append(actions);
          }
          const sequence = observationIdentity(report)?.sequence_number;
          cells[3].append(el('span', `${context.emission_kind || 'Unknown'}${sequence == null ? '' : ` #${sequence}`}`));
          const key = JSON.stringify([observationNodeId(report), uuid]);
          const eventTime = observationEventMs(report);
          if (context.emission_kind === 'end' && eventTime != null && periodicTimes.get(key) > eventTime) {
            cells[3].append(el('div', earlierIntervalLabel));
          }
          renderAssessment(report, cells[4]);
        }
        list.append(table);
      }

      function focusObservationSlot(list, slot, selectedId) {
        observationViewState.slotStartMs = slot.start;
        observationViewState.slotIds = new Set(
          slot.items.map((item) => observationReportKey(item)).filter(Boolean)
        );
        const chooseId = selectedId && observationViewState.slotIds.has(selectedId)
          ? selectedId
          : (observationReportKey(slot.items[0]) || null);
        observationViewState.selectedId = chooseId;
        applyObservationListSelection(list, chooseId);
        const target = chooseId
          ? list.querySelector(`.timeline-entry[data-report-key="${CSS.escape(chooseId)}"]`)
          : null;
        if (target) {
          target.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
          target.focus({ preventScroll: true });
        }
        return chooseId
          ? slot.items.find((item) => observationReportKey(item) === chooseId) || null
          : null;
      }

      function updateObservationCountCards(countBody, observations) {
        const dbTotal = Number(countBody?.total);
        const uniqueTotal = Number(countBody?.unique_observations);
        document.getElementById('hub-observation-db-total').textContent = Number.isFinite(dbTotal)
          ? String(dbTotal)
          : '—';
        document.getElementById('hub-observation-unique-total').textContent = Number.isFinite(uniqueTotal)
          ? String(uniqueTotal)
          : '—';
        updateObservationLoadedCards(observations);
      }

      function updateObservationLoadedCards(observations) {
        const recentUnique = countUniqueObservationIds(observations);
        document.getElementById('hub-observation-count').textContent =
          `${recentUnique} unique · ${observations.length} reports`;
        document.getElementById('latest-observation-card').textContent = observations.length
          ? formatSeen(observations[0].received_time_utc)
          : 'None';
      }

      function renderObservationView(options = {}) {
        const preserveDetails = Boolean(options.preserveDetails);
        const followLive = observationViewState.autoRefresh;
        const observations = observationViewState.items;
        const filterStatus = document.getElementById('observation-filter-status');
        const chart = document.getElementById('observation-chart');
        const list = document.getElementById('observation-list');
        const details = document.getElementById('latest-observation-details');
        const detailsOpen = preserveDetails ? details.open : observationViewState.detailsOpen;
        const latestJson = document.getElementById('latest-observation-json');
        const jsonSummary = document.getElementById('latest-observation-summary');
        const visible = filteredObservationReports(observations);
        const sourceUnique = countUniqueObservationIds(observations);
        const visibleUnique = countUniqueObservationIds(visible);
        const nodeFilterCount = observationViewState.filterNodeIds.size;
        const observationFilterCount = observationViewState.filterObservationIds.size;
        const emissionCount = observationViewState.filterEmissionKinds.size;
        const filtersActive = nodeFilterCount > 0 || observationFilterCount > 0
          || emissionCount !== observationEmissionKinds.length;

        filterStatus.className = 'notice';
        if (!observations.length && !filtersActive) {
          filterStatus.textContent = '';
        } else if (!filtersActive) {
          filterStatus.textContent =
            `Showing all ${observations.length} report${observations.length === 1 ? '' : 's'} `
            + `in the loaded history `
            + `(${sourceUnique} distinct observation_id${sourceUnique === 1 ? '' : 's'} in this window). `
            + 'Hold Ctrl/Cmd to multi-select in either filter.';
        } else {
          const parts = [];
          if (nodeFilterCount) {
            parts.push(`${nodeFilterCount} node${nodeFilterCount === 1 ? '' : 's'}`);
          }
          if (observationFilterCount) {
            parts.push(
              `${observationFilterCount} observation id${observationFilterCount === 1 ? '' : 's'}`
            );
          }
          if (emissionCount !== observationEmissionKinds.length) {
            parts.push(`${emissionCount} emission kinds`);
          }
          filterStatus.textContent =
            `Filtered to ${visible.length} report${visible.length === 1 ? '' : 's'} `
            + `(${visibleUnique} distinct observation_id${visibleUnique === 1 ? '' : 's'}) `
            + `of ${observations.length} in the loaded history. `
            + `${parts.join(', ')} selected. ${observationFilterNotes(observations)}`.trimEnd();
        }

        const selectObservation = (observation, selectOptions = {}) => {
          const openDetails = Boolean(selectOptions.openDetails);
          const identity = observationIdentity(observation) || {};
          observationViewState.selectedId = observationReportKey(observation);
          latestJson.textContent = JSON.stringify(observation, null, 2);
          const history = document.getElementById('observation-assessment-history');
          if (history) {
            const related = observations.filter((item) =>
              observationNodeId(item) === identity.node_id
              && observationIdValue(item) === identity.observation_id
              && Number.isInteger(observationIdentity(item)?.sequence_number)
            ).sort((a, b) => observationIdentity(a).sequence_number - observationIdentity(b).sequence_number);
            history.replaceChildren();
            history.hidden = related.length < 2;
            if (!history.hidden) {
              history.append(el('strong', 'Assessment history in report order'));
              const entries = el('ol');
              for (const item of related) {
                const phase = observationContext(item)?.emission_kind;
                const number = observationIdentity(item).sequence_number;
                entries.append(el('li', `#${number} · ${phase} · ${observationAssessmentLabel(item)}`));
              }
              history.append(entries);
            }
          }
          jsonSummary.textContent = observationReportKey(observation) === observationViewState.latestId
            ? 'Latest observation report JSON'
            : `${identity.node_id || 'unknown'} observation report JSON`;
          if (openDetails) details.open = true;
        };

        const { slots, slotMs, samples } = buildObservationSlots(visible);
        renderObservationSlotChart(chart, slots, slotMs, samples, (slot) => {
          pauseObservationAutoRefresh();
          const chosen = focusObservationSlot(list, slot, observationViewState.selectedId);
          document.querySelectorAll('#observation-chart .obs-slot-bar').forEach((bar) => {
            bar.setAttribute('aria-pressed', String(Number(bar.dataset.slotIndex) === slot.index));
          });
          if (chosen) selectObservation(chosen, { openDetails: true });
        });
        renderObservationList(list, visible, selectObservation);

        let selected = null;
        if (!followLive && observationViewState.selectedId) {
          selected = visible.find(
            (item) => observationReportKey(item) === observationViewState.selectedId
          ) || null;
        }
        if (!selected && visible.length) {
          selected = visible[0];
          observationViewState.selectedId = observationReportKey(selected);
          if (followLive) {
            observationViewState.slotStartMs = null;
            observationViewState.slotIds = null;
          }
        }
        if (!followLive && observationViewState.slotStartMs != null) {
          const slot = slots.find((item) => item.start === observationViewState.slotStartMs);
          if (slot && slot.items.length) {
            const chosen = focusObservationSlot(list, slot, observationViewState.selectedId);
            document.querySelectorAll('#observation-chart .obs-slot-bar').forEach((bar) => {
              bar.setAttribute('aria-pressed', String(Number(bar.dataset.slotIndex) === slot.index));
            });
            if (chosen) selected = chosen;
          } else {
            observationViewState.slotStartMs = null;
            observationViewState.slotIds = null;
          }
        }
        if (selected) {
          applyObservationListSelection(list, observationReportKey(selected));
          selectObservation(selected, { openDetails: !followLive && detailsOpen });
          if (followLive) details.open = detailsOpen;
        } else {
          jsonSummary.textContent = 'Latest observation report JSON';
          latestJson.textContent = observations.length
            ? 'No observation reports match the current filters.'
            : 'No observation reports have been received yet.';
        }
      }

      async function refreshObservationTotalsOnly() {
        try {
          const countBody = await requestCount();
          updateObservationCountCards(countBody, observationViewState.items);
        } catch (_error) {
          /* Keep the current inspection view intact. */
        }
      }

      function renderObservationStatistics() {
        const status = document.getElementById('observation-stats-status');
        const wrap = document.getElementById('observation-stats-table-wrap');
        const notes = document.getElementById('observation-stats-notes');
        const legend = document.getElementById('observation-stats-legend');
        const refreshButton = document.getElementById('refresh-observation-stats');
        wrap.replaceChildren();
        notes.replaceChildren();
        legend.hidden = true;
        refreshButton.disabled = observationStatsState.status === 'loading';

        if (observationStatsState.status === 'idle') {
          status.className = 'notice';
          status.textContent = 'Open Statistics to load complete retained-history statistics.';
          return;
        }
        if (observationStatsState.status === 'loading') {
          status.className = 'notice';
          status.textContent = 'Loading complete retained Observation history…';
          return;
        }
        if (observationStatsState.status === 'error') {
          status.className = 'notice error';
          status.textContent = observationStatsState.error
            || 'Could not load Observation Statistics.';
          return;
        }

        const summary = observationStatsState.summary;
        const meta = observationStatsState.fetchMeta || {};
        const complete = meta.complete_snapshot === true;
        if (observationStatsState.status === 'empty' || !summary || summary.report_count === 0) {
          status.className = 'notice';
          status.textContent = complete
            ? 'No retained observation reports in retained history.'
            : (meta.completeness_warning
              || 'Snapshot incomplete; no reports available to summarize.');
          return;
        }

        const fetchedLabel = observationStatsState.fetchedAt
          ? formatSeen(observationStatsState.fetchedAt)
          : 'unknown';
        const oldestMs = summary.oldest_report_event_time_ms;
        const oldestLabel = oldestMs != null ? formatSeen(new Date(oldestMs)) : 'unknown';
        const snapshotPart = meta.snapshot_id != null
          ? `hub_snapshot_id=${meta.snapshot_id}`
          : 'hub_snapshot_id=none';
        if (!complete) {
          status.className = 'notice error';
          status.textContent =
            `Incomplete snapshot — do not treat these figures as complete retained history. `
            + `${meta.completeness_warning || ''} `
            + `${summary.report_count} report${summary.report_count === 1 ? '' : 's'} shown · `
            + `oldest ${oldestLabel} · fetched ${fetchedLabel} · ${snapshotPart}.`;
        } else {
          status.className = 'notice';
          status.textContent =
            `Complete retained history: ${summary.report_count} report`
            + `${summary.report_count === 1 ? '' : 's'} · oldest ${oldestLabel} · `
            + `fetched ${fetchedLabel} · ${snapshotPart}.`;
        }

        const durationCell = typeof observationLifecycleDurationCell === 'function'
          ? observationLifecycleDurationCell
          : (stats, which) => {
            const value = which === 'shortest'
              ? stats.shortest_completed_ms
              : which === 'longest'
                ? stats.longest_completed_ms
                : (stats.completed_with_duration ? stats.total_completed_ms : null);
            if (value == null) return 'n/a';
            return typeof formatObservationDurationMs === 'function'
              ? formatObservationDurationMs(value)
              : String(value);
          };

        const table = el('table');
        table.id = 'observation-stats-table';
        const head = document.createElement('thead');
        const headRow = el('tr');
        for (const label of ['Device', 'Unique', 'Completed', 'Open', 'Shortest', 'Longest', 'Total']) {
          headRow.append(el('th', label));
        }
        head.append(headRow);
        const body = document.createElement('tbody');
        const rows = [summary.combined, ...(summary.devices || [])];
        for (const stats of rows) {
          const row = el('tr');
          row.dataset.node = stats.node_id;
          row.append(
            el('td', stats.node_id),
            el('td', String(stats.unique_observations)),
            el('td', String(stats.completed_observations)),
            el('td', String(stats.open_observations)),
            el('td', durationCell(stats, 'shortest')),
            el('td', durationCell(stats, 'longest')),
            el('td', durationCell(stats, 'total')),
          );
          body.append(row);
        }
        table.append(head, body);
        wrap.append(table);
        legend.hidden = false;

        const qualityNotes = [...(summary.quality_notes || [])];
        if (typeof meta.duplicate_delivery_dropped === 'number' && meta.duplicate_delivery_dropped > 0) {
          qualityNotes.push(
            `dropped ${meta.duplicate_delivery_dropped} duplicate `
            + '(node_id, sequence_number) delivery(ies) while fetching'
          );
        }
        if (!complete && meta.completeness_warning) {
          qualityNotes.unshift(meta.completeness_warning);
        }
        for (const note of qualityNotes) {
          notes.append(el('li', note));
        }
      }

      async function refreshObservationStatistics(options = {}) {
        const force = Boolean(options.force);
        /* Retained-history fetch is on-demand only (panel open / Refresh). */
        if (!force) {
          renderObservationStatistics();
          return;
        }
        if (observationStatsState.status === 'loading') {
          renderObservationStatistics();
          return;
        }
        if (typeof summarizeObservationLifecycles !== 'function') {
          observationStatsState = {
            status: 'error',
            summary: null,
            fetchMeta: null,
            error: 'observation-lifecycle.js failed to load; cannot compute statistics.',
            fetchedAt: null,
          };
          renderObservationStatistics();
          return;
        }

        observationStatsState = {
          ...observationStatsState,
          status: 'loading',
          error: null,
        };
        renderObservationStatistics();
        try {
          const snapshot = await requestSnapshot();
          const reports = snapshot.reports || [];
          const meta = snapshot.meta || {};
          const fetchedAt = new Date();
          const summary = summarizeObservationLifecycles(reports, { fetchedAt });
          const complete = meta.complete_snapshot === true;
          let status = 'ready';
          if (!complete) status = 'incomplete';
          else if (!reports.length) status = 'empty';
          observationStatsState = {
            status,
            summary,
            fetchMeta: meta,
            error: null,
            fetchedAt,
          };
        } catch (error) {
          observationStatsState = {
            status: 'error',
            summary: null,
            fetchMeta: null,
            error: error?.message || 'Could not load Observation Statistics.',
            fetchedAt: null,
          };
        }
        renderObservationStatistics();
      }

      async function refreshObservations(options = {}) {
        const force = Boolean(options.force);
        if (!force && !observationViewState.autoRefresh) {
          await refreshObservationTotalsOnly();
          return;
        }

        if (observationViewState.autoRefresh && !options.older) clearObservationDigDown();

        const state = observationViewState;
        const loadOlder = Boolean(options.older);
        const pagination = state.pagination;
        const olderButton = document.getElementById('load-older-observations');
        if (loadOlder && (!pagination?.snapshot_id || pagination.page >= pagination.total_pages)) return;
        if (loadOlder) pauseObservationAutoRefresh();

        const requestId = ++state.requestId;
        if (!loadOlder) state.pagination = null;
        const page = loadOlder ? pagination.page + 1 : 1;
        const query = new URLSearchParams(`page=${page}&page_size=200&order=newest`);
        if (loadOlder) query.set('snapshot_id', pagination.snapshot_id);
        if (state.receivedFrom) query.set('received_from', state.receivedFrom);
        if (state.receivedBefore) query.set('received_before', state.receivedBefore);
        const status = document.getElementById('observation-refresh-status');
        state.detailsOpen = document.getElementById('latest-observation-details').open;
        olderButton.disabled = true;
        status.textContent = loadOlder ? 'Loading older observation reports…' : 'Loading observation reports…';
        status.className = 'notice';
        try {
          const [observationPage, countBody] = await Promise.all([
            requestReports(query),
            loadOlder ? null : requestCount(),
          ]);
          if (requestId !== state.requestId) return;
          if (!Array.isArray(observationPage?.reports) || !observationPage.pagination) {
            throw new Error('The service returned an invalid observation list envelope.');
          }
          state.items = loadOlder ? state.items.concat(observationPage.reports) : observationPage.reports;
          state.pagination = observationPage.pagination;
          state.latestId = observationReportKey(state.items[0]) || null;
          if (countBody) updateObservationCountCards(countBody, state.items);
          else updateObservationLoadedCards(state.items);
          updateObservationFilterOptions(state.items);
          renderObservationView({ preserveDetails: true });

          markUpdated('observation');
          status.textContent = state.autoRefresh ? '' : observationPausedStatus;
        } catch (error) {
          if (requestId !== state.requestId) return;
          status.textContent = `Could not load observations. ${error.message}`;
          status.className = 'notice error';
        } finally {
          if (requestId === state.requestId) {
            olderButton.disabled = false;
            olderButton.hidden = !state.pagination?.snapshot_id
              || state.pagination.page >= state.pagination.total_pages;
          }
        }
      }

      document.getElementById('observation-auto-refresh').addEventListener('change', (event) => {
        setObservationAutoRefresh(event.currentTarget.checked);
      });
      document.getElementById('refresh-observations').addEventListener('click', () => {
        if (observationViewState.autoRefresh) clearObservationDigDown();
        refreshObservations({ force: true });
      });
      document.getElementById('refresh-observation-stats').addEventListener('click', () => {
        refreshObservationStatistics({ force: true });
      });
      const observationSubtabs = [
        document.getElementById('observation-subtab-reports'),
        document.getElementById('observation-subtab-statistics'),
      ];
      function selectObservationSubtab(button) {
        const statistics = button.id === 'observation-subtab-statistics';
        for (const tab of observationSubtabs) {
          const selected = tab === button;
          tab.setAttribute('aria-selected', String(selected));
          tab.tabIndex = selected ? 0 : -1;
        }
        document.getElementById('observation-panel').hidden = statistics;
        document.getElementById('observation-statistics-panel').hidden = !statistics;
        if (!statistics) return;
        if (observationStatsState.status === 'idle' || observationStatsState.status === 'error') {
          refreshObservationStatistics({ force: true });
        } else {
          renderObservationStatistics();
        }
      }
      for (const tab of observationSubtabs) {
        tab.addEventListener('click', () => selectObservationSubtab(tab));
        tab.addEventListener('keydown', (event) => {
          const index = observationSubtabs.indexOf(tab);
          let next = index;
          if (event.key === 'ArrowRight') next = (index + 1) % observationSubtabs.length;
          else if (event.key === 'ArrowLeft') next = (index - 1 + observationSubtabs.length) % observationSubtabs.length;
          else if (event.key === 'Home') next = 0;
          else if (event.key === 'End') next = observationSubtabs.length - 1;
          else return;
          event.preventDefault();
          observationSubtabs[next].focus();
          selectObservationSubtab(observationSubtabs[next]);
        });
      }
      document.getElementById('observation-filter-node').addEventListener('change', () => {
        readObservationFiltersFromDom();
        updateObservationFilterOptions(observationViewState.items);
        applyObservationFilters();
      });
      document.getElementById('observation-filter-observation').addEventListener('change', () => {
        readObservationFiltersFromDom();
        applyObservationFilters();
      });
      document.getElementById('observation-id-form').addEventListener('submit', (event) => {
        event.preventDefault();
        const input = document.getElementById('observation-id-input');
        if (addObservationId(input.value)) input.value = '';
      });
      document.querySelector('.observation-emissions').addEventListener('change', (event) => {
        const kind = event.target.value;
        if (event.target.checked) observationViewState.filterEmissionKinds.add(kind);
        else observationViewState.filterEmissionKinds.delete(kind);
        applyObservationFilters();
      });
      document.getElementById('load-older-observations').addEventListener('click', () => {
        refreshObservations({ force: true, older: true });
      });
      document.getElementById('observation-date-form').addEventListener('input', () => {
        document.getElementById('observation-date-end').setCustomValidity('');
      });
      document.getElementById('observation-date-form').addEventListener('submit', (event) => {
        event.preventDefault();
        const start = document.getElementById('observation-date-start');
        const end = document.getElementById('observation-date-end');
        const startClock = document.getElementById('observation-clock-start').value;
        const endClock = document.getElementById('observation-clock-end').value;
        const from = start.value ? Date.parse(`${start.value}T${startClock}Z`) : null;
        const through = end.value ? Date.parse(`${end.value}T${endClock}Z`) : null;
        if (from !== null && through !== null && from > through) {
          end.setCustomValidity('End time must be on or after the start time.');
          end.reportValidity();
          return;
        }
        pauseObservationAutoRefresh();
        clearObservationDigDown();
        observationViewState.receivedFrom = from === null ? '' : new Date(from).toISOString();
        observationViewState.receivedBefore = through === null
          ? '' : new Date(through + 60_000).toISOString();
        refreshObservations({ force: true });
      });
      document.getElementById('observation-filter-clear').addEventListener('click', () => {
        clearObservationFilters();
      });

      return {
        refresh: refreshObservations,
        select() {
          syncObservationAutoRefreshCheckbox();
          refreshObservations({ force: observationViewState.autoRefresh });
        },
        focusObservation(observationId) {
          addObservationId(String(observationId || ''));
        },
        start() {
          observationViewState.autoRefresh = true;
          clearObservationDigDown();
          syncObservationAutoRefreshCheckbox();
        },
        clear() {
          observationViewState.requestId += 1;
          observationViewState.pagination = null;
          observationViewState.items = [];
        },
      };
  }
  global.createSPObservationTab = createSPObservationTab;
})(typeof window !== 'undefined' ? window : globalThis);

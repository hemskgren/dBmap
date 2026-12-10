"""Exercise the Hub timeline and refresh controls with a real DOM and stub API."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

INDEX = Path(__file__).resolve().parents[2] / "web" / "index.html"


@pytest.mark.parametrize("width", [1280, 500])
def test_observation_timeline_in_browser(tmp_path, width):
    chrome = next(
        (path for name in ("google-chrome", "chromium") if (path := shutil.which(name))),
        None,
    )
    if not chrome:
        pytest.skip("Chrome or Chromium is required for the timeline browser test")

    html = INDEX.read_text()
    script = html.split("    <script>")[-1].split("</script>", 1)[0]

    def block(start, end):
        return script.split(start, 1)[1].split(end, 1)[0]

    production = (
        "async function fetchAllListItems("
        + block("async function fetchAllListItems(", "async function fetchAllObservationReportsSnapshot")
        + "function el(" + block("function el(", "function renderObservationStatistics(")
        + "async function refreshObservations("
        + block("async function refreshObservations(", "function formatCounts(")
        + "function showStatus(" + block("function showStatus(", "let createOwnersReady")
        + "document.getElementById('observation-filter-node').addEventListener"
        + block(
            "document.getElementById('observation-filter-node').addEventListener",
            "document.getElementById('refresh-users')",
        )
    )

    checks = r"""
      const get = (id) => document.getElementById(id);
      const expect = (condition, message) => { if (!condition) throw Error(message); };
      const requests = [];
      const copied = [];
      let fail = false;
      const a = '11111111-1111-1111-1111-111111111111';
      const b = '22222222-2222-2222-2222-222222222222';
      const c = '33333333-3333-3333-3333-333333333333';
      const absent = 'AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA';
      const report = (node_id, observation_id, sequence_number, emission_kind, assessment, origin) => ({
        identity: { node_id, observation_id, sequence_number },
        context: { emission_kind, origin, event_time_utc: '2026-11-22T17:24:36Z' },
        acoustic: { assessment, classification: { source_family: 'OBSOLETE' } },
        received_time_utc: '2026-11-22T17:24:36Z',
      });
      const assessment = { schema: 'ear_hyp_v2', path: [
        { id: 'ALARM', confidence: 0.78 }, { id: 'SE_PUBLIC_ALERT', confidence: 0.74 },
        { id: 'ZERO', confidence: 0 }, { id: 'MISSING' },
      ] };
      let reports = [
        report('EAR-C', c, 4, 'complete', {schema: 'ear_hyp_v1', primary: {family: 'alarm', tier: 'possible'}}),
        report('EAR-A', a, 3, 'end', assessment),
        report('EAR-B', b, 2, 'periodic', null, 'critical_path'),
        report('EAR-A', a, 1, 'start', null),
      ];
      const api = async (path) => {
        requests.push(path);
        if (fail) throw Error('Offline');
        if (path.startsWith('/api/v1/devices/?')) return {
          items: [], pagination: {page: 1, page_size: 500, order: 'newest',
            total_count: 0, total_pages: 0, snapshot_id: null},
        };
        if (path.endsWith('/count')) return { total: reports.length, unique_observations: 3 };
        const query = new URL(path, 'https://hub.test').searchParams;
        if (query.has('received_from')) {
          return { reports: [report('EAR-B', b, 99, 'start', null)],
            pagination: { page: 1, total_pages: 1, snapshot_id: 8 } };
        }
        if (query.get('page') === '2') {
          expect(query.get('snapshot_id') === '7', 'older page reuses snapshot');
          return { reports: [report('EAR-B', b, 0, 'start', null)],
            pagination: { page: 2, total_pages: 2, snapshot_id: 7 } };
        }
        return { reports, pagination: { page: 1, total_pages: 2, snapshot_id: 7 } };
      };
      const renderDevices = () => {};
      const formatDisplayDateTime = () => '2026-11-22 17:24:36 CET';
      Object.defineProperty(navigator, 'clipboard', {
        value: { writeText: async (value) => copied.push(value) },
      });
      const node = get('observation-filter-node');
      const ids = get('observation-filter-observation');
      const draft = get('observation-id-input');
      const selected = (select) => [...select.selectedOptions].map((option) => option.value);
      const change = (control) => control.dispatchEvent(new Event('change', { bubbles: true }));
      const choose = (select, values) => {
        for (const option of select.options) option.selected = values.includes(option.value);
        change(select);
      };
      const rows = () => [...document.querySelectorAll('.observation-table tbody tr')];
      const keys = () => rows().map((row) => row.querySelector('.timeline-entry').dataset.reportKey);
      const state = () => get('observation-filter-status').textContent;
      const submit = () => get('observation-id-form').dispatchEvent(
        new Event('submit', { cancelable: true })
      );
      const reset = () => get('observation-filter-clear').click();

      (async () => {
        get('dashboard').hidden = false;
        get('tab-observations').hidden = false;
        for (const key of ['hub', 'devices', 'observation']) {
          const time = get(key + '-updated');
          expect(time.hidden, 'timestamp must start hidden');
          expect(time.previousElementSibling.tagName === 'H2', 'timestamp beside H2');
        }
        markUpdated('hub');
        await refreshDevices();
        const refresh = refreshObservations();
        expect(get('observation-refresh-status').textContent.includes('Loading'), 'loading state');
        await refresh;
        expect(requests.includes('/api/v1/observations?page=1&page_size=200&order=newest'), '200 report request');
        for (const key of ['hub', 'devices', 'observation']) {
          expect(get(key + '-updated').textContent.includes('17:24:36 CET'), 'local timestamp');
          expect(Boolean(get(key + '-updated').dateTime), 'machine-readable timestamp');
        }
        expect(get('observation-refresh-status').textContent === '', 'live refresh has no duplicate status');
        expect(get('hub-observation-db-total').textContent === '4' &&
          get('hub-observation-unique-total').textContent === '3', 'database totals appear in cards');
        const columns = [...document.querySelectorAll('.observation-table th')];
        expect(columns.map((th) => th.textContent).join('|') ===
          'Acoustic time|Node|Observation ID|Report|Assessment', 'column order');
        expect(getComputedStyle(columns[0].closest('table')).tableLayout === 'fixed', 'stable layout');
        expect(new Set(rows().map((row) => row.cells[2].getBoundingClientRect().width)).size === 1,
          'consistent ID widths');
        const idCell = rows()[1].cells[2];
        expect(getComputedStyle(idCell).display ===
          (matchMedia('(max-width: 900px)').matches ? 'grid' : 'table-cell'), 'responsive layout');
        expect(idCell.scrollWidth <= idCell.clientWidth + 1, 'UUID and actions fit in cell');
        expect(keys().join() === 'EAR-C:4,EAR-A:3,EAR-B:2,EAR-A:1', 'newest order and all kinds');
        expect(rows()[1].cells[2].querySelector('code').textContent === a, 'full UUID');
        expect(rows()[1].cells[4].textContent ===
          'ALARM 0.78 / SE_PUBLIC_ALERT 0.74 / ZERO 0.00 / MISSING', 'ordered assessment');
        expect(rows()[0].cells[4].textContent === 'alarm (possible)', 'legacy assessment');
        expect(rows()[2].cells[4].textContent === 'Critical path · No assessment', 'critical report');
        expect(rows()[3].cells[4].textContent === 'No assessment', 'absent assessment');
        expect(rows()[1].cells[3].textContent === 'end #3', 'sequence shown independently');
        const lateStart = report('EAR-D', a, 11, 'start', null);
        lateStart.acoustic.evidence = { schema: 'ear_ev_v2', admission: {
          candidate_id: '13', gap_events: 1, levels: [
            {from_ms: -7000, duration_ms: 1000, rms_dbfs: -43, quality: 'ok'},
            {from_ms: -1000, duration_ms: 1000, rms_dbfs: -42, quality: 'degraded'},
          ],
        } };
        const chartFixture = document.createElement('div');
        const timeline = buildObservationSlots([lateStart]);
        renderObservationSlotChart(chartFixture, timeline.slots, timeline.slotMs, timeline.samples, () => {});
        expect(chartFixture.querySelectorAll('.obs-candidate-sample').length === 2, 'sparse lead-in samples');
        expect(timeline.slots.flatMap((slot) => slot.items).length === 1, 'lead-in does not add reports');


        choose(node, ['EAR-A', 'EAR-B']);
        expect([...ids.options].find((option) => option.value === c).parentElement.label === 'Other nodes',
          'cross-node UUID must remain available');
        choose(ids, [a, b]);
        expect(keys().join() === 'EAR-A:3,EAR-B:2,EAR-A:1', 'OR within each group and AND between them');
        draft.value = '  ' + absent + '  ';
        submit();
        expect(selected(ids).includes(absent.toLowerCase()) && selected(ids).length === 3, 'UUID paste adds');
        draft.value = '11111111';
        submit();
        expect(draft.getAttribute('aria-invalid') === 'true' && selected(ids).length === 3,
          'prefix rejected without removing selection');
        expect(state().includes('Outside the loaded reports'), 'out-of-window warning');

        choose(node, ['EAR-C']);
        expect(!rows().length && state().includes('Outside the selected nodes'), 'explicit conflict');
        expect(selected(ids).length === 3 && selected(node)[0] === 'EAR-C', 'conflict preserves filters');
        choose(node, ['EAR-A', 'EAR-B']);
        const checks = [...document.querySelectorAll('.observation-emissions input')];
        for (const box of checks.filter((box) => ['periodic', 'complete'].includes(box.value))) {
          box.checked = false;
          change(box);
        }
        expect(keys().join() === 'EAR-A:3,EAR-A:1', 'Start + End only');
        expect(document.querySelector('.obs-slot-bar').textContent === '2', 'chart shares list filter');
        const details = get('latest-observation-details');
        details.open = false;
        rows()[1].querySelector('[aria-label^="Copy"]').click();
        await Promise.resolve();
        expect(copied.length === 1 && copied[0] === a && !details.open, 'Copy uses full UUID only');
        rows()[1].querySelector('[aria-label^="Filter"]').click();
        expect(selected(ids).join() === a && selected(node).length === 2 && !details.open,
          'Filter replaces UUIDs while preserving nodes and independent JSON navigation');
        expect(keys().join() === 'EAR-A:3,EAR-A:1', 'Filter preserves emissions and order');
        rows()[1].querySelector('.timeline-entry').click();
        expect(details.open && JSON.parse(get('latest-observation-json').textContent).identity.sequence_number === 1,
          'same UUID reports open distinct JSON');
        document.querySelector('.obs-slot-bar').click();
        expect(rows().every((row) => row.classList.contains('in-slot-focus')), 'chart focuses exact visible reports');

        reports = reports.filter((entry) => entry.identity.observation_id !== a);
        await refreshObservations({ force: true });
        expect(selected(ids).join() === a && state().includes('Outside the loaded reports'),
          'refresh retains aged-out selection');
        const lastUpdated = get('observation-updated').dateTime;
        const pausedStatus = get('observation-refresh-status').textContent;
        expect(pausedStatus.startsWith('Auto-refresh off.') && !/unique|database|reports/i.test(pausedStatus),
          'manual refresh displays pause guidance without duplicate totals');
        expect(get('hub-observation-db-total').textContent === '2', 'manual refresh updates totals card');
        const requestCount = requests.length;
        await refreshObservations();
        expect(requests.slice(requestCount).join() === '/api/v1/observations/count', 'paused totals-only request');
        expect(get('observation-updated').dateTime === lastUpdated, 'paused timestamp unchanged');
        expect(get('observation-refresh-status').textContent === pausedStatus, 'paused poll keeps status stable');
        reset();
        expect(!selected(ids).length && !selected(node).length &&
          checks.every((box) => box.checked) && !draft.value && draft.getAttribute('aria-invalid') === 'false',
          'Clear restores defaults');
        for (const box of checks) {
          box.checked = false;
          change(box);
        }
        expect(!rows().length && !document.querySelector('.obs-slot-bar'), 'zero emissions match nothing');
        reset();
        await refreshObservations({ force: true, older: true });
        expect(keys().at(-1) === 'EAR-B:0' && get('load-older-observations').hidden,
          'older page appends and hides button at end');
        choose(node, ['EAR-B']);
        get('observation-date-start').value = '2026-10-01';
        get('observation-clock-start').value = '08:30';
        get('observation-date-end').value = '2026-10-02';
        get('observation-clock-end').value = '21:45';
        get('observation-date-form').dispatchEvent(new Event('submit', { cancelable: true }));
        await Promise.resolve();
        await Promise.resolve();
        const dateQuery = new URL(requests.findLast((path) => path.includes('received_from')),
          'https://hub.test').searchParams;
        expect(dateQuery.get('received_from') === '2026-10-01T08:30:00.000Z' &&
          dateQuery.get('received_before') === '2026-10-02T21:46:00.000Z' &&
          keys().join() === 'EAR-B:99' && selected(node).join() === 'EAR-B',
          'server date search replaces loaded reports and keeps node filter');
        fail = true;
        await refreshObservations({ force: true });
        await refreshDevices();
        expect(get('observation-refresh-status').textContent.includes('Could not load'), 'observation error retained');
        expect(get('refresh-status').textContent === 'Offline', 'device error retained');
        document.body.dataset.testResult = 'passed';
      })().catch((error) => { document.body.dataset.testResult = error.message; });
    """
    markup = re.sub(r"<script\b[^>]*>.*?</script>", "", html, flags=re.DOTALL)
    fixture = tmp_path / "timeline.html"
    fixture.write_text(markup.replace("</body>", f"<script>{production}\n{checks}</script></body>"))
    result = subprocess.run(
        [
            chrome, "--headless", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
            "--disable-background-networking", f"--user-data-dir={tmp_path / 'profile'}",
            f"--window-size={width},900", "--dump-dom", fixture.as_uri(),
        ],
        capture_output=True, text=True, timeout=30, check=True,
    )
    outcome = re.search(r'data-test-result="([^"]*)"', result.stdout)
    assert outcome and outcome[1] == "passed", outcome[1] if outcome else result.stderr[-2000:]

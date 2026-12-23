import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_local_devices_keeps_order_filters_and_selection_across_pages(tmp_path):
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if chrome is None:
        pytest.skip("Chrome or Chromium is required")
    markup = (ROOT / "web/index.html").read_text()
    device_source = (ROOT / "packages/sp-device-web/src/device.js").read_text()
    device_markup = re.search(
        r"const content = `\n(.*?)\n`;", device_source, re.DOTALL
    ).group(1)
    placeholder = (
        '<section id="tab-devices" role="tabpanel" '
        'aria-labelledby="tab-button-devices" hidden></section>'
    )
    markup = markup.replace(
        placeholder, placeholder.replace("</section>", f"{device_markup}</section>")
    )
    script = markup.split("    <script>")[-1].split("</script>", 1)[0]

    def block(start, end):
        return start + script.split(start, 1)[1].split(end, 1)[0]

    production = (
        block("async function fetchAllListItems(", "async function fetchAllObservationReportsSnapshot(")
        + block("function el(", "function markUpdated(")
        + block("let allDevices = [];", "// Latitude/longitude")
        + block("async function fetchDeviceList(", "let createOwnersReady")
    )
    fixture = r"""
      const currentRole = 'viewer';
      let selectedDeviceId = 'EAR-0501';
      const sourceLabel = value => value;
      const showDevice = () => {};
      const markUpdated = () => {};
      let errorStatus;
      const showStatus = (message, error) => { if (error) errorStatus = message; };
      const requests = [];
      const devices = Array.from({length: 501}, (_, i) => ({
        device_id: 'EAR-' + String(501 - i).padStart(4, '0'),
        node_type: 'ear', lifecycle_state: 'active', status: 'online',
        provisioning_state: 'provisioned', management_source: 'local',
        ...(i ? {owner_id:'group-1', owner_type:'group', owner_display_name:'Group One'} : {}),
      }));
      let duplicate = false;
      async function api(path) {
        const query = new URL(path, location.href).searchParams;
        const page = Number(query.get('page'));
        requests.push([page, query.get('snapshot_id')]);
        return {
          items: page === 1 ? devices.slice(0, 500) : [devices[duplicate ? 0 : 500]],
          pagination: {page, page_size:500, total_count:501, total_pages:2,
            snapshot_id:600, order:'newest'},
        };
      }
      (async () => {
        const get = id => document.getElementById(id);
        const assert = (ok, message) => { if (!ok) throw Error(message); };
        const ids = () => [...get('device-list').rows].map(row => row.cells[0].textContent);
        get('device-detail').hidden = false;
        await refreshDevices();
        assert(JSON.stringify(requests) === '[[1,null],[2,"600"]]', 'Snapshot across pages');
        assert(ids().length === 501 && ids()[0] === 'EAR-0001' && ids()[500] === 'EAR-0501', 'Display order');
        assert(document.querySelector('#device-list button').textContent === 'Show device', 'Viewer actions');
        assert(selectedDeviceId === 'EAR-0501' && !get('device-detail').hidden, 'Detail selection retained');
        get('device-filter-owner').value = 'unassigned';
        await refreshDevices();
        assert(ids().join() === 'EAR-0501', 'Unassigned filter preserved');
        duplicate = true;
        await refreshDevices();
        assert(errorStatus?.includes('changed during refresh') && ids().join() === 'EAR-0501',
          'Duplicate page rejected without replacing the prior list');
        document.body.dataset.deviceInventory = 'passed';
      })().catch(error => { document.body.dataset.deviceInventory = error.message; });
    """
    markup = re.sub(r"<script\b[^>]*>.*?</script>", "", markup, flags=re.DOTALL)
    page = tmp_path / "devices.html"
    page.write_text(markup.replace("</body>", f"<script>{production}\n{fixture}</script></body>"))
    result = subprocess.run(
        [
            chrome, "--headless", "--no-sandbox", "--disable-gpu",
            "--disable-dev-shm-usage", "--disable-background-networking",
            f"--user-data-dir={tmp_path / 'profile'}", "--dump-dom", page.as_uri(),
        ],
        capture_output=True, text=True, timeout=30, check=True,
    )
    assert 'data-device-inventory="passed"' in result.stdout, re.search(
        r'data-device-inventory="[^"]*"', result.stdout
    )

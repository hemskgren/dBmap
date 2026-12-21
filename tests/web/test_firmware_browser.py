"""Browser regression for the shared firmware controls using isolated API fixtures."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("profile", ["local", "regional"])
def test_operation_feedback_survives_catalog_refresh_and_tabs(tmp_path, profile):
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if chrome is None:
        pytest.skip("Chrome or Chromium is required")
    markup = (
        ROOT / ("web" if profile == "local" else "regional/web") / "index.html"
    ).read_text()
    markup = re.sub(r"<script\b[^>]*>.*?</script>", "", markup, flags=re.DOTALL)
    scripts = "\n".join(
        (ROOT / path).read_text()
        for path in [
            "packages/sp-status-web/src/status.js",
            "packages/sp-firmware-web/src/firmware.js",
        ]
    )
    fixture = r"""
    const root = document.getElementById('tab-firmware');
    const get = selector => root.querySelector(selector);
    const assert = (condition, message) => { if (!condition) throw Error(message); };
    const upload = get('#firmware-upload-form, #upload-firmware');
    const feedback = get('#firmware-upload-feedback, #upload-result');
    const operation = get('#firmware-catalog-feedback');
    const calls = [];
    let completeUpload;
    const uploadRequest = () => new Promise((resolve, reject) => {
        completeUpload = reject;
    });
    const request = async path => {
      const query = new URL(path, 'https://example.invalid').searchParams;
      calls.push(query);
      const page = Number(query.get('page'));
      return {
        items: [{firmware_id: 'firmware-' + page, status: 'candidate'}],
        counts: {registered: 1, candidate: 2},
        pagination: {page, page_size: 10, order: query.get('order'), snapshot_id: 42, total_count: 21, total_pages: 3},
      };
    };
    (async () => {
      SPFirmware.tabs(root, true);
      const releases = await SPFirmware.registeredReleases(async path => {
        const query = new URL(path, 'https://example.invalid').searchParams;
        const page = Number(query.get('page'));
        assert(query.get('status') === 'registered', 'Registration filters registered releases');
        if (page === 2) assert(query.get('snapshot_id') === '99', 'Registration snapshot');
        const items = Array.from({length: page === 1 ? 200 : 1}, (_, i) => ({
          firmware_id: 'release-' + ((page - 1) * 200 + i),
          status: 'registered', node_type: page === 2 ? 'ear' : 'output', platform: 'esp32s3',
        }));
        return {items, pagination:{page, page_size:200, order:'newest', snapshot_id:99, total_count:201, total_pages:2}};
      });
      assert(releases.find(item => item.node_type === 'ear').firmware_id === 'release-200',
        'Registration can select a compatible release past the first page');

      const pager = SPFirmware.catalogPager(root, request, entries => {
        get('#firmware-catalog-list').textContent = entries[0].firmware_id;
      });
      SPFirmware.bindUpload(upload, feedback, uploadRequest, () => pager.load());
      await pager.load();
      assert(!get('#firmware-catalog-panel').hidden, 'Catalog must open by default');
      get('[data-firmware-tab=upload]').click();
      upload.dispatchEvent(new Event('submit', {cancelable: true}));
      assert(feedback.classList.contains('sp-status-progress'), 'In-progress upload');
      completeUpload(new Error('Invalid firmware manifest'));
      await Promise.resolve();
      assert(feedback.classList.contains('sp-status-error'), 'Failed upload must remain visible');
      assert(feedback.textContent.includes('Invalid firmware manifest'), 'Detailed upload error');
      SPStatus.show(operation, 'warning', 'Candidate needs review');
      get('[data-firmware-tab=catalog]').click();
      await pager.load();
      get('[data-catalog-next]').click();
      await Promise.resolve();
      assert(calls.at(-1).get('snapshot_id') === '42', 'Page uses snapshot');
      get('[data-catalog-previous]').click();
      await Promise.resolve();
      assert(calls.at(-1).get('snapshot_id') === '42', 'Previous page reuses snapshot');
      const filter = get('[data-catalog-status]');
      filter.value = 'registered';
      filter.dispatchEvent(new Event('change'));
      await Promise.resolve();
      assert(calls.at(-1).get('status') === 'registered', 'Status filter is server side');
      get('[data-catalog-order]').value = 'oldest';
      get('[data-catalog-order]').dispatchEvent(new Event('change'));
      await Promise.resolve();
      assert(calls.at(-1).get('order') === 'oldest', 'Sort is server side');
      assert(operation.textContent.includes('Candidate needs review'), 'Catalog operation warning survives refresh');
      assert(get('#firmware-catalog-status').textContent.includes('1 registered'), 'Catalog summary independent');
      get('[data-firmware-tab=upload]').click();
      assert(!feedback.hidden && feedback.textContent.includes('Invalid firmware manifest'), 'Upload error survives tab changes and refresh');
      feedback.querySelector('button').click();
      assert(feedback.hidden, 'Operation feedback explicitly dismissible');
      SPFirmware.tabs(root, false);
      assert(get('#firmware-upload-panel').hidden, 'Reader upload controls hidden');
      const builder = get('[data-firmware-tab=build]');
      assert(Boolean(builder) !== REGIONAL, 'Local-only builder');
      if (builder) assert(builder.hidden, 'Reader builder controls hidden');
      const flash = get('[data-firmware-tab=flash]');
      assert(Boolean(flash) !== REGIONAL, 'Local-only flash sub-tab');
      if (flash) {
        assert(flash.hidden && get('#firmware-flash-panel').hidden, 'Reader cannot navigate to flashing');
        SPFirmware.tabs(root, true);
        assert(!flash.hidden, 'Administrator can navigate to flashing');
        flash.click();
        assert(!get('#firmware-flash-panel').hidden, 'Administrator can view flashing controls');
        SPFirmware.tabs(root, false);
        assert(get('#firmware-flash-panel').hidden, 'Reader role hides active flashing panel');
      }
      document.body.dataset.firmwareTest = 'passed';
    })().catch(error => { document.body.dataset.firmwareTest = error.message; });
    """.replace("REGIONAL", "true" if profile == "regional" else "false")
    page = tmp_path / "firmware.html"
    page.write_text(
        markup.replace("</body>", f"<script>{scripts}\n{fixture}</script></body>")
    )
    result = subprocess.run(
        [
            chrome,
            "--headless",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--disable-background-networking",
            f"--user-data-dir={tmp_path / 'chrome'}",
            "--virtual-time-budget=1500",
            "--dump-dom",
            page.as_uri(),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert 'data-firmware-test="passed"' in result.stdout, re.search(
        r'data-firmware-test="[^"]*"', result.stdout
    )

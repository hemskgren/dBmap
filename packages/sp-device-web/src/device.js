/* Shared Devices tab structure and accessible subtab navigation. */
(function (global) {
  const content = `
          <div class="toolbar">
            <div><div class="refresh-heading"><h2>Devices</h2><time id="devices-updated" hidden></time></div><p id="refresh-status" class="notice" aria-live="polite"></p></div>
            <button id="refresh" class="secondary" type="button">Refresh</button>
          </div>
          <div class="sp-device-subtabs" role="tablist" aria-label="Devices">
            <button type="button" role="tab" id="device-tab-list" data-device-tab="list" aria-controls="device-list-panel" aria-selected="true">Devices</button>
            <button type="button" role="tab" id="device-tab-registration" data-device-tab="registration" aria-controls="device-registration-tab-panel" aria-selected="false" data-admin hidden>Device registration</button>
          </div>
          <div id="device-list-panel" role="tabpanel" aria-labelledby="device-tab-list">
          <div class="overview-grid" aria-live="polite">
            <article class="overview-card"><span>Registered devices</span><strong id="hub-device-count">—</strong></article>
            <article class="overview-card"><span>Devices online</span><strong id="hub-online-count">—</strong></article>
          </div>
          <section>
            <h3>Device state summary</h3>
            <dl id="hub-device-state" class="meta"><dt>Lifecycle</dt><dd>Loading…</dd><dt>Availability</dt><dd>Loading…</dd></dl>
            <h3>Installation summary</h3>
            <dl id="hub-installation-summary" class="meta"><dt>Completed</dt><dd>Loading…</dd><dt>Missing, incomplete, or invalid installations</dt><dd>Loading…</dd></dl>
          </section>
          <section>
            <h2>Device list</h2>
            <div id="device-filters" aria-label="Filter device list">
              <label for="device-filter-type">Type
                <select id="device-filter-type"><option value="">All types</option></select>
              </label>
              <label for="device-filter-status">Status
                <select id="device-filter-status"><option value="">All statuses</option></select>
              </label>
              <label for="device-filter-lifecycle">Lifecycle
                <select id="device-filter-lifecycle"><option value="">All lifecycle states</option></select>
              </label>
              <label for="device-filter-owner">Assigned owner
                <select id="device-filter-owner"><option value="">All owners</option></select>
              </label>
              <button id="usb-console-launch" class="secondary" type="button">USB: Console &amp; Logs</button>
            </div>
            <!-- Keep USB console in the Devices panel, outside the registration subtab. -->
            <dialog id="usb-console-dialog" class="usb-console-dialog" aria-labelledby="usb-console-title">
              <h3 id="usb-console-title">USB: Console &amp; Logs</h3>
              <p class="notice">Live serial at 115200 baud. In-browser log retention is about 460&nbsp;KiB, then oldest lines are dropped.<br>
                <span class="usb-console-notice-aside">Close this before ESP Web Tools or USB provisioning needs the port.</span></p>
              <div class="usb-console-toolbar">
                <div class="actions">
                  <button id="usb-console-open" class="secondary" type="button">Open USB console</button>
                  <button id="usb-console-clear" class="secondary" type="button" disabled>Clear</button>
                  <button id="usb-console-download" class="secondary" type="button" disabled>Download logs</button>
                  <button id="usb-console-close" class="secondary" type="button" disabled>Close console</button>
                  <button id="usb-console-dismiss" class="secondary" type="button">Close</button>
                </div>
                <div class="usb-console-find" aria-label="Highlight log terms">
                  <label>Highlight 1
                    <input id="usb-console-find-0" type="search" enterkeyhint="search" autocomplete="off" spellcheck="false" disabled>
                    <span id="usb-console-find-count-0" class="usb-console-find-count"></span>
                  </label>
                  <label>Highlight 2
                    <input id="usb-console-find-1" type="search" enterkeyhint="search" autocomplete="off" spellcheck="false" disabled>
                    <span id="usb-console-find-count-1" class="usb-console-find-count"></span>
                  </label>
                  <label>Highlight 3
                    <input id="usb-console-find-2" type="search" enterkeyhint="search" autocomplete="off" spellcheck="false" disabled>
                    <span id="usb-console-find-count-2" class="usb-console-find-count"></span>
                  </label>
                </div>
              </div>
              <p id="usb-console-status" class="notice usb-console-hint" role="status">Console is closed.</p>
              <details id="usb-console-comparison" hidden>
                <summary id="usb-console-comparison-title">Changes since Hub snapshot</summary>
                <p id="usb-console-baseline" class="notice"></p>
                <ul id="usb-console-changes"></ul>
              </details>
              <pre id="usb-console-output" aria-live="polite"></pre>
              <div id="usb-console-meter" aria-live="polite">0 lines · 0% · —</div>
            </dialog>
            <div class="table-wrap">
              <table>
                <thead><tr><th>Device</th><th>Type</th><th>Status</th><th>Provisioning</th><th>Lifecycle</th><th>Management</th><th>Assigned owner</th><th>Location</th><th></th></tr></thead>
                <tbody id="device-list" aria-live="polite"></tbody>
              </table>
            </div>
          </section>
          <section id="device-detail" hidden aria-live="polite"></section>
          </div>
          <div id="device-registration-tab-panel" role="tabpanel" aria-labelledby="device-tab-registration" hidden>
          <section id="admin-panel" hidden>
            <div id="device-registration-panel">
              <div class="registration-body">
            <p>USB-first deployment: inspect the ESP chip and MAC, configure owner and firmware, flash, then create the Hub record and provision NVS. Adapter VID/PID is diagnostic only; chip identity comes from the bootloader.</p>
            <div class="actions">
              <button id="inspect-device" class="secondary" type="button">Inspect USB chip</button>
              <span id="usb-inspection-status" class="notice" role="status">USB inspection has not been started.</span>
            </div>
            <dl id="usb-inspection-details" class="meta" hidden></dl>
            <label id="confirm-new-device-label" hidden>
              <input id="confirm-new-device" type="checkbox">
              Chip or dBmap identity could not be fully read; I have verified this is a new supported device and want to continue.
            </label>
            <label id="confirm-replacement-label" hidden>
              <input id="confirm-replacement" type="checkbox">
              I intentionally want a replacement dBmap registration. I will deactivate the existing Hub node first if it may still be operating.
            </label>
            <section id="existing-device-deploy" hidden>
              <h3>Existing device</h3>
              <p id="existing-device-deploy-status" class="notice" role="status">This USB identity is already registered.</p>
              <div class="actions">
                <button id="existing-device-open" class="secondary" type="button">Open device details</button>
              </div>
            </section>
            <form id="create-panel">
              <label for="node-type">Register device
                <select id="node-type">
                  <option value="ear">Ear</option>
                  <option value="output">Output</option>
                </select>
              </label>
              <div id="registration-firmware-choice" hidden>
                <label for="registration-firmware">Firmware release
                  <select id="registration-firmware" disabled><option value="">Loading supported firmware…</option></select>
                </label>
              </div>
              <label for="create-owner-type">Owner type
                <select id="create-owner-type" required disabled>
                  <option value="user">User</option>
                  <option value="group">Group</option>
                </select>
              </label>
              <label for="create-owner-id">Assign owner
                <select id="create-owner-id" required disabled>
                  <option value="">Loading owners…</option>
                </select>
              </label>
              <label for="wifi-ssid">Wi-Fi SSID
                <input id="wifi-ssid" type="text" maxlength="32" autocomplete="off" required>
              </label>
              <label for="wifi-password">Wi-Fi password
                <input id="wifi-password" type="password" autocomplete="new-password" required>
              </label>
              <label for="registration-route">Device call-home route
                <select id="registration-route" required>
                  <option value="local">Local Hub</option>
                </select>
              </label>
              <button type="submit" disabled>Flash firmware (then register)</button>
            </form>
            <p id="registration-firmware-status" class="notice" aria-live="polite">Checking for registered firmware compatible with the selected device type…</p>
            <p id="create-status" class="notice" aria-live="polite">The Wi-Fi password is collected for this step only; it is not sent to or stored by the Hub. The Hub device record is created after a successful flash.</p>
            <section id="registration-flash-step" hidden aria-labelledby="registration-flash-title">
              <h3 id="registration-flash-title">Flash firmware</h3>
              <p>Install the selected firmware with ESP Web Tools before the Hub creates the device record. Leave “Erase device” unchecked unless you intend to wipe NVS.</p>
              <div id="registration-flash-launch"></div>
              <div id="registration-flash-status" class="notice" aria-live="polite">Ready to flash.</div>
              <div class="actions" id="registration-finalize-actions" hidden>
                <button id="registration-finalize-button" type="button">Register device and continue</button>
              </div>
            </section>
            <div id="created-token" hidden role="status"></div>
            <section id="registration-provision-step" hidden aria-labelledby="registration-provision-title">
              <h3 id="registration-provision-title">Provision configuration</h3>
              <p>Close the ESP Web Tools dialog, then send Wi-Fi and Hub settings over USB. After NVS accepts the configuration the firmware restarts itself (no browser reset pulse). Hub online verification stays pending until the board calls home.</p>
              <div class="actions">
                <button id="registration-provision-button" type="button" disabled>Send configuration over USB</button>
                <div id="registration-provision-status" class="notice" aria-live="polite">Flash and register the device first.</div>
              </div>
            </section>
            <details id="build-handoff" hidden>
              <summary>Handoff preview</summary>
              <p class="notice">This allowlisted preview excludes Wi-Fi credentials, the bootstrap token, the Hub access token, and the device API token. The device API token is issued once at HTTPS provisioning and stored only in device NVS.</p>
              <pre id="build-handoff-json"></pre>
            </details>
              </div>
            </div>
          </section>
          </div>
`;
  global.SPDeviceWeb = {
    mount(root) {
      root.innerHTML = content;
      this.setRole(root, false);
      this.select(root, 'list');
      root.querySelectorAll('[data-device-tab]').forEach((button) => {
        button.addEventListener('click', () => this.select(root, button.dataset.deviceTab));
        button.addEventListener('keydown', (event) => {
          if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
          event.preventDefault();
          const buttons = [...root.querySelectorAll('[role="tab"]')].filter((item) => !item.hidden);
          const index = buttons.indexOf(button);
          const target = event.key === 'Home' ? buttons[0] : event.key === 'End' ? buttons.at(-1) :
            buttons[(index + (event.key === 'ArrowLeft' ? -1 : 1) + buttons.length) % buttons.length];
          this.select(root, target.dataset.deviceTab);
          target.focus();
        });
      });
    },
    select(root, name) {
      const registration = name === 'registration' && !root.querySelector('#device-tab-registration').hidden;
      const selected = registration ? 'registration' : 'list';
      for (const [tabName, buttonId, panelId] of [
        ['list', 'device-tab-list', 'device-list-panel'],
        ['registration', 'device-tab-registration', 'device-registration-tab-panel'],
      ]) {
        const button = root.querySelector(`#${buttonId}`);
        const active = selected === tabName;
        button.setAttribute('aria-selected', String(active));
        button.tabIndex = active ? 0 : -1;
        root.querySelector(`#${panelId}`).hidden = !active;
      }
    },
    setRole(root, isAdmin) {
      const registration = root.querySelector('#device-tab-registration');
      registration.hidden = !isAdmin;
      const selected = isAdmin && registration.getAttribute('aria-selected') === 'true' ? 'registration' : 'list';
      this.select(root, selected);
    },
  };
})(window);

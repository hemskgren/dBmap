import shutil
import subprocess

import pytest
from test_regional_web_contract import INDEX


def test_regional_devices_table_and_actions_in_browser(tmp_path):
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if chrome is None:
        pytest.skip("Chrome or Chromium is required")
    fixture = tmp_path / "devices.html"
    html = INDEX.read_text(encoding="utf-8")
    packages = INDEX.parents[2] / "packages"
    shared = "\n".join((packages / name).read_text() for name in [
        "sp-status-web/src/status.js",
        "sp-firmware-web/src/firmware.js",
        "sp-firmware-web/src/builder.js",
    ])
    mock = """
      const deviceCalls = [];
      const registrationAttempts = [];
      const user = {user_id: 'person', display_name: 'Example Member', role: 'member'};
      const group = {group_id: 'team', name: 'Example Team', status: 'active', member_count: 1};
      const liveRoute = {
        https_url: 'https://hub.example', mqtt_host: 'mqtt.example', mqtt_port: 8883,
      };
      const hub = {
        hub_id: 'hub', name: 'Example Hub', https_url: null, mqtt_host: null, mqtt_port: null,
        route_state: 'unverified',
        route_last_error: 'This Local Hub has no public device route. Set its public HTTPS URL, MQTT hostname, MQTT port, and MQTT TLS, then refresh the route.',
      };
      let eligibleGroups = [group];
      let eligibleUsers = [user];
      let device = {
        device_id: 'device-1', display_name: 'West hall', node_type: 'ear', status: 'online',
        provisioning_state: 'provisioned', registration_state: 'registered',
        lifecycle_state: 'active', owner_name: user.display_name, owner_type: 'user',
        owner_id: user.user_id, hub_name: hub.name, hub_id: hub.hub_id, health: 'healthy',
        availability: 'available', sync_state: 'confirmed', source_revision: 2,
        regional_labels: ['work'], can_manage: true,
        member_reference_url: 'https://member.example.test/',
        installation: {latitude: 59.32, longitude: 18.06},
        assignment_history: [{
          owner_type: 'user', owner_id: user.user_id, owner_name: user.display_name,
          valid_from: '2026-11-28T00:00:00Z',
        }],
      };
      const page = (items, current = 1, total = items.length) => ({
        items, pagination: {page: current, total_count: total, total_pages: total, snapshot_id: 17},
      });
      window.fetch = async (path, options) => {
        const url = new URL(path, 'https://regional.example.test');
        switch (url.pathname) {
          case '/api/v1/local-hubs/hub/usb-identity/001122aabbcc': {
            if (url.searchParams.get('reported_hub_id') === 'missing')
              return Response.json({mode: 'unknown', reported_hub_id: 'missing'});
            if (url.searchParams.get('reported_hub_id') === 'hub-2')
              return Response.json({mode: 'blocked', local_device_id: 'EAR-004', management_hub_name: 'Second Hub'});
            return Response.json({mode: 'new'});
          }
          case '/api/v1/local-hubs/hub/usb-identity/f85b1b92901c':
            if (url.searchParams.get('reported_node_id') !== 'EAR-005') throw Error('Missing NVS identity hint');
            return Response.json({mode: 'missing', previous_hub_name: 'sth-hub-01'});
          case '/api/v1/devices/usb-registration': {
            registrationAttempts.push(JSON.parse(options.body));
            if (window.registrationDiscovery === 'unavailable') {
              return Response.json({detail: 'Device registration unavailable. Hub hub is not currently configured to accept external devices. Please contact the Hub administrator and try again later.'}, {status: 422});
            }
            if (!window.confirmRegionalMapping) return Response.json({detail: 'Regional mapping unavailable'}, {status: 409});
            return Response.json({
              device_id: 'mapped', local_device_id: 'EAR-777', display_name: 'EAR-777',
              hub_id: 'hub', bootstrap_token: 'fixture-bootstrap',
              provisioning: {hub_id: 'hub', hub_url: liveRoute.https_url, mqtt_profile: 'external',
                mqtt_host: liveRoute.mqtt_host, mqtt_port: liveRoute.mqtt_port},
            });
          }
          case '/api/v1/auth/login': return Response.json({access_token: 'fixture', user});
          case '/api/v1/local-hubs': return Response.json([hub]);
          case '/api/v1/users': return Response.json(page(eligibleUsers));
          case '/api/v1/groups': {
            const size = Number(url.searchParams.get('page_size'));
            const current = Number(url.searchParams.get('page'));
            const search = url.searchParams.get('search') || '';
            const matches = eligibleGroups.filter((item) => item.name.includes(search));
            const result = page(matches.slice((current - 1) * size, current * size), current, matches.length);
            result.pagination.total_pages = Math.ceil(matches.length / size);
            return Response.json(result);
          }
          case '/api/v1/firmware/catalog': return Response.json({items: [], counts: {registered:0, candidate:0}, pagination: {page:1, page_size:Number(url.searchParams.get("page_size") || 200), order:"newest", total_count:0, total_pages:0, snapshot_id:null}});
          case '/api/v1/firmware/catalog/ear-s3/flash-manifest':
            return Response.json({builds: [{chipFamily: 'ESP32-S3', parts: [{path: 'firmware.bin'}]}]});
          case '/api/v1/firmware/catalog/ear-s3/flash-images/firmware.bin':
            return new Response('invalid image contents', {headers: {'X-Content-SHA256': 'wrong-hash'}});
          case '/api/v1/devices/': {
            if (options?.method === 'POST') {
              const fields = JSON.parse(options.body);
              if (fields.admin_reference_url !== undefined || fields.owner_id !== user.user_id) {
                throw Error('Unexpected registration payload');
              }
              return Response.json({request_id: 'test-request', device_id: device.device_id});
            }
            deviceCalls.push(url.searchParams);
            const current = Number(url.searchParams.get('page'));
            return Response.json(page([
              current === 1 ? device : {...device, display_name: 'East hall'},
            ], current, 2));
          }
          case '/api/v1/devices/device-1': return Response.json(device);
          case '/api/v1/devices/device-1/metadata': {
            const fields = JSON.parse(options.body);
            if (fields.owner_id !== 'team' || Object.keys(fields).length !== 2) {
              throw Error('Unexpected ownership payload');
            }
            device = {...device, ...fields, owner_name: group.name};
            return Response.json(device);
          }
          default: throw Error('Unexpected request ' + path);
        }
      };
      window.confirm = () => true;
      const mockSerial = new EventTarget();
      Object.defineProperty(navigator, 'serial', {value: mockSerial});
      mockSerial.requestPort = async () => {
        let pending;
        let calls = 0;
        return {
          open: async ({baudRate}) => { if (baudRate !== 115200) throw Error('Wrong baud rate'); },
          close: async () => {},
          readable: {getReader: () => ({
            read: () => calls++ === 0
              ? Promise.resolve({value: new TextEncoder().encode('node_id=EAR-001 uptime_s=5\\n')})
              : new Promise((resolve) => { pending = resolve; }),
            cancel: async () => pending({done: true}),
            releaseLock: () => {},
          })},
        };
      };
    """
    checks = r"""
      const pageErrors = [];
      window.addEventListener('unhandledrejection', (event) => pageErrors.push(String(event.reason)));
      window.addEventListener('error', (event) => pageErrors.push(event.message));
      const expect = (value, message) => { if (!value) throw Error(message); };
      const waitFor = async (condition, message) => {
        for (let i = 0; i < 100; i++) {
          if (condition()) return;
          await new Promise((resolve) => setTimeout(resolve, 10));
        }
        throw Error(message);
      };
      const change = (select) => select.dispatchEvent(new Event('change', {bubbles: true}));
      (async () => {
        $('#login').dispatchEvent(new Event('submit', {cancelable: true}));
        await waitFor(() => $('#device-list').rows.length, 'Devices did not load');
        $('[data-tab=devices]').click();
        expect($('#device-list').textContent.includes('West hall'), 'Readable device name');
        expect($('#device-list').textContent.includes('Example Member (U)'), 'Readable individual owner name');
        $('#devices-next').click();
        await waitFor(() => $('#device-list').textContent.includes('East hall'), 'Next device page');
        expect(deviceCalls.at(-1).get('snapshot_id') === '17', 'Next page must reuse the snapshot');
        $('#devices-previous').click();
        await waitFor(() => $('#device-list').textContent.includes('West hall'), 'Previous device page');
        $('#device-list button').click();
        await waitFor(() => $('#device-detail .detail-grid'), 'Device details did not load');
        expect($('#device-detail').textContent.includes('59.32'), 'Installation coordinates');
        expect($('#device-detail').textContent.includes('Device metadata'), 'Device metadata heading');
        expect(!$('#device-detail [name=admin_reference_url]'), 'Admin field hidden from member');
        expect($('#device-detail [name=member_reference_url]').value.includes('member.example'),
          'Member reference is visible');
        const deactivate = Array.from($('#device-detail').querySelectorAll('button'))
          .find((button) => button.textContent === 'Deactivate');
        expect(deactivate && !deactivate.disabled, 'Deactivate is sent to the owning Local Hub');
        expect($('#device-detail').textContent.includes('owning Local Hub'), 'Local Hub remains authoritative');
        const owner = Array.from($('#device-detail').querySelectorAll('details'))
          .find((details) => details.querySelector('summary').textContent === 'Manage ownership');
        owner.open = true;
        const editor = owner.querySelector('form');
        editor.elements.owner_type.value = 'group';
        change(editor.elements.owner_type);
        await waitFor(() => editor.elements.owner_id.options.length === 2, 'Group page did not load');
        editor.elements.owner_id.value = 'team';
        editor.requestSubmit();
        await waitFor(() => $('#device-detail').textContent.includes('Regional ownership transferred'),
          'Ownership transfer completion');
        expect($('#device-detail [name=regional_labels]').value === 'work', 'Tags after transfer');
        expect($('#device-detail').textContent.includes('Example Team (G)'), 'Readable group owner name');
        expect(!$('#register-device [name=display_name]') && !$('#usb-register-device [name=display_name]'),
          'Local Hub allocates device names');
        expect(!$('#manual-registration').open && !$('#device-provisioning').open,
          'Registration workflows are separately collapsed');
        eligibleGroups = [];
        eligibleUsers = [user];
        expect($('#manual-registration').hidden, 'Manual registration is hidden from a member');
        state.hubs = [hub, {...hub, hub_id: 'hub-2', name: 'Second Hub'}];
        render();

        eligibleGroups = Array.from({length: 21}, (_, i) => ({...group, group_id: 'team-' + i, name: 'Team ' + i}));
        const usb = $('#usb-register-device');
        expect(!$('#firmware-flash-panel') && !$('[data-firmware-tab=flash]') && $('#device-provisioning').hidden,
          'Regional has no Firmware flashing tab and members cannot access USB registration');
        $('#device-provisioning').open = true;
        await waitFor(() => usb.elements.owner_id.value, 'USB owner choices');
        expect(!usb.elements.owner_type.hidden, 'Multiple eligible owner types show the selection control');
        usb.elements.owner_type.value = 'group';
        change(usb.elements.owner_type);
        const picker = usb.querySelector('[data-owner-picker]');
        await waitFor(() => !picker.querySelector('[data-next]').disabled, 'Group picker has another page');
        expect(!picker.hidden && !usb.elements.owner_id.value, 'One item in eligibility probe did not select an owner');
        picker.querySelector('[data-next]').click();
        await waitFor(() => !usb.elements.owner_id.disabled && usb.elements.owner_id.options.length === 2,
          'Last owner page contains one choice');
        expect(!picker.hidden && !usb.elements.owner_id.value, 'Single item on a later page stays selectable');
        usb.elements.owner_id.value = 'team-20';
        usb.elements.hub_id.value = 'hub';
        change(usb.elements.hub_id);
        state.user = {...state.user, role: 'admin'};
        render();
        $('#tab-devices').hidden = false;
        $('#tab-firmware').hidden = true;
        expect(!$('#device-provisioning').hidden, 'Administrator can access USB registration in Devices');
        for (const [reportedHub, message] of [
          ['hub-2', 'EAR-004 is managed by Second Hub'],
        ]) {
          inspectedChip = {chipFamily: 'esp32s3', mac: '001122aabbcc',
            identity: {deviceId: 'EAR-004', hubId: reportedHub}};
          await resolveInspectedChip();
          expect($('#usb-inspection-status').textContent.includes(message), 'USB inspection shows verified Hub status');
        }
        inspectedChip = {chipFamily: 'esp32s3', mac: '001122aabbcc',
          identity: {deviceId: 'EAR-004', hubId: 'missing'}};
        await resolveInspectedChip();
        expect(inspectedChip.lookup.mode === 'unknown' && $('#flash').disabled &&
          !$('#confirm-replacement-label').hidden &&
          $('#confirm-replacement-text').textContent.includes('may still be active'),
          'An unknown reported Hub can be registered after confirmation');
        inspectedChip = {chipFamily: 'esp32s3', mac: '001122aabbcc', identity: null};
        await resolveInspectedChip();
        expect(inspectedChip.lookup.mode === 'new', 'A board without an app identity is checked by MAC');
        inspectedChip = {chipFamily: 'esp32s3', mac: 'f85b1b92901c',
          identity: {deviceId: 'EAR-005', hubId: 'local-01'}};
        await resolveInspectedChip();
        expect(inspectedChip.hubId === 'hub' && inspectedChip.lookup.mode === 'missing',
          'A deleted Local registration is eligible for new registration');
        expect(!$('#confirm-replacement-label').hidden &&
          $('#usb-inspection-status').textContent.includes('Previous registration not found on sth-hub-01'),
          'EAR-005 requires explicit confirmation');
        const firmware = $('#provision-firmware');
        const compatible = {
          firmware_id: 'ear-s3', firmware_version: '1', node_type: 'ear',
          status: 'registered', platform: 'ESP32-S3',
        };
        state.firmware = [
          {...compatible, firmware_id: 'ear-wrong-chip', platform: 'ESP32'},
          {...compatible, firmware_id: 'ear-candidate', status: 'candidate'},
        ];
        renderRegistrationFirmware();
        expect(firmware.disabled && $('#flash').disabled &&
          firmware.nextElementSibling.textContent.includes('No registered firmware'),
          'Incompatible releases and candidates do not enable flashing');
        state.firmware.push(compatible);
        renderRegistrationFirmware();
        expect(usb.elements.node_type.hidden && usb.elements.node_type.value === 'ear' &&
          firmware.hidden && firmware.value === compatible.firmware_id && $('#flash').disabled,
          'One compatible family and release are selected and submitted normally');
        inspectedChip.lookup = {mode: 'replace', local_device_id: 'EAR-OLD'};
        syncFlashControl();
        expect($('#flash').disabled, 'Replacement requires explicit confirmation');
        $('#confirm-replacement').checked = true;
        change($('#confirm-replacement'));
        expect(!$('#flash').disabled, 'Replacement confirmation unlocks flash preparation');
        inspectedChip.lookup = {mode: 'new'};
        state.firmware.push({...compatible, firmware_id: 'ear-s3-other'});
        renderRegistrationFirmware();
        expect(!firmware.hidden && firmware.options.length === 3, 'Multiple eligible releases show the existing picker');
        inspectedChip = null;
        renderRegistrationFirmware();
        expect($('#flash').disabled && firmware.nextElementSibling.textContent.includes('Inspect the USB chip'),
          'Clearing inspection disables flashing and explains what is needed');
        $('#usb-console-launch').click();
        await waitFor(() => $('#usb-console-output').textContent.includes('EAR-001'), 'USB console logs');
        $('#usb-console-dismiss').click();
        await waitFor(() => $('#usb-console-open').disabled === false, 'USB port released');
        // The flasher sends its result from the dialog attached to document.body.
        const flashDialog = document.createElement('div');
        const provisioned = document.createElement('div');
        const encodeLine = (text) => ({value: new TextEncoder().encode(text + '\n')});
        let serialOpens = 0;
        let writes = 0;
        let reads = 0;
        let requestId;
        let provisioningReady = false;
        const provisionPort = {
          open: async () => { serialOpens++; reads = 0; },
          close: async () => {},
          setSignals: async () => {},
          readable: {getReader: () => ({
            read: async () => !provisioningReady ? {done: true} : ++reads === 1
              ? encodeLine('SP_PROVISION_READY')
              : encodeLine('SP_PROVISION_RESULT:' + JSON.stringify({
                request_id: requestId, status: 'accepted',
              })),
            cancel: async () => {},
            releaseLock: () => {},
          })},
          writable: {getWriter: () => ({
            write: async (bytes) => {
              const request = JSON.parse(new TextDecoder().decode(bytes));
              requestId = request.request_id;
              const cfg = request.configuration;
              expect(request.protocol === 1 && request.operation === 'configure', 'Local wire protocol');
              expect(cfg.hub_id === 'hub' && cfg.hub_url === 'https://hub.example' &&
                cfg.mqtt_profile === 'external' && cfg.mqtt_host === 'mqtt.example' &&
                cfg.mqtt_port === 8883, 'Live discovery route is written to NVS');
              expect(cfg.bootstrap_token === 'fixture-bootstrap' && cfg.ssid === 'Test Wi-Fi' &&
                cfg.wifi_password === 'fixture-wifi',
                'USB receives Local-issued token and Wi-Fi');
              writes++;
            },
            releaseLock: () => {},
          })},
        };
        inspectedChip = {chipFamily: 'esp32s3', mac: 'f85b1b92901c',
          identity: {deviceId: 'EAR-005', hubId: 'local-01'}};
        state.firmware = [compatible];
        await resolveInspectedChip();
        renderRegistrationFirmware();
        expect($('#flash').disabled, 'Missing registration confirmation is required before flashing');
        $('#confirm-replacement').checked = true;
        $('#confirm-replacement').dispatchEvent(new Event('change', {bubbles: true}));
        expect(!$('#flash').disabled, 'Explicit confirmation allows flash preparation');
        inspectedSerialPort = provisionPort;
        usb.requestSubmit();
        await waitFor(() => $('#install-status').textContent.includes('image integrity check failed'),
          'Firmware image hash mismatch');
        expect(registrationAttempts.length === 0 && serialOpens === 0,
          'Unverified firmware does not register or start provisioning');
        registrationDraft = {port: provisionPort, flashButton: provisioned,
          firmwareId: firmware.value, fields: {node_type: 'ear', hub_id: 'hub',
            owner_type: usb.elements.owner_type.value, owner_id: usb.elements.owner_id.value,
            reported_node_id: 'EAR-005', reported_hub_id: 'local-01',
            confirm_missing_identity: true, replaces_node_id: null, attempt_id: 'same-attempt'}};
        document.body.append(flashDialog);
        const signal = (state) => flashDialog.dispatchEvent(new CustomEvent('installation-state-changed', {
          detail: {state}, bubbles: true,
        }));
        flashDialog.port = {};
        signal('finished');
        expect($('#registration-provision-step').hidden, 'Ignore a flash result from a different port');
        flashDialog.port = provisionPort;
        signal('error');
        signal('cancelled');
        expect($('#registration-provision-step').hidden && registrationAttempts.length === 0,
          'Failed and cancelled flash do not register');
        signal('finished');
        expect(!$('#registration-provision-step').hidden && registrationAttempts.length === 0,
          'A successful flash alone still does not register');
        expect($('#write-nvs').disabled, 'Wi-Fi is required');
        $('#wifi-ssid').value = 'Test Wi-Fi';
        $('#wifi-password').value = 'fixture-wifi';
        $('#wifi-ssid').dispatchEvent(new Event('input'));
        $('#write-nvs').click();
        await waitFor(() => $('#install-status').textContent.includes('connection closed'),
          'No firmware provisioning prompt');
        expect(registrationAttempts.length === 0 && writes === 0, 'Missing prompt prevents creation');
        await waitFor(() => !$('#write-nvs').disabled, 'Serial connection released');
        provisioningReady = true;
        $('#write-nvs').click();
        await waitFor(() => $('#install-status').textContent.includes('Regional mapping unavailable'),
          'Failed Regional mapping');
        expect(registrationAttempts.length === 1 && writes === 0, 'Mapping failure blocks NVS');
        expect(hub.https_url === null && hub.route_state === 'unverified',
          'Register device calls live discovery from an unverified cache');
        await waitFor(() => !$('#write-nvs').disabled, 'Serial connection released after mapping failure');
        window.registrationDiscovery = 'unavailable';
        $('#write-nvs').click();
        await waitFor(() => $('#install-status').textContent.includes('contact the Hub administrator'),
          'Community route error');
        expect(!$('#install-status').textContent.includes('MQTT') &&
          !$('#install-status').textContent.includes('Local Hub') &&
          !$('#install-status').textContent.includes('public HTTPS'),
          'Community route error hides administrator instructions');
        expect(registrationAttempts.length === 2 && writes === 0, 'Failed live discovery blocks NVS');
        await waitFor(() => !$('#write-nvs').disabled, 'Serial connection released after route failure');
        window.registrationDiscovery = '';
        window.confirmRegionalMapping = true;
        $('#write-nvs').click();
        await waitFor(() => $('#install-status').textContent.includes('accepted the NVS configuration'),
          'Regional NVS acknowledgment');
        expect(writes === 1 && serialOpens === 4 && $('#wifi-password').value === '',
          'One acknowledged write and Wi-Fi secret cleared');
        expect(registrationAttempts.length === 3 && registrationAttempts.every((attempt) =>
          attempt.attempt_id === 'same-attempt' && attempt.confirm_missing_identity && attempt.replaces_node_id === null),
          'Recovery reuses the same attempt without passing an existing replacement ID');
        expect($('#install-status').textContent.includes('pending confirmation'),
          'NVS success only confirms the board write');
        document.body.dataset.testResult = 'passed';
      })().catch((error) => { document.body.dataset.testResult = error.message + ' | ' + $('#install-status').textContent + ' | ' + pageErrors.join(', '); });
    """
    fixture.write_text(
        html.replace("<script>", f"<script>{shared}\n{mock}</script><script>", 1)
        .replace("</body>", f"<script>{checks}</script></body>"),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            chrome, "--headless", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
            "--disable-background-networking", f"--user-data-dir={tmp_path / 'profile'}",
            "--window-size=1280,900", "--virtual-time-budget=10000", "--dump-dom", fixture.as_uri(),
        ],
        capture_output=True, text=True, timeout=30, check=True,
    )
    body = result.stdout.split("<body", 1)[1].split(">", 1)[0]
    assert 'data-test-result="passed"' in body, body

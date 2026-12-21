/* Shared Firmware Builder UI. The host supplies its authenticated session. */
window.createSPFirmwareBuilder = function ({publicBasePath, token, isAdmin, formatSeen, formatBytes}) {
  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }
  let firmwareBuildPollTimer = null;
  let firmwareBuildInProgress = false;
  let firmwareBuildJobs = [];
  let firmwareBuildPage = 0;
  let firmwareBuildSnapshot = null;
  let jobsRequest = 0;
  let firmwareBuildsShowDeleted = false;
  const FIRMWARE_BUILD_PAGE_SIZE = 5;
  const expandedFirmwareBuildLogs = new Set();
  const firmwareBuildLogCache = new Map();
  const firmwareBuildLogLoads = new Map();
  const firmwareBuildStatuses = new Map();

  async function firmwareBuilderApi(path, options = {}) {
    const response = await fetch(`${publicBasePath}${path}`, {
      ...options,
      headers: {
        Authorization: `Bearer ${token()}`,
        ...(options.headers || {}),
      },
      cache: 'no-store',
    });
    const contentType = response.headers.get('content-type') || '';
    let result;
    if (contentType.includes('application/json')) {
      result = await response.json();
    } else {
      const body = await response.text();
      const detail = contentType.includes('text/html')
        ? new DOMParser().parseFromString(body, 'text/html').querySelector('main')?.textContent.replace(/\s+/g, ' ').trim()
        : body.trim();
      result = { detail: detail || `Builder request failed (${response.status}).` };
    }
    if (!response.ok) throw SPStatus.responseError(response, result);
    return result;
  }

  function syncFirmwareBuildProfiles() {
    const targetSelect = document.getElementById('firmware-build-target');
    const select = document.getElementById('firmware-build-profile');
    const profiles = JSON.parse(targetSelect.selectedOptions[0]?.dataset.profiles || '[]');
    const pendingTarget = sessionStorage.getItem('dbmap-pending-build-target');
    const selected = pendingTarget
      ? sessionStorage.getItem('dbmap-pending-build-profile') || ''
      : select.value;
    select.replaceChildren(new Option('Target defaults', ''));
    for (const profile of profiles) select.append(new Option(profile.label, profile.id));
    // Keep an uncertain request retryable even if the target list changed.
    if (pendingTarget && selected && !profiles.some(profile => profile.id === selected)) {
      select.append(new Option(selected, selected));
    }
    select.value = [...select.options].some(option => option.value === selected) ? selected : '';
    document.getElementById('firmware-build-profile-label').hidden = select.options.length === 1;
    select.disabled = Boolean(pendingTarget) || firmwareBuildInProgress;
  }

  function syncFirmwareBuildActionButtons() {
    const targetSelect = document.getElementById('firmware-build-target');
    const buildButton = document.getElementById('start-firmware-build');
    const listButton = document.getElementById('list-firmware-dbmap-config');
    const disabled = firmwareBuildInProgress || !targetSelect.value;
    buildButton.disabled = disabled;
    listButton.disabled = disabled;
    document.getElementById('firmware-build-profile').disabled = disabled || Boolean(sessionStorage.getItem('dbmap-pending-build-target'));
  }

  async function refreshFirmwareBuildTargets() {
    const targetSelect = document.getElementById('firmware-build-target');
    const status = document.getElementById('firmware-build-status');
    const button = document.getElementById('start-firmware-build');
    const listButton = document.getElementById('list-firmware-dbmap-config');
    const selectedTarget = targetSelect.value;
    button.disabled = true;
    listButton.disabled = true;
    try {
      const targets = await SPFirmware.allItems(firmwareBuilderApi, '/api/v1/firmware/targets', 'id');
      targetSelect.replaceChildren(new Option('Select a build target', ''));
      for (const target of targets) {
        const option = new Option(
          `${target.id} · ${target.node_type || 'device'} · ${target.chip} · ${target.hardware_revision} · firmware ${target.firmware_series}.x · ESP-IDF ${target.esp_idf_version}`,
          target.id,
        );
        option.dataset.profiles = JSON.stringify(target.diagnostic_profiles || []);
        targetSelect.append(option);
      }
      const pendingTarget = sessionStorage.getItem('dbmap-pending-build-target');
      const selected = pendingTarget || selectedTarget;
      if (selected && targets.some((target) => target.id === selected)) targetSelect.value = selected;
      syncFirmwareBuildProfiles();
      syncFirmwareBuildActionButtons();
      status.textContent = targets.length
        ? 'Optional builder is available. Builds contain no device-specific credentials.'
        : 'The builder reports no supported firmware targets.';
      status.className = targets.length ? 'notice' : 'notice error';
    } catch (error) {
      targetSelect.replaceChildren(new Option('Builder unavailable', ''));
      syncFirmwareBuildProfiles();
      button.disabled = true;
      listButton.disabled = true;
      const builderStopped = error.message.includes('Optional firmware builder is not running');
      status.textContent = builderStopped
        ? error.message
        : `Optional builder unavailable. ${error.message}`;
      status.className = builderStopped ? 'notice' : 'notice error';
    }
  }

  async function listFirmwareDbmapConfig() {
    const targetSelect = document.getElementById('firmware-build-target');
    const status = document.getElementById('firmware-build-feedback');
    const panel = document.getElementById('firmware-dbmap-config-panel');
    const output = document.getElementById('firmware-dbmap-config-output');
    const listButton = document.getElementById('list-firmware-dbmap-config');
    if (!targetSelect.value) {
      SPStatus.show(status, 'error', 'Select a supported build target first.');
      return;
    }
    listButton.disabled = true;
    const target = targetSelect.value;
    const profile = document.getElementById('firmware-build-profile').value;
    const query = profile ? `?profile=${encodeURIComponent(profile)}` : '';
    SPStatus.show(status, 'progress', `Resolving build preview for ${target}…`);
    try {
      const config = await firmwareBuilderApi(
        `/api/v1/firmware/targets/${encodeURIComponent(target)}/dbmap-config${query}`,
      );
      if (target !== targetSelect.value || profile !== document.getElementById('firmware-build-profile').value) return;
      output.textContent = JSON.stringify(config, null, 2);
      panel.hidden = false;
      panel.open = true;
      const highlightCount = Array.isArray(config.highlights) ? config.highlights.length : 0;
      SPStatus.show(status, 'success', highlightCount
        ? `Listed config for ${targetSelect.value} (${highlightCount} value(s) differ from Kconfig defaults). Review before building.`
        : `Listed config for ${targetSelect.value}. Review before building.`);
    } catch (error) {
      SPStatus.show(status, 'error', `Could not list config: ${error.message}`);
    } finally {
      syncFirmwareBuildActionButtons();
    }
  }

  function firmwareBuildLogTitle(status) {
    if (status === 'succeeded') return 'Full successful build log';
    if (status === 'failed') return 'Full failed build log';
    return 'Build log';
  }

  function updateFirmwareBuildPager(visibleCount, deletedCount) {
    const toolbar = document.getElementById('firmware-build-toolbar');
    const showDeletedLabel = document.getElementById('firmware-builds-show-deleted-label');
    const previous = document.getElementById('firmware-builds-previous');
    const next = document.getElementById('firmware-builds-next');
    const label = document.getElementById('firmware-builds-page');
    toolbar.hidden = visibleCount === 0 && deletedCount === 0;
    showDeletedLabel.hidden = deletedCount === 0;
    const start = visibleCount === 0 ? 0 : firmwareBuildPage * FIRMWARE_BUILD_PAGE_SIZE + 1;
    const end = Math.min(visibleCount, (firmwareBuildPage + 1) * FIRMWARE_BUILD_PAGE_SIZE);
    const hiddenNote = deletedCount > 0 && !firmwareBuildsShowDeleted
      ? ` · ${deletedCount} deleted hidden`
      : '';
    label.textContent = visibleCount
      ? `${start}–${end} of ${visibleCount}${hiddenNote}`
      : `${deletedCount} deleted hidden`;
    const paged = visibleCount > FIRMWARE_BUILD_PAGE_SIZE;
    previous.hidden = !paged;
    next.hidden = !paged;
    previous.disabled = firmwareBuildPage <= 0;
    next.disabled = end >= visibleCount;
  }

  function renderFirmwareBuilds(result) {
    firmwareBuildJobs = result.items;
    firmwareBuildInProgress = result.active_count > 0;
    syncFirmwareBuildActionButtons();
    updateFirmwareBuildPager(result.pagination.total_count, result.deleted_count);
    const list = document.getElementById('firmware-build-jobs');
    const pageJobs = firmwareBuildJobs;
    if (!pageJobs.length) {
      const message = result.deleted_count && !firmwareBuildsShowDeleted ? 'Deleted builds are hidden.' : 'No firmware builds yet.';
      list.replaceChildren(el('p', message, 'notice'));
      return;
    }
    const jobs = pageJobs;
    const jobIds = new Set(jobs.map((job) => job.id));
    for (const row of list.querySelectorAll('article[data-build-id]')) {
      if (!jobIds.has(row.dataset.buildId)) row.remove();
    }
    for (const placeholder of list.querySelectorAll(':scope > p')) placeholder.remove();
    jobs.forEach((job, index) => {
      const previousStatus = firmwareBuildStatuses.get(job.id);
      const statusChanged = previousStatus !== undefined && previousStatus !== job.status;
      firmwareBuildStatuses.set(job.id, job.status);
      let row = list.querySelector(`article[data-build-id="${job.id}"]`);
      if (!row) {
        row = el('article', undefined, 'firmware-build-job');
        row.dataset.buildId = job.id;
        row.append(
          el('strong', '', undefined),
          el('span', '', undefined),
          el('p', '', 'notice error'),
          el('span', '', undefined),
        );
        row.children[0].dataset.buildStatus = '';
        row.children[1].dataset.buildStarted = '';
        row.children[2].dataset.buildError = '';
        row.children[3].dataset.buildArtifact = '';
        const actions = el('div', undefined, 'actions');
        for (const [label, kind, className] of [
          ['Download firmware ZIP', 'artifact', 'secondary'],
          ['Download matching metadata JSON', 'metadata', 'secondary'],
        ]) {
          const button = el('button', label, className);
          button.type = 'button';
          button.addEventListener('click', () => downloadFirmwareBuildFile(job.id, kind));
          button.dataset.buildAction = kind;
          actions.append(button);
        }
        const deleteArtifact = el('button', 'Delete artifact', 'danger');
        deleteArtifact.type = 'button';
        deleteArtifact.dataset.buildAction = 'delete-artifact';
        deleteArtifact.addEventListener('click', () => deleteFirmwareBuild(job.id));
        actions.append(deleteArtifact);
        const removeFailed = el('button', 'Remove failed build', 'danger');
        removeFailed.type = 'button';
        removeFailed.dataset.buildAction = 'remove-failed';
        removeFailed.addEventListener('click', () => deleteFirmwareBuild(job.id));
        actions.append(removeFailed);
        row.append(actions);
        const logDetails = document.createElement('details');
        logDetails.className = 'firmware-build-log';
        logDetails.dataset.buildLog = job.id;
        logDetails.open = expandedFirmwareBuildLogs.has(job.id);
        logDetails.append(el('summary', 'Build log'));
        const refreshLog = el('button', 'Refresh log', 'secondary');
        refreshLog.type = 'button';
        refreshLog.addEventListener('click', (event) => {
          event.preventDefault();
          event.stopPropagation();
          loadFirmwareBuildLog(job.id, logDetails.querySelector('pre'), true);
        });
        const logOutput = document.createElement('pre');
        logOutput.textContent = firmwareBuildLogCache.get(job.id) || 'Expand to load the full build log.';
        logDetails.append(refreshLog, logOutput);
        logDetails.addEventListener('toggle', () => {
          if (logDetails.open) {
            expandedFirmwareBuildLogs.add(job.id);
            logDetails.dataset.lastRefreshAt = String(Date.now());
            loadFirmwareBuildLog(job.id, logOutput, true);
          } else {
            expandedFirmwareBuildLogs.delete(job.id);
          }
        });
        const diagnosticDetails = document.createElement('details');
        diagnosticDetails.dataset.buildDiagnostics = '';
        diagnosticDetails.append(
          el('summary', 'Requested, preview and generated diagnostic settings'),
          document.createElement('pre'),
        );
        row.append(diagnosticDetails, logDetails);
      }
      const diagnosticDetails = row.querySelector('[data-build-diagnostics]');
      diagnosticDetails.hidden = !job.diagnostics;
      diagnosticDetails.querySelector('pre').textContent = job.diagnostics
        ? JSON.stringify(job.diagnostics, null, 2)
        : '';
      row.querySelector('[data-build-status]').textContent = `${job.target}${job.profile ? ` · ${job.profile}` : ''}${job.hardware_revision ? ` · ${job.hardware_revision}` : ''}${job.firmware_version ? ` · ${job.firmware_version}` : ''}${job.esp_idf_version ? ` · ESP-IDF ${job.esp_idf_version}` : ''} · ${job.status} · ${job.stage}`;
      row.querySelector('[data-build-started]').textContent = `Build ${job.id} · started ${formatSeen(new Date((job.started_at || job.created_at) * 1000))}`;
      const error = row.querySelector('[data-build-error]');
      error.textContent = job.error || "";
      error.hidden = !error.textContent;
      error.title = error.textContent;
      const artifact = row.querySelector('[data-build-artifact]');
      artifact.textContent = job.artifact
        ? `SHA-256 ${job.artifact.sha256} · ${formatBytes(job.artifact.size_bytes)}`
        : '';
      artifact.hidden = !job.artifact;
      row.querySelector('[data-build-action="artifact"]').hidden = !job.artifact;
      row.querySelector('[data-build-action="metadata"]').hidden = !job.artifact;
      row.querySelector('[data-build-action="delete-artifact"]').hidden = !job.artifact;
      row.querySelector('[data-build-action="remove-failed"]').hidden = job.status !== 'failed';
      const logDetails = row.querySelector('details[data-build-log]');
      logDetails.querySelector('summary').textContent = firmwareBuildLogTitle(job.status);
      if (logDetails.open) {
        expandedFirmwareBuildLogs.add(job.id);
        const lastRefresh = Number(logDetails.dataset.lastRefreshAt || 0);
        const liveRefreshDue = job.status === 'running' && Date.now() - lastRefresh >= 5000;
        if (statusChanged || liveRefreshDue) {
          logDetails.dataset.lastRefreshAt = String(Date.now());
          loadFirmwareBuildLog(job.id, logDetails.querySelector('pre'), true);
        }
      }
      const currentAtIndex = list.children[index];
      if (currentAtIndex !== row) {
        list.insertBefore(row, currentAtIndex || null);
      }
    });
  }

  async function loadFirmwareBuildLog(jobId, output, refresh = false) {
    if (!refresh && firmwareBuildLogCache.has(jobId)) {
      output.textContent = firmwareBuildLogCache.get(jobId);
      return;
    }
    if (firmwareBuildLogLoads.has(jobId)) {
      output.textContent = await firmwareBuildLogLoads.get(jobId);
      return;
    }
    output.textContent = 'Loading full build log…';
    const request = (async () => {
      const response = await fetch(
        `${publicBasePath}/api/v1/firmware/builds/${encodeURIComponent(jobId)}/log`,
        { headers: { Authorization: `Bearer ${token()}` }, cache: 'no-store' },
      );
      const body = await response.text();
      if (response.status === 404) {
        const message = 'No full log was saved for this build. Full logs are available for builds started after the builder update.';
        firmwareBuildLogCache.set(jobId, message);
        return message;
      }
      if (!response.ok) throw new Error(body.trim() || `Build log request failed (${response.status}).`);
      firmwareBuildLogCache.set(jobId, body || 'No build output was recorded.');
      return firmwareBuildLogCache.get(jobId);
    })();
    firmwareBuildLogLoads.set(jobId, request);
    try {
      output.textContent = await request;
    } catch (error) {
      output.textContent = `Could not load build log: ${error.message}`;
    } finally {
      firmwareBuildLogLoads.delete(jobId);
    }
  }

  async function refreshFirmwareBuilds() {
    if (!isAdmin()) return;
    const request = ++jobsRequest;
    const list = document.getElementById('firmware-build-jobs');
    try {
      const params = new URLSearchParams({
        page: firmwareBuildPage + 1, page_size: FIRMWARE_BUILD_PAGE_SIZE,
        status: firmwareBuildsShowDeleted ? 'all' : 'not_deleted',
      });
      if (firmwareBuildPage > 0 && firmwareBuildSnapshot !== null) params.set('snapshot_id', firmwareBuildSnapshot);
      const result = await firmwareBuilderApi('/api/v1/firmware/builds?' + params);
      if (request !== jobsRequest || !isAdmin()) return;
      firmwareBuildSnapshot = result.pagination.snapshot_id;
      if (firmwareBuildPage > 0 && firmwareBuildPage >= result.pagination.total_pages) {
        firmwareBuildPage = Math.max(0, result.pagination.total_pages - 1);
        return refreshFirmwareBuilds();
      }
      renderFirmwareBuilds(result);
      if (firmwareBuildPollTimer) window.clearTimeout(firmwareBuildPollTimer);
      if (result.active_count > 0) {
        firmwareBuildPollTimer = window.setTimeout(refreshFirmwareBuilds, 3000);
      }
    } catch (error) {
      if (request !== jobsRequest || !isAdmin()) return;
      const builderStopped = error.message.includes('Optional firmware builder is not running');
      const message = builderStopped
        ? 'Build history will appear when the optional firmware builder is started.'
        : `Could not load builder history: ${error.message}`;
      firmwareBuildJobs = [];
      document.getElementById('firmware-build-toolbar').hidden = true;
      list.replaceChildren(el('p', message, builderStopped ? 'notice' : 'notice error'));
    }
  }

  async function startFirmwareBuild() {
    const targetSelect = document.getElementById('firmware-build-target');
    const pendingTarget = sessionStorage.getItem('dbmap-pending-build-target');
    const target = pendingTarget || targetSelect.value;
    const profile = pendingTarget
      ? sessionStorage.getItem('dbmap-pending-build-profile') || ''
      : document.getElementById('firmware-build-profile').value;
    const button = document.getElementById('start-firmware-build');
    const status = document.getElementById('firmware-build-feedback');
    if (!target || !isAdmin()) return;
    if (targetSelect.value !== target) {
      targetSelect.value = target;
      SPStatus.show(status, 'error', `Retry the uncertain request for ${target} before starting a different build.`);
      return;
    }
    if (!window.confirm(`Build a generic ${target} image using ${profile || 'target defaults'}? The build does not flash or change a device.`)) return;
    button.disabled = true;
    document.getElementById('list-firmware-dbmap-config').disabled = true;
    SPStatus.show(status, 'progress', 'Submitting validated firmware build…');
    const idempotencyKey = sessionStorage.getItem('dbmap-pending-build-key') || crypto.randomUUID();
    sessionStorage.setItem('dbmap-pending-build-key', idempotencyKey);
    sessionStorage.setItem('dbmap-pending-build-target', target);
    sessionStorage.setItem('dbmap-pending-build-profile', profile);
    syncFirmwareBuildProfiles();
    try {
      const job = await firmwareBuilderApi('/api/v1/firmware/builds', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': idempotencyKey },
        body: JSON.stringify(profile ? { target, profile } : { target }),
      });
      sessionStorage.removeItem('dbmap-pending-build-key');
      sessionStorage.removeItem('dbmap-pending-build-target');
      sessionStorage.removeItem('dbmap-pending-build-profile');
      SPStatus.show(status, 'success', `Build ${job.id} ${job.status}: ${job.stage}.`);
      firmwareBuildPage = 0;
      firmwareBuildSnapshot = null;
      await refreshFirmwareBuilds();
    } catch (error) {
      SPStatus.show(status, 'error', `Build request failed or its result is uncertain. Retry the same request safely: ${error.message}`);
    } finally {
      syncFirmwareBuildActionButtons();
    }
  }

  async function downloadFirmwareBuildFile(buildId, fileType) {
    try {
      const response = await fetch(`${publicBasePath}/api/v1/firmware/builds/${encodeURIComponent(buildId)}/${fileType}`, {
        headers: { Authorization: `Bearer ${token()}` },
        cache: 'no-store',
      });
      if (!response.ok) throw new Error(`Download failed (${response.status}).`);
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement('a');
      link.href = url;
      const disposition = response.headers.get('Content-Disposition') || '';
      const filename = disposition.match(/filename="([^"]+)"/);
      link.download = filename ? filename[1] : `dBmap-${buildId}.${fileType === 'metadata' ? 'json' : 'zip'}`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      const status = document.getElementById('firmware-build-feedback');
      SPStatus.show(status, 'error', error.message);
    }
  }

  async function deleteFirmwareBuild(buildId) {
    if (!window.confirm(`Remove build ${buildId} and its retained files? This cannot be undone.`)) return;
    try {
      await firmwareBuilderApi(`/api/v1/firmware/builds/${encodeURIComponent(buildId)}`, { method: 'DELETE' });
      await refreshFirmwareBuilds();
    } catch (error) {
      const status = document.getElementById('firmware-build-feedback');
      SPStatus.show(status, 'error', `Could not delete build artifact: ${error.message}`);
    }
  }

  function clearFirmwareBuildPreview() {
    document.getElementById('firmware-dbmap-config-panel').hidden = true;
    document.getElementById('firmware-dbmap-config-panel').open = false;
    document.getElementById('firmware-dbmap-config-output').textContent =
      'Select a target and click List config.';
  }
  document.getElementById('firmware-build-target').addEventListener('change', (event) => {
    const pendingTarget = sessionStorage.getItem('dbmap-pending-build-target');
    if (pendingTarget) event.currentTarget.value = pendingTarget;
    syncFirmwareBuildProfiles();
    syncFirmwareBuildActionButtons();
    clearFirmwareBuildPreview();
  });
  document.getElementById('firmware-build-profile').addEventListener('change', clearFirmwareBuildPreview);
  document.getElementById('list-firmware-dbmap-config').addEventListener('click', listFirmwareDbmapConfig);
  document.getElementById('start-firmware-build').addEventListener('click', startFirmwareBuild);
  document.getElementById('firmware-builds-show-deleted').addEventListener('change', (event) => {
    firmwareBuildsShowDeleted = event.currentTarget.checked;
    firmwareBuildPage = 0;
    firmwareBuildSnapshot = null;
    refreshFirmwareBuilds();
  });
  document.getElementById('firmware-builds-previous').addEventListener('click', () => {
    firmwareBuildPage = Math.max(0, firmwareBuildPage - 1);
    refreshFirmwareBuilds();
  });
  document.getElementById('firmware-builds-next').addEventListener('click', () => {
    firmwareBuildPage += 1;
    refreshFirmwareBuilds();
  });
  return {refreshTargets: refreshFirmwareBuildTargets, refreshJobs: refreshFirmwareBuilds, reset() {
    firmwareBuildLogCache.clear();
    firmwareBuildLogLoads.clear();
    firmwareBuildStatuses.clear();
    expandedFirmwareBuildLogs.clear();
    firmwareBuildJobs = [];
    firmwareBuildPage = 0;
    firmwareBuildsShowDeleted = false;
    document.getElementById('firmware-builds-show-deleted').checked = false;
    document.getElementById('firmware-build-toolbar').hidden = true;
    document.getElementById('firmware-build-jobs').replaceChildren();
    firmwareBuildSnapshot = null;
    jobsRequest++;
    window.clearTimeout(firmwareBuildPollTimer);
  }};
};

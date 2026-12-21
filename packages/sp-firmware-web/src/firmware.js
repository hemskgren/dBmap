/* Firmware catalog navigation shared across Hub profiles. */
window.SPFirmware = {
  tabs(root, isAdmin) {
    const buttons = [...root.querySelectorAll('[data-firmware-tab]')];
    const select = (name) => {
      for (const button of buttons) {
        const allowed = !button.hasAttribute('data-admin') || isAdmin;
        button.hidden = !allowed;
        const active = allowed && button.dataset.firmwareTab === name;
        button.setAttribute('aria-selected', String(active));
        button.tabIndex = active ? 0 : -1;
        const panel = root.querySelector('#' + button.getAttribute('aria-controls'));
        panel.setAttribute('aria-labelledby', button.id);
        panel.hidden = !active;
      }
    };
    const selected = buttons.find(button => button.getAttribute('aria-selected') === 'true');
    select(selected && (!selected.hasAttribute('data-admin') || isAdmin) ? selected.dataset.firmwareTab : 'catalog');
    for (const button of buttons) {
      button.onclick = () => select(button.dataset.firmwareTab);
      button.onkeydown = event => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        const allowed = buttons.filter(item => !item.hidden);
        const index = allowed.indexOf(button);
        const target = event.key === 'Home' ? allowed[0] : event.key === 'End' ? allowed.at(-1) :
          allowed[(index + (event.key === 'ArrowLeft' ? -1 : 1) + allowed.length) % allowed.length];
        select(target.dataset.firmwareTab);
        target.focus();
      };
    }
  },
  bindUpload(form, feedback, upload, refresh) {
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const button = form.querySelector('button[type="submit"]');
      if (button.disabled) return;
      button.disabled = true;
      SPStatus.show(feedback, 'progress', 'Uploading and verifying firmware bundle and metadata…');
      try {
        await upload(new FormData(form));
        form.reset();
        SPStatus.show(feedback, 'success', 'Firmware candidate uploaded and verified.');
      } catch (error) {
        SPStatus.show(feedback, 'error', `Could not upload firmware candidate: ${error.message}`);
        return;
      } finally {
        button.disabled = false;
      }
      await refresh();
    });
  },
  async catalogMutation(feedback, request, refresh, {id, action, confirm, success}) {
    if (!window.confirm(confirm)) return;
    SPStatus.show(feedback, 'progress', `Updating ${id}…`);
    try {
      const path = '/api/v1/firmware/catalog/' + encodeURIComponent(id);
      await request(action === 'delete' ? path : path + '/' + action, {
        method: action === 'delete' ? 'DELETE' : 'POST',
      });
      SPStatus.show(feedback, action === 'unregister' ? 'warning' : 'success', success);
    } catch (error) {
      SPStatus.show(feedback, 'error', `Could not update firmware ${id}: ${error.message}`);
      return;
    }
    await refresh();
  },
  async allItems(request, path, key = 'firmware_id') {
    const entries = [];
    let snapshot = null;
    let total = null;
    const size = 200;
    for (let page = 1; ; page++) {
      const params = new URLSearchParams({page, page_size: size, order: 'newest'});
      if (snapshot !== null) params.set('snapshot_id', snapshot);
      const result = await request(path + (path.includes('?') ? '&' : '?') + params);
      const meta = result.pagination;
      if (page === 1) { snapshot = meta.snapshot_id; total = meta.total_count; }
      if (!Number.isInteger(total) || total < 0 || meta.total_pages !== Math.ceil(total / size)
          || meta.page_size !== size || meta.order !== 'newest'
          || (meta.total_pages > 1 && (!Number.isInteger(snapshot) || snapshot < 1))
          || meta.snapshot_id !== snapshot || meta.total_count !== total || meta.page !== page
          || result.items.length !== Math.max(0, Math.min(size, total - (page - 1) * size))) {
        throw new Error('Firmware inventory changed during loading. Refresh and retry.');
      }
      entries.push(...result.items);
      if (page >= meta.total_pages) break;
    }
    if (entries.length !== total || entries.some(entry => typeof entry[key] !== 'string')
        || new Set(entries.map(entry => entry[key])).size !== total) {
      throw new Error('Incomplete firmware inventory.');
    }
    return entries;
  },
  registeredReleases(request) {
    return this.allItems(request, '/api/v1/firmware/catalog?status=registered');
  },
  renderCatalog(container, entries, {isAdmin, formatDate, formatBytes, download, promote, unregister, remove}) {
    const el = (tag, text, className) => {
      const node = document.createElement(tag);
      if (text !== undefined) node.textContent = text;
      if (className) node.className = className;
      return node;
    };
    container.replaceChildren();
    if (!entries.length) container.append(el('p', 'No firmware catalog entries are available.', 'notice'));
    for (const entry of entries) {
      const row = el('article', undefined, 'firmware-entry');
      row.append(
        el('strong', entry.firmware_id),
        el('span', entry.status === 'registered' ? 'Registered · available' : 'Unregistered candidate · admin review required'),
        el('span', `${entry.node_type} · ${entry.platform} · ${entry.hardware_revision}`),
        el('span', `Version ${entry.firmware_version} · ESP-IDF ${entry.esp_idf_version} · built ${formatDate(entry.build_date_utc)}`),
        el('span', `Uploaded ${formatDate(entry.uploaded_at)} · ${formatBytes(entry.artifact_size_bytes)}`),
      );
      const metadata = el('details', undefined, 'firmware-entry-metadata');
      metadata.append(el('summary', 'Inspect build metadata and digest'), el('pre', JSON.stringify(entry, null, 2)));
      row.append(metadata);
      const action = (label, callback, className) => {
        const button = el('button', label, className);
        button.type = 'button';
        button.addEventListener('click', () => callback(entry.firmware_id));
        row.append(button);
      };
      action('Download ZIP', download, 'secondary');
      if (isAdmin) {
        if (entry.status === 'candidate') action('Promote to registered', promote);
        else action('Return to candidate', unregister, 'secondary');
        action('Delete', remove, 'danger');
      }
      container.append(row);
    }
  },
  catalogPager(root, request, render) {
    let page = 1;
    let snapshot = null;
    let sequence = 0;
    const status = root.querySelector('[data-catalog-status]');
    const order = root.querySelector('[data-catalog-order]');
    const previous = root.querySelector('[data-catalog-previous]');
    const next = root.querySelector('[data-catalog-next]');
    const summary = root.querySelector('[data-catalog-page]');
    async function load(reset = false, keepSnapshot = false) {
      if (reset) { page = 1; snapshot = null; }
      if (page === 1 && !keepSnapshot) snapshot = null;
      const ticket = ++sequence;
      const params = new URLSearchParams({page, page_size: 10, order: order.value});
      if (status.value) params.set('status', status.value);
      if (snapshot !== null) params.set('snapshot_id', snapshot);
      previous.disabled = next.disabled = true;
      summary.textContent = 'Loading catalog…';
      try {
        const result = await request('/api/v1/firmware/catalog?' + params);
        if (sequence !== ticket) return;
        const pagination = result.pagination;
        if (page > 1 && page > pagination.total_pages) {
          page = Math.max(1, pagination.total_pages);
          return load();
        }
        snapshot = pagination.snapshot_id;
        page = pagination.page;
        render(result.items);
        const resourceSummary = root.querySelector('#firmware-catalog-status');
        if (result.counts) resourceSummary.textContent =
          `${result.counts.registered} registered firmware image(s); ${result.counts.candidate} unregistered candidate(s).`;
        resourceSummary.className = 'notice';
        summary.textContent = pagination.total_count ? `Page ${page} of ${pagination.total_pages} · ${pagination.total_count} images` : 'No images in catalog';
        previous.disabled = page <= 1;
        next.disabled = page >= pagination.total_pages;
      } catch (error) {
        if (sequence === ticket) summary.textContent = 'Could not load catalog: ' + error.message;
      }
    }
    previous.onclick = () => { page--; load(false, true); };
    next.onclick = () => { page++; load(false, true); };
    status.onchange = order.onchange = () => load(true);
    return {load};
  },
};

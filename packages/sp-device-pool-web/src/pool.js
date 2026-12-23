export function createDeviceIdPoolView({root, request, status = window.SPStatus}) {
  if (!root || typeof request !== 'function') throw new TypeError('root and request are required');
  const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  let hubId = '';
  let editable = false;
  let rows = [];
  const statusRoot = document.createElement('div');

  async function load() {
    const items = [];
    let page = 1;
    let snapshotId = null;
    let total = null;
    do {
      const query = new URLSearchParams({hub_id: hubId, page: String(page), page_size: '500', order: 'oldest'});
      if (snapshotId !== null) query.set('snapshot_id', String(snapshotId));
      const result = await request(`/api/v1/device-id-pools?${query}`);
      if (!Array.isArray(result.items) || !result.pagination) throw new Error('Device ID pool response is not a paginated collection.');
      snapshotId = result.pagination.snapshot_id;
      total = result.pagination.total_count;
      items.push(...result.items);
      page += 1;
    } while (items.length < total);
    if (items.length !== total) throw new Error('Device ID pool collection was incomplete.');
    rows = items;
    render();
  }

  function render() {
    root.replaceChildren();
    const heading = document.createElement('h4');
    heading.textContent = 'Device ID pools';
    root.append(heading);
    const note = document.createElement('p');
    note.className = 'sp-device-pool-note';
    note.textContent = 'Planning only. Local Hub allocation does not yet enforce these ranges.';
    root.append(note);
    if (!rows.length) {
      const empty = document.createElement('p');
      empty.textContent = 'No device ID pools assigned.';
      root.append(empty);
    }
    for (const pool of rows) {
      const row = document.createElement('div');
      row.className = 'sp-device-pool-row';
      row.innerHTML = `<span>Suffixes ${esc(String(pool.start_suffix).padStart(3, '0'))}–${esc(String(pool.end_suffix).padStart(3, '0'))}</span><label>Initial assigned suffix <input type="number" min="${pool.start_suffix}" max="${pool.end_suffix}" value="${pool.initial_suffix}" ${editable ? '' : 'disabled'}></label>`;
      const input = row.querySelector('input');
      if (editable) {
        const save = document.createElement('button');
        save.type = 'button'; save.textContent = 'Save initial suffix'; save.className = 'secondary';
        save.addEventListener('click', () => run(save, () => request(`/api/v1/device-id-pools/${encodeURIComponent(pool.pool_id)}`, {method: 'PUT', body: JSON.stringify({initial_suffix: Number(input.value)})})));
        const remove = document.createElement('button');
        remove.type = 'button'; remove.textContent = 'Remove pool'; remove.className = 'danger';
        remove.addEventListener('click', () => {
          if (window.confirm(`Remove suffix range ${pool.start_suffix}–${pool.end_suffix}?`)) {
            run(remove, () => request(`/api/v1/device-id-pools/${encodeURIComponent(pool.pool_id)}`, {method: 'DELETE'}));
          }
        });
        row.append(save, remove);
      }
      root.append(row);
    }
    if (editable) {
      const form = document.createElement('form');
      form.className = 'sp-device-pool-add';
      form.innerHTML = '<label>First suffix <input name="start_suffix" type="number" min="1" max="999999" required></label><label>Last suffix <input name="end_suffix" type="number" min="1" max="999999" required></label><label>Initial suffix <input name="initial_suffix" type="number" min="1" max="999999" required></label><button type="submit">Add device ID pool</button>';
      form.addEventListener('submit', (event) => {
        event.preventDefault();
        const values = Object.fromEntries(new FormData(form));
        run(form.querySelector('button'), () => request('/api/v1/device-id-pools', {method: 'POST', body: JSON.stringify({hub_id: hubId, start_suffix: Number(values.start_suffix), end_suffix: Number(values.end_suffix), initial_suffix: Number(values.initial_suffix)})}));
      });
      root.append(form);
    }
    root.append(statusRoot);
  }

  async function run(control, operation) {
    control.disabled = true;
    try { await operation(); await load(); if (status?.show) status.show(statusRoot, 'success', 'Device ID pool updated.'); }
    catch (error) { if (status?.show) status.show(statusRoot, 'error', error.message); else root.dataset.error = error.message; }
    finally { control.disabled = false; }
  }

  return {
    async open(nextHubId, nextEditable = false) { hubId = nextHubId; editable = nextEditable; await load(); },
    clear() { root.replaceChildren(); hubId = ''; rows = []; },
  };
}

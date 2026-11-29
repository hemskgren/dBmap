// Sensor Platform Security view integration.
export function createSecurityView({root, request}) {
  let generation = 0;

  function clear() {
    generation += 1;
    root.replaceChildren();
  }

  async function open() {
    clear();
    const current = generation;
    const overview = await request('/api/v1/security/overview');
    if (current !== generation) return;
    const title = document.createElement('h2');
    title.textContent = 'Security & Access';
    const status = document.createElement('p');
    status.textContent = overview.collection_status;
    root.append(title, status);
  }

  return {clear, open};
}

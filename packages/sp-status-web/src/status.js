/* Contextual, dismissible operation feedback. Refreshes own their own status. */
window.SPStatus = {
  responseError(response, body) {
    const detail = body?.detail;
    let message = typeof detail === 'string' ? detail : '';
    if (Array.isArray(detail)) message = detail.map(item => item.msg).filter(Boolean).join('; ');
    if (detail && typeof detail === 'object' && !Array.isArray(detail)) message = detail.message || detail.msg || '';
    const errorCode = body?.code || detail?.code;
    const requestId = response.headers.get('X-Request-ID') || response.headers.get('X-Correlation-ID');
    const safeIdentifier = value => typeof value === 'string' && /^[A-Za-z0-9._:-]{1,128}$/.test(value);
    const suffix = [safeIdentifier(errorCode) ? `Code: ${errorCode}` : '', safeIdentifier(requestId) ? `Request: ${requestId}` : ''].filter(Boolean).join(' · ');
    const error = new Error((message || `Request failed (${response.status})`) + (suffix ? '\n' + suffix : ''));
    error.status = response.status;
    return error;
  },
  show(root, severity, message) {
    root.replaceChildren();
    root.hidden = false;
    root.className = 'sp-operation-status sp-status-' + severity;
    const text = document.createElement('div');
    text.className = 'sp-status-message';
    text.setAttribute('role', severity === 'error' ? 'alert' : 'status');
    const label = {info: 'Information', success: 'Success', warning: 'Warning', error: 'Error', progress: 'In progress'}[severity];
    const title = document.createElement('strong');
    title.textContent = label;
    const body = document.createElement('div');
    body.textContent = String(message);
    text.append(title);
    if (severity === 'error' && String(message).length > 240) {
      const details = document.createElement('details');
      details.open = true;
      const summary = document.createElement('summary');
      summary.textContent = 'Technical details';
      details.append(summary, body);
      text.append(details);
    } else {
      text.append(body);
    }
    root.append(text);
    if (severity !== 'progress') {
      const dismiss = document.createElement('button');
      dismiss.type = 'button';
      dismiss.className = 'secondary';
      dismiss.textContent = 'Dismiss';
      dismiss.addEventListener('click', () => { root.hidden = true; });
      root.append(dismiss);
    }
  },
};

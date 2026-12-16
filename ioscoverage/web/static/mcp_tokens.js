/* One dialog owns its requests and one-time secret. Nothing is written to browser storage. */
(() => {
  const element = id => document.getElementById(id);
  const dialog = element('api-key-dialog');
  const opener = element('api-keys-open');
  if (!dialog || !opener) return;

  let generation = 0;
  let listRequest = 0;
  let mutating = false;
  let secretId = null;
  let currentUser = null;
  let triggerFocus = null;
  let pageCursor = null;
  let nextCursor = null;
  let previousPages = [];
  let loading = false;

  function updatePager() {
    element('api-key-pagination').hidden = previousPages.length === 0 && !nextCursor;
    element('api-key-previous').disabled = mutating || loading || previousPages.length === 0;
    element('api-key-next').disabled = mutating || loading || !nextCursor;
  }

  function isCurrent(view) { return dialog.open && generation === view; }

  function status(message = '', error = false) {
    const node = element('api-key-status');
    node.textContent = message;
    node.classList.toggle('is-error', error);
    node.hidden = !message;
  }

  async function request(path, method = 'GET', payload) {
    const response = await fetch(path, {
      method, cache: 'no-store', credentials: 'same-origin',
      ...(payload === undefined ? {} : {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)})
    });
    let result;
    try { result = await response.json(); } catch (_) { throw new Error('Unable to read the server response. Try again.'); }
    if (!response.ok) throw new Error(response.status === 401 ? 'Your session has expired. Please sign in again.' : (result.message || result.error || 'The request failed. Try again.'));
    return result;
  }

  function hideSecret() {
    element('api-key-value').value = '';
    element('api-key-secret').hidden = true;
    secretId = null;
  }

  function setBusy(value) {
    mutating = value;
    for (const control of dialog.querySelectorAll('button, input, select')) control.disabled = value;
    element('api-key-submit').textContent = value ? 'Creating…' : 'Create API Key';
    updatePager();
  }

  function resetForm() {
    element('api-key-create').reset();
    element('api-key-create').hidden = true;
    element('api-key-new').hidden = false;
  }

  function clearView() {
    generation += 1;
    listRequest += 1;
    hideSecret();
    resetForm();
    status();
    pageCursor = nextCursor = null; previousPages = []; loading = false; updatePager();
    document.body.classList.remove('api-key-modal-open');
  }

  function closeDialog() {
    if (!mutating) dialog.close();
  }

  function dateLabel(value) {
    return new Date(value).toLocaleDateString('en-US', {year: 'numeric', month: 'short', day: 'numeric'});
  }

  function renderKeys(keys) {
    const list = element('api-key-list');
    list.replaceChildren();
    element('api-key-count').textContent = `(${keys.length}${previousPages.length || nextCursor ? " on this page" : ""})`;
    element('api-key-empty').hidden = keys.length !== 0;
    for (const key of keys) {
      const row = document.createElement('div'); row.className = 'api-key-row';
      const info = document.createElement('div'); info.className = 'api-key-row-info';
      const name = document.createElement('span'); name.className = 'api-key-row-name'; name.textContent = key.label;
      const meta = document.createElement('div'); meta.className = 'api-key-row-meta';
      const expired = key.expires_at && new Date(key.expires_at).getTime() <= Date.now();
      const expiry = key.revoked_at ? 'Revoked' : expired ? 'Expired' : key.expires_at ? `Expires ${dateLabel(key.expires_at)}` : 'Never expires';
      const permission = key.scopes.includes('mcp_line_mark') ? 'Read + line annotations' : 'Read only';
      const owner = element('api-key-all').checked ? `${key.username || key.user_id} · ` : '';
      meta.textContent = `${owner}Created ${dateLabel(key.created_at)} · ${expiry} · ${permission}`;
      info.append(name, meta); row.append(info);
      if (key.revoked_at || expired) {
        const badge = document.createElement('span'); badge.className = 'api-key-badge'; badge.textContent = key.revoked_at ? 'Revoked' : 'Expired'; row.append(badge);
      } else {
        const revoke = document.createElement('button');
        revoke.type = 'button'; revoke.className = 'api-key-secondary api-key-revoke'; revoke.textContent = 'Revoke';
        revoke.setAttribute('aria-label', `Revoke ${key.label}`); revoke.disabled = mutating;
        revoke.addEventListener('click', () => revokeKey(key)); row.append(revoke);
      }
      list.append(row);
    }
  }

  async function loadKeys(view, cursor = null, previous = []) {
    const sequence = ++listRequest;
    const all = element('api-key-all').checked && currentUser?.role === 'admin';
    const query = [];
    if (all) query.push('all=true');
    if (cursor) query.push('cursor=' + encodeURIComponent(cursor));
    loading = true; updatePager();
    element('api-key-list').setAttribute('aria-busy', 'true');
    try {
      // Owner names travel with this bounded page; no all-users lookup can block it.
      const result = await request('/api/v1/auth/mcp-tokens' + (query.length ? '?' + query.join('&') : ''));
      if (!isCurrent(view) || sequence !== listRequest) return;
      pageCursor = cursor; nextCursor = result.next_cursor || null; previousPages = previous;
      renderKeys(result.tokens);
    } catch (error) {
      if (isCurrent(view) && sequence === listRequest) throw error;
    } finally {
      if (isCurrent(view) && sequence === listRequest) {
        loading = false; updatePager();
        element('api-key-list').setAttribute('aria-busy', 'false');
      }
    }
  }

  async function openDialog() {
    if (dialog.open) return;
    triggerFocus = document.activeElement;
    hideSecret(); resetForm(); status('Loading API keys…');
    element('api-key-list').replaceChildren(); element('api-key-count').textContent = '';
    element('api-key-empty').hidden = true; element('api-key-admin').hidden = true;
    element('api-key-all').checked = false;
    pageCursor = nextCursor = null; previousPages = []; loading = false; updatePager();
    dialog.showModal(); document.body.classList.add('api-key-modal-open');
    const view = ++generation;
    try {
      const session = await request('/api/v1/auth/session');
      if (!isCurrent(view)) return;
      currentUser = session.user;
      element('api-key-admin').hidden = currentUser.role !== 'admin';
      await loadKeys(view);
      if (isCurrent(view)) status();
    } catch (error) { if (isCurrent(view)) status(error.message, true); }
  }

  async function createKey(event) {
    event.preventDefault();
    if (mutating) return;
    const view = generation;
    const scopes = ['mcp_read'];
    if (element('api-key-annotations').checked) scopes.push('mcp_line_mark');
    const payload = {label: element('api-key-name').value.trim() || 'API Key', scopes};
    const days = element('api-key-expiry').value;
    if (days !== 'never') payload.expires_at = new Date(Date.now() + Number(days) * 86400000).toISOString().replace(/Z$/, '+00:00');
    hideSecret(); status(); setBusy(true);
    let created = false;
    try {
      const result = await request('/api/v1/auth/mcp-tokens', 'POST', payload);
      if (!isCurrent(view)) return;
      created = true; secretId = result.id;
      element('api-key-value').value = result.token;
      element('api-key-secret').hidden = false;
      resetForm();
    } catch (error) { if (isCurrent(view)) status(error.message, true); }
    finally { setBusy(false); }
    if (created && isCurrent(view)) {
      element('api-key-copy').focus();
      try { await loadKeys(view); }
      catch (_) { if (isCurrent(view)) status('Your key was created. The key list could not be refreshed.', true); }
    }
  }

  async function revokeKey(key) {
    if (mutating) return;
    const view = generation;
    status(); setBusy(true);
    try {
      await request('/api/v1/auth/mcp-tokens/' + encodeURIComponent(key.id) + '/revoke', 'POST', {});
      if (!isCurrent(view)) return;
      if (secretId === key.id) hideSecret();
      status('API key revoked.');
    } catch (error) { if (isCurrent(view)) status(error.message, true); return; }
    finally { setBusy(false); }
    try { await loadKeys(view, pageCursor, previousPages); }
    catch (_) { if (isCurrent(view)) status('The key was revoked. The key list could not be refreshed.', true); }
  }

  async function copyKey() {
    const field = element('api-key-value');
    const value = field.value;
    const view = generation;
    if (!value) return;
    try {
      let copied = false;
      if (navigator.clipboard?.writeText) {
        try { await navigator.clipboard.writeText(value); copied = true; } catch (_) { /* Use selected text on LAN HTTP. */ }
      }
      if (!isCurrent(view) || field.value !== value) return;
      if (!copied) {
        field.focus(); field.select();
        if (!document.execCommand('copy')) throw new Error('copy_failed');
      }
      if (isCurrent(view)) { element('api-key-copy').focus(); status('API key copied.'); }
    } catch (_) { if (isCurrent(view)) status('Copy failed. Select and copy the key manually.', true); }
  }

  opener.addEventListener('click', openDialog);
  element('api-key-new').addEventListener('click', () => {
    hideSecret(); status(); element('api-key-create').hidden = false;
    element('api-key-new').hidden = true; element('api-key-name').focus();
  });
  element('api-key-create-cancel').addEventListener('click', () => { resetForm(); element('api-key-new').focus(); });
  element('api-key-create').addEventListener('submit', createKey);
  element('api-key-copy').addEventListener('click', copyKey);
  element('api-key-hide').addEventListener('click', hideSecret);
  element('api-key-close').addEventListener('click', closeDialog);
  element('api-key-dismiss').addEventListener('click', closeDialog);
  element('api-key-all').addEventListener('change', () => {
    const view = generation;
    status(); loadKeys(view).catch(error => { if (isCurrent(view)) status(error.message, true); });
  });
  element('api-key-next').addEventListener('click', () => {
    if (mutating || loading || !nextCursor) return;
    const view = generation;
    status(); return loadKeys(view, nextCursor, [...previousPages, pageCursor]).catch(error => {
      if (isCurrent(view)) status(error.message, true);
    });
  });
  element('api-key-previous').addEventListener('click', () => {
    if (mutating || loading || !previousPages.length) return;
    const view = generation;
    status(); return loadKeys(view, previousPages[previousPages.length - 1], previousPages.slice(0, -1)).catch(error => {
      if (isCurrent(view)) status(error.message, true);
    });
  });
  dialog.addEventListener('cancel', event => { if (mutating) event.preventDefault(); });
  dialog.addEventListener('close', () => { clearView(); if (triggerFocus) triggerFocus.focus(); });
  dialog.addEventListener('click', event => {
    const bounds = dialog.getBoundingClientRect();
    if (event.target === dialog && (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom)) closeDialog();
  });
  window.addEventListener('pagehide', clearView);
  if (opener.dataset.autoOpen === 'true') openDialog();
})();

// Behavioral checks for the shared API Key dialog, including in-flight request ownership.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {test} = require('node:test');
const vm = require('node:vm');
const source = readFileSync(new URL('../../ioscoverage/web/static/mcp_tokens.js', `file://${__filename}`), 'utf8');

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}

function page({clipboard, override} = {}) {
  const nodes = new Map(), requests = [], copies = [], lifecycle = new Map();
  let keys = [];
  let nextId = 0;
  let document;
  function node(tag = 'div') {
    const classes = new Set();
    return {
      tag, children: [], handlers: new Map(), hidden: false, value: '', checked: false, dataset: {}, disabled: false,
      attributes: {}, textContent: '',
      classList: {add: key => classes.add(key), remove: key => classes.delete(key), toggle(key, on) { on ? classes.add(key) : classes.delete(key); }, contains: key => classes.has(key)},
      append(...items) { this.children.push(...items); }, replaceChildren(...items) { this.children = items; },
      setAttribute(key, value) { this.attributes[key] = value; },
      addEventListener(key, callback) { this.handlers.set(key, callback); },
      focus() { document.activeElement = this; }, select() { this.selected = true; },
      querySelectorAll() { return [...nodes.values()]; },
      showModal() { this.open = true; },
      close() { this.open = false; this.handlers.get('close')?.(); },
      getBoundingClientRect() { return {left: 10, right: 500, top: 10, bottom: 600}; },
      reset() { get('api-key-name').value = ''; get('api-key-expiry').value = 'never'; get('api-key-annotations').checked = false; }
    };
  }
  const get = id => { if (!nodes.has(id)) nodes.set(id, node()); return nodes.get(id); };
  document = {getElementById: get, createElement: node, body: node('body'), execCommand: command => {
    assert.equal(command, 'copy'); assert.equal(document.activeElement.selected, true);
    copies.push(document.activeElement.value); return true;
  }};
  get('api-key-dialog').open = false;
  get('api-key-expiry').value = 'never';
  function response(result, ok = true, status = 200) { return {ok, status, json: async () => result}; }
  async function fetch(path, options) {
    const call = {path, options}; requests.push(call);
    const replacement = override?.(call);
    if (replacement !== undefined) return replacement;
    if (path === '/api/v1/auth/session') return response({user: {id: 'owner', role: 'admin'}});
    if (path === '/api/v1/admin/users') return response({users: [{id: 'owner', username: 'Example user'}]});
    if (options.method === 'POST' && path.endsWith('/revoke')) {
      const id = path.split('/').at(-2);
      keys = keys.map(key => key.id === id ? {...key, revoked_at: '2026-01-02T00:00:00+00:00'} : key);
      return response({status: 'revoked'});
    }
    if (options.method === 'POST') {
      const payload = JSON.parse(options.body);
      const key = {...payload, id: String(++nextId), user_id: 'owner', created_at: '2026-01-01T00:00:00+00:00', expires_at: payload.expires_at || null, revoked_at: null};
      keys.push(key); return response({...key, token: 'fictional-one-time-secret'});
    }
    return response({tokens: keys});
  }
  const context = vm.createContext({document, navigator: {clipboard}, window: {addEventListener: (key, callback) => lifecycle.set(key, callback)}, fetch, console});
  vm.runInContext(source, context);
  const click = async id => { const control = get(id); assert.equal(control.disabled, false); return control.handlers.get('click')?.(); };
  const create = () => get('api-key-create').handlers.get('submit')({preventDefault() {}});
  return {get, click, create, requests, copies, lifecycle, response, keys: () => keys};
}

test('account action opens the dialog; creating a default key does not send an expiry or broaden scopes', async () => {
  const p = page();
  await p.click('api-keys-open'); assert.equal(p.get('api-key-dialog').open, true);
  await p.click('api-key-new'); assert.equal(p.get('api-key-create').hidden, false);
  await p.create();
  const payload = JSON.parse(p.requests.find(r => r.options.method === 'POST').options.body);
  assert.deepEqual(payload, {label: 'API Key', scopes: ['mcp_read']});
  assert.equal(p.get('api-key-value').value, 'fictional-one-time-secret');
  assert.equal(p.get('api-key-secret').hidden, false);
  assert.match(p.get('api-key-list').children[0].children[0].children[1].textContent, /Never expires/);
  await p.click('api-key-close');
  assert.equal(p.get('api-key-dialog').open, false);
  assert.equal(p.get('api-key-value').value, '');
  assert.equal(p.get('api-key-secret').hidden, true);
  await p.click('api-keys-open');
  assert.equal(p.get('api-key-value').value, '');
  assert.equal(p.get('api-key-expiry').value, 'never');
});

test('annotation scope and a finite lifetime are explicit opt-ins', async () => {
  const p = page(); await p.click('api-keys-open'); await p.click('api-key-new');
  p.get('api-key-name').value = 'My assistant'; p.get('api-key-expiry').value = '30'; p.get('api-key-annotations').checked = true;
  await p.create();
  const payload = JSON.parse(p.requests.find(r => r.options.method === 'POST').options.body);
  assert.deepEqual(payload.scopes, ['mcp_read', 'mcp_line_mark']); assert.equal(payload.label, 'My assistant');
  assert.match(payload.expires_at, /\+00:00$/);
  assert.ok(Date.parse(payload.expires_at) > Date.now() + 29 * 86400000);
});

test('LAN HTTP copy fallback copies the new secret and revocation clears it', async () => {
  const p = page({clipboard: {writeText: async () => { throw new Error('not secure'); }}});
  await p.click('api-keys-open'); await p.click('api-key-new'); await p.create();
  await p.click('api-key-copy'); assert.deepEqual(p.copies, ['fictional-one-time-secret']);
  const revoke = p.get('api-key-list').children[0].children[1];
  await revoke.handlers.get('click')();
  assert.equal(p.get('api-key-value').value, ''); assert.equal(p.keys()[0].revoked_at !== null, true);
  assert.equal(p.get('api-key-list').children[0].children[1].textContent, 'Revoked');
});

test('closing or Escape cannot discard a key while creation is still committing', async () => {
  const write = deferred();
  const p = page({override: ({options}) => options.method === 'POST' ? write.promise : undefined});
  await p.click('api-keys-open'); await p.click('api-key-new');
  const pending = p.create(); assert.equal(p.get('api-key-close').disabled, true);
  let prevented = false;
  p.get('api-key-dialog').handlers.get('cancel')({preventDefault() { prevented = true; }});
  assert.equal(prevented, true);
  write.resolve(p.response({id: 'new', token: 'fictional-one-time-secret'}));
  await pending;
  assert.equal(p.get('api-key-close').disabled, false); assert.equal(p.get('api-key-value').value, 'fictional-one-time-secret');
  p.lifecycle.get('pagehide')(); assert.equal(p.get('api-key-value').value, '');
});

test('late data from a closed dialog cannot overwrite a reopened dialog', async () => {
  const oldList = deferred(); let calls = 0;
  const p = page({override: ({path, options}) => path === '/api/v1/auth/mcp-tokens' && options.method === 'GET' && ++calls === 1 ? oldList.promise : undefined});
  const oldOpen = p.click('api-keys-open'); await new Promise(resolve => setImmediate(resolve));
  await p.click('api-key-close'); await p.click('api-keys-open');
  oldList.resolve(p.response({tokens: [{id: 'old', label: 'Old request', scopes: [], created_at: '2026-01-01'}]}));
  await oldOpen;
  assert.equal(p.get('api-key-list').children.length, 0);
  assert.equal(p.get('api-key-empty').hidden, false);
});

test('a failed list refresh after creation preserves the created secret and reports success accurately', async () => {
  let reads = 0;
  const p = page({override: ({path, options}) => {
    if (path === '/api/v1/auth/mcp-tokens' && options.method === 'GET' && ++reads > 1) throw new Error('offline');
  }});
  await p.click('api-keys-open'); await p.click('api-key-new'); await p.create();
  assert.equal(p.get('api-key-value').value, 'fictional-one-time-secret');
  assert.match(p.get('api-key-status').textContent, /Your key was created/);
  assert.equal(p.requests.filter(r => r.options.method === 'POST').length, 1);
});

test('history navigation replaces each page instead of accumulating the lifetime key list', async () => {
  const key = number => ({id: String(number), label: 'History ' + number, user_id: 'owner', username: 'Example user', scopes: ['mcp_read'], created_at: '2026-01-01', revoked_at: '2026-01-02'});
  const p = page({override: ({path, options}) => {
    if (path.startsWith('/api/v1/auth/mcp-tokens') && options.method === 'GET') {
      const second = path.includes('cursor=second-page');
      return Promise.resolve({ok: true, json: async () => ({tokens: second ? Array.from({length: 11}, (_, i) => key(i + 50)) : Array.from({length: 50}, (_, i) => key(i)), next_cursor: second ? null : 'second-page'})});
    }
  }});
  await p.click('api-keys-open');
  assert.equal(p.get('api-key-list').children.length, 50);
  assert.equal(p.get('api-key-previous').disabled, true);
  assert.equal(p.get('api-key-next').disabled, false);
  await p.click('api-key-next');
  assert.equal(p.get('api-key-list').children.length, 11);
  assert.equal(p.get('api-key-next').disabled, true);
  assert.equal(p.get('api-key-previous').disabled, false);
  await p.click('api-key-previous');
  assert.equal(p.get('api-key-list').children.length, 50);
  assert.equal(p.get('api-key-previous').disabled, true);
});

test('admin history renders bounded owner names without depending on the all-users endpoint', async () => {
  const p = page({override: ({path}) => {
    if (path === '/api/v1/admin/users') throw new Error('owner lookup must not run');
    if (path.includes('?all=true')) return Promise.resolve({ok: true, json: async () => ({tokens: [{id: 'one', label: 'Owner key', username: 'Second user', user_id: 'other', scopes: ['mcp_read'], created_at: '2026-01-01'}], next_cursor: null})});
  }});
  await p.click('api-keys-open'); p.get('api-key-all').checked = true;
  p.get('api-key-all').handlers.get('change')();
  await new Promise(resolve => setImmediate(resolve));
  assert.match(p.get('api-key-list').children[0].children[0].children[1].textContent, /Second user/);
  assert.equal(p.requests.some(request => request.path === '/api/v1/admin/users'), false);
});

test('a delayed history page cannot replace a newly opened first page', async () => {
  const late = deferred();
  const p = page({override: ({path, options}) => {
    if (path.includes('cursor=old-page')) return late.promise;
    if (path === '/api/v1/auth/mcp-tokens' && options.method === 'GET') return Promise.resolve({ok: true, json: async () => ({tokens: [], next_cursor: 'old-page'})});
  }});
  await p.click('api-keys-open'); const pending = p.click('api-key-next');
  await p.click('api-key-close'); await p.click('api-keys-open');
  late.resolve(p.response({tokens: [{id: 'late', label: 'Late history', scopes: [], created_at: '2026-01-01'}], next_cursor: null}));
  await pending;
  assert.equal(p.get('api-key-list').children.length, 0);
  assert.equal(p.get('api-key-next').disabled, false);
});

// Run with: node --test tests/web/cycle_report.test.js
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {test} = require('node:test');
const vm = require('node:vm');
const source = readFileSync(new URL('../../ioscoverage/web/static/report.js', `file://${__filename}`), 'utf8')
  .replace('__CYCLE_ID_JSON__', '"cycle"');

function snapshot(id = 'a'.repeat(64), version = '123') {
  const file = {file_id:'f'.repeat(64), repo_relative_path:'Guide.md', covered:0, uncovered:0, not_measurable:1, unknown:0};
  return {can_annotate:true, presentation_id:id, page_version:version,
    mr:{iid:'42', diff:{head_sha:'new-commit'}}, analysis:{status:'succeeded'},
    report:{generation:7, current_build_id:'old-build', updated_at:'2026-01-02T03:04:05Z',
      build_diff:{head_sha:'old-commit'}, summary:{changed_line_coverage_percent:99.83}},
    projection:{strict_match:false, files:[file], summary:{covered:0, uncovered:0, not_measurable:1, unknown:0, changed_line_coverage_percent:null}}};
}
function detail(s, text = 'latest documentation') {
  return {cycle_id:'cycle', presentation_id:s.presentation_id, page_version:s.page_version,
    file:s.projection.files[0], lines:[{new_line_number:3, state:'not_measurable', coverage_source:'none', source_text:text}]};
}
function page({admin = false, hidden = false, deferSession = false, script = source} = {}) {
  const elements = new Map(), calls = [], pending = [], timers = [];
  const scheduled = new Map();
  let now = 0, timerId = 0;
  function element() {
    return {children:[], handlers:{}, hidden:true, checked:false,
      append(...items) { this.children.push(...items); },
      replaceChildren(...items) { this.children = items; },
      addEventListener(name, handler) { this.handlers[name] = handler; }};
  }
  const heading = element();
  const document = {createElement:element, title:'iOS Coverage Report', hidden,
    visibilityState:hidden ? 'hidden' : 'visible', handlers:{},
    addEventListener(name, handler) { this.handlers[name] = handler; },
    querySelector(selector) { return selector === 'h1' ? heading : null; }, getElementById(id) {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  }};
  const context = vm.createContext({document, URLSearchParams,
    fetch(path, options) {
      calls.push(path);
      if (path === '/api/v1/auth/session' && !deferSession) return admin
        ? Promise.resolve({ok:true, json:async()=>({user:{role:'admin'}})})
        : Promise.reject(new Error('anonymous'));
      return new Promise((resolve, reject) => pending.push({path, options, resolve, reject, started:now}));
    }, setTimeout:(callback, delay)=>{
      timers.push(delay); scheduled.set(++timerId, {callback, due:now + delay}); return timerId;
    }, clearTimeout:id=>scheduled.delete(id)});
  vm.runInContext(script, context);
  const tick = () => new Promise(resolve => setImmediate(resolve));
  async function advance(milliseconds) {
    now += milliseconds;
    for (const [id, timer] of [...scheduled]) {
      if (timer.due <= now) { scheduled.delete(id); timer.callback(); }
    }
    await tick();
  }
  async function reply(payload, status = 200, index = 0) {
    pending.splice(index, 1)[0].resolve({ok:status === 200, status, json:async()=>payload});
    await tick();
  }
  function setHidden(value) {
    document.hidden = value;
    document.visibilityState = value ? 'hidden' : 'visible';
    document.handlers.visibilitychange?.();
  }
  return {context, calls, pending, timers, reply, tick, advance, scheduled, heading, document, el:id=>document.getElementById(id),
    setHidden, nextDelay:()=>scheduled.values().next().value?.due - now,
    run:script=>vm.runInContext(script, context)};
}

function assertPolling(p, delay) {
  assert.equal(p.scheduled.size, 1);
  assert.equal(p.nextDelay(), delay);
}

test('visibility cannot start reads or timers before a delayed Session settles', async () => {
  for (const session of ['admin', 'user', 'unauthorized', 'network-error']) {
    for (const hidden of [false, true]) {
      const p = page({hidden:!hidden, deferSession:true}); await p.tick();
      for (const next of [true, false, true, false, hidden]) {
        p.setHidden(next);
        assert.equal(p.scheduled.size, 0);
        assert.equal(p.pending.length, 1);
        assert.equal(p.pending[0].path, '/api/v1/auth/session');
      }
      await p.advance(90000);
      assert.equal(p.scheduled.size, 0);
      assert.deepEqual(p.calls, ['/api/v1/auth/session']);
      if (session === 'network-error') {
        p.pending.shift().reject(new TypeError('Failed to fetch')); await p.tick();
      } else if (session === 'unauthorized') await p.reply({error:'unauthorized'}, 401);
      else await p.reply({user:{role:session}});
      assert.equal(p.pending.length, 1);
      assert.match(p.pending[0].path, /\/mr-presentation$/);
      assert.equal(p.scheduled.size, 0);
      await p.reply(snapshot());
      if (session === 'admin') {
        assert.equal(p.pending.length, 1);
        assert.match(p.pending[0].path, /\/analysis$/);
        await p.reply({status:'succeeded'});
      }
      assert.equal(p.pending.length, 0);
      assert.equal(p.calls.filter(path=>path.endsWith('/mr-presentation')).length, 1);
      assertPolling(p, hidden ? 30000 : 5000);
      // The listener becomes active after initialization, including failed Sessions.
      if (!hidden) p.setHidden(true);
      p.setHidden(false);
      assert.equal(p.pending.length, 1);
      await p.reply(snapshot());
      if (session === 'admin') await p.reply({status:'succeeded'});
      assertPolling(p, 5000);
    }
  }
});

test('returning during delayed admin initialization starts one archive round and keeps retry hidden', async () => {
  const p = page({hidden:true, deferSession:true}); await p.tick();
  p.setHidden(false);
  assert.deepEqual(p.calls, ['/api/v1/auth/session']);
  await p.reply({user:{role:'admin'}});
  assert.equal(p.pending.length, 1);
  await p.reply(archive()); await p.tick();
  assert.equal(p.el('retry-analysis').hidden, true);
  assert.equal(p.pending.length, 0);
  assert.equal(p.calls.filter(path=>path.endsWith('/mr-presentation')).length, 1);
  assert.equal(p.calls.filter(path=>path.endsWith('/analysis')).length, 0);
  assertPolling(p, 60000);
  p.setHidden(true); p.setHidden(false);
  assert.equal(p.pending.length, 1);
  await p.reply(archive());
  assert.equal(p.el('retry-analysis').hidden, true);
  assertPolling(p, 60000);
});

test('automatic polling waits five seconds after the entire round, including admin state', async () => {
  for (const admin of [false, true]) {
    const p = page({admin}); await p.tick();
    assert.equal(p.pending.length, 1); // Initial load is immediate.
    await p.advance(20000);
    assert.equal(p.pending.length, 1); // Slow requests never overlap.
    assert.equal(p.scheduled.size, 0);
    await p.reply(snapshot());
    if (admin) {
      assert.match(p.pending[0].path, /\/analysis$/);
      assert.equal(p.scheduled.size, 0);
      await p.advance(20000);
      assert.equal(p.pending.length, 1);
      await p.reply({status:'succeeded'});
    }
    assert.equal(p.timers.at(-1), 5000);
    assert.equal(p.scheduled.size, 1);
    await p.advance(4999); assert.equal(p.pending.length, 0);
    await p.advance(1); assert.equal(p.pending.length, 1);
    assert.match(p.pending[0].path, /\/mr-presentation$/);
    // An interactive refresh joins the in-flight poll, rather than duplicating it.
    const refresh = p.run('refresh()');
    assert.equal(p.pending.length, 1);
    await p.reply(snapshot());
    if (admin) await p.reply({status:'succeeded'});
    await refresh;
    assert.equal(p.scheduled.size, 1);
  }
});

test('archive and reopening switch between sixty and five seconds, including read failures', async () => {
  const p = page(); await p.tick();
  await p.reply({error:'reader_maintenance_busy'}, 503);
  assert.equal(p.timers.at(-1), 5000);
  await p.advance(5000); await p.reply(snapshot());
  const archived = {...snapshot(), lifecycle:'archived', round_number:1, archives:[],
    archived_at:'2026-01-01T00:00:00Z', notice:'Final MR coverage'};
  // Explicit refresh remains immediate despite the pending automatic timer.
  const manual = p.run('refresh()');
  assert.equal(p.pending.length, 1);
  await p.reply(archived); await manual;
  assert.equal(p.scheduled.size, 1);
  assert.equal(p.timers.at(-1), 60000);
  await p.advance(59999); assert.equal(p.pending.length, 0);
  await p.advance(1); await p.reply({error:'reader_maintenance_busy'}, 503);
  assert.equal(p.timers.at(-1), 60000);
  await p.advance(60000); await p.reply({...snapshot(), lifecycle:'active', round_number:2});
  assert.equal(p.timers.at(-1), 5000);
});

test('hiding replaces the visible timer and returning immediately refreshes', async () => {
  const p = page(); await p.tick(); await p.reply(snapshot());
  await p.advance(4000);
  p.setHidden(true);
  assertPolling(p, 30000);
  await p.advance(29999); assert.equal(p.pending.length, 0);
  await p.advance(1); assert.equal(p.pending.length, 1);
  await p.reply(snapshot()); assertPolling(p, 30000);
  await p.advance(1000);
  p.setHidden(false);
  assert.equal(p.pending.length, 1);
  assert.equal(p.scheduled.size, 0);
  await p.reply(snapshot()); assertPolling(p, 5000);
  await p.advance(4999); assert.equal(p.pending.length, 0);
  await p.advance(1); assert.equal(p.pending.length, 1);
});

test('an initially hidden page loads immediately and waits thirty seconds after completion', async () => {
  const p = page({hidden:true}); await p.tick();
  assert.equal(p.pending.length, 1);
  await p.advance(45000);
  assert.equal(p.pending.length, 1);
  assert.equal(p.scheduled.size, 0);
  await p.reply(snapshot()); assertPolling(p, 30000);
});

function archive() {
  return {...snapshot(), lifecycle:'archived', round_number:1, archives:[],
    archived_at:'2026-01-01T00:00:00Z', notice:'Final MR coverage'};
}

test('archives keep sixty seconds in either visibility and immediately check on return', async () => {
  for (const hidden of [false, true]) {
    const p = page({admin:true, hidden}); await p.tick(); await p.reply(archive());
    assert.equal(p.pending.length, 0); // Archives do not read admin analysis.
    assertPolling(p, 60000);
    p.setHidden(true); assertPolling(p, 60000);
    await p.advance(59999); assert.equal(p.pending.length, 0);
    p.setHidden(false);
    assert.equal(p.pending.length, 1);
    assert.equal(p.scheduled.size, 0);
    await p.reply(archive()); assertPolling(p, 60000);
    await p.advance(59999); assert.equal(p.pending.length, 0);
    await p.advance(1); assert.equal(p.pending.length, 1);
  }
});

test('a reopened archive uses visibility at completion for the new active round', async () => {
  for (const hidden of [false, true]) {
    const p = page(); await p.tick(); await p.reply(archive());
    p.setHidden(true); p.setHidden(false);
    assert.equal(p.pending.length, 1);
    if (hidden) p.setHidden(true);
    await p.reply({...snapshot(), lifecycle:'active', round_number:2});
    assertPolling(p, hidden ? 30000 : 5000);
  }
});

test('rapid visibility changes join slow report reads and leave one latest-state timer', async () => {
  for (const hidden of [false, true]) {
    const p = page(); await p.tick();
    const shared = p.run('refresh()');
    for (let i = 0; i < 5; i++) { p.setHidden(true); p.setHidden(false); }
    p.setHidden(hidden);
    assert.equal(p.run('refresh()'), shared);
    await p.advance(90000);
    assert.equal(p.pending.length, 1);
    assert.equal(p.scheduled.size, 0);
    assert.equal(p.calls.filter(path=>path.endsWith('/mr-presentation')).length, 1);
    await p.reply(snapshot()); await shared;
    assertPolling(p, hidden ? 30000 : 5000);
    // An immediate interaction removes the pending timer even if the read is slow.
    const manual = p.run('refresh()');
    assert.equal(p.scheduled.size, 0);
    await p.advance(90000);
    assert.equal(p.pending.length, 1);
    await p.reply(snapshot()); await manual;
    assertPolling(p, hidden ? 30000 : 5000);
  }
});

test('visibility changes during sequential admin state reads wait for the full round', async () => {
  for (const hidden of [false, true]) {
    const p = page({admin:true}); await p.tick(); await p.reply(snapshot());
    assert.match(p.pending[0].path, /\/analysis$/);
    const shared = p.run('refresh()');
    p.setHidden(true); p.setHidden(false); p.setHidden(true); p.setHidden(hidden);
    await p.advance(90000);
    assert.equal(p.pending.length, 1);
    assert.equal(p.scheduled.size, 0);
    assert.equal(p.run('refresh()'), shared);
    await p.reply({status:'succeeded'}); await shared;
    assertPolling(p, hidden ? 30000 : 5000);
    assert.equal(p.calls.filter(path=>path.endsWith('/analysis')).length, 1);
    assert.equal(p.calls.filter(path=>path.endsWith('/mr-presentation')).length, 1);
  }
});

test('initial and later read failures use current visibility and last known lifecycle', async () => {
  for (const hidden of [false, true]) {
    for (const [error, status] of [['reader_maintenance_busy', 503], ['unauthorized', 401]]) {
      const p = page({hidden:!hidden}); await p.tick(); p.setHidden(hidden);
      await p.reply({error}, status);
      assertPolling(p, hidden ? 30000 : 5000);
      for (const state of [snapshot(), archive()]) {
        const success = p.run('refresh()'); await p.reply(state); await success;
        const failed = p.run('refresh()');
        p.setHidden(!hidden); p.setHidden(hidden);
        await p.reply({error}, status); await failed;
        assertPolling(p, state.lifecycle === 'archived' ? 60000 : hidden ? 30000 : 5000);
      }
    }
  }
});

test('admin state failure still schedules once using completion visibility', async () => {
  const p = page({admin:true}); await p.tick(); await p.reply(snapshot());
  p.setHidden(true);
  await p.reply({error:'reader_maintenance_busy'}, 503);
  assertPolling(p, 30000);
});

test('manual admin retry remains immediate on a hidden tab without adding a timer', async () => {
  const p = page({admin:true, hidden:true}); await p.tick(); await p.reply(snapshot());
  await p.reply({status:'succeeded'}); assertPolling(p, 30000);
  const retry = p.el('retry-analysis').handlers.click();
  assert.equal(p.pending.length, 1);
  assert.match(p.pending[0].path, /\/analysis\/retry$/);
  assert.equal(p.pending[0].options.method, 'POST');
  await p.reply({status:'queued'});
  assert.match(p.pending[0].path, /\/analysis$/);
  await p.reply({status:'queued'}); await retry;
  assertPolling(p, 30000);
  assert.equal(p.pending.length, 0);
  await p.advance(30000);
  assert.equal(p.pending.length, 1);
  assert.match(p.pending[0].path, /\/mr-presentation$/);
});

test('the same two-second response latency produces fewer hidden automatic rounds', async () => {
  async function count(hidden) {
    const p = page({hidden}); await p.tick();
    for (let second = 0; second < 90; second++) {
      await p.advance(1000);
      if (p.pending.length && p.pending[0].started + 2000 <= (second + 1) * 1000) {
        await p.reply(snapshot());
      }
    }
    return p.calls.filter(path=>path.endsWith('/mr-presentation')).length;
  }
  const visible = await count(false), hidden = await count(true);
  assert.equal(visible, 13);
  assert.equal(hidden, 3);
  assert.ok(hidden < visible);
});

test('latest MR counts and source are separate from formal build percentage', async () => {
  const p = page(); await p.tick(); const s = snapshot(); await p.reply(s);
  assert.equal(p.calls.at(-1), '/api/v1/cycles/cycle/mr-presentation');
  assert.equal(p.el('not-measurable').textContent, 1);
  assert.equal(p.el('partial-summary').hidden, true);
  assert.equal(p.el('percent').textContent, '—');
  assert.match(p.el('report-meta').textContent, /new-comm/);
  assert.match(p.el('build-report-meta').textContent, /old-build.*99.83%/);
  assert.equal(p.heading.textContent, 'iOS Changed Line Coverage Report');
  assert.equal(p.document.title, 'iOS Coverage Report');
  const loading = p.run("loadFile('" + 'f'.repeat(64) + "')");
  assert.match(p.pending[0].path, /page_version=123&presentation_id=a{64}&file_id=f{64}/);
  await p.reply(detail(s)); await loading;
  assert.equal(p.el('detail').children[0].children[3].textContent, 'latest documentation');
  p.el('only-uncovered').checked = true;
  p.el('only-uncovered').handlers.change();
  assert.match(p.el('file-list').children[0].textContent, /No files match/);
});

test('waiting labels replace selection failure without changing coverage or selected details', async () => {
  const p = page(); await p.tick(); const s = snapshot();
  s.analysis = {status:'failed', display_status:'waiting_build'};
  Object.assign(s.projection.summary, {covered:1248, uncovered:162, changed_line_coverage_percent:88.51});
  await p.reply(s);
  assert.equal(p.el('status-text').textContent, 'Waiting for Build');
  assert.equal(p.el('status-dot').className, 'dot waiting_build');
  assert.doesNotMatch(p.el('analysis-note').textContent, /failed/i);
  assert.equal(p.el('percent').textContent, '88.51%');
  const loading = p.run(`loadFile('${'f'.repeat(64)}')`);
  await p.reply(detail(s)); await loading;
  const refreshing = p.run('refresh()');
  s.analysis.display_status = 'waiting_runs';
  await p.reply(s); await refreshing;
  assert.equal(p.el('status-text').textContent, 'Waiting for Test Data');
  assert.match(p.el('analysis-note').textContent, /current Build.*verified coverage/);
  assert.equal(p.el('detail').children[0].children[3].textContent, 'latest documentation');
  // The admin endpoint retains raw failure diagnostics but uses the same label.
  p.run("setStatus({status:'failed',display_status:'waiting_runs',error:{code:'current_build_not_found'}})");
  assert.equal(p.el('status-text').textContent, 'Waiting for Test Data');
  assert.doesNotMatch(p.el('analysis-note').textContent, /failed|current_build_not_found/i);
  p.run("setStatus({status:'failed',display_status:'failed',error:{code:'llvm_export_failed'}})");
  assert.equal(p.el('status-text').textContent, 'Failed');
  assert.match(p.el('analysis-note').textContent, /llvm_export_failed/);
  assert.equal(p.el('percent').textContent, '88.51%');
});

test('waiting input labels keep queued and running attempts visible and diff-only wording accurate', async () => {
  const p = page(); await p.tick(); const s = snapshot();
  Object.assign(s, {status:'diff_only',report:null,build_count:0});
  s.analysis = {status:'failed',display_status:'waiting_build'};
  await p.reply(s);
  assert.equal(p.el('status-text').textContent, 'Waiting for Build');
  assert.match(p.el('analysis-note').textContent, /showing diff only/);
  for (const [status, label] of [['queued','Queued'],['running','Analyzing'],['succeeded','Completed']]) {
    p.run(`setStatus({status:'${status}',display_status:'${status}'})`);
    assert.equal(p.el('status-text').textContent, label);
  }
});

test('Android labels and root-isolated Build sources retain their own detail endpoint', async () => {
  const p = page(); await p.tick(); const s = snapshot();
  const file = {file_id:'e'.repeat(64), repo_relative_path:'Guide.md', source_root_id:'embedded-library',
    kind:'build_source', covered:1, uncovered:0, not_measurable:0, unknown:0};
  Object.assign(s.report, {coverage_engine:'jacoco', variant:'primaryDebug', build_source_files:[file]});
  await p.reply(s);
  assert.equal(p.heading.textContent, 'Android Changed Line Coverage Report');
  assert.equal(p.document.title, 'Android Coverage Report');
  assert.match(p.el('build-report-meta').textContent, /Android \/ JaCoCo.*primaryDebug.*partial coverage stays red/);
  assert.equal(p.el('file-list').children.length, 2);
  assert.match(p.el('file-list').children[1].children[0].textContent, /Full Build Source \(outside MR\).*embedded-library/);
  const loading = p.run(`loadFile('${file.file_id}')`);
  assert.equal(p.pending[0].path, `/api/v1/cycles/cycle/report/files/${file.file_id}`);
  await p.reply({cycle_id:'cycle', generation:7, file,
    lines:[{new_line_number:1, state:'covered', coverage_source:'current_build', source_text:'library source'}]});
  await loading;
  assert.equal(p.el('detail').children[0].children[3].textContent, 'library source');
  assert.equal(p.el('not-measurable').textContent, 1);
});

test('updated MR displays its own coverage ratio and retains the formal Build percentage', async () => {
  const p = page(); await p.tick(); const s = snapshot();
  Object.assign(s.projection.summary, {covered:431, uncovered:210, measurable:641,
    changed_line_coverage_percent:431 / 641 * 100});
  await p.reply(s);
  assert.equal(p.el('percent').textContent, '67.24%');
  assert.match(p.el('report-meta').textContent, /Covered \/ \(Covered \+ Uncovered\)/);
  assert.doesNotMatch(p.el('report-meta').textContent, /coverage is not calculated/i);
  assert.match(p.el('build-report-meta').textContent, /99.83%/);
});

test('the same diff displays one ratio while retaining formal Build identity', async () => {
  const p = page(); await p.tick(); const s = snapshot();
  s.mr.diff = {base_sha:'base', start_sha:'base', head_sha:'current'};
  s.report.build_diff = {...s.mr.diff};
  Object.assign(s.projection.summary, {covered:379, uncovered:79, measurable:458,
    changed_line_coverage_percent:379 / 458 * 100});
  s.report.summary.changed_line_coverage_percent = 85.33;
  await p.reply(s);
  assert.equal(p.el('percent').textContent, '82.75%');
  assert.match(p.el('build-report-meta').textContent, /Generation 7.*old-build.*current/);
  assert.doesNotMatch(p.el('build-report-meta').textContent, /%|Measurable Coverage/);

  const refresh = p.run('refresh()');
  s.report.build_diff.base_sha = 'other-base';
  await p.reply(s); await refresh;
  assert.match(p.el('build-report-meta').textContent, /85.33%/);
});

test('new presentation at the same generation invalidates old rows and late detail', async () => {
  const p = page(); await p.tick(); const a = snapshot(); await p.reply(a);
  const loading = p.run("loadFile('" + 'f'.repeat(64) + "')");
  const refreshing = p.run('refresh()');
  await p.reply(snapshot('b'.repeat(64), '124'), 200, 1); await refreshing;
  await p.reply(detail(a, 'old text')); await loading;
  assert.match(p.el('detail').children[0].textContent, /Select a file/);
  assert.equal(p.el('content').hidden, false);
});

test('unchanged polling allows a pending bound detail to finish', async () => {
  const p = page(); await p.tick(); const s = snapshot(); await p.reply(s);
  const loading = p.run("loadFile('" + 'f'.repeat(64) + "')");
  const refreshing = p.run('refresh()'); await p.reply(snapshot(), 200, 1); await refreshing;
  await p.reply(detail(s)); await loading;
  assert.equal(p.el('detail').children[0].children[3].textContent, 'latest documentation');
});

test('a file click immediately selects the file and shows loading feedback', async () => {
  const p = page(); await p.tick(); const s = twoFiles(); await p.reply(s);
  const first = p.el('file-list').children[0].handlers.click();
  assert.match(p.el('file-list').children[0].className, /active/);
  assert.match(p.el('detail').children[0].textContent, /Loading code/);
  await p.reply(detail(s, 'file A')); await first;
  const second = p.el('file-list').children[1].handlers.click();
  assert.match(p.el('file-list').children[1].className, /active/);
  assert.match(p.el('detail').children[0].textContent, /Loading code/);
  await p.reply({...detail(s, 'file B'), file:s.projection.files[1]}); await second;
  assert.equal(p.el('detail').children[0].children[3].textContent, 'file B');
});

test('maintenance polling keeps the MR view and pending file without formal fallback', async () => {
  const p = page(); await p.tick(); const s = snapshot();
  Object.assign(s.projection.summary, {covered:1454, uncovered:90, partially_covered:37, marked_unreachable:49});
  await p.reply(s);
  const loading = p.run(`loadFile('${s.projection.files[0].file_id}')`);
  const refreshing = p.run('refresh()');
  await p.reply({error:'reader_maintenance_busy'}, 503, 1); await refreshing;
  assert.equal(p.calls.some(path => path.endsWith('/report')), false);
  assert.equal(p.el('content').hidden, false);
  assert.equal(p.el('uncovered').textContent, 90);
  assert.equal(p.el('partial-summary').textContent, 'Partially Covered: 37');
  assert.equal(p.el('marked-summary').textContent, 'Marked Unreachable: 49');
  assert.match(p.el('page-error').textContent, /maintenance/i);
  assert.match(p.el('detail').children[0].textContent, /Loading code/);
  await p.reply(detail(s)); await loading;
  const row = p.el('detail').children[0];
  const retry = p.run('refresh()'); await p.reply(s); await retry;
  assert.equal(p.el('page-error').hidden, true);
  assert.equal(p.el('detail').children[0], row);
});

test('a maintenance-delayed file shows an actionable error and can be selected again', async () => {
  const p = page(); await p.tick(); const s = snapshot(); await p.reply(s);
  const loading = p.el('file-list').children[0].handlers.click();
  await p.reply({error:'reader_maintenance_busy'}, 503); await loading;
  assert.match(p.el('detail').children[0].textContent, /maintenance.*try again/i);
  const retry = p.el('file-list').children[0].handlers.click();
  assert.match(p.el('detail').children[0].textContent, /Loading code/);
  await p.reply(detail(s)); await retry;
  assert.equal(p.el('detail').children[0].children[3].textContent, 'latest documentation');
});

test('maintenance on first load skips formal fallback and recovers on the next poll', async () => {
  const p = page(); await p.tick();
  await p.reply({error:'reader_maintenance_busy'}, 503);
  assert.equal(p.pending.length, 0);
  assert.equal(p.calls.some(path => path.endsWith('/report')), false);
  assert.equal(p.el('page-error').hidden, false);
  assert.match(p.el('page-error').textContent, /maintenance/i);
  const retry = p.run('refresh()'); await p.reply(snapshot()); await retry;
  assert.equal(p.el('content').hidden, false);
  assert.equal(p.el('page-error').hidden, true);
});

test('file clicks cannot overwrite a newer selection', async () => {
  const p = page(); await p.tick(); const s = snapshot(); await p.reply(s);
  const first = p.run("loadFile('" + 'f'.repeat(64) + "')");
  const second = p.run("loadFile('" + 'f'.repeat(64) + "')");
  await p.reply(detail(s, 'second'), 200, 1); await second;
  await p.reply(detail(s, 'first')); await first;
  assert.equal(p.el('detail').children[0].children[3].textContent, 'second');
});

for (const hidden of [false, true]) {
  test(`expired detail immediately refreshes with one timer (hidden=${hidden})`, async () => {
    const p = page({hidden}); await p.tick(); const s = snapshot(); await p.reply(s);
    const loading = p.run("loadFile('" + 'f'.repeat(64) + "')");
    await p.reply({error:'presentation_expired'}, 409);
    assert.equal(p.scheduled.size, 0);
    assert.equal(p.pending.length, 1);
    assert.equal(p.pending[0].path, '/api/v1/cycles/cycle/mr-presentation');
    const next = snapshot('b'.repeat(64), '124');
    await p.reply(next);
    assert.match(p.pending[0].path, /page_version=124&presentation_id=b{64}/);
    await p.reply(detail(next)); await loading;
    assertPolling(p, hidden ? 30000 : 5000);
    assert.equal(p.el('detail').children[0].children[3].textContent, 'latest documentation');
  });
}

test('unverified latest MR falls back to separately labeled formal report', async () => {
  const p = page(); await p.tick(); await p.reply(snapshot());
  const refreshing = p.run('refresh()');
  await p.reply({can_annotate:false, projection:null, status:'page_version_unverified'});
  assert.equal(p.pending[0].path, '/api/v1/cycles/cycle/report');
  const s = snapshot();
  await p.reply({...s.report, files:s.projection.files}); await refreshing;
  assert.equal(p.el('content').hidden, false);
  assert.match(p.el('report-notice').textContent, /MR is updating.*not the latest MR diff/);
  assert.equal(p.el('diff-title').textContent, 'Build Changed Files and New Lines');
});

test('non-MR legacy cycle retains formal summary and report file API', async () => {
  const p = page(); await p.tick(); const s = snapshot(null, null); s.mr = null;
  s.projection.strict_match = true; s.projection.summary.changed_line_coverage_percent = 99.83;
  await p.reply(s); assert.equal(p.el('percent').textContent, '99.83%');
  const loading = p.run("loadFile('" + 'f'.repeat(64) + "')");
  assert.match(p.pending[0].path, /\/report\/files\/f{64}$/);
  await p.reply(detail(s)); await loading;
});

for (const unavailable of ['closed', 'gitlab-error', 'network-error']) {
  test(`${unavailable} still permits formal report source browsing and later MR recovery`, async () => {
    const p = page(); await p.tick(); const s = snapshot();
    if (unavailable === 'closed') {
      await p.reply({can_annotate:false, projection:null, status:'mr_not_open'});
    } else if (unavailable === 'network-error') {
      p.pending.shift().reject(new TypeError('Failed to fetch'));
      await p.tick();
    } else {
      await p.reply({error:'gitlab_unavailable'}, 502);
    }
    assert.equal(p.pending[0].path, '/api/v1/cycles/cycle/report');
    await p.reply({...s.report, orchestration_input_sha256:'old-input', files:s.projection.files});
    assert.equal(p.el('content').hidden, false);
    assert.equal(p.el('page-error').hidden, true);
    assert.match(p.el('report-notice').textContent, /formal Build report, not the latest MR diff/);
    if (unavailable === 'closed') assert.match(p.el('report-notice').textContent, /closed or merged/);
    const loading = p.run("loadFile('" + 'f'.repeat(64) + "')");
    assert.match(p.pending[0].path, /\/report\/files\/f{64}$/);
    await p.reply(detail(s, 'formal build source')); await loading;
    assert.equal(p.el('detail').children[0].children[3].textContent, 'formal build source');
    const refreshing = p.run('refresh()'); await p.reply(s); await refreshing;
    assert.match(p.el('diff-title').textContent, /Latest MR/);
    assert.equal(p.el('report-notice').textContent, '');
    assert.match(p.el('detail').children[0].textContent, /Select a file/);
  });
}

test('missing or corrupt formal report is never fabricated as fallback', async () => {
  const p = page(); await p.tick();
  await p.reply({can_annotate:false, projection:null, status:'mr_not_open'});
  await p.reply({error:'report_not_available'}, 409);
  assert.equal(p.el('content').hidden, true);
  assert.equal(p.el('page-error').hidden, false);
  assert.match(p.el('page-error').textContent, /report_not_available/);
});

test('authorization failure does not attempt report fallback', async () => {
  const p = page(); await p.tick(); await p.reply({error:'unauthorized'}, 401);
  assert.equal(p.pending.length, 0);
  assert.equal(p.el('content').hidden, true);
});

function twoFiles() {
  const s = snapshot();
  s.projection.files.push({...s.projection.files[0], file_id:'e'.repeat(64), repo_relative_path:'Other.md'});
  return s;
}

test('same-ID expiry restores requested B after displaying A, even during an existing refresh', async () => {
  const p = page(); await p.tick(); const s = twoFiles(); await p.reply(s);
  const first = p.run("loadFile('" + 'f'.repeat(64) + "')");
  await p.reply(detail(s, 'file A')); await first;
  const loading = p.run("loadFile('" + 'e'.repeat(64) + "')");
  const refreshing = p.run('refresh()');
  await p.reply({error:'presentation_expired'}, 409);
  assert.equal(p.pending.length, 1); // Recovery joins the existing refresh.
  await p.reply(twoFiles()); await refreshing;
  assert.match(p.pending[0].path, /file_id=e{64}/);
  await p.reply({...detail(s, 'file B'), file:s.projection.files[1]}); await loading;
  assert.equal(p.el('detail').children[0].children[3].textContent, 'file B');
  assert.match(p.el('file-list').children[1].className, /active/);
});

test('expiry retries only once and exposes a second failure', async () => {
  const p = page(); await p.tick(); const s = snapshot(); await p.reply(s);
  const loading = p.run("loadFile('" + 'f'.repeat(64) + "')");
  await p.reply({error:'presentation_expired'}, 409); await p.reply(snapshot());
  await p.reply({error:'presentation_expired'}, 409); await loading;
  assert.equal(p.pending.length, 0);
  assert.match(p.el('detail').children[0].textContent, /presentation_expired/);
});

test('maintenance during expiry recovery ends loading even when the next poll has the same identity', async () => {
  const p = page(); await p.tick(); const s = snapshot(); await p.reply(s);
  const loading = p.run(`loadFile('${s.projection.files[0].file_id}')`);
  await p.reply({error:'presentation_expired'}, 409);
  await p.reply({error:'reader_maintenance_busy'}, 503); await loading;
  assert.equal(p.pending.length, 0);
  assert.equal(p.run('loadingFile'), false);
  assert.match(p.el('detail').children[0].textContent, /select.*again.*retry/i);
  const refreshing = p.run('refresh()'); await p.reply(s); await refreshing;
  assert.equal(p.el('page-error').hidden, true);
  assert.doesNotMatch(p.el('detail').children[0].textContent, /Loading code/);
  const retry = p.el('file-list').children[0].handlers.click();
  await p.reply(detail(s)); await retry;
  assert.equal(p.el('detail').children[0].children[3].textContent, 'latest documentation');
});

test('failed expiry recovery cannot end a newer pending file selection', async () => {
  const p = page(); await p.tick(); const s = twoFiles(); await p.reply(s);
  const old = p.run(`loadFile('${s.projection.files[0].file_id}')`);
  await p.reply({error:'presentation_expired'}, 409);
  const newer = p.run(`loadFile('${s.projection.files[1].file_id}')`);
  await p.reply({error:'reader_maintenance_busy'}, 503); await old;
  assert.equal(p.pending.length, 1);
  assert.match(p.el('detail').children[0].textContent, /Loading code/);
  await p.reply({...detail(s, 'newer source'), file:s.projection.files[1]}); await newer;
  assert.equal(p.el('detail').children[0].children[3].textContent, 'newer source');
});

for (const field of ['file_id', 'presentation_id', 'page_version', 'cycle_id']) {
  test(`rejected ${field} detail identity ends loading without displaying mismatched source`, async () => {
    const p = page(); await p.tick(); const s = snapshot(); await p.reply(s);
    const loading = p.run(`loadFile('${s.projection.files[0].file_id}')`);
    const invalid = detail(s, 'mismatched source');
    if (field === 'file_id') invalid.file = {...invalid.file, file_id:'e'.repeat(64)};
    else invalid[field] = 'mismatched';
    await p.reply(invalid); await loading;
    assert.equal(p.pending.length, 0);
    assert.equal(p.run('loadingFile'), false);
    assert.match(p.el('detail').children[0].textContent, /select.*again.*retry/i);
    assert.doesNotMatch(p.el('detail').children[0].textContent, /mismatched source/);
  });
}

test('a failed poll invalidating pending detail cannot revive an orphaned loader on a later same-ID poll', async () => {
  const p = page(); await p.tick(); const s = snapshot(); await p.reply(s);
  const loading = p.run(`loadFile('${s.projection.files[0].file_id}')`);
  const refreshing = p.run('refresh()');
  await p.reply({error:'unauthorized'}, 401, 1); await refreshing;
  await p.reply(detail(s, 'invalidated source')); await loading;
  const retry = p.run('refresh()'); await p.reply(s); await retry;
  assert.equal(p.run('loadingFile'), false);
  assert.doesNotMatch(p.el('detail').children[0].textContent, /Loading code|invalidated source/);
});

test('expiry recovery never overrides a newer user selection', async () => {
  const p = page(); await p.tick(); const s = twoFiles(); await p.reply(s);
  const loading = p.run("loadFile('" + 'e'.repeat(64) + "')");
  await p.reply({error:'presentation_expired'}, 409);
  const newer = p.run("loadFile('" + 'f'.repeat(64) + "')");
  await p.reply(detail(s, 'newer click'), 200, 1); await newer;
  await p.reply(twoFiles()); await loading;
  assert.equal(p.pending.length, 0);
  assert.equal(p.el('detail').children[0].children[3].textContent, 'newer click');
});

test('MR evidence time advances independently of formal report and failed-attempt times', async () => {
  const p = page(); await p.tick(); const s = snapshot();
  s.projection.updated_at = '2026-01-02T06:00:00Z';
  await p.reply(s);
  const before = p.el('updated-at').textContent;
  assert.equal(before, `Coverage evidence updated ${new Date(s.projection.updated_at).toLocaleString('en-US')}`);
  assert.match(p.el('build-report-meta').textContent, new RegExp('Updated '));
  assert.ok(p.el('build-report-meta').textContent.includes(new Date(s.report.updated_at).toLocaleString('en-US')));
  p.run("setStatus({status:'running',requested_at:'2026-02-01T01:00:00Z',started_at:'2026-02-01T01:01:00Z'})");
  assert.match(p.el('analysis-times').textContent, /Requested.*Started/);
  assert.equal(p.el('updated-at').textContent, before);
  const refreshing = p.run('refresh()');
  s.projection.updated_at = '2026-01-02T09:00:00Z';
  await p.reply(s); await refreshing;
  assert.equal(p.el('updated-at').textContent, `Coverage evidence updated ${new Date(s.projection.updated_at).toLocaleString('en-US')}`);
  assert.equal(p.el('percent').textContent, '—');
  assert.ok(p.el('build-report-meta').textContent.includes(new Date(s.report.updated_at).toLocaleString('en-US')));
  const fallback = p.run('refresh()');
  await p.reply({can_annotate:false, projection:null, status:'page_version_unverified'});
  await p.reply({...s.report, files:s.projection.files}); await fallback;
  assert.equal(p.el('updated-at').textContent, `Build report updated ${new Date(s.report.updated_at).toLocaleString('en-US')}`);
});

function diffOnly() {
  const s = snapshot();
  s.status = 'diff_only'; s.report = null; s.build_count = 0;
  s.analysis = {status:'idle', completed_generation:0};
  s.notice = 'No Build package yet; showing the MR diff only, without coverage data.';
  return s;
}

test('no-build Cycle displays verified diff and source without reading formal report', async () => {
  const p = page(); await p.tick(); const s = diffOnly(); await p.reply(s);
  assert.equal(p.el('content').hidden, false);
  assert.equal(p.el('percent').textContent, '—');
  assert.equal(p.el('status-text').textContent, 'Diff Only');
  assert.equal(p.el('updated-at').textContent, 'No coverage evidence yet');
  assert.match(p.el('report-notice').textContent, /No Build package yet/);
  assert.doesNotMatch(p.el('build-report-meta').textContent, /old-build|99.83/);
  assert.equal(p.calls.some(path => path.endsWith('/report')), false);
  const loading = p.run("loadFile('" + 'f'.repeat(64) + "')");
  await p.reply(detail(s, '# Unbuilt doc')); await loading;
  assert.equal(p.el('detail').children[0].children[3].textContent, '# Unbuilt doc');
});

test('diff-only polling and later first formal report replace old rows safely', async () => {
  const p = page(); await p.tick(); const s = diffOnly(); await p.reply(s);
  const polling = p.run('refresh()'); await p.reply(diffOnly()); await polling;
  assert.equal(p.el('content').hidden, false);
  const loading = p.run("loadFile('" + 'f'.repeat(64) + "')");
  const refreshing = p.run('refresh()');
  const built = snapshot('b'.repeat(64));
  await p.reply(built, 200, 1); await refreshing;
  await p.reply(detail(s, 'obsolete unbuilt row')); await loading;
  assert.match(p.el('build-report-meta').textContent, /old-build.*99.83%/);
  assert.equal(p.el('report-notice').textContent, '');
  assert.match(p.el('detail').children[0].textContent, /Select a file/);
});

test('diff-only analysis failure does not claim verified Build evidence', async () => {
  const p = page(); await p.tick(); const s = diffOnly();
  s.analysis = {status:'failed'}; await p.reply(s);
  assert.match(p.el('analysis-note').textContent, /showing diff only/i);
  assert.doesNotMatch(p.el('analysis-note').textContent, /verified Build evidence/);
});

test('same-ID first Build registration updates metadata without clearing selected or pending detail', async () => {
  const p = page(); await p.tick(); const s = diffOnly(); await p.reply(s);
  const first = p.run("loadFile('" + 'f'.repeat(64) + "')");
  await p.reply(detail(s, 'selected source')); await first;
  const selectedRow = p.el('detail').children[0];
  const fileButton = p.el('file-list').children[0];
  const loading = p.run("loadFile('" + 'f'.repeat(64) + "')");
  const refreshing = p.run('refresh()');
  const registered = diffOnly();
  registered.build_count = 1;
  registered.notice = 'No successful Build report yet; showing the MR diff only, without coverage data.';
  registered.analysis.status = 'running';
  await p.reply(registered, 200, 1); await refreshing;
  assert.equal(p.el('build-report-meta').textContent, 'No successful formal Build report yet');
  assert.doesNotMatch(p.el('build-report-meta').textContent, /No Build package yet/);
  assert.equal(p.el('status-text').textContent, 'Analyzing');
  assert.equal(p.el('report-notice').textContent, registered.notice);
  assert.equal(p.el('detail').children[0], selectedRow);
  assert.equal(p.el('file-list').children[0], fileButton);
  assert.match(fileButton.className, /active/);
  await p.reply(detail(registered, 'pending source')); await loading;
  assert.equal(p.el('detail').children[0].children[3].textContent, 'pending source');
});

test('late Build source detail cannot replace a newer file or generation', async () => {
  const p = page(); await p.tick(); const s = snapshot();
  const files = ['e', 'd'].map(letter => ({
    file_id:letter.repeat(64), repo_relative_path:'Owner.java', source_root_id:letter,
    kind:'build_source', covered:1, uncovered:0, not_measurable:0, unknown:0
  }));
  Object.assign(s.report, {coverage_engine:'jacoco', variant:'debug', build_source_files:files});
  await p.reply(s);
  const selected = (index) => p.run(`loadFile('${files[index].file_id}')`);
  const payload = (index, text, generation = 7) => ({
    cycle_id:'cycle', generation, file:files[index],
    lines:[{new_line_number:1, state:'covered', coverage_source:'current_build', source_text:text}]
  });
  const first = selected(0);
  const second = selected(1);
  await p.reply(payload(1, 'selected root'), 200, 1); await second;
  await p.reply(payload(0, 'late root')); await first;
  assert.equal(p.el('detail').children[0].children[3].textContent, 'selected root');

  const stale = selected(0);
  await p.reply(payload(0, 'different formal generation', 8));
  assert.match(p.pending[0].path, /mr-presentation$/);
  const updated = structuredClone(s);
  updated.report.generation = 8;
  updated.report.orchestration_input_sha256 = '8'.repeat(64);
  await p.reply(updated); await stale;
  assert.match(p.el('detail').children[0].textContent, /Select a file/);
});

for (const recovery of ['busy', 'unchanged']) {
  test(`Build generation mismatch with ${recovery} recovery ends loading`, async () => {
    const p = page(); await p.tick(); const s = snapshot();
    const file = {file_id:'e'.repeat(64), repo_relative_path:'Owner.java', source_root_id:'main',
      kind:'build_source', covered:1, uncovered:0, not_measurable:0, unknown:0};
    Object.assign(s.report, {coverage_engine:'jacoco', build_source_files:[file]});
    await p.reply(s);
    const loading = p.run(`loadFile('${file.file_id}')`);
    await p.reply({cycle_id:'cycle', generation:8, file,
      lines:[{new_line_number:1, state:'covered', source_text:'mismatched generation'}]});
    if (recovery === 'busy') await p.reply({error:'reader_maintenance_busy'}, 503);
    else await p.reply(s);
    await loading;
    assert.equal(p.pending.length, 0);
    assert.equal(p.run('loadingFile'), false);
    assert.match(p.el('detail').children[0].textContent, /select.*again.*retry/i);
    assert.doesNotMatch(p.el('detail').children[0].textContent, /mismatched generation/);
  });
}

for (const hidden of [false, true]) {
  test(`MR marks and revokes immediately with one timer (hidden=${hidden})`, async () => {
    const p = page({hidden}); await p.tick();
    const initial = snapshot();
    initial.can_manage_mr_line_marks = true;
    const file = initial.projection.files[0];
    Object.assign(file, {uncovered:1, marked_unreachable:0});
    Object.assign(initial.projection.summary, {covered:6, uncovered:2, marked_unreachable:0, partially_covered:1,
      changed_line_coverage_percent:75});
    await p.reply(initial);
    const loading = p.run(`loadFile('${file.file_id}')`);
    const row = {new_line_number:3, state:'uncovered', source_text:'run()', can_mark_unreachable:true};
    await p.reply({...detail(initial), lines:[row]}); await loading;
    p.el('only-uncovered').checked = true;
    p.el('only-uncovered').handlers.change();
    let button = p.el('detail').children[0].children[4];
    assert.equal(button.textContent, 'Mark Unreachable');
    const mark = button.handlers.click();
    assert.equal(p.pending[0].path, '/api/v1/cycles/cycle/mr-line-marks');
    assert.deepEqual(JSON.parse(p.pending[0].options.body), {action:'mark', page_version:'123',
      presentation_id:initial.presentation_id, file_id:file.file_id, line:3});
    await p.reply({annotation_id:'mark-id', marked:true});
    assert.equal(p.scheduled.size, 0);
    assert.equal(p.pending.length, 1);
    assert.match(p.pending[0].path, /\/mr-presentation$/);
    const marked = structuredClone(initial); marked.presentation_id = 'b'.repeat(64);
    marked.projection.summary.marked_unreachable = marked.projection.files[0].marked_unreachable = 1;
    await p.reply(marked);
    await p.reply({...detail(marked), lines:[{...row, can_mark_unreachable:false, marked_unreachable:'mark-id'}]});
    await mark;
    assertPolling(p, hidden ? 30000 : 5000);
    assert.equal(p.el('percent').textContent, '75.00%');
    assert.equal(p.el('uncovered').textContent, 2);
    assert.equal(p.el('partial-summary').hidden, false);
    assert.equal(p.el('partial-summary').textContent, 'Partially Covered: 1');
    assert.equal(p.el('marked-summary').textContent, 'Marked Unreachable: 1');
    assert.match(p.el('file-list').children[0].children[1].textContent, /including 1 Marked Unreachable/);
    assert.equal(p.el('detail').children[0].children[1].textContent, 'Marked Unreachable');
    button = p.el('detail').children[0].children[4];
    assert.equal(button.textContent, 'Revoke Annotation');
    const revoke = button.handlers.click();
    assert.deepEqual(JSON.parse(p.pending[0].options.body), {action:'revoke', page_version:'123',
      presentation_id:marked.presentation_id, file_id:file.file_id, line:3, annotation_id:'mark-id'});
    await p.reply({annotation_id:'mark-id', marked:false});
    initial.presentation_id = 'c'.repeat(64);
    await p.reply(initial);
    await p.reply({...detail(initial), lines:[row]});
    await revoke;
    assertPolling(p, hidden ? 30000 : 5000);
    assert.equal(p.el('marked-summary').textContent, 'Marked Unreachable: 0');
    assert.equal(p.el('detail').children[0].children[4].textContent, 'Mark Unreachable');
  });
}

test('a completed mark reloads the newer file selection against the refreshed presentation', async () => {
  const p = page(); await p.tick();
  const initial = twoFiles();
  initial.can_manage_mr_line_marks = true;
  const [first, second] = initial.projection.files;
  await p.reply(initial);
  const openFirst = p.run(`loadFile('${first.file_id}')`);
  const eligible = {new_line_number:3, state:'uncovered', source_text:'file A', can_mark_unreachable:true};
  await p.reply({...detail(initial), lines:[eligible]}); await openFirst;
  const marking = p.el('detail').children[0].children[4].handlers.click();

  const openSecond = p.run(`loadFile('${second.file_id}')`);
  await p.reply({...detail(initial, 'file B'), file:second}, 200, 1); await openSecond;
  await p.reply({annotation_id:'mark-id', marked:true});
  const latest = {...initial, presentation_id:'b'.repeat(64)};
  await p.reply(latest);

  assert.equal(p.pending.length, 1);
  assert.match(p.pending[0].path, /presentation_id=b{64}&file_id=e{64}/);
  await p.reply({...detail(latest, 'refreshed file B'), file:second}); await marking;
  assert.equal(p.el('detail').children[0].children[3].textContent, 'refreshed file B');
  assert.match(p.el('file-list').children[1].className, /active/);
});

test('partial rows stay in the uncovered filter without a mark button', async () => {
  const p = page();
  await p.tick();
  const report = snapshot();
  report.can_manage_mr_line_marks = true;
  const file = report.projection.files[0];
  file.uncovered = 2;
  await p.reply(report);
  const loading = p.run(`loadFile('${file.file_id}')`);
  await p.reply({ ...detail(report), lines: [
    { new_line_number: 1, state: 'covered', source_text: 'tested()' },
    { new_line_number: 2, state: 'uncovered', partially_covered: true, source_text: 'partlyTested()' },
    { new_line_number: 3, state: 'uncovered', can_mark_unreachable: true, source_text: 'miss()' },
  ] });
  await loading;
  p.el('only-uncovered').checked = true;
  p.el('only-uncovered').handlers.change();
  const rows = p.el('detail').children;
  assert.equal(rows.length, 2);
  assert.equal(rows[0].children[1].textContent, 'Partially Covered');
  assert.equal(rows[0].children[4], undefined);
  assert.equal(rows[1].children[1].textContent, 'Uncovered');
  assert.equal(rows[1].children[4].textContent, 'Mark Unreachable');
});


test('final archive preserves evidence time, retired origin and reopening-only refresh', async () => {
  const p = page(); await p.tick(); const s = snapshot();
  Object.assign(s, {lifecycle:'archived', round_number:1, archive_id:s.presentation_id,
    archived_at:'2026-12-01T00:00:00Z', platform:'android', can_manage_mr_line_marks:false,
    analysis_origin:s.report, report:null, notice:'Final MR archive (read only).'});
  s.analysis = {status:'failed', display_status:'archived'};
  s.projection.updated_at = '2026-01-02T03:04:05Z';
  await p.reply(s);
  assert.equal(p.heading.textContent, 'Android Final MR Coverage');
  assert.equal(p.el('status-text').textContent, 'Archived');
  assert.match(p.el('build-report-meta').textContent, /Source Build old-build.*retired/);
  assert.match(p.el('updated-at').textContent, /Coverage evidence updated/);
  assert.match(p.el('diff-title').textContent, /Final MR/);
  assert.equal(p.el('retry-analysis').hidden, true);
  assert.equal(p.timers.at(-1),60000);
  assert.ok(!p.calls.some(path=>path.endsWith('/report')));
});

test('damaged archive never falls back to retired formal report', async () => {
  const p = page(); await p.tick();
  await p.reply({error:'mr_archive_invalid',message:'Restore a verified archive'},500);
  assert.ok(!p.calls.some(path=>path.endsWith('/report')));
  assert.match(p.el('page-error').textContent,/verified archive/);
});

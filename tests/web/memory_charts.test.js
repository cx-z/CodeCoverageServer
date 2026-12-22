// Run with: node --test tests/web/memory_charts.test.js
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {test} = require('node:test');
const vm = require('node:vm');

const context = vm.createContext({window:{}});
vm.runInContext(readFileSync(new URL('../../ioscoverage/web/static/memory_charts.js', `file://${__filename}`), 'utf8'), context);
const charts = context.window.MemoryCharts;
const point = (utc, value, run=1) => ({utc, rss:value, footprint:value*.8, display_run:run, complete:true});

test('MB axes fit observations and retain a short peak without smoothing', () => {
  const model = charts.model({points:[point(100,100e6),point(101,480e6),point(102,120e6)]});
  assert.equal(model.unitName,'MB');
  assert.equal(model.yTicks[0].value,0);
  assert.ok(model.maximum>=480e6);
  assert.equal(model.series[0].peak,480e6);
  assert.equal(model.series[0].segments.length,1);
  assert.equal(model.series[0].segments[0][1].point.rss,480e6);
  assert.ok(model.xTicks[0].label.includes(':'));
  assert.ok(model.xTicks.at(-1).x>model.xTicks[0].x);
});

test('unknown values and true display-run changes break lines without inventing zero', () => {
  const points=[point(1,20e6),point(2,30e6),{...point(3,0),complete:false,rss:null,footprint:null},
    point(4,40e6,2),point(5,50e6,2),point(6,60e6,3),{...point(7,0,3),rss:null}];
  const model=charts.model({points});
  assert.deepEqual(Array.from(model.series[0].segments,segment=>segment.length),[2,2,1]);
  assert.equal(model.series[0].latest,null);
  assert.equal(model.series[1].latest,0);
  assert.ok(model.gaps.length>=2);
  assert.equal(charts.bytes(null),'Unavailable');
  assert.equal(charts.bytes(0),'0 B');
});

test('GB reference scale is opt-in so a small task remains readable', () => {
  const curve={points:[point(1,20e6),point(2,50e6)]};
  const options={limits:[2e9,2.5e9]};
  const fitted=charts.model(curve,options,360);
  const full=charts.model(curve,{...options,includeLimits:true},360);
  assert.equal(fitted.unitName,'MB');
  assert.ok(fitted.maximum<2e9);
  assert.equal(full.unitName,'GB');
  assert.ok(full.maximum>=2.5e9);
  assert.ok(full.xTicks.length<=3);
});

test('host metrics stay separate and empty or single-point curves remain finite', () => {
  const host=charts.model({points:[{utc:1,complete:true,wired_bytes:4e9,compressor_bytes:8e9,swap_used_bytes:2e9}]},{host:true});
  assert.equal(host.series.length,3);
  assert.equal(host.series[0].key,'wired_bytes');
  assert.equal(host.unitName,'GB');
  assert.ok(Number.isFinite(host.series[0].segments[0][0].x));
  const empty=charts.model({points:[]});
  assert.equal(empty.samples.length,0);
  assert.equal(empty.series[0].peak,null);
  assert.ok(Number.isFinite(empty.maximum));
});

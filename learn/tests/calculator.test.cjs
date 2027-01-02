// Run from learn with node --test tests/calculator.test.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

// Exercise the page's inline script, recording the labels sent to the canvas.
const html = fs.readFileSync(path.join(__dirname, '../public/calculator.html'), 'utf8');
const script = html.split('<script>')[1].split('</script>')[0];
const noop = () => {};
let page, labels, info;
const run = code => vm.runInContext(code, page, { timeout: 1000 });

test.beforeEach(() => {
  labels = [];
  const ctx = {
    beginPath: noop, moveTo: noop, lineTo: noop, stroke: noop, fill: noop, closePath: noop,
    clearRect: noop, fillRect: noop, measureText: text => ({ width: text.length * 6 }),
    fillText(text) { if (Number.isFinite(Number(text))) labels.push(text); },
  };
  const canvas = { getContext: () => ctx, addEventListener: noop, clientWidth: 1000, clientHeight: 600 };
  info = {};
  page = vm.createContext({
    document: {
      getElementById: id => id === 'view-range' ? info : canvas,
      documentElement: { classList: { contains: () => false } },
      addEventListener: noop,
    },
    window: { addEventListener: noop },
    MutationObserver: class { observe() {} },
  });
  run(script);
});

test('pan right and zoom 40 times', () => {
  run('resetView(); panRight(); for (let i = 0; i < 40; i++) zoomIn()');
  labels.length = 0;
  run('draw()');
  assert.deepEqual(labels.slice(0, 7), [
    '3.599985', '3.59999', '3.599995', '3.6', '3.600005', '3.60001', '3.600015',
  ]);
  assert.match(info.textContent, /^x \[3\.59998, 3\.60002\]/);
});

test('tick accuracy across scales and signs', () => {
  for (const step of [100, 10, 5, 2, 1, .5, .25, .2, .1, .05, .025, .01, .005, .001, .0001, .000005, 1e-8, 1e-9]) {
    const format = page.tickFormatter(step);
    for (const n of [-10, -5, -2, -1, 0, 1, 2, 3, 5, 10]) {
      assert.equal(format(n * step), String(Number((n * step).toPrecision(3))));
    }
  }
  for (const [step, values] of [
    [.000005, [-3.60001, -3.600005, -3.6, -3.599995]],
    [.001, [1000000.001, 1000000.002, 1000000.003]],
    [1e-5, [1e10, 1e10 + 1e-5]],
    [Number.MIN_VALUE, [Number.MIN_VALUE, 2 * Number.MIN_VALUE]],
  ]) {
    assert.deepEqual(values.map(page.tickFormatter(step)).map(Number), values);
  }
  const format = page.tickFormatter(.1);
  assert.equal(format(.1 + .2), '0.3');
  assert.equal(format(1.9999999999999998), '2');
  assert.equal(format(-0), '0');
  assert.equal(format(-1e-16), '0');
});

test('independent axis scales and grid settings', () => {
  for (const [setting, step] of [[1, .025], [2, .05], [3, .1]]) {
    run(`onGridSizeChange(${setting})`);
    assert.equal(page.niceStep(.5, 10), step);
  }
  labels.length = 0;
  run('gridSizeMul = .5; V = { xMin: -2.5, xMax: 2.5, yMin: -.2, yMax: .2 }; draw()');
  assert.ok(labels.includes('0.25'));
  assert.ok(labels.includes('0.025'));
  assert.match(info.textContent, /x \[-2.5, 2.5\]\s+y \[-0.2, 0.2\]/);
});

test('finite bounds stay distinct up to adjacent doubles', () => {
  for (const bounds of [
    [-.000005, .000005], [-3.600005, -3.6], [1000000.00001, 1000000.00002],
    [1, 1 + Number.EPSILON], [0, Number.MIN_VALUE], [-Number.MAX_VALUE, Number.MAX_VALUE],
  ]) {
    assert.deepEqual(JSON.parse(page.formatRange(...bounds)), bounds);
  }
});

test('invalid steps and stalled indices terminate in both renderers', () => {
  for (const step of [0, NaN, Infinity, -Infinity, -1]) {
    assert.deepEqual([...page.gridTicks(-1, 1, step)], []);
    assert.equal(page.tickFormatter(step)(1), '');
  }
  const adjacent = [1, 1 + Number.EPSILON];
  assert.deepEqual([...page.gridTicks(...adjacent, Number.EPSILON / 8)], adjacent);
  assert.deepEqual(adjacent.map(page.tickFormatter(Number.EPSILON)).map(Number), adjacent);
  run('V = { xMin: 1, xMax: 1 + Number.EPSILON, yMin: 0, yMax: Number.MIN_VALUE }; draw(); drawFs(800, 600)');
});

test('grid ticks include decimal endpoints without crossing the bounds', () => {
  const next = 1 + Number.EPSILON;
  for (const [min, max, step, expected] of [
    [-.3, .3, .1, [-.3, -.2, -.1, 0, .1, .2, .3]],
    [0, .3, .1, [0, .1, .2, .3]],
    [-.3, 0, .1, [-.3, -.2, -.1, 0]],
    [.1, .7, .1, [.1, .2, .3, .4, .5, .6, .7]],
    [-.075, .025, .025, [-.075, -.05, -.025, 0, .025]],
    [-.5, .75, .25, [-.5, -.25, 0, .25, .5, .75]],
    [-.29, .26, .1, [-.2, -.1, 0, .1, .2]],
    [.30000000000000004, .39999999999999997, .1, []],
    [1000000.001, 1000000.003, .001, [1000000.001, 1000000.002, 1000000.003]],
    [1000000.0010000002, 1000000.0029999999, .001, [1000000.002]],
    [-3e-12, 1e-12, 1e-12, [-3e-12, -2e-12, -1e-12, 0, 1e-12]],
    [1, next, Number.EPSILON / 8, [1, next]],
  ]) {
    const ticks = [...page.gridTicks(min, max, step)];
    assert.equal(ticks.length, expected.length, `[${min}, ${max}] step ${step}`);
    assert.deepEqual(ticks.map(page.tickFormatter(step)), expected.map(String));
    ticks.forEach((tick, i) => {
      assert.ok(tick >= min && tick <= max);
      assert.ok(i === 0 || tick > ticks[i - 1]);
      assert.ok(Math.abs(tick - expected[i]) <= Number.EPSILON * Math.abs(expected[i]));
    });
  }
});

test('16-digit grid endpoints survive rounding without merging nearby doubles', () => {
  const ticks = [...page.gridTicks(2.9999999999999787, 3, 2e-15)];
  assert.equal(ticks.length, 11);
  assert.equal(ticks.at(-1), 3);
  assert.equal(new Set(ticks.map(page.tickFormatter(2e-15))).size, ticks.length);

  const adjacent = [4.0000000000000036, 4.000000000000004];
  assert.deepEqual(adjacent.map(page.tickFormatter(1e-15)).map(Number), adjacent);
});

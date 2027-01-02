const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { test } = require('node:test');
const vm = require('node:vm');

const app = readFileSync(require.resolve('../static/app.js'), 'utf8');
const ids = ['population', 'mutation_rate', 'generations'];

function lab(defaults = [40, 5, 20]) {
  const frames = new Map();
  let handle = 0;
  let greetings = 0;
  let organisms = 0;
  const canvas = {
    clearRect() {}, fillRect() {}, beginPath() {}, fill() {}, fillText() {},
    arc() { organisms++; },
  };
  const elements = new Map();
  class Element extends EventTarget {
    style = {};
    classList = { add() {} };
    append() {}
    appendChild() {}
    setAttribute() {}
    getContext() { return canvas; }
    set id(id) { elements.set(id, this); }
  }
  const element = () => new Element();

  // Run the browser entry point in isolation, including its real event listeners.
  const document = Object.assign(element(), {
    createElement: element,
    querySelectorAll: () => [],
    querySelector(selector) {
      const id = selector.slice(1);
      if (!elements.has(id)) elements.set(id, element());
      return elements.get(id);
    },
    getElementById: id => elements.get(id),
  });
  const context = vm.createContext({
    document, matchMedia: element, MutationObserver: class { observe() {} },
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    fetch: async () => ({ ok: true, json: () => ({ experiments: [] }) }),
    setTimeout: () => ++greetings, clearTimeout() {},
    requestAnimationFrame(draw) { frames.set(++handle, draw); return handle; },
    cancelAnimationFrame: id => frames.delete(id),
    Math: Object.create(Math),
  });
  context.window = context;
  context.Math.random = () => 0.5;
  vm.runInContext(app, context);

  function reset() {
    organisms = 0;
    elements.get('resetBtn').dispatchEvent(new Event('click'));
  }
  reset(); // No experiment selected.
  context.selectExperiment({
    id: 'natural_selection',
    parameters: ids.map((id, i) => ({ id, default: defaults[i] })),
  });

  function advance(count) {
    for (let i = 0; i < count; i++) {
      assert.equal(frames.size, 1);
      const [[id, draw]] = frames;
      frames.delete(id);
      draw();
    }
  }

  function check(generation, population, fitness) {
    const html = elements.get('measurements').innerHTML;
    for (const [label, value] of Object.entries({
      Generation: generation, Population: population, 'Avg Fitness': fitness,
    })) {
      if (value === undefined) continue;
      const expected = `>${label}</div><div class="meas-value">${value}</div>`;
      assert.ok(html.includes(expected), `Expected ${label} = ${value} in ${html}`);
    }
  }

  function checkReset() {
    context.Math.random = () => 0.25;
    reset();
    assert.deepEqual(ids.map(id => +elements.get('param-' + id).value), defaults);
    assert.deepEqual(ids.map(id => +elements.get('val-' + id).textContent), defaults);
    check(0, defaults[0], '0.250');
    assert.equal(organisms, defaults[0]);
    assert.equal(frames.size, 1);
    assert.equal(greetings, 1);
  }

  function change(id, value) {
    const slider = elements.get('param-' + id);
    slider.value = String(value);
    slider.dispatchEvent(new Event('input'));
  }

  return { advance, change, check, checkReset, frames, context };
}

test('Reset after completion redraws a fresh population and restarts at generation zero', () => {
  const { advance, change, check, checkReset } = lab();
  change('population', 100);
  change('mutation_rate', 15);
  advance(60 * 20 - 1); // Selection draws the first frame synchronously.
  check(20, 100);
  checkReset();
  advance(58);
  check(0, 40);
  advance(1);
  check(1, 40);
});

test('Reset mid-generation restores metadata defaults and restarts the frame count', () => {
  const { advance, change, check, checkReset } = lab([30, 10, 15]);
  change('generations', 50);
  change('population', 80);
  change('mutation_rate', 0);
  advance(205);
  check(3, 80);
  checkReset();
  advance(58);
  check(0, 30);
  change('population', 70);
  advance(1);
  check(1, 70);
});

test('rapid resets keep one cancellable loop and schedule no extra mentor greeting', () => {
  const { advance, check, checkReset, frames, context } = lab();
  for (let i = 0; i < 10; i++) checkReset();
  advance(59);
  check(1, 40);
  context.loadDomain('chemistry');
  assert.equal(frames.size, 0);
});

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = readFileSync(join(__dirname, '../static/app.js'), 'utf8');

function setup() {
  const elements = new Map();
  const requests = [];
  let scheduled;
  const createElement = () => ({
    disabled: false,
    value: '',
    handlers: {},
    classList: { add() {}, remove() {} },
    getContext: () => ({}),
    setAttribute() {},
    appendChild() {},
    remove() {},
    addEventListener(name, callback) { this.handlers[name] = callback; },
  });
  const matchMedia = () => ({ matches: true, addEventListener() {} });
  const ctx = vm.createContext({
    window: { matchMedia },
    matchMedia,
    document: {
      documentElement: {},
      querySelectorAll: () => [],
      querySelector(sel) {
        if (!elements.has(sel)) elements.set(sel, createElement());
        return elements.get(sel);
      },
      createElement,
      addEventListener() {},
    },
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    MutationObserver: class { observe() {} },
    setTimeout(callback) { scheduled = callback; return 1; },
    clearTimeout() { scheduled = undefined; },
    fetch(url, options) {
      if (url !== '/api/mentor') {
        return Promise.resolve({ ok: true, json: async () => ({ experiments: [] }) });
      }
      return new Promise((resolve, reject) => requests.push({
        message: JSON.parse(options.body).message,
        succeed: () => resolve({ ok: true, json: async () => ({ response: 'reply' }) }),
        fail: reject,
      }));
    },
  });
  vm.runInContext(source, ctx);
  const input = elements.get('#chatInput');
  const button = elements.get('#sendBtn');
  return {
    input,
    button,
    requests,
    enter: () => input.handlers.keydown({ key: 'Enter', shiftKey: false, preventDefault() {} }),
    greet() {
      vm.runInContext("state.experiment = { id: 'pendulum' }; autoMentorGreet('overview', 'pendulum');", ctx);
      return scheduled();
    },
  };
}

const settle = () => new Promise(resolve => setImmediate(resolve));

test('Enter while waiting does not start another request or clear the next draft', async () => {
  const { input, button, requests, enter } = setup();
  input.value = 'first question';
  enter();
  assert.equal(button.disabled, true);
  input.value = 'next question';
  enter();
  assert.deepEqual(requests.map(r => r.message), ['first question']);
  assert.equal(input.value, 'next question');
  requests[0].succeed();
  await settle();
  assert.equal(button.disabled, false);
  enter();
  assert.deepEqual(requests.map(r => r.message), ['first question', 'next question']);
  requests[1].succeed();
  await settle();
});

test('an automatic greeting does not start a second request', async () => {
  const { input, requests, enter, greet } = setup();
  input.value = 'first question';
  enter();
  const greeting = greet();
  assert.deepEqual(requests.map(r => r.message), ['first question']);
  requests[0].succeed();
  await greeting;
  await settle();
});

test('a failed request re-enables sending', async () => {
  const { input, button, requests, enter } = setup();
  input.value = 'first question';
  enter();
  requests[0].fail(new Error('offline'));
  await settle();
  assert.equal(button.disabled, false);
  input.value = 'retry';
  enter();
  assert.deepEqual(requests.map(r => r.message), ['first question', 'retry']);
  requests[1].succeed();
  await settle();
});

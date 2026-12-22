import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/experiment-embed.js', import.meta.url), 'utf8');
const learnOrigin = 'https://learn.alphaonelabs.com';

function harness({ search = '?domain=physics&experiment=pendulum', ok = true } = {}) {
  const replies = [];
  const requests = [];
  const restored = [];
  const state = { params: { length: 1 } };
  const parent = { postMessage: (message, target) => replies.push({ message, target }) };
  const status = { hidden: false, textContent: '' };
  let onMessage;

  vm.runInNewContext(source, {
    URLSearchParams, state,
    document: { getElementById: () => status },
    window: {
      parent,
      location: { search },
      addEventListener: (_, listener) => { onMessage = listener; },
    },
    fetch: async (url) => {
      requests.push(url);
      return { ok, json: async () => ({ id: 'pendulum' }) };
    },
    selectExperiment: () => {},
    applyExperimentParameters: (params) => {
      restored.push(params);
      state.params.length = params.length;
    },
  });

  return {
    status, requests, replies, restored,
    send: (type, { origin = learnOrigin, from = parent, ...details } = {}) =>
      onMessage({ origin, source: from, data: { type, version: 1, ...details } }),
  };
}

test('authorized parent restores settings once and captures a matching snapshot', async () => {
  const frame = harness();
  await frame.send('quantalab:connect', { params: { length: 2.5 } });
  await frame.send('quantalab:connect', { params: { length: 1 } });
  await frame.send('quantalab:capture', { requestId: 7 });

  assert.deepEqual(frame.requests, ['/api/experiments/physics/pendulum']);
  assert.equal(frame.status.hidden, true);
  assert.deepEqual(frame.restored, [{ length: 2.5 }]);
  assert.deepEqual(JSON.parse(JSON.stringify(frame.replies.at(-1))), {
    target: learnOrigin,
    message: {
      type: 'quantalab:state', version: 1, domain: 'physics', experiment: 'pendulum',
      params: { length: 2.5 }, requestId: 7,
    },
  });
});

test('captures require a connected parent, matching origin, and protocol version', async () => {
  const frame = harness();
  await frame.send('quantalab:capture', { requestId: 1 });
  await frame.send('quantalab:connect', { origin: 'https://example.test', params: { length: 3 } });
  await frame.send('quantalab:connect', { from: {} });
  await frame.send('quantalab:connect', { version: 2 });
  await frame.send('quantalab:capture', { requestId: 2 });

  assert.deepEqual(frame.replies, []);
  assert.deepEqual(frame.restored, []);
});

test('a missing experiment returns an error to the authorized parent', async () => {
  const frame = harness({ ok: false });
  await frame.send('quantalab:connect');
  assert.equal(frame.replies[0].message.type, 'quantalab:error');
  assert.equal(frame.status.hidden, false);
  assert.match(frame.status.textContent, /could not be opened/);
});

test('an invalid selection does not request the catalog', async () => {
  const frame = harness({ search: '?domain=other&experiment=unknown' });
  await frame.send('quantalab:connect');
  assert.deepEqual(frame.requests, []);
  assert.equal(frame.replies[0].message.type, 'quantalab:error');
});

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { sendCommand, sendStart } from '../src/commandKey.mjs';

test('a manual retry recovers the same request key after a lost response and starts fresh after acknowledgment', async () => {
  const body = { topic: '私有标题', material: '私有材料' };
  const scope = 'test/report/start';
  const keys = [];
  const retained = new Map();
  const old = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: {
    getItem: key => retained.get(key) ?? null, setItem: (key, value) => retained.set(key, value),
    removeItem: key => retained.delete(key),
  } });
  try {
    const fail = ({ request_key }) => { keys.push(request_key); throw new Error('connection lost'); };
    await assert.rejects(sendCommand(scope, body, fail), /lost/);
    assert.equal(keys.length, 1);
    assert.equal(retained.size, 1);
    assert.ok(!JSON.stringify([...retained]).includes(body.topic));
    assert.ok(!JSON.stringify([...retained]).includes(body.material));
    const reloaded = await import('../src/commandKey.mjs?lost-response');
    const acknowledge = ({ request_key }) => { keys.push(request_key); return { run_id: 'a' }; };
    await reloaded.sendCommand(scope, body, acknowledge);
    assert.equal(keys[0], keys[1]);
    assert.equal(retained.size, 0);
    await reloaded.sendCommand(scope, body, acknowledge);
    assert.notEqual(keys[1], keys[2]);
  } finally {
    if (old) Object.defineProperty(globalThis, 'sessionStorage', old);
    else delete globalThis.sessionStorage;
  }
});

test('unknown outcomes surface for reconciliation and do not trigger a second send', async () => {
  let attempts = 0;
  let key;
  const scope = 'test/unknown/parse';
  const body = { description: '先列提纲，再按提纲写报告' };
  await assert.rejects(sendCommand(scope, body, data => {
    attempts++;
    key = data.request_key;
    throw Object.assign(new Error('unknown'), { details: { code: 'model_outcome_unknown' } });
  }), /核对/);
  assert.equal(attempts, 1);
  await sendCommand(scope, body, data => {
    assert.equal(data.request_key, key);
    attempts++;
    return {};
  });
  assert.equal(attempts, 2);
});

test('a confirmed rejection allows a corrected connection to receive a fresh key for the same form', async () => {
  for (const channel of ['error', 'diagnostics']) {
    const scope = 'test/rejected/' + channel;
    const body = { topic: '季度报告' };
    const keys = [];
    const code = 'model_request_rejected';
    const attempt = sendCommand(scope, body, ({ request_key }) => {
      keys.push(request_key);
      if (channel === 'error') throw Object.assign(new Error('authentication rejected'), { details: { code } });
      return { diagnostics: [{ code }] };
    });
    if (channel === 'error') await assert.rejects(attempt, /authentication rejected/);
    else assert.equal((await attempt).diagnostics[0].code, code);
    assert.equal(keys.length, 1);
    await sendCommand(scope, body, ({ request_key }) => keys.push(request_key));
    assert.notEqual(keys[0], keys[1]);
  }
});

test('invalid model responses and located compiler diagnostics retain the original key', async () => {
  const keys = [];
  const body = { description: '先列提纲，再按提纲写报告' };
  const scope = 'test/invalid/parse';
  const invoke = reply => sendCommand(scope, body, ({ request_key }) => {
    keys.push(request_key);
    if (reply instanceof Error) throw reply;
    return reply;
  });
  await assert.rejects(invoke(Object.assign(new Error('invalid body'), { details: { code: 'model_response_invalid' } })));
  await invoke({ diagnostics: [{ code: 'model_response_invalid' }] });
  await invoke({ diagnostics: [{ edge: { node: 'outline', port: 'outline' } }] });
  await invoke({ diagnostics: [] });
  assert.equal(keys.length, 4);
  assert.equal(new Set(keys).size, 1);
});

test('only an explicit new start for the matching invalid receipt releases its key', async () => {
  const scope = 'canvas/test/start';
  const inputs = { topic: '报告', format: 'docx' };
  const keys = [];
  let invalid;
  async function fail({ request_key }) {
    keys.push(request_key);
    throw Object.assign(new Error('invalid result'), { details: { code: 'model_response_invalid' } });
  }
  try { await sendStart(scope, inputs, fail); } catch (error) { invalid = error; }
  await assert.rejects(sendStart(scope, inputs, fail), /invalid result/);
  assert.equal(keys[0], keys[1]);
  let unknown;
  try {
    await sendStart(scope, inputs, ({ request_key }) => {
      keys.push(request_key);
      throw Object.assign(new Error('timeout'), { details: { code: 'model_outcome_unknown' } });
    }, invalid);
  } catch (error) { unknown = error; }
  assert.notEqual(keys[1], keys[2]);
  await sendStart(scope, inputs, ({ request_key }) => { keys.push(request_key); return {}; }, unknown);
  assert.equal(keys[2], keys[3]);
});

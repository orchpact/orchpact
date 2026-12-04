// Keep ambiguous commands recoverable across a reopened dialog or a tab reload.
// Only the payload digest and a random request key are stored in this tab.
const pending = new Map();

function commandPrefix(scope) {
  return 'orchpact:command:' + scope + ':';
}

export function pendingStartKeys(scope) {
  const prefix = commandPrefix(scope);
  const keys = new Set();
  try {
    for (let index = 0; index < sessionStorage.length; index++) {
      const slot = sessionStorage.key(index);
      if (slot?.startsWith(prefix)) keys.add(sessionStorage.getItem(slot));
    }
  } catch { /* In-memory requests still work if tab storage is unavailable. */ }
  for (const [slot, key] of pending) {
    if (slot.startsWith(prefix)) keys.add(key);
  }
  return [...keys].filter(Boolean).slice(-32).reverse();
}

async function commandKey(scope, body) {
  const bytes = new TextEncoder().encode(JSON.stringify(body));
  const digest = await crypto.subtle.digest('SHA-256', bytes);
  const fingerprint = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
  const slot = commandPrefix(scope) + fingerprint;
  let key = pending.get(slot);
  try { key ??= sessionStorage.getItem(slot); } catch { /* Tab storage may be disabled. */ }
  if (!key) {
    key = crypto.randomUUID();
    try { sessionStorage.setItem(slot, key); } catch { /* Keep the in-memory copy. */ }
  }
  pending.set(slot, key);
  return { key, slot };
}

function completeCommand({ slot }) {
  pending.delete(slot);
  try { sessionStorage.removeItem(slot); } catch { /* No persistent entry. */ }
}

export async function sendCommand(scope, body, send) {
  const command = await commandKey(scope, body);
  try {
    const response = await send({ ...body, request_key: command.key });
    // A diagnostic may describe an already received, chargeable result.
    if ((response?.diagnostics || []).every(d => d.code === 'model_request_rejected')) completeCommand(command);
    return response;
  } catch (error) {
    if (error.details?.code === 'model_response_invalid') error.failedCommandKey = command.key;
    if (error.details?.code === 'model_request_rejected') completeCommand(command);
    if (error.details?.code === 'model_outcome_unknown') {
      error.message = '请先核对模型服务记录。' + error.message + '（请求编号 ' + command.key + '）';
    }
    throw error;
  }
}

// A user can start over after a definite invalid result without releasing another pending request.
export async function sendStart(scope, body, send, failedStart) {
  if (failedStart?.details?.code === 'model_response_invalid') {
    const command = await commandKey(scope, body);
    if (command.key === failedStart.failedCommandKey) completeCommand(command);
  }
  return sendCommand(scope, body, send);
}

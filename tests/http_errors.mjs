/** The family app's and the console's requests fail the same way (6.0):
 *  node --test tests/http_errors.mjs. No server, no browser: fetch is a stub. */
import assert from 'node:assert/strict';
import test from 'node:test';

const answers = [];
globalThis.fetch = async (url, options = {}) => {
  if (options.signal?.aborted) throw Object.assign(new Error('aborted'), { name: 'AbortError' });
  const next = answers.shift();
  if (next instanceof Error) throw next;
  return {
    ok: next.status < 400, status: next.status, statusText: next.statusText || '',
    text: async () => next.body,
  };
};

const http = await import('../ninaivu/static/js/http.js');
const { apiError, cancelled, consoleJson, homeSend, onUnreachable, reasonFor } = http;

async function failure(send) {
  try {
    await send();
  } catch (error) {
    return error;
  }
  throw new Error('it did not fail');
}

for (const [name, send] of [
  ['family app', (url) => homeSend('POST', url, { body: {}, signal: new AbortController().signal })],
  ['console', (url) => consoleJson(url, { method: 'POST', body: {} })],
]) {
  test(`${name}: the server's reason, status and sentence are kept`, async () => {
    answers.push({ status: 400, body: JSON.stringify({ error: 'Bad folder.', reason: 'invalid_path', status: 400 }) });
    const error = await failure(() => send('/api/library/root'));
    assert.equal(error.status, 400);
    assert.equal(error.reason, 'invalid_path');
    assert.equal(error.data.reason, 'invalid_path');
    assert.match(error.message, /Bad folder/);
  });

  test(`${name}: an answer without a reason is given its status's`, async () => {
    answers.push({ status: 409, body: JSON.stringify({ error: 'Busy.' }) });
    assert.equal((await failure(() => send('/api/x'))).reason, 'conflict');
  });

  test(`${name}: a body that is not JSON is the same error in both`, async () => {
    answers.push({ status: 502, body: '<html>proxy</html>' });
    const error = await failure(() => send('/api/x'));
    assert.match(error.message, /Unexpected response/);
    assert.equal(error.status, 502);
    assert.equal(error.reason, 'unreachable');
  });
}

test('a request called off is told apart, and is not the server being away', async () => {
  let away = 0;
  const stop = onUnreachable(() => { away += 1; });
  const controller = new AbortController();
  controller.abort();
  const error = await failure(() => consoleJson('/api/x', { signal: controller.signal }));
  assert.ok(cancelled(error));
  assert.equal(away, 0);
  answers.push(new TypeError('Failed to fetch'));
  const lost = await failure(() => consoleJson('/api/x'));
  assert.ok(!cancelled(lost));
  assert.equal(away, 1);
  stop();
});

test('the reasons for a status are the ones the server sends', () => {
  assert.equal(reasonFor(401), 'signed_out');
  assert.equal(reasonFor(418), 'bad_request');
  assert.equal(reasonFor(599), 'server_error');
  const error = apiError({ status: 403, statusText: 'Forbidden' }, null, '/api/auth/x');
  assert.equal(error.reason, 'forbidden');
});

test('every route function is in exactly one area, and it is the same function', async () => {
  const { areas, home, admin } = await import('../ninaivu/static/js/api.js');
  for (const [face, all] of [['home', home], ['admin', admin]]) {
    const seen = new Map();
    for (const [areaName, part] of Object.entries(areas[face])) {
      for (const [name, fn] of Object.entries(part)) {
        assert.ok(!seen.has(name), `${face}.${name} is in ${seen.get(name)} and ${areaName}`);
        seen.set(name, areaName);
        assert.equal(fn, all[name], `${face}.${areaName}.${name}`);
      }
    }
    assert.equal(seen.size, Object.keys(all).length, face);
  }
  assert.equal(areas.home.albums.getAlbums, home.getAlbums);
  assert.equal(areas.admin.backupHealth.getAdminBackupHealth, admin.getAdminBackupHealth);
});

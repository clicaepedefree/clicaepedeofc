'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const { EventEmitter } = require('node:events');
const { Readable } = require('node:stream');
const { verify, run } = require('./operational_public.cjs');
const HOST = 'evolution-staging.clicaepede.com.br';
const digest = ids => createHash('sha256').update(JSON.stringify(ids)).digest('hex');
const input = () => ({ nonce: 'a'.repeat(32), host: HOST, domain_id: 'domain_140',
  evolution_id: 'b'.repeat(64), api_key: 'offline-secret-never-print',
  expected_instance_ids_sha256: digest(['a', 'z']),
  default_hostname: 'iosw1234.easypanel.host' });
function fixture(change = () => {}) {
  const calls = [];
  const transport = async request => {
    const index = calls.push(request) - 1;
    const result = { status: index === 0 ? 308 : index < 3 ? 401 : index === 3 ? 200 : 418,
      headers: index === 0 ? { location: `https://${HOST}/` } : {},
      body: Buffer.from(index === 3 ? '[{"id":"z"},{"instance":{"id":"a"}}]' : ''),
      tlsValid: request.protocol === 'https:' };
    await change(result, index, request);
    return result;
  };
  return { transport, calls };
}
test('exact proof, sorted identity hash, eight one-shot requests, no key leakage', async () => {
  const f = fixture();
  const proof = await verify(input(), { transport: f.transport, expectedNonce: 'a'.repeat(32) });
  assert.deepEqual(Object.keys(proof).sort(), ['schema', 'nonce', 'observed_at_local_ns',
    'host', 'domain_id', 'evolution_id', 'missing_status', 'invalid_status', 'valid_status',
    'redirect_status', 'tls_valid', 'backend_attributed', 'instance_ids_sha256', 'denied_count'].sort());
  assert.equal(proof.denied_count, 4);
  assert.equal(proof.instance_ids_sha256, input().expected_instance_ids_sha256);
  assert.match(proof.observed_at_local_ns, /^\d+$/);
  assert.equal('observed_at_ns' in proof, false);
  assert.equal(JSON.stringify(proof).includes(input().api_key), false);
  assert.equal(f.calls.length, 8);
  assert.deepEqual(f.calls.slice(4).map(r => [r.protocol, r.hostname]), [
    ['http:', '177.7.60.14'], ['https:', '177.7.60.14'],
    ['http:', input().default_hostname], ['https:', input().default_hostname]]);
  assert.deepEqual(f.calls[1].headers, {});
  assert.notEqual(f.calls[2].headers.apikey, input().api_key);
  assert.equal(f.calls[3].headers.apikey, input().api_key);
  assert.ok(f.calls.slice(4).every(r => !('apikey' in r.headers)));
});
for (const [name, index, mutate, code] of [
  ['spoof redirect', 0, r => { r.headers.location = `https://${HOST}.attacker/`; }, 'REDIRECT_INVALID'],
  ['redirect wrong path', 0, r => { r.headers.location = `https://${HOST}/other`; }, 'REDIRECT_INVALID'],
  ['bad TLS on good host', 1, r => { r.tlsValid = false; }, 'TLS_INVALID'],
  ['missing auth succeeds', 1, r => { r.status = 200; }, 'MISSING_AUTH_STATUS'],
  ['invalid auth succeeds', 2, r => { r.status = 200; }, 'INVALID_AUTH_STATUS'],
  ['valid auth fails', 3, r => { r.status = 401; }, 'VALID_AUTH_STATUS'],
  ['ID mismatch', 3, r => { r.body = Buffer.from('[{"id":"other"}]'); }, 'INSTANCE_HASH_MISMATCH'],
  ['oversize before parsing', 3, r => { r.body = Buffer.alloc(2097153); }, 'BODY_TOO_LARGE'],
  ['malformed JSON', 3, r => { r.body = Buffer.from('{secret'); }, 'INSTANCE_JSON'],
  ['duplicate IDs', 3, r => { r.body = Buffer.from('[{"id":"a"},{"id":"a"}]'); }, 'INSTANCE_IDS'],
  ['HTTP guard redirect', 4, r => { r.status = 308; }, 'GUARD_STATUS'],
  ['HTTPS guard success', 5, r => { r.status = 200; }, 'GUARD_STATUS'],
]) {
  test(name, async () => {
    const f = fixture((r, i) => { if (i === index) mutate(r); });
    await assert.rejects(verify(input(), { transport: f.transport }), { message: code });
    assert.equal(f.calls.length, index + 1);
  });
}
test('wrong nonce rejected before transport', async () => {
  const f = fixture();
  await assert.rejects(verify(input(), { transport: f.transport, expectedNonce: 'c'.repeat(32) }),
    { message: 'NONCE_MISMATCH' });
  assert.equal(f.calls.length, 0);
});
test('precise TLS denials count on both guard HTTPS requests only', async () => {
  const f = fixture((r, i) => {
    if (i === 5 || i === 7) throw Object.assign(new Error('sensitive URL'), {
      code: i === 5 ? 'ERR_TLS_CERT_ALTNAME_INVALID' : 'DEPTH_ZERO_SELF_SIGNED_CERT' });
  });
  assert.equal((await verify(input(), { transport: f.transport })).denied_count, 4);
});
for (const code of ['ENETUNREACH', 'ECONNREFUSED', 'ETIMEDOUT', 'ECONNRESET', 'CERT_HAS_EXPIRED']) {
  test(`${code} is not a guard denial`, async () => {
    const f = fixture((r, i) => {
      if (i === 5) throw Object.assign(new Error('secret/url/body'), { code });
    });
    await assert.rejects(verify(input(), { transport: f.transport }), { message: 'NETWORK_FAILURE' });
    assert.equal(f.calls.length, 6);
  });
}
test('TLS denial never excuses good-host failure or HTTP guard failure', async () => {
  for (const index of [1, 4, 6]) {
    const f = fixture((r, i) => {
      if (i === index) throw Object.assign(new Error('private'), { code: 'ERR_TLS_CERT_ALTNAME_INVALID' });
    });
    await assert.rejects(verify(input(), { transport: f.transport }),
      { message: 'ERR_TLS_CERT_ALTNAME_INVALID' });
  }
});
test('strict schema and destination validation before transport', async () => {
  for (const patch of [{ host: 'attacker.example' }, { default_hostname: '127.0.0.1' },
    { default_hostname: 'qa.easypanel.host/secret' }, { domain_id: '../bad' },
    { api_key: 'bad\r\nheader' }, { nonce: 'bad' }, { unexpected: true }]) {
    const f = fixture();
    await assert.rejects(verify({ ...input(), ...patch }, { transport: f.transport }));
    assert.equal(f.calls.length, 0);
  }
});

// Exercise native transport with synthetic streams, without sockets or DNS.
function nativeFixture(t, { oversized = false } = {}) {
  const requests = [];
  let streamDestroyed = false;
  const fake = (options, onResponse) => {
    const index = requests.push(options) - 1;
    const req = new EventEmitter();
    req.destroy = () => {};
    req.end = () => queueMicrotask(() => {
      const res = new EventEmitter();
      res.statusCode = index === 0 ? 301 : index < 3 ? 401 : index === 3 ? 200 : 418;
      res.headers = index === 0 ? { location: `https://${HOST}/` } : {};
      res.socket = { authorized: options.protocol === 'https:' };
      res.destroy = () => { streamDestroyed = true; };
      onResponse(res);
      if (oversized && index === 3) {
        res.emit('data', Buffer.alloc(2 * 1024 * 1024));
        res.emit('data', Buffer.from('x'));
        // Intentionally no end: the limit must reject during streaming.
      } else {
        res.emit('data', Buffer.from(index === 3 ? '[{"id":"z"},{"id":"a"}]' : ''));
        res.emit('end');
      }
    });
    return req;
  };
  t.mock.method(require('node:http'), 'request', fake);
  t.mock.method(require('node:https'), 'request', fake);
  return { requests, destroyed: () => streamDestroyed };
}
test('native transport pins hosts, disables pooling, and requires trusted TLS', async t => {
  const f = nativeFixture(t);
  assert.equal((await verify(input())).denied_count, 4);
  assert.equal(f.requests.length, 8);
  for (const request of f.requests) {
    assert.equal(request.agent, false);
    assert.equal(request.rejectUnauthorized, true);
    assert.equal(request.method, 'GET');
    assert.equal('checkServerIdentity' in request, false);
    assert.equal('ca' in request, false);
    assert.equal('lookup' in request, false);
  }
});
test('native transport aborts oversized stream before end or JSON parsing', async t => {
  const f = nativeFixture(t, { oversized: true });
  await assert.rejects(verify(input()), { message: 'BODY_TOO_LARGE' });
  assert.equal(f.destroyed(), true);
  assert.equal(f.requests.length, 4);
});
test('stdin client prints only proof on success, static code on failure', async () => {
  if (process.platform !== 'win32') {
    let err = '';
    assert.equal(await run({ stderr: { write: s => { err += s; } } }), 1);
    assert.equal(err, '{"error":"WINDOWS_CLIENT_REQUIRED"}\n');
    return;
  }
  let out = '', err = '';
  const io = { stdout: { write: s => { out += s; } }, stderr: { write: s => { err += s; } } };
  const f = fixture();
  assert.equal(await run({ ...io, stdin: Readable.from([JSON.stringify(input())]),
    transport: f.transport }), 0);
  assert.equal(JSON.parse(out).nonce, input().nonce);
  assert.equal(out.includes(input().api_key), false);
  assert.equal(err, '');
  out = '';
  assert.equal(await run({ ...io, stdin: Readable.from(['{private-secret']) }), 1);
  assert.equal(out, '');
  assert.equal(err, '{"error":"INPUT_JSON"}\n');
});

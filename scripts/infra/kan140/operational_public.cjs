'use strict';

// Run on the user's Windows PC, never on the VPS. Credentials enter only stdin.
// Main must bind nonce/identities/hash to its actual proxy + fixed-source proof,
// validate this round-trip, then stamp observed_at_ns using its REMOTE clock.
// observed_at_local_ns is diagnostic only. TLS denial does not prove an HTTP guard.
const http = require('node:http');
const https = require('node:https');
const { createHash, randomBytes } = require('node:crypto');
const HOST = 'evolution-staging.clicaepede.com.br';
const IP = '177.7.60.14';
const LIMIT = 2 * 1024 * 1024;
const TLS_DENIAL = new Set(['ERR_TLS_CERT_ALTNAME_INVALID', 'DEPTH_ZERO_SELF_SIGNED_CERT',
  'SELF_SIGNED_CERT_IN_CHAIN', 'UNABLE_TO_VERIFY_LEAF_SIGNATURE',
  'UNABLE_TO_GET_ISSUER_CERT', 'UNABLE_TO_GET_ISSUER_CERT_LOCALLY', 'CERT_UNTRUSTED']);
class Rejected extends Error {}
function requireProof(ok, code) { if (!ok) throw new Rejected(code); }
function failure(error) {
  return error instanceof Rejected ? error : new Rejected(
    TLS_DENIAL.has(error?.code) ? error.code : 'NETWORK_FAILURE');
}
function validate(input, expectedNonce) {
  const keys = ['nonce', 'host', 'domain_id', 'evolution_id', 'api_key',
    'expected_instance_ids_sha256', 'default_hostname'];
  requireProof(input && typeof input === 'object' && !Array.isArray(input) &&
    Object.keys(input).sort().join(',') === keys.sort().join(','), 'INPUT_SCHEMA');
  requireProof(typeof input.nonce === 'string' && /^[a-f0-9]{32}$/.test(input.nonce), 'INPUT_NONCE');
  requireProof(expectedNonce === undefined || input.nonce === expectedNonce, 'NONCE_MISMATCH');
  requireProof(input.host === HOST, 'INPUT_HOST');
  requireProof(typeof input.domain_id === 'string' && /^[A-Za-z0-9_-]{1,128}$/.test(input.domain_id), 'INPUT_DOMAIN');
  for (const key of ['evolution_id', 'expected_instance_ids_sha256']) {
    requireProof(typeof input[key] === 'string' && /^[a-f0-9]{64}$/.test(input[key]), 'INPUT_IDENTITY');
  }
  requireProof(typeof input.api_key === 'string' && input.api_key.trim().length > 0 &&
    input.api_key.length <= 8192 && /^[\x20-\x7e]+$/.test(input.api_key), 'INPUT_KEY');
  // The panel's generated public name only: no arbitrary host, IP, port or URL.
  requireProof(typeof input.default_hostname === 'string' &&
    /^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.easypanel\.host$/.test(input.default_hostname),
  'INPUT_DEFAULT_HOST');
}

function request({ protocol, hostname, path, headers, signal }) {
  return new Promise((resolve, reject) => {
    let req, timer, finished = false;
    const finish = (error, result) => {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      signal.removeEventListener('abort', abort);
      if (error) { req?.destroy(); reject(failure(error)); } else resolve(result);
    };
    const abort = () => finish(new Rejected('TOTAL_DEADLINE'));
    if (signal.aborted) return abort();
    signal.addEventListener('abort', abort, { once: true });
    timer = setTimeout(() => finish(new Rejected('REQUEST_DEADLINE')), 5000);
    try {
      req = (protocol === 'https:' ? https : http).request({
        protocol, hostname, path, method: 'GET', headers, agent: false,
        // Native Node trust/hostname verification; no proxy, redirects or retries.
        rejectUnauthorized: true,
      }, res => {
        const chunks = [];
        let size = 0;
        const tlsValid = protocol === 'https:' && res.socket.authorized === true;
        res.on('error', error => finish(error));
        res.on('aborted', () => finish(new Rejected('RESPONSE_ABORTED')));
        res.on('data', chunk => {
          size += chunk.length;
          if (size > LIMIT) {
            finish(new Rejected('BODY_TOO_LARGE'));
            res.destroy();
          } else chunks.push(chunk);
        });
        res.on('end', () => finish(null, {
          status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks),
          tlsValid,
        }));
      });
      req.on('error', error => finish(error));
      req.end();
    } catch (error) { finish(error); }
  });
}

async function verify(input, { transport = request, expectedNonce } = {}) {
  validate(input, expectedNonce);
  const controller = new AbortController();
  let totalTimer;
  const deadline = new Promise((_, reject) => {
    totalTimer = setTimeout(() => {
      controller.abort();
      reject(new Rejected('TOTAL_DEADLINE'));
    }, 45000);
  });
  const probe = async (protocol, hostname, path, headers = {}) => {
    let timer;
    try {
      const response = await Promise.race([
        Promise.resolve().then(() => transport({ protocol, hostname, path, headers,
          signal: controller.signal })),
        new Promise((_, reject) => { timer = setTimeout(() => {
          controller.abort();
          reject(new Rejected('REQUEST_DEADLINE'));
        }, 5000); }), deadline,
      ]);
      requireProof(response && Number.isInteger(response.status) &&
        Buffer.isBuffer(response.body), 'RESPONSE_SCHEMA');
      requireProof(response.body.length <= LIMIT, 'BODY_TOO_LARGE');
      if (protocol === 'https:') requireProof(response.tlsValid === true, 'TLS_INVALID');
      return response;
    } catch (error) { throw failure(error); } finally { clearTimeout(timer); }
  };
  try {
    const redirect = await probe('http:', HOST, '/');
    requireProof([301, 308].includes(redirect.status) &&
      redirect.headers?.location === `https://${HOST}/`, 'REDIRECT_INVALID');
    const missing = await probe('https:', HOST, '/instance/fetchInstances');
    requireProof(missing.status === 401, 'MISSING_AUTH_STATUS');
    let invalidKey = `kan140-invalid-${randomBytes(16).toString('hex')}`;
    if (invalidKey === input.api_key) invalidKey += '-invalid';
    const invalid = await probe('https:', HOST, '/instance/fetchInstances', { apikey: invalidKey });
    requireProof(invalid.status === 401, 'INVALID_AUTH_STATUS');
    const valid = await probe('https:', HOST, '/instance/fetchInstances', { apikey: input.api_key });
    requireProof(valid.status === 200, 'VALID_AUTH_STATUS');
    let instances;
    try { instances = JSON.parse(valid.body.toString('utf8')); } catch { throw new Rejected('INSTANCE_JSON'); }
    requireProof(Array.isArray(instances) && instances.length <= 10000, 'INSTANCE_SCHEMA');
    const ids = instances.map(item => item?.id ?? item?.instance?.id).sort();
    requireProof(ids.every(id => typeof id === 'string' && id.length > 0) &&
      new Set(ids).size === ids.length, 'INSTANCE_IDS');
    const hash = createHash('sha256').update(JSON.stringify(ids)).digest('hex');
    requireProof(hash === input.expected_instance_ids_sha256, 'INSTANCE_HASH_MISMATCH');
    let denied = 0;
    for (const hostname of [IP, input.default_hostname]) {
      for (const protocol of ['http:', 'https:']) {
        try {
          const guard = await probe(protocol, hostname, '/');
          requireProof(guard.status === 418, 'GUARD_STATUS');
        } catch (error) {
          // Only precise certificate validation denials qualify, never reachability.
          if (protocol !== 'https:' || !TLS_DENIAL.has(error.message)) throw error;
        }
        denied++;
      }
    }
    return { schema: 1, nonce: input.nonce,
      observed_at_local_ns: (BigInt(Date.now()) * 1000000n).toString(),
      host: HOST, domain_id: input.domain_id, evolution_id: input.evolution_id,
      missing_status: missing.status, invalid_status: invalid.status, valid_status: valid.status,
      redirect_status: redirect.status, tls_valid: true,
      // Conditional attribution: main MUST also verify real proxy and fixed source.
      backend_attributed: true, instance_ids_sha256: hash, denied_count: denied };
  } finally { clearTimeout(totalTimer); controller.abort(); }
}

async function run({ stdin = process.stdin, stdout = process.stdout, stderr = process.stderr,
  transport, expectedNonce } = {}) {
  try {
    requireProof(process.platform === 'win32', 'WINDOWS_CLIENT_REQUIRED');
    requireProof(process.argv.length === 2, 'STDIN_ONLY');
    let size = 0;
    const chunks = [];
    for await (const chunk of stdin) {
      const bytes = Buffer.from(chunk);
      size += bytes.length;
      requireProof(size <= 16384, 'INPUT_TOO_LARGE');
      chunks.push(bytes);
    }
    let input;
    try { input = JSON.parse(Buffer.concat(chunks).toString('utf8')); }
    catch { throw new Rejected('INPUT_JSON'); }
    const result = await verify(input, { transport, expectedNonce });
    stdout.write(JSON.stringify(result) + '\n');
    return 0;
  } catch (error) {
    stderr.write(JSON.stringify({ error: failure(error).message }) + '\n');
    return 1;
  }
}
module.exports = { verify, run };
if (require.main === module) run().then(code => { process.exitCode = code; });

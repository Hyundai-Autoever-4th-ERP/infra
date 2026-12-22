const http = require('node:http');
const https = require('node:https');
const { performance } = require('node:perf_hooks');
const { setTimeout: sleep } = require('node:timers/promises');

const origins = [
  { name: 'main', origin: 'https://erp-frontend-pi-gray.vercel.app' },
  { name: 'develop', origin: 'https://erp-frontend-git-develop-heui-jeong-wu.vercel.app' },
  { name: 'denied', origin: 'https://erp-cors-denied.vercel.app', denied: true },
];
const transient = new Set(['EAI_AGAIN', 'ENOTFOUND', 'ECONNRESET', 'ECONNREFUSED', 'EPIPE', 'ETIMEDOUT', 'ENETUNREACH', 'EHOSTUNREACH']);
const rolloutFailure = 42;

function request(url, origin, timeout, trace) {
  const client = url.protocol === 'https:' ? https : http;
  const headers = origin ? {
    Origin: origin,
    'Access-Control-Request-Method': 'POST',
    'Access-Control-Request-Headers': 'content-type',
  } : {};
  return new Promise((resolve, reject) => {
    const req = client.request(url, { method: origin ? 'OPTIONS' : 'GET', headers, agent: false });
    const timer = setTimeout(() => req.destroy(Object.assign(new Error('deadline'), { code: 'ETIMEDOUT' })), timeout);
    req.once('close', () => clearTimeout(timer));
    req.once('error', reject);
    req.once('socket', socket => {
      socket.once('lookup', error => { if (!error) trace.phase = 'tcp'; });
      socket.once('connect', () => { trace.phase = client === https ? 'tls' : 'headers'; });
      socket.once('secureConnect', () => { trace.phase = 'headers'; });
    });
    req.once('response', res => {
      trace.phase = 'body';
      res.once('error', reject);
      res.once('end', () => {
        trace.phase = 'complete';
        resolve({ status: res.statusCode, headers: res.headers });
      });
      res.resume();
    });
    req.end();
  });
}

function safe(value) {
  return /^[a-zA-Z0-9_-]{1,80}$/.test(value || '') ? value : '-';
}

async function probe(base, target, { timeout, delays, log }) {
  const path = target.origin ? '/api/auth/login' : '/swagger-ui/index.html';
  for (let i = 0; ; i++) {
    const start = performance.now();
    const trace = { phase: 'dns' };
    const label = 'CORS ' + target.name + ' start=' + new Date().toISOString() + ' attempt=' + (i + 1);
    const timing = () => ' phase=' + trace.phase + ' elapsedMs=' + Math.round(performance.now() - start);
    try {
      const { status, headers } = await request(new URL(path, base), target.origin, timeout, trace);
      const slot = headers['x-erp-gateway-slot'];
      log(label + timing() + ' status=' + status + ' slot=' + safe(slot) + ' requestId=' + safe(headers['x-request-id']));
      if (![502, 503, 504].includes(status) || i >= delays.length) return { status, headers, slot };
    } catch (err) {
      log(label + timing() + ' error=' + safe(err.code));
      if (!transient.has(err.code) || i >= delays.length) return null;
    }
    await sleep(delays[i]);
  }
}

function policyErrors(target, { status, headers }) {
  const prefix = 'access-control-allow-';
  if (target.denied) {
    const leaked = Object.keys(headers).filter(key => key.startsWith(prefix));
    return status === 403 ? leaked : ['unexpected-allow', ...leaked];
  }
  const tokens = key => (headers[prefix + key] || '').split(',').map(s => s.trim());
  const errors = [];
  if (status === 403) errors.push('unexpected-denial');
  if (headers[prefix + 'origin'] !== target.origin) errors.push('origin');
  if (headers[prefix + 'credentials'] !== 'true') errors.push('credentials');
  if (!tokens('methods').includes('POST')) errors.push('methods');
  if (!tokens('headers').some(h => h.toLowerCase() === 'content-type')) errors.push('headers');
  return errors;
}

async function checkCors(base, { timeout = 8000, delays = [500, 1000], log = console.log } = {}) {
  const opts = { timeout, delays, log };
  const reference = await probe(base, { name: 'swagger' }, opts);
  if (reference?.status !== 200 || !['blue', 'green'].includes(reference.slot)) {
    log('CORS inconclusive: Swagger slot unavailable');
    return 1;
  }
  let inconclusive = false;
  let mismatch = false;
  for (const target of origins) {
    const result = await probe(base, target, opts);
    if (!result || result.slot !== reference.slot ||
        (result.status !== 403 && (result.status < 200 || result.status >= 300))) {
      log('CORS ' + target.name + ' inconclusive: expected slot=' + reference.slot + ' and HTTP 2xx/403');
      inconclusive = true;
      continue;
    }
    const errors = policyErrors(target, result);
    if (errors.length) {
      log('CORS ' + target.name + ' policy mismatch=' + errors.join(','));
      mismatch = true;
    }
  }
  // Never roll back on incomplete evidence, even if one of the other origins failed.
  if (inconclusive) return 1;
  if (mismatch) return rolloutFailure;
  log('CORS passed slot=' + reference.slot);
  return 0;
}

module.exports = { checkCors };
if (!module.parent) {
  checkCors(process.env.DEV_GATEWAY_URL || 'https://cog-erp.duckdns.org')
    .then(code => { process.exitCode = code; })
    .catch(() => { console.error('CORS probe failed'); process.exitCode = 1; });
}

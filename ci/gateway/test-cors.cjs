const assert = require('node:assert/strict');
const http = require('node:http');
const { EventEmitter, once } = require('node:events');
const { test } = require('node:test');
const { checkCors } = require('./check-cors.cjs');
const { retryDns, login, verifyList } = require('./check-swagger.cjs');

const main = 'https://erp-frontend-pi-gray.vercel.app';
const develop = 'https://erp-frontend-git-develop-heui-jeong-wu.vercel.app';
const denied = 'https://erp-cors-denied.vercel.app';

async function run(t, override, timeout = 1500) {
  const seen = [];
  const logs = [];
  const server = http.createServer((req, res) => {
    const origin = req.headers.origin;
    seen.push(origin || 'swagger');
    assert.equal(req.headers.authorization, undefined);
    assert.equal(req.headers.cookie, undefined);
    res.setHeader('X-ERP-Gateway-Slot', 'blue');
    res.setHeader('X-Request-Id', 'id-123');
    if (origin) {
      assert.equal(req.method, 'OPTIONS');
      assert.equal(req.url, '/api/auth/login');
      assert.equal(req.headers['access-control-request-method'], 'POST');
      assert.equal(req.headers['access-control-request-headers'], 'content-type');
      if (origin === denied) {
        res.statusCode = 403;
      } else {
        res.setHeader('Access-Control-Allow-Origin', origin);
        res.setHeader('Access-Control-Allow-Credentials', 'true');
        res.setHeader('Access-Control-Allow-Methods', 'GET, POST');
        res.setHeader('Access-Control-Allow-Headers', 'Authorization, Content-Type');
      }
    } else {
      assert.equal(req.method, 'GET');
      assert.equal(req.url, '/swagger-ui/index.html');
    }
    res.setHeader('Set-Cookie', 'session=private');
    if (override && override(origin, res, seen) === 'stop') return;
    res.end('private');
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => server.close());
  const code = await checkCors('http://127.0.0.1:' + server.address().port, {
    delays: [1, 1], timeout, log: line => logs.push(line),
  });
  const output = logs.join('\n');
  assert.doesNotMatch(output, /private/);
  return { code, seen, output };
}

test('matches both Vercel origins and rejects a third on the Swagger slot', async t => {
  const { code, seen, output } = await run(t);
  assert.equal(code, 0);
  assert.deepEqual(seen, ['swagger', main, develop, denied]);
  assert.match(output, /start=\S+ attempt=1 phase=complete elapsedMs=\d+ status=403 slot=blue requestId=id-123/);
});

for (const [label, origin, change] of [
  ['main rejected', main, res => { res.statusCode = 403; }],
  ['wildcard', develop, res => res.setHeader('Access-Control-Allow-Origin', '*')],
  ['duplicate origin', main, res => res.setHeader('Access-Control-Allow-Origin', [main, main])],
  ['missing credentials', main, res => res.removeHeader('Access-Control-Allow-Credentials')],
  ['wrong method', main, res => res.setHeader('Access-Control-Allow-Methods', 'POSTFIX')],
  ['wrong header', develop, res => res.setHeader('Access-Control-Allow-Headers', 'X-Content-Type')],
  ['unexpected success', denied, res => { res.statusCode = 204; }],
  ['leaked permission', denied, res => res.setHeader('Access-Control-Allow-Origin', denied)],
]) {
  test(label + ' is a policy failure without retries', async t => {
    const { code, seen } = await run(t, (o, res) => { if (o === origin) change(res); });
    assert.equal(code, 42);
    assert.deepEqual(seen, ['swagger', main, develop, denied]);
  });
}

test('a reset retries only the interrupted preflight', async t => {
  const { code, seen, output } = await run(t, (origin, res, requests) => {
    if (origin === develop && requests.length === 3) {
      res.destroy();
      return 'stop';
    }
  });
  assert.equal(code, 0);
  assert.deepEqual(seen, ['swagger', main, develop, develop, denied]);
  assert.match(output, /phase=headers elapsedMs=\d+ error=ECONNRESET/);
});

test('deadline expires after three attempts and prevents rollback on partial evidence', async t => {
  const { code, seen, output } = await run(t, (origin, res) => {
    if (origin === main) res.statusCode = 403;
    if (origin === develop) return 'stop';
  }, 100);
  assert.equal(code, 1);
  assert.deepEqual(seen, ['swagger', main, develop, develop, develop, denied]);
  assert.match(output, /attempt=3 phase=headers elapsedMs=\d+ error=ETIMEDOUT/);
});

for (const [label, change] of [
  ['different slot', res => res.setHeader('X-ERP-Gateway-Slot', 'green')],
  ['missing slot', res => res.removeHeader('X-ERP-Gateway-Slot')],
  ['server error', res => { res.statusCode = 500; }],
  ['redirect', res => { res.writeHead(302, { Location: '/redirect' }); }],
]) {
  test(label + ' leaves the release pending', async t => {
    const { code, seen } = await run(t, (origin, res) => { if (origin === denied) change(res); });
    assert.equal(code, 1);
    assert.deepEqual(seen, ['swagger', main, develop, denied]);
  });
}

test('missing Swagger slot cannot authorize a rollback', async t => {
  const { code, seen } = await run(t, (_, res) => res.removeHeader('X-ERP-Gateway-Slot'));
  assert.equal(code, 1);
  assert.deepEqual(seen, ['swagger']);
});

test('accepts a preflight with 204 and valid headers after a brief 502', async t => {
  const { code, seen } = await run(t, (origin, res, requests) => {
    if (origin === main) res.statusCode = requests.length === 2 ? 502 : 204;
  });
  assert.equal(code, 0);
  assert.deepEqual(seen, ['swagger', main, main, develop, denied]);
});

test('persistent gateway errors are inconclusive', async t => {
  const { code, seen } = await run(t, (origin, res, requests) => {
    if (origin === main) res.statusCode = requests.length === 2 ? 503 : 504;
  });
  assert.equal(code, 1);
  assert.deepEqual(seen, ['swagger', main, main, main, develop, denied]);
});

for (const failures of [1, 3]) {
  test('CORS retries ENOTFOUND and leaves persistent failures pending (' + failures + ')', async t => {
    let attempts = 0;
    const logs = [];
    t.mock.method(http, 'request', (_, { headers: { Origin: origin } }) => {
      const req = new EventEmitter();
      req.end = () => {
        if (origin === develop && ++attempts <= failures) {
          req.emit('error', Object.assign(new Error('private'), { code: 'ENOTFOUND' }));
        } else {
          const res = new EventEmitter();
          res.statusCode = origin === denied ? 403 : 200;
          res.headers = { 'x-erp-gateway-slot': 'blue' };
          if (origin && origin !== denied) Object.assign(res.headers, {
            'access-control-allow-origin': origin, 'access-control-allow-credentials': 'true',
            'access-control-allow-methods': 'POST', 'access-control-allow-headers': 'content-type',
          });
          res.resume = () => res.emit('end');
          req.emit('response', res);
        }
        req.emit('close');
      };
      return req;
    });
    const code = await checkCors('http://gateway.invalid', { delays: [0, 0], log: line => logs.push(line) });
    assert.equal(code, failures === 1 ? 0 : 1);
    assert.equal(attempts, failures === 1 ? 2 : 3);
    assert.equal(logs.filter(line => /phase=dns .*error=ENOTFOUND/.test(line)).length, failures);
    assert.doesNotMatch(logs.join('\n'), /private/);
  });
}

function captureSwagger(t) {
  const logs = [];
  for (const method of ['error', 'log']) t.mock.method(console, method, (...args) => logs.push(args.join(' ')));
  t.after(() => assert.doesNotMatch(logs.join('\n'), /private/));
  return logs;
}

test('Swagger recovers from a temporary DNS failure without logging request details', async t => {
  const logs = captureSwagger(t);
  const run = t.mock.fn(() => 'ok');
  run.mock.mockImplementationOnce(() => { throw new Error('getaddrinfo ENOTFOUND private'); });
  assert.equal(await retryDns('list', run, [0]), 'ok');
  assert.equal(run.mock.callCount(), 2);
  assert.match(logs[0], /phase=dns .*error=ENOTFOUND/);
});

test('Swagger script DNS failures followed by locator timeouts cannot trigger rollback', async t => {
  captureSwagger(t);
  const newPage = t.mock.fn(() => {
    const page = new EventEmitter();
    page.goto = url => {
      page.emit('requestfailed', {
        url: () => new URL('/swagger-ui/swagger-ui-bundle.js', url).href,
        failure: () => ({ errorText: 'net::ERR_DNS_MALFORMED_RESPONSE' }),
      });
    };
    page.locator = () => { throw new Error('Timeout private'); };
    page.close = () => {};
    page.isClosed = () => false;
    return page;
  });
  const get = t.mock.fn(() => ({ status: () => 200, json: async () => ({ content: [] }) }));
  const list = { docs: '/docs/item', path: '/api/items', legacy: '/api/v1/items' };
  await assert.rejects(verifyList({ newPage, isConnected: () => true }, { get }, 'private', list), /DNS/);
  assert.equal(newPage.mock.callCount(), 3);
  assert.equal(get.mock.callCount(), 0);
});

test('Swagger retries login after DNS failure but never after HTTP 401 or a connection reset', async t => {
  captureSwagger(t);
  const env = process.env;
  process.env = { ...env, HQ_STAFF_EMPLOYEE_NUMBER: 'private-id', HQ_STAFF_PASSWORD: 'private-password' };
  t.after(() => { process.env = env; });
  const user = { employeeNumber: 'private-id', role: 'HQ_STAFF', accessToken: 'private-token' };
  const retry = t.mock.fn(() => ({ status: () => 200, json: async () => user }));
  retry.mock.mockImplementationOnce(() => { throw new Error('apiRequestContext.post: getaddrinfo EAI_AGAIN private'); });
  assert.equal(await login({ post: retry }), user.accessToken);
  assert.equal(retry.mock.callCount(), 2);
  for (const [response, reason] of [
    [() => ({ status: () => 401 }), /HTTP 401/],
    [() => { throw new Error('read ECONNRESET private-password'); }, /Could not reach Auth login/],
  ]) {
    const post = t.mock.fn(response);
    await assert.rejects(login({ post }), reason);
    assert.equal(post.mock.callCount(), 1);
  }
});

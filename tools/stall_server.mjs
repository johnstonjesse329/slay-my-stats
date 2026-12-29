// A local stand-in for the site's CDN that can stall, for tools/check_month_stall.py. Node built-ins only.
//
//   node tools/stall_server.mjs '<one JSON object of options>'
//
// A TLS HTTP/2 server (no HTTP/1) answers from an upstream (tools/serve_site.py, HTTP/1.1). In front of it, in
// this same process, a raw TCP relay holds the public port, so a whole connection can be frozen (server ->
// client bytes stop while the socket stays open) and bandwidth and latency can be shaped. It prints
// {"port": N} on stdout and exits when its stdin ends, closes or fails.
//
// Options:
//   upstream      "http://127.0.0.1:N"
//   cert, key     PEM files made for this run by the caller
//   log           file that gets one JSON line per month request (with its method and the body bytes sent)
//   controlLog    file that gets the path of each request for the catalog, a file the browser keeps for good
//   overlay       folder served instead of the upstream for paths outside /users (an older dist)
//   month         "YYYY-MM": the month file the fault applies to, or "all" (with "connection" only: the
//                 connection freezes once each of the `months` requests has part of its body)
//   months        how many month files there are, for month "all"
//   fault         "stream"      ~30% of the body, then nothing more on that stream (other streams carry on)
//                 "connection"  after ~30% of the body the whole TCP connection freezes
//                 "reset"       the stream is reset mid-body
//                 "no-headers"  never answered
//   faultOn       the method the fault applies to (default "GET"); a HEAD it catches gets no headers, whatever the fault
//   affected      how many attempts at that month get the fault: a number, or "all"
//   faultAt       the first attempt at that month to get the fault (default 1)
//   changeFrom    from this GET of that month on, its file has other contents (each run's seed is "MONTH_B"). A HEAD
//                 answers for the GET that would come next, so its ETag changes with them.
//                 Attempts are counted per method.
//   healMs        a stalled stream or frozen connection resumes after this long; null = never
//   freezeAll     with "connection": every connection freezes, new ones too (else a new one is healthy)
//   kbps          server -> client bandwidth, one token bucket for all connections (kilobits per second)
//   latencyMs     round trip added by the relay (half in each direction)
import crypto from 'node:crypto';
import fs from 'node:fs';
import http from 'node:http';
import http2 from 'node:http2';
import net from 'node:net';
import path from 'node:path';
import zlib from 'node:zlib';

const opt = JSON.parse(process.argv[2]);
const upstream = new URL(opt.upstream);
const started = Date.now();
const affected = opt.affected === 'all' ? Infinity : (opt.affected ?? 1);
const faultAt = opt.faultAt ?? 1;
const faultOn = opt.faultOn ?? 'GET';
const halfLatency = (opt.latencyMs || 0) / 2;
const MONTH_RE = /^\/users\/[a-z0-9-]+\/(\d{4}-\d{2})\.json\.gz$/;
const CONTROL_RE = /^\/catalog\.[0-9a-f]+\.json$/;
const PART = 0.3;
const SETTLE_MS = 150;   // time for the first part of a body to leave the relay before it freezes

// ---- the relay ------------------------------------------------------------

const conns = new Set();
const byPort = new Map();   // the relay's local port towards the h2 server -> connection
let nextConn = 0;
let frozenAll = false;
const rate = opt.kbps ? (opt.kbps * 1000) / 8 : 0;   // bytes per second
let tokens = 0;
let filled = Date.now();

function flush(conn) {
  if (rate || conn.frozen) return;   // a shaped link is drained by the pump alone
  while (conn.queue.length) {
    const chunk = conn.queue.shift();
    if (chunk === null) { conn.client.end(); return; }
    conn.client.write(chunk);
  }
}

if (rate) {
  let turn = 0;
  setInterval(() => {
    const now = Date.now();
    tokens = Math.min(tokens + (rate * (now - filled)) / 1000, Math.max(8192, rate / 10));
    filled = now;
    const list = [...conns];
    let idle = 0;
    while (tokens >= 1 && list.length && idle < list.length) {
      const conn = list[turn++ % list.length];
      if (conn.frozen || !conn.queue.length) { idle++; continue; }
      idle = 0;
      const chunk = conn.queue[0];
      if (chunk === null) { conn.queue.shift(); conn.client.end(); continue; }
      const n = Math.min(chunk.length, 1460, Math.floor(tokens));
      conn.client.write(chunk.subarray(0, n));
      tokens -= n;
      if (n === chunk.length) conn.queue.shift();
      else conn.queue[0] = chunk.subarray(n);
    }
  }, 10);
}

function later(fn) {
  if (halfLatency) setTimeout(fn, halfLatency);
  else fn();
}

function freeze(conn) {
  const hit = opt.freezeAll ? [...conns] : [conn];
  if (opt.freezeAll) frozenAll = true;
  for (const c of hit) c.frozen = true;
  if (opt.healMs != null) {
    setTimeout(() => {
      frozenAll = false;
      for (const c of hit.concat(opt.freezeAll ? [...conns] : [])) { c.frozen = false; flush(c); }
    }, opt.healMs);
  }
}

function relay(innerPort) {
  return net.createServer(client => {
    const conn = { id: ++nextConn, client, queue: [], frozen: frozenAll };
    const inner = net.connect(innerPort, '127.0.0.1', () => byPort.set(inner.localPort, conn));
    conns.add(conn);
    client.setNoDelay(true);
    inner.setNoDelay(true);
    client.on('data', d => later(() => { if (!inner.destroyed) inner.write(d); }));
    inner.on('data', d => later(() => { conn.queue.push(d); flush(conn); }));
    inner.on('end', () => later(() => { conn.queue.push(null); flush(conn); }));
    const drop = () => { conns.delete(conn); client.destroy(); inner.destroy(); };
    client.on('close', drop);
    client.on('error', drop);
    inner.on('error', drop);
  });
}

// ---- the h2 server --------------------------------------------------------

const attempts = new Map();   // "method month-path" -> requests so far
const open = new Set();       // month requests not yet logged
const held = [];              // month "all": the streams waiting for the last one before the freeze

function logLine(entry) {
  if (!open.delete(entry)) return;
  const { t0, ...line } = entry;
  fs.appendFileSync(opt.log, JSON.stringify({ ...line, durMs: Date.now() - t0 }) + '\n');
}

function fetchUpstream(method, url) {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: upstream.hostname, port: upstream.port, method, path: url }, res => {
      const parts = [];
      res.on('data', d => parts.push(d));
      res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, body: Buffer.concat(parts) }));
      res.on('error', reject);
    });
    req.on('error', reject);
    req.end();
  });
}

const TYPES = { '.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
  '.json': 'application/json', '.webp': 'image/webp', '.png': 'image/png', '.ttf': 'font/ttf', '.woff2': 'font/woff2',
  '.svg': 'image/svg+xml', '.txt': 'text/plain' };

// The overlay's copy of a path, or null. Page addresses get the overlay's index.html.
function fromOverlay(pathname) {
  if (!opt.overlay || pathname.startsWith('/users/') || pathname.startsWith('/auth/')) return null;
  const root = path.resolve(opt.overlay);
  let rel = decodeURIComponent(pathname).replace(/^\/+/, '');
  if (!rel || rel.startsWith('u/') || !path.extname(rel)) rel = 'index.html';
  const file = path.resolve(root, rel);
  if (!file.startsWith(root + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) return null;
  const headers = { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' };
  headers['cache-control'] = path.extname(file) === '.html' ? 'no-store' : 'public, max-age=31536000, immutable';
  return { status: 200, headers, body: fs.readFileSync(file) };
}

async function answer(stream, headers) {
  const url = headers[':path'];
  const pathname = url.split('?')[0];
  const month = MONTH_RE.exec(pathname)?.[1];
  const conn = byPort.get(stream.session.socket.remotePort);
  let entry = null;
  let attempt = 0;
  const method = headers[':method'];
  stream.on('error', () => {});
  if (opt.controlLog && CONTROL_RE.test(pathname)) fs.appendFileSync(opt.controlLog, pathname + '\n');
  if (month) {
    const key = `${method} ${pathname}`;
    attempt = (attempts.get(key) || 0) + 1;
    attempts.set(key, attempt);
    entry = { url, method, month, attempt, bytes: 0, conn: conn?.id ?? null, ms: Date.now() - started, cookie: !!headers.cookie,
      range: !!headers.range, conditional: !!headers['if-none-match'], onFrozen: !!conn?.frozen, outcome: 'sent', t0: Date.now() };
    open.add(entry);
    stream.on('close', () => {
      if (stream.rstCode && !entry.outcome.startsWith('reset')) entry.outcome += ', client aborted';
      logLine(entry);
    });
  }
  const fault = month && method === faultOn && (opt.month === 'all' || month === opt.month) &&
    attempt >= faultAt && attempt < faultAt + affected ? opt.fault : null;
  if (fault === 'no-headers' || (fault && method === 'HEAD')) {
    entry.outcome = method === 'HEAD' ? 'no-headers (HEAD)' : 'no-headers';
    return;
  }

  // A month's HEAD is answered from the file itself, which the ETag and any changed contents come from.
  const got = fromOverlay(pathname) || await fetchUpstream(month ? 'GET' : method, url);
  if (stream.destroyed) return;
  let { body } = got;
  const send = { ':status': got.status };
  for (const name of ['content-type', 'content-encoding', 'cache-control', 'etag']) {
    if (got.headers[name]) send[name] = got.headers[name];
  }
  if (month && got.status === 200) {
    const download = method === 'HEAD' ? (attempts.get(`GET ${pathname}`) || 0) + 1 : attempt;
    if (opt.changeFrom && month === opt.month && download >= opt.changeFrom) {
      const doc = JSON.parse(zlib.gunzipSync(body));
      for (const run of doc.runs) run.seed = 'MONTH_B';
      body = zlib.gzipSync(JSON.stringify(doc));
    }
    send['cache-control'] = 'public, max-age=31536000';
    send.etag = `"${crypto.createHash('md5').update(body).digest('hex')}"`;
    if (!fault && headers['if-none-match'] === send.etag) {
      entry.outcome = '304';
      stream.respond({ ':status': 304, etag: send.etag, 'cache-control': send['cache-control'] }, { endStream: true });
      return;
    }
  } else if (!send['content-encoding'] && /^(text\/|application\/json)/.test(send['content-type'] || '') &&
      body.length > 1000 && /\bgzip\b/.test(headers['accept-encoding'] || '')) {
    body = zlib.gzipSync(body);   // the CDN compresses these
    send['content-encoding'] = 'gzip';
  }
  send['content-length'] = body.length;
  if (method === 'HEAD' || got.status === 304) {
    if (entry) entry.outcome = String(got.status);
    stream.respond(send, { endStream: true });
    return;
  }
  if (entry) entry.bytes = body.length;
  stream.respond(send);
  if (!fault) { stream.end(body); return; }

  const cut = Math.max(1, Math.floor(body.length * PART));
  const rest = body.subarray(cut);
  stream.write(body.subarray(0, cut));
  if (fault === 'stream') {
    entry.outcome = 'stream stalled';
    if (opt.healMs != null) setTimeout(() => { if (!stream.destroyed) { entry.outcome = 'stream stalled, healed'; stream.end(rest); } }, opt.healMs);
  } else if (fault === 'reset') {
    entry.outcome = 'reset';
    setTimeout(() => stream.close(http2.constants.NGHTTP2_INTERNAL_ERROR), SETTLE_MS);
  } else if (fault === 'connection' && opt.month === 'all') {
    entry.outcome = 'connection frozen';
    held.push([stream, rest]);
    if (held.length === opt.months) {
      setTimeout(() => {
        if (conn) freeze(conn);
        for (const [s, tail] of held) if (!s.destroyed) s.end(tail);   // held in the relay
      }, SETTLE_MS + halfLatency);
    }
  } else if (fault === 'connection') {
    entry.outcome = 'connection frozen';
    setTimeout(() => {
      if (conn) freeze(conn);
      if (!stream.destroyed) stream.end(rest);   // held in the relay until the connection heals
    }, SETTLE_MS + (rate ? (cut / rate) * 1000 : 0) + halfLatency);
  } else {
    throw new Error(`unknown fault ${fault}`);
  }
}

const h2 = http2.createSecureServer({ cert: fs.readFileSync(opt.cert), key: fs.readFileSync(opt.key), allowHTTP1: false });
h2.on('stream', (stream, headers) => {
  answer(stream, headers).catch(err => {
    console.error(`stall_server: ${headers[':path']}: ${err.message}`);
    if (!stream.destroyed) stream.close(http2.constants.NGHTTP2_INTERNAL_ERROR);
  });
});
h2.on('sessionError', () => {});
h2.on('tlsClientError', () => {});

h2.listen(0, '127.0.0.1', () => {
  const front = relay(h2.address().port);
  front.listen(0, '127.0.0.1', () => console.log(JSON.stringify({ port: front.address().port })));
});

function shutDown() {
  for (const entry of [...open]) logLine(entry);   // still open: stalled to the end
  process.exit(0);
}
process.stdin.resume();
for (const event of ['end', 'close', 'error']) process.stdin.on(event, shutDown);

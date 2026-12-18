// Test target that accepts at most LIMIT calls at once and rejects the rest with 429.
// It records, for each second, the highest number of calls in flight, and serves the data at GET /stats.
const http = require('http');
const url = require('url');

const LIMIT = parseInt(process.env.TARGET_LIMIT || '20', 10);
const PORT = process.env.PORT || 8080;

let inFlight = 0;
let seconds = new Map();   // epoch second -> {max, accepted, rejected, done}
let calls = [];            // [startMs, durationMs, latencyMs] for each accepted call
let totals = { accepted: 0, rejected: 0, done: 0, maxInFlight: 0 };

function bucket(now) {
  const key = Math.floor(now / 1000);
  let entry = seconds.get(key);
  if (!entry) { entry = { max: inFlight, accepted: 0, rejected: 0, done: 0 }; seconds.set(key, entry); }
  return entry;
}

setInterval(() => { const entry = bucket(Date.now()); if (inFlight > entry.max) entry.max = inFlight; }, 250);

function send(res, status, body) {
  const text = JSON.stringify(body);
  res.writeHead(status, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(text) });
  res.end(text);
}

http.createServer((req, res) => {
  const parsed = url.parse(req.url, true);
  const now = Date.now();
  if (parsed.pathname === '/work') {
    const entry = bucket(now);
    if (inFlight >= LIMIT) {
      entry.rejected++; totals.rejected++;
      return send(res, 429, { error: 'too many concurrent calls', limit: LIMIT });
    }
    inFlight++; entry.accepted++; totals.accepted++;
    if (inFlight > entry.max) entry.max = inFlight;
    if (inFlight > totals.maxInFlight) totals.maxInFlight = inFlight;
    const duration = Math.min(Math.max(parseInt(parsed.query.ms || '1000', 10) || 1000, 0), 60000);
    const sentMs = Date.parse(parsed.query.sent || '');
    setTimeout(() => {
      inFlight--;
      const end = Date.now();
      bucket(end).done++; totals.done++;
      calls.push([now, end - now, isNaN(sentMs) ? -1 : end - sentMs]);
      send(res, 200, { ok: true, durationMs: end - now });
    }, duration);
    return;
  }
  if (parsed.pathname === '/stats') {
    const since = parseInt(parsed.query.since || '0', 10);
    const rows = [];
    for (const [key, entry] of seconds) if (key >= since) rows.push([key, entry.max, entry.accepted, entry.rejected, entry.done]);
    return send(res, 200, { limit: LIMIT, inFlight, totals, seconds: rows, calls: parsed.query.calls ? calls.filter(call => call[0] >= since * 1000) : undefined });
  }
  if (parsed.pathname === '/reset' && req.method === 'POST') {
    seconds = new Map(); calls = []; totals = { accepted: 0, rejected: 0, done: 0, maxInFlight: inFlight };
    return send(res, 200, { reset: true });
  }
  send(res, 200, { limit: LIMIT, inFlight });
}).listen(PORT);

/**
 * Managed content adapter for a customer-owned Node runtime (Node 20+).
 * JSON storage plus sanitized, server-rendered detail, hub and sitemap routes.
 * Bind behind HTTPS; use a private storage directory and a site-specific secret.
 */
import http from 'node:http';
import { trackingCsp } from './performance-tracking.mjs';
import { createHmac, createHash, timingSafeEqual, randomUUID } from 'node:crypto';
import { mkdir, readFile, writeFile, rename, unlink, readdir, link, stat } from 'node:fs/promises';
import { hostname } from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { publicUrl, renderArticle, renderHub, renderSitemap, cleanHtml } from './public.mjs';

const TYPES = ['blog', 'city', 'page'];
const TOKEN = /^[A-Za-z0-9_-]{16,128}$/;
const sha = value => createHash('sha256').update(value).digest('hex');
const fail = (status, code, message) => Object.assign(new Error(message), { status, code });
const text = (value, max, required = false) => {
  if (typeof value !== 'string' || value.length > max || (required && !value.trim())) throw fail(422, 'invalid_content', 'Invalid text field.');
  return value.trim().replace(/<[^>]*>/g, '');
};
const safeUrl = value => {
  if (typeof value !== 'string' || /[\u0000-\u0020\u007f]/.test(value)) return false;
  try { const url = new URL(value); return url.protocol === 'https:' && !url.username && !url.password; } catch { return false; }
};
const publicItem = (item, includeHtml = false) => {
  const { _idempotencyKeyHash, _requestHash, ...result } = item;
  if (!includeHtml) delete result.html;
  return result;
};
async function jsonRead(file, fallback) {
  try { return JSON.parse(await readFile(file, 'utf8')); } catch (error) {
    if (error.code === 'ENOENT' && fallback !== undefined) return fallback;
    throw error;
  }
}
async function atomicJson(file, value) {
  const tmp = `${file}.${process.pid}.${randomUUID()}.tmp`;
  try {
    await writeFile(tmp, JSON.stringify(value), { mode: 0o600, flag: 'wx' });
    await rename(tmp, file);
  } finally { await unlink(tmp).catch(error => { if (error.code !== 'ENOENT') throw error; }); }
}
async function lockStorage(storage, fn) {
  const lock = path.join(storage, '.write-lock');
  const token = randomUUID();
  const ownerPath = path.join(storage, `.lock-owner-${token}.json`);
  const owner = { pid: process.pid, token, host: hostname(), createdAt: Date.now() };
  // Linking a fully written owner file makes acquisition atomic: a crashed
  // process can never leave a newly acquired lock without a readable owner.
  await writeFile(ownerPath, JSON.stringify(owner), { mode: 0o600, flag: 'wx' });
  const deadline = Date.now() + 4000;
  let acquired = false;
  try {
    for (;;) {
      try { await link(ownerPath, lock); acquired = true; break; } catch (error) {
        if (error.code !== 'EEXIST') throw error;
        await recoverDeadLock(lock, ownerPath);
        if (Date.now() > deadline) throw fail(503, 'storage_busy', 'Storage is busy; retry with a fresh nonce.');
        await new Promise(resolve => setTimeout(resolve, 25));
      }
    }
    return await fn();
  } finally {
    if (acquired && (await jsonRead(lock, {})).token === token) await unlink(lock);
    await unlink(ownerPath).catch(error => { if (error.code !== 'ENOENT') throw error; });
  }
}
const deadPid = pid => {
  try { process.kill(pid, 0); return false; } catch (error) { return error.code === 'ESRCH'; }
};
const validOwner = owner => owner && owner.host === hostname() && Number.isInteger(owner.pid) && owner.pid > 0 && /^[a-f0-9-]{36}$/.test(owner.token || '') && Number.isFinite(owner.createdAt) && owner.createdAt <= Date.now();
async function recoverDeadLock(lock, ownerPath) {
  let old;
  try {
    if (!(await stat(lock)).isFile()) return; // Legacy unowned directory needs operator review.
    old = await jsonRead(lock);
  } catch (error) { if (error.code === 'ENOENT') return; throw error; }
  if (!validOwner(old) || !deadPid(old.pid)) return;
  // Exactly one reclaimer per generation; recheck while holding this guard so
  // two concurrent requests cannot unlink a replacement live owner's lock.
  let recovery = lock + '.recover-' + old.token, claimed = false;
  for (let depth = 0; depth < 8; depth++) {
    try { await link(ownerPath, recovery); claimed = true; break; } catch (error) {
      if (error.code !== 'EEXIST') throw error;
      const guard = await jsonRead(recovery, {});
      if (!validOwner(guard) || !deadPid(guard.pid)) return;
      // A crash in recovery itself is another durable owner generation. Follow
      // a bounded chain instead of racing to unlink someone else's guard.
      recovery = lock + '.recover-' + sha(recovery + guard.token);
    }
  }
  if (!claimed) return;
  try {
    const current = await jsonRead(lock, {});
    if (current.token === old.token && deadPid(current.pid)) await unlink(lock).catch(error => { if (error.code !== 'ENOENT') throw error; });
  } finally { await unlink(recovery).catch(error => { if (error.code !== 'ENOENT') throw error; }); }
}
function validateItem(body, config) {
  const { type, slug } = body;
  if (!TYPES.includes(type) || typeof slug !== 'string' || slug.length > 160 || !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(slug)) throw fail(422, 'invalid_content', 'Invalid type or slug.');
  const title = text(body.title, 240, true);
  if (typeof body.html !== 'string' || Buffer.byteLength(body.html) > 800000) throw fail(422, 'invalid_content', 'HTML must be a string under 800 kB.');
  const status = body.status ?? 'draft';
  if (!['draft', 'published'].includes(status)) throw fail(422, 'invalid_content', 'Invalid status.');
  const meta = body.meta ?? {};
  if (typeof meta !== 'object' || meta === null || Array.isArray(meta)) throw fail(422, 'invalid_content', 'Meta must be an object.');
  const requestedCanonical = meta.canonical ?? '';
  if (requestedCanonical !== '' && !safeUrl(requestedCanonical)) throw fail(422, 'invalid_content', 'Canonical must be an HTTPS URL.');
  const coverImage = typeof body.coverImage === 'string' && !body.coverImage.trim() ? null : (body.coverImage ?? null);
  if (coverImage !== null && !safeUrl(coverImage)) throw fail(422, 'invalid_content', 'Cover image must be an HTTPS URL.');
  const now = new Date().toISOString();
  const publishedAt = status === 'published' ? (body.publishedAt ?? now) : null;
  if (publishedAt !== null && (typeof publishedAt !== 'string' || !Number.isFinite(Date.parse(publishedAt)))) throw fail(422, 'invalid_content', 'Invalid publishedAt date.');
  const canonical = `${config.publicUrlBase || config.siteUrl + config.urlPrefix}/${type}/${slug}`;
  if (body.noindex !== undefined && typeof body.noindex !== 'boolean') throw fail(422, 'invalid_content', 'noindex must be boolean.');
  return { id: `${type}/${slug}`, type, slug, title, excerpt: text(body.excerpt ?? '', 1000), html: cleanHtml(body.html, config.siteUrl), noindex: body.noindex === true,
    status, meta: { title: text(meta.title ?? title, 240), description: text(meta.description ?? '', 500), canonical, ...(body.noindex ? { robots: 'noindex, nofollow' } : {}) }, coverImage,
    url: `${config.publicUrlBase || config.siteUrl + config.urlPrefix}/${type}/${slug}`, publishedAt, updatedAt: now };
}

async function storedItems(config, includeHtml = false) {
  const items = [];
  for (const type of TYPES) {
    for (const file of await readdir(path.join(config.storage, type))) {
      if (!/^[a-z0-9]+(?:-[a-z0-9]+)*\.json$/.test(file)) continue;
      const item = await jsonRead(path.join(config.storage, type, file));
      if (item.type !== type || `${item.slug}.json` !== file || item.id !== `${type}/${item.slug}`) throw fail(503, 'invalid_storage', 'Stored content identity is invalid.');
      items.push(publicItem(item, includeHtml));
    }
  }
  return items.sort((a, b) => String(b.updatedAt).localeCompare(String(a.updatedAt)) || a.id.localeCompare(b.id));
}
function inventoryPage(config, body, items, catalogExport) {
  const catalog = Array.isArray(catalogExport) ? catalogExport : catalogExport?.items;
  if (!Array.isArray(catalog)) throw fail(503, 'invalid_catalog', 'catalog.json must be an array or an export object with items.');
  const limit = body.limit ?? 100;
  if (!Number.isInteger(limit) || limit < 1 || limit > 200 || Object.keys(body).some(key => !['limit','cursor'].includes(key))) throw fail(422, 'invalid_cursor', 'Use limit 1..200 and an optional cursor.');
  const snapshotId = sha(JSON.stringify([items, catalog]));
  let offset = 0;
  if (body.cursor !== undefined && body.cursor !== null) {
    if (typeof body.cursor !== 'string' || body.cursor.length > 500 || !/^[A-Za-z0-9_-]+\.[a-f0-9]{64}$/.test(body.cursor)) throw fail(422, 'invalid_cursor', 'Invalid inventory cursor.');
    const [encoded, signature] = body.cursor.split('.');
    const expected = createHmac('sha256', config.secret).update(encoded).digest('hex');
    if (!timingSafeEqual(Buffer.from(signature), Buffer.from(expected))) throw fail(422, 'invalid_cursor', 'Invalid inventory cursor.');
    let cursor; try { cursor = JSON.parse(Buffer.from(encoded, 'base64url').toString()); } catch { throw fail(422, 'invalid_cursor', 'Invalid inventory cursor.'); }
    if (cursor.snapshotId !== snapshotId) throw fail(409, 'inventory_snapshot_changed', 'Inventory changed; start a new complete snapshot.');
    if (!Number.isInteger(cursor.offset) || cursor.offset < 0 || cursor.offset > items.length + catalog.length) throw fail(422, 'invalid_cursor', 'Invalid inventory cursor.');
    offset = cursor.offset;
  }
  const end = Math.min(offset + limit, items.length + catalog.length);
  let nextCursor = null;
  if (end < items.length + catalog.length) {
    const encoded = Buffer.from(JSON.stringify({ snapshotId, offset: end })).toString('base64url');
    nextCursor = encoded + '.' + createHmac('sha256', config.secret).update(encoded).digest('hex');
  }
  return { ok: true, items: items.slice(offset, Math.min(end, items.length)), catalog: catalog.slice(Math.max(0, offset - items.length), Math.max(0, end - items.length)), nextCursor, snapshotId, complete: nextCursor === null, coverage: { managedPagesComplete: true, catalogComplete: !Array.isArray(catalogExport) && catalogExport.complete === true }, site: { url: config.siteUrl } };
}
async function getRawBody(req, limit) {
  const chunks = []; let length = 0;
  for await (const chunk of req) {
    length += chunk.length;
    if (length > limit) throw fail(413, 'body_too_large', 'Maximum request size is 1 MiB.');
    chunks.push(chunk);
  }
  return Buffer.concat(chunks).toString('utf8');
}

export async function createConnector(options = {}) {
  const config = { secret: process.env.SEO_CONNECTOR_SECRET ?? '', storage: process.env.SEO_CONNECTOR_STORAGE ?? '',
    siteUrl: (process.env.SEO_SITE_URL ?? '').replace(/\/$/, ''), urlPrefix: '/icerik',
    publicUrlBase: (process.env.SEO_PUBLIC_URL_BASE ?? '').replace(/\/$/, ''), maxBodyBytes: 1048576,
    siteName: process.env.SEO_SITE_NAME ?? '',
    indexNowKey: process.env.SEO_INDEXNOW_KEY ?? '',
    trackingSiteId: process.env.SEO_TRACKING_SITE_ID ?? '', trackingKey: process.env.SEO_TRACKING_KEY ?? '', trackingBaseUrl: process.env.SEO_TRACKING_BASE_URL ?? '',
    clockSkewSeconds: 300, ...options };
  config.siteUrl = config.siteUrl.replace(/\/+$/, '');
  config.publicUrlBase = config.publicUrlBase.replace(/\/+$/, '');
  if (Buffer.byteLength(config.secret) < 32 || !path.isAbsolute(config.storage) || !safeUrl(config.siteUrl)
      || (config.publicUrlBase && (!safeUrl(config.publicUrlBase) || new URL(config.publicUrlBase).origin !== new URL(config.siteUrl).origin))
      || new URL(config.siteUrl).search || new URL(config.siteUrl).hash
      || (config.publicUrlBase && (new URL(config.publicUrlBase).search || new URL(config.publicUrlBase).hash))) throw new Error('Configure a 32+ byte secret, absolute private storage path, and same-origin HTTPS site/public URLs.');
  if (typeof config.indexNowKey !== 'string' || (config.indexNowKey !== '' && !/^[a-f0-9]{32}$/.test(config.indexNowKey))) throw new Error('SEO_INDEXNOW_KEY must be empty or exactly 32 lowercase hexadecimal characters.');
  await mkdir(config.storage, { recursive: true, mode: 0o700 });
  for (const type of TYPES) await mkdir(path.join(config.storage, type), { recursive: true, mode: 0o700 });
  const server = http.createServer(async (req, res) => {
    const respond = (status, payload) => { res.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store', 'x-content-type-options': 'nosniff' }); res.end(JSON.stringify(payload)); };
    try {
      // Public ownership proof only; never resolve a request path on disk.
      // Compare the raw URL so encoded aliases, dot paths and query variants
      // cannot accidentally turn this into a generic public file route.
      if (config.indexNowKey && req.url === `/${config.indexNowKey}.txt`) {
        if (req.method !== 'GET' && req.method !== 'HEAD') { res.setHeader('allow', 'GET, HEAD'); throw fail(405, 'method_not_allowed', 'Use GET or HEAD.'); }
        res.writeHead(200, { 'content-type': 'text/plain; charset=utf-8', 'content-length': Buffer.byteLength(config.indexNowKey), 'cache-control': 'no-store', 'x-content-type-options': 'nosniff' });
        res.end(req.method === 'HEAD' ? '' : config.indexNowKey); return;
      }
      if (req.method === 'GET' || req.method === 'HEAD') {
        const pathname = new URL(req.url, 'http://localhost').pathname;
        const basePath = new URL(publicUrl(config)).pathname.replace(/\/$/, '');
        if (pathname !== basePath && !pathname.startsWith(basePath + '/')) throw fail(404, 'not_found', 'Page not found.');
        const route = pathname.slice(basePath.length).replace(/^\//, '').replace(/\/$/, '');
        const items = await storedItems(config, true);
        let content, contentType = 'text/html; charset=utf-8', trackerPolicy = '';
        if (!route) content = renderHub(config, items);
        else if (route === 'sitemap.xml') { content = renderSitemap(config, items); contentType = 'application/xml; charset=utf-8'; }
        else {
          if (!/^(blog|city|page)\/[a-z0-9]+(?:-[a-z0-9]+)*$/.test(route)) throw fail(404, 'not_found', 'Page not found.');
          const item = items.find(row => row.id === route && row.status === 'published');
          if (!item) throw fail(404, 'not_found', 'Page not found.');
          content = renderArticle(config, item);
          trackerPolicy = trackingCsp(config,item,publicUrl(config,item.type,item.slug));
        }
        res.writeHead(200, { 'content-type': contentType, 'cache-control': 'no-store', 'x-content-type-options': 'nosniff', 'content-security-policy': "default-src 'none'; style-src 'unsafe-inline'; img-src https:; base-uri 'none'; frame-ancestors 'none'"+trackerPolicy });
        res.end(req.method === 'HEAD' ? '' : content); return;
      }
      if (req.method !== 'POST') throw fail(405, 'method_not_allowed', 'Use POST.');
      const action = new URL(req.url, 'http://localhost').pathname.replace(/^\/v1\//, '');
      if (!['status', 'inventory', 'publish'].includes(action)) throw fail(404, 'unknown_action', 'Unknown connector action.');
      const raw = await getRawBody(req, config.maxBodyBytes);
      const timestamp = req.headers['x-seo-timestamp'] ?? '';
      const nonce = req.headers['x-seo-nonce'] ?? '';
      const signature = req.headers['x-seo-signature'] ?? '';
      if (!/^[0-9]{10}$/.test(timestamp) || Math.abs(Date.now() / 1000 - Number(timestamp)) > config.clockSkewSeconds || !TOKEN.test(nonce) || !/^[a-f0-9]{64}$/.test(signature)) throw fail(401, 'invalid_signature', 'Authentication failed.');
      const expected = createHmac('sha256', config.secret).update(`${timestamp}\n${nonce}\n${raw}`).digest();
      if (!timingSafeEqual(expected, Buffer.from(signature, 'hex'))) throw fail(401, 'invalid_signature', 'Authentication failed.');
      let body;
      try { body = JSON.parse(raw); } catch { throw fail(400, 'invalid_json', 'Malformed JSON.'); }
      if (!body || typeof body !== 'object' || Array.isArray(body)) throw fail(400, 'invalid_json', 'A JSON object is required.');
      const response = await lockStorage(config.storage, async () => {
        const stateFile = path.join(config.storage, 'state.json');
        const state = await jsonRead(stateFile, { nonces: {}, keys: {} });
        const now = Math.floor(Date.now() / 1000);
        for (const [key, expires] of Object.entries(state.nonces)) if (expires < now) delete state.nonces[key];
        const nonceHash = sha(nonce);
        if (Object.hasOwn(state.nonces, nonceHash)) throw fail(409, 'replayed_request', 'Nonce has already been used.');
        state.nonces[nonceHash] = now + 2 * config.clockSkewSeconds;
        await atomicJson(stateFile, state);
        if (action === 'status') return [200, { ok: true, version: '2.0.0', contractVersion: '2.0', site: { url: config.siteUrl }, runtime: 'node', capabilities: { inventory: true, publish: true, htmlSanitization: true, nativeCmsWrites: false, managedPages: true, publicDetail: true, publicHub: true, sitemap: true, noindex: true, inventoryPagination: true }, publicUrlBase: publicUrl(config).replace(/\/$/, ''), publicRoutes: { baseUrl: publicUrl(config).replace(/\/$/, ''), hubUrl: publicUrl(config), sitemapUrl: publicUrl(config) + 'sitemap.xml' }, publicLive: false, requiresVerification: true, serverTime: new Date().toISOString() }];
        if (action === 'inventory') {
          return [200, inventoryPage(config, body, await storedItems(config), await jsonRead(path.join(config.storage, 'catalog.json'), []))];
        }
        const key = req.headers['x-seo-idempotency-key'] ?? '';
        if (!TOKEN.test(key)) throw fail(400, 'invalid_idempotency_key', 'Publish requires X-SEO-Idempotency-Key (16–128 URL-safe characters).');
        if (body.idempotencyKey !== undefined && body.idempotencyKey !== key) throw fail(400, 'idempotency_mismatch', 'Body and header idempotency keys differ.');
        const bodyHash = sha(raw), keyHash = sha(key);
        if (Object.hasOwn(state.keys, keyHash)) {
          if (state.keys[keyHash].bodyHash !== bodyHash) throw fail(409, 'idempotency_conflict', 'This key belongs to a different request.');
          return [200, { ok: true, item: state.keys[keyHash].item, duplicate: true, publicLive: false, requiresVerification: true }];
        }
        let item = validateItem(body, config);
        const file = path.join(config.storage, item.type, `${item.slug}.json`);
        const existing = await jsonRead(file, null);
        if (existing) {
          if (existing._idempotencyKeyHash !== keyHash || existing._requestHash !== bodyHash) throw fail(409, 'slug_exists', 'This slug already exists. Existing pages are never overwritten.');
          item = existing;
        } else {
          item._idempotencyKeyHash = keyHash; item._requestHash = bodyHash;
          await atomicJson(file, item);
        }
        const result = publicItem(item, true);
        state.keys[keyHash] = { bodyHash, item: result };
        await atomicJson(stateFile, state);
        return [201, { ok: true, item: result, duplicate: false, publicLive: false, requiresVerification: true }];
      });
      respond(...response);
    } catch (error) {
      if (!error.status) console.error('SEO connector request failed:', error.message);
      if (!res.headersSent) respond(error.status ?? 500, { ok: false, error: { code: error.code ?? 'storage_error', message: error.status ? error.message : 'The connector could not finish this request.' } });
    }
  });
  server.requestTimeout = 15000;
  server.headersTimeout = 10000;
  return server;
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  const server = await createConnector();
  server.listen(Number(process.env.PORT ?? 8788), process.env.HOST ?? '127.0.0.1', () => console.log('SEO connector listening on private interface.'));
}

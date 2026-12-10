import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, rm, writeFile, readFile } from 'node:fs/promises';
import { tmpdir, hostname } from 'node:os';
import { spawnSync } from 'node:child_process';
import { createHmac, randomBytes, randomUUID } from 'node:crypto';
import path from 'node:path';
import { createConnector } from './adapter.mjs';

const secret = 'managed-runtime-fixture-key-over-thirty-two-bytes';
async function fixture(run) {
  const storage = await mkdtemp(path.join(tmpdir(), 'seo-managed-'));
  const server = await createConnector({ secret, storage, siteUrl: 'https://alpha.example', siteName: 'Gerçek işletme', publicUrlBase: 'https://alpha.example/icerik' });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const base = `http://127.0.0.1:${server.address().port}`;
  const send = async (action, body = {}, key = '') => {
    const raw = JSON.stringify(body), timestamp = String(Math.floor(Date.now()/1000)), nonce = randomBytes(16).toString('hex');
    const response = await fetch(base + '/v1/' + action, { method: 'POST', body: raw, headers: { 'content-type': 'application/json', 'x-seo-timestamp': timestamp, 'x-seo-nonce': nonce, 'x-seo-signature': createHmac('sha256', secret).update(`${timestamp}\n${nonce}\n${raw}`).digest('hex'), ...(key ? { 'x-seo-idempotency-key': key } : {}) } });
    return { status: response.status, data: await response.json() };
  };
  try { await run({ storage, base, send }); } finally { await new Promise(resolve => server.close(resolve)); await rm(storage, { recursive: true, force: true }); }
}
const item = (slug, extra = {}) => ({ type: 'blog', slug, title: 'Gerçek ekipman rehberi', html: '<h2>Doğru seçimi yapın</h2><p onclick="alert(1)">Gerçek kaynaklardan alınan teknik bilgi ve açıklamalar.</p><script>alert(2)</script><a href="/urun">İlgili ürün</a>', excerpt: 'Mevcut ürünler hakkında gerçek bilgiler.', meta: { title: 'Gerçek teknik bilgiler', description: 'Doğrulanmış ürün bilgileriyle hazırlanan kapsamlı rehber.' }, status: 'published', ...extra });

test('blank cover in a signed publish is optional and never creates an image placeholder', async () => fixture(async ({ base, send }) => {
  const response = await send('publish', item('kapaksiz-rehber', { coverImage: '' }), 'managed-empty-cover-key-001');
  assert.equal(response.status, 201);
  const html = await (await fetch(base + '/icerik/blog/kapaksiz-rehber')).text();
  assert.doesNotMatch(html, /<figure\b|<img\b/);
  assert.doesNotMatch(html, /"image"\s*:/);
  assert.match(html, /class="ezar-seo-prose"/);
}));

test('managed Node pages serve actual sanitized HTML, hub, sitemap and private noindex proof', async () => fixture(async ({ base, send }) => {
  const status = (await send('status')).data;
  assert.equal(status.site.url, 'https://alpha.example');
  assert.equal(status.contractVersion, '2.0');
  assert.equal(status.capabilities.managedPages, true);
  assert.equal(status.capabilities.nativeCmsWrites, false);
  assert.equal(status.publicLive, false, 'A signed status is not remote proxy verification.');
  const published = await send('publish', item('gercek-rehber'), 'managed-publish-key-001');
  assert.equal(published.status, 201);
  assert.equal((await send('publish', item('gercek-rehber'), 'managed-publish-key-001')).data.duplicate, true);
  const html = await (await fetch(base+'/icerik/blog/gercek-rehber')).text();
  assert.match(html, /<h1>Gerçek ekipman rehberi<\/h1>/);
  assert.match(html, /name="ezar-seo-content-id" content="blog\/gercek-rehber"/);
  assert.match(html, /rel="canonical" href="https:\/\/alpha.example\/icerik\/blog\/gercek-rehber"/);
  assert.match(html, /href="https:\/\/alpha.example\/urun"/);
  assert.doesNotMatch(html, /onclick|alert\(1\)|alert\(2\)/);
  assert.match(await (await fetch(base+'/icerik/')).text(), /\/icerik\/blog\/gercek-rehber/);
  await send('publish', item('gizli-taslak', { status: 'draft' }), 'managed-publish-key-002');
  assert.equal((await fetch(base+'/icerik/blog/gizli-taslak')).status, 404);
  await send('publish', item('yayin-testi', { noindex: true }), 'managed-publish-key-003');
  const proof = await (await fetch(base+'/icerik/blog/yayin-testi')).text();
  assert.match(proof, /name="robots" content="noindex, nofollow"/);
  assert.doesNotMatch(proof, /application\/ld\+json/);
  for (const endpoint of ['/icerik/','/icerik/sitemap.xml']) {
    const body = await (await fetch(base+endpoint)).text();
    assert.match(body, /gercek-rehber/);
    assert.doesNotMatch(body, /gizli-taslak|yayin-testi|managed-runtime-fixture|_requestHash/);
  }
  assert.equal((await fetch(base+'/icerik/../state.json')).status, 404);
  assert.equal((await fetch(base+'/icerik/blog/gercek-rehber', { method: 'HEAD' })).status, 200);
}));

test('inventory cursor covers full export and rejects changed or forged snapshots', async () => fixture(async ({ storage, send }) => {
  const catalog = Array.from({ length: 1205 }, (_, i) => ({ id: 'product-'+i, type: 'product', title: 'Gerçek ürün '+i, url: 'https://alpha.example/urun-'+i }));
  await writeFile(path.join(storage,'catalog.json'), JSON.stringify({ items: catalog, complete: true }));
  const first = await send('inventory', { limit: 137 });
  assert.equal(first.data.coverage.catalogComplete, true);
  assert.equal(first.data.complete, false);
  let cursor = first.data.nextCursor, rows = [...first.data.catalog];
  while (cursor) {
    const next = await send('inventory', { cursor, limit: 137 });
    assert.equal(next.data.snapshotId, first.data.snapshotId);
    rows.push(...next.data.catalog); cursor = next.data.nextCursor;
  }
  assert.equal(rows.length, 1205); assert.equal(new Set(rows.map(row => row.id)).size, 1205);
  assert.equal((await send('inventory', { cursor: first.data.nextCursor.slice(0,-1)+'x' })).status, 422);
  await writeFile(path.join(storage,'catalog.json'), JSON.stringify(catalog.slice(1)));
  assert.equal((await send('inventory', { cursor: first.data.nextCursor })).data.error.code, 'inventory_snapshot_changed');
  assert.equal((await send('inventory')).data.coverage.catalogComplete, false);
}));

test('a dead process lock is recovered once; an alive owner is never stolen', async () => fixture(async ({ storage, send }) => {
  const lock = path.join(storage,'.write-lock');
  const script = `require('node:fs').writeFileSync(process.argv[1],JSON.stringify({pid:process.pid,host:require('node:os').hostname(),token:require('node:crypto').randomUUID(),createdAt:Date.now()}))`;
  assert.equal(spawnSync(process.execPath, ['-e',script,lock]).status, 0);
  const responses = await Promise.all([send('status'),send('status'),send('status')]);
  assert.deepEqual(responses.map(row => row.status), [200,200,200]);
  const recoveryCrash = `const fs=require('node:fs'),crypto=require('node:crypto');const owner=()=>({pid:process.pid,host:require('node:os').hostname(),token:crypto.randomUUID(),createdAt:Date.now()});const main=owner();fs.writeFileSync(process.argv[1],JSON.stringify(main));fs.writeFileSync(process.argv[1]+'.recover-'+main.token,JSON.stringify(owner()))`;
  assert.equal(spawnSync(process.execPath,['-e',recoveryCrash,lock]).status,0);
  assert.equal((await send('status')).status,200,'A crash in lock recovery itself must also be resumable.');
  const owner = { pid: process.pid, host: hostname(), token: randomUUID(), createdAt: Date.now()-86400000 };
  await writeFile(lock,JSON.stringify(owner));
  assert.equal((await send('status')).status,503);
  assert.equal(JSON.parse(await readFile(lock,'utf8')).token,owner.token);
  await rm(lock);
}));

test('public content base must remain on the configured tenant origin', async () => {
  await assert.rejects(createConnector({ secret, storage: path.join(tmpdir(),'unused-managed-config'), siteUrl:'https://alpha.example', publicUrlBase:'https://beta.example/icerik' }), /same-origin/);
});

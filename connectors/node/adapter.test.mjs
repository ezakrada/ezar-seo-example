import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, rm, readFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { createHmac, randomBytes } from 'node:crypto';
import { createConnector } from './adapter.mjs';

const secret = 'test-only-secret-with-at-least-thirty-two-bytes';

test('signed connector validates authentication, replay, isolation, idempotency and durable inventory', async () => {
  const storage = await mkdtemp(path.join(tmpdir(), 'seo-connector-test-'));
  let server = await createConnector({ secret, storage, siteUrl: 'https://example.test' });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  let base = `http://127.0.0.1:${server.address().port}`;
  const sign = (body, changes = {}) => {
    const raw = JSON.stringify(body), timestamp = String(Math.floor(Date.now() / 1000)), nonce = randomBytes(16).toString('hex');
    return { raw, headers: { 'content-type': 'application/json', 'x-seo-timestamp': timestamp, 'x-seo-nonce': nonce,
      'x-seo-signature': createHmac('sha256', secret).update(`${timestamp}\n${nonce}\n${raw}`).digest('hex'), ...changes } };
  };
  const send = async (action, request) => {
    const response = await fetch(`${base}/v1/${action}`, { method: 'POST', headers: request.headers, body: request.raw });
    return { status: response.status, body: await response.json() };
  };
  const publish = { type: 'blog', slug: 'istanbul-rehberi', title: 'İstanbul rehberi', html: '<p>Özgün içerik</p>', status: 'published', meta: { description: 'Örnek' } };
  const key = 'publish-key-00000001';
  try {
    const auth = sign({});
    assert.equal((await send('status', auth)).status, 200);
    assert.equal((await send('status', auth)).body.error.code, 'replayed_request');
    assert.equal((await send('status', sign({}, { 'x-seo-signature': '0'.repeat(64) }))).status, 401);
    assert.equal((await send('status', sign({}, { 'x-seo-timestamp': '1000000000' }))).status, 401);
    assert.equal((await send('publish', sign({ ...publish, slug: '../../escape' }, { 'x-seo-idempotency-key': key }))).status, 422);
    const concurrent = await Promise.all([1, 2].map(() => send('publish', sign(publish, { 'x-seo-idempotency-key': key }))));
    assert.deepEqual(concurrent.map(r => r.status).sort(), [200, 201]);
    assert.equal(concurrent.filter(r => r.body.duplicate).length, 1);
    assert.equal((await send('publish', sign({ ...publish, title: 'Başka başlık' }, { 'x-seo-idempotency-key': key }))).body.error.code, 'idempotency_conflict');
    assert.equal((await send('publish', sign(publish, { 'x-seo-idempotency-key': 'another-key-00000001' }))).body.error.code, 'slug_exists');
    const inventory = await send('inventory', sign({}));
    assert.equal(inventory.body.items.length, 1);
    assert.equal(inventory.body.items[0].url, 'https://example.test/icerik/blog/istanbul-rehberi');
    assert.equal(inventory.body.items[0].meta.canonical, inventory.body.items[0].url);
    assert.equal(inventory.body.items[0].html, undefined);
    assert.equal(inventory.body.items[0]._requestHash, undefined);
    assert.match(await readFile(path.join(storage, 'blog', 'istanbul-rehberi.json'), 'utf8'), /Özgün içerik/);
    await new Promise(resolve => server.close(resolve));
    server = await createConnector({ secret, storage, siteUrl: 'https://example.test' });
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
    base = `http://127.0.0.1:${server.address().port}`;
    assert.equal((await send('status', auth)).body.error.code, 'replayed_request');
    assert.equal((await send('publish', sign(publish, { 'x-seo-idempotency-key': key }))).body.duplicate, true);
  } finally {
    await new Promise(resolve => server.close(resolve));
    await rm(storage, { recursive: true, force: true });
  }
});

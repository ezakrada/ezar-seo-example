import test from 'node:test';
import assert from 'node:assert/strict';
import { renderArticle, renderHub } from './public.mjs';
import { editorialCoverUrl, editorialCss } from './editorial.mjs';

const config = { siteUrl: 'https://alpha.example', siteName: 'Gerçek firma', publicUrlBase: 'https://alpha.example/icerik', urlPrefix: '/icerik' };
const item = coverImage => ({ id: 'blog/editorial-test', type: 'blog', slug: 'editorial-test', title: 'Gerçek ürünleri karşılaştıran teknik rehber', html: '<h2>Teknik karşılaştırma</h2><p>Doğrulanan ürün bilgileri.</p>', excerpt: 'Ürün seçiminde kullanılan teknik ölçütler.', meta: { title: 'Teknik rehber', description: 'Kaynaklı teknik bilgiler.' }, status: 'published', coverImage });

for (const cover of [undefined, null, '', 'https://alpha.example/logo.png', 'https://cdn.example/BirinciKonteynerLogo.webp', 'https://alpha.example/brand-mark.svg', 'https://alpha.example/favicon.ico', 'https://alpha.example/default-image.png', 'https://alpha.example/placeholder.webp']) {
  test(`article omits missing or branding cover ${String(cover)}`, () => {
    const html = renderArticle(config, item(cover));
    assert.doesNotMatch(html, /<figure\b/);
    assert.doesNotMatch(html, /"image"\s*:/);
    assert.match(html, /class="ezar-seo-prose"/);
    assert.match(html, /<h1>Gerçek ürünleri karşılaştıran teknik rehber<\/h1>/);
  });
}

test('explicit real cover remains an optional bounded figure and structured image', () => {
  const image = 'https://cdn.example/product-photo.webp';
  const html = renderArticle(config, item(image));
  assert.match(html, /<figure class="ezar-seo-cover"><img/);
  assert.ok(html.includes(`src="${image}"`));
  assert.ok(html.includes(`"image":["${image}"]`));
  assert.match(editorialCss, /max-height:420px;object-fit:contain/);
  assert.match(editorialCss, /max-height:280px/);
  assert.match(editorialCss, /max-width:72ch/);
});

test('empty URLs never resolve to the site root as article covers', () => {
  assert.equal(editorialCoverUrl('', config.siteUrl), '');
  assert.equal(editorialCoverUrl(null, config.siteUrl), '');
  assert.equal(editorialCoverUrl('javascript:alert(1)'), '');
  assert.equal(editorialCoverUrl('//cdn.example/photo.webp', config.siteUrl), '');
  assert.equal(editorialCoverUrl('https://alpha.example/%6cogo.png'), '');
});

test('article image filter does not remove the brand name or alter unrelated content', () => {
  const html = renderArticle(config, item(null));
  assert.match(html, /<strong>Gerçek firma<\/strong>/);
  assert.match(html, /Teknik karşılaştırma/);
  const hub = renderHub(config, [item('https://alpha.example/logo.png')]);
  assert.doesNotMatch(hub, /<img|placeholder/);
  assert.match(hub, /\/icerik\/blog\/editorial-test/);
});

test('editorial rules are scoped and do not reset customer header images', () => {
  assert.doesNotMatch(editorialCss, /(?:^|\})\s*(?:\*|body|header|footer|img|h[123])\s*\{/m);
  assert.match(editorialCss, /\.ezar-seo-editorial \.ezar-seo-prose h2/);
  assert.match(editorialCss, /overflow-x:auto/);
});

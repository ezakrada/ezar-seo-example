/** Manual browser layout regression. Uses local Playwright; all image traffic is intercepted. */
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { editorialCss } from './editorial.mjs';
import { renderArticle } from './public.mjs';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const require = createRequire(import.meta.url);
const { chromium } = require(path.join(root, '.qa/node_modules/playwright'));
const artifactArg = process.argv.indexOf('--artifacts');
const output = artifactArg >= 0 ? path.resolve(process.argv[artifactArg + 1]) : null;
if (output) fs.mkdirSync(output, { recursive: true });
const title = 'Konteyner seçiminde taşıma ve saha koşulları nasıl değerlendirilir?';
const body = '<h2>Teknik ölçüleri karşılaştırın</h2><p>' + 'Mevcut ürünün ölçüleri ve saha koşulları dikkatle değerlendirilir. '.repeat(8) + '</p><h3>Uygulama adımları</h3><ul><li>Alan ve erişim koşullarını kontrol edin.</li><li>Gerçek teknik bilgileri karşılaştırın.</li></ul><table><tr>' + '<th>Teknik karşılaştırma ölçütü</th>'.repeat(14) + '</tr><tr>' + '<td>Gerçek ürün değeri</td>'.repeat(14) + '</tr></table>';
const coverUrl = 'https://media.example/product-photo.webp';
const photo = '<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024"><rect width="1024" height="1024" fill="#dce8f4"/><rect x="130" y="310" width="764" height="404" rx="14" fill="#37638f"/></svg>';
// Match the specificity and load order of the actual customer theme, including its mobile rule.
const priorThemeCss = 'body{margin:0;font-family:Arial}.shell{width:min(1240px,calc(100% - 40px));margin:auto}.article-header__inner{padding:112px 0}.breadcrumbs{margin-bottom:64px}.article-header__grid{display:grid;grid-template-columns:1fr 1fr;min-height:700px}.article-header h1{font-size:84px}.prose h2{font-size:50.4px}.prose h3{font-size:34.56px}.prose table{min-width:1400px}.pg-head h1{color:white}body.page-post main .article-header h1{font-size:clamp(3.1rem,13.5vw,5rem)}body.page-post main .article-header__grid{display:grid;grid-template-columns:1fr 1fr;gap:100px}body.page-post main .article-layout{display:grid;grid-template-columns:240px 800px 1fr}';

function fixture(kind, hasCover) {
  if (kind === 'generic') return renderArticle({ siteUrl: 'https://alpha.example', siteName: 'Birinci Teknik', publicUrlBase: 'https://alpha.example/icerik', urlPrefix: '/icerik' }, { id: 'blog/qa', type: 'blog', slug: 'qa', status: 'published', title, html: body, excerpt: 'Doğrulanan ürün ve saha bilgileriyle hazırlanan rehber.', meta: { title }, coverImage: hasCover ? coverUrl : null });
  const image = hasCover ? '<figure class="' + (kind === 'bilisim' ? 'article-header__visual ' : '') + 'ezar-seo-cover"><img src="' + coverUrl + '" alt="Ürün fotoğrafı"></figure>' : '';
  const chrome = '<html><meta name="viewport" content="width=device-width, initial-scale=1"><style>' + editorialCss + priorThemeCss + '</style><body class="' + (kind === 'bilisim' ? 'page-post' : '') + '"><header id="customer-header" style="height:92px;' + (kind === 'konteyner' ? 'position:fixed;inset:0 0 auto;z-index:10;' : '') + '"><img id="customer-logo" style="width:120px;height:40px" src="https://media.example/header.svg" alt="Marka"></header><main>';
  if (kind === 'bilisim') return chrome + '<article class="article-page ezar-seo-editorial ezar-seo-native"><header class="article-header"><div class="shell article-header__inner"><div class="article-header__grid"><div class="article-header__copy"><h1>' + title + '</h1><p class="article-header__excerpt">Doğrulanan teknik verilerle hazırlanan kaynaklı rehber.</p></div>' + image + '</div></div></header><div class="shell article-layout"><aside class="article-aside">Bu yazıda</aside><div class="prose prose--article ezar-seo-prose">' + body + '</div></div></article></body></html>';
  return chrome + '<article class="ezar-seo-editorial ezar-seo-native"><section class="pg-head ezar-seo-title"><div class="container"><h1>' + title + '</h1><p class="ezar-seo-lead">Doğrulanan teknik verilerle hazırlanan rehber.</p></div></section>' + image + '<section class="ezar-seo-article-body"><div class="ezar-seo-prose">' + body + '</div></section></article></body></html>';
}

const browser = await chromium.launch({ headless: true });
const rows = [];
try {
  for (const width of [1440, 390, 320]) for (const kind of ['generic', 'konteyner', 'bilisim']) for (const hasCover of [false, true]) {
    const page = await browser.newPage({ viewport: { width, height: 1000 } });
    await page.route('**/*', route => route.fulfill({ status: 200, contentType: 'image/svg+xml', body: photo }));
    await page.setContent(fixture(kind, hasCover));
    await page.locator('img').evaluateAll(images => Promise.all(images.map(img => img.complete ? Promise.resolve() : new Promise(resolve => { img.onload = resolve; img.onerror = resolve; }))));
    const metrics = await page.evaluate(() => {
      const prose = document.querySelector('.ezar-seo-prose');
      const image = document.querySelector('.ezar-seo-cover img');
      const logo = document.querySelector('#customer-logo');
      const table = prose.querySelector('table');
      const heading = document.querySelector('h1');
      return { overflow: document.documentElement.scrollWidth > innerWidth + 1, bodyWidth: prose.getBoundingClientRect().width, bodyY: prose.getBoundingClientRect().y, h1: parseFloat(getComputedStyle(heading).fontSize), h1Color: getComputedStyle(heading).color, h1Y: heading.getBoundingClientRect().y, headerBottom: document.querySelector('#customer-header')?.getBoundingClientRect().bottom, h2: parseFloat(getComputedStyle(prose.querySelector('h2')).fontSize), h3: parseFloat(getComputedStyle(prose.querySelector('h3')).fontSize), tableScroll: table.scrollWidth > table.clientWidth, image: image ? { width: image.getBoundingClientRect().width, height: image.getBoundingClientRect().height, fit: getComputedStyle(image).objectFit } : null, logoWidth: logo?.getBoundingClientRect().width };
    });
    rows.push({ width, kind, hasCover, ...metrics });
    assert.equal(metrics.overflow, false, JSON.stringify(rows.at(-1)));
    assert.ok(metrics.h2 <= 30 && metrics.h3 <= 24, JSON.stringify(rows.at(-1)));
    if (kind === 'bilisim') {
      assert.ok(metrics.h1 <= (width < 600 ? 30 : 44), JSON.stringify(rows.at(-1)));
      assert.equal(metrics.h1Color, 'rgb(23, 52, 85)');
      assert.ok(metrics.bodyY < 850, JSON.stringify(rows.at(-1)));
    }
    if (kind === 'konteyner') {
      assert.equal(metrics.h1Color, 'rgb(255, 255, 255)');
      assert.ok(metrics.h1Y >= metrics.headerBottom + 20, JSON.stringify(rows.at(-1)));
    }
    assert.equal(metrics.tableScroll, true, 'Wide tables must scroll inside the article');
    if (hasCover) {
      assert.ok(metrics.image.height <= (width < 600 ? 281 : 421));
      assert.equal(metrics.image.fit, 'contain');
      assert.ok(Math.abs(metrics.image.width / metrics.image.height - 1) < .01, 'Square source must keep its aspect ratio');
    } else assert.equal(metrics.image, null);
    if (kind !== 'generic') assert.equal(metrics.logoWidth, 120);
    if (output && ((kind === 'generic' && hasCover) || (kind === 'bilisim' && !hasCover))) await page.screenshot({ path: path.join(output, kind + '-' + width + (hasCover ? '-cover' : '-text') + '.png'), fullPage: true });
    await page.close();
  }
  if (output) fs.writeFileSync(path.join(output, 'browser-metrics.json'), JSON.stringify(rows, null, 2));
  process.stdout.write(JSON.stringify({ passed: rows.length, rows }, null, 2));
} finally { await browser.close(); }

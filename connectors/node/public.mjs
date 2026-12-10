/** Server-rendered managed pages. No browser API, storage path or credential is emitted. */
import sanitizeHtml from 'sanitize-html';
import { trackingScript } from './performance-tracking.mjs';
import { editorialCoverUrl, editorialCss } from './editorial.mjs';

const labels = { blog: 'Yazılar', city: 'Şehir rehberleri', page: 'Rehberler' };
export const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]));
const plain = value => sanitizeHtml(String(value ?? ''), { allowedTags: [], allowedAttributes: {} }).replace(/\s+/g, ' ').trim();
export function publicUrl(config, type, slug) {
  const base = config.publicUrlBase || config.siteUrl + config.urlPrefix;
  return type ? `${base}/${type}/${slug}` : base + '/';
}
export function safeHref(value, base) {
  if (typeof value !== 'string' || /[\u0000-\u0020\u007f\\]/.test(value) || value.startsWith('//')) return '';
  try { const url = new URL(value, base); return url.protocol === 'https:' && !url.username && !url.password ? url.href : ''; } catch { return ''; }
}
export function cleanHtml(value, base) {
  return sanitizeHtml(String(value ?? ''), {
    allowedTags: ['p','h2','h3','h4','ul','ol','li','a','strong','em','b','i','blockquote','br','hr','figure','figcaption','img','table','thead','tbody','tr','th','td','code','pre'],
    allowedAttributes: { a: ['href','title','rel'], img: ['src','alt','loading'] },
    allowedSchemes: ['https'], allowProtocolRelative: false,
    transformTags: {
      a: (_, attributes) => ({ tagName: 'a', attribs: { ...(safeHref(attributes.href, base) ? { href: safeHref(attributes.href, base) } : {}), title: attributes.title || '', rel: 'noopener' } }),
      img: (_, attributes) => ({ tagName: 'img', attribs: { ...(safeHref(attributes.src, base) ? { src: safeHref(attributes.src, base) } : {}), alt: attributes.alt || '', loading: 'lazy' } }),
    }, exclusiveFilter: frame => frame.tag === 'img' && !frame.attribs.src,
  });
}
const css = editorialCss;
function shell(config, title, description, url, body, { noindex = false, id = '', structured = '' } = {}) {
  const name = config.siteName || new URL(config.siteUrl).hostname;
  return `<!doctype html><html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>${escapeHtml(title)}</title><meta name="description" content="${escapeHtml(description)}"><meta name="robots" content="${noindex ? 'noindex, nofollow' : 'index, follow'}"><link rel="canonical" href="${escapeHtml(url)}">${id ? `<meta name="ezar-seo-content-id" content="${escapeHtml(id)}">` : ''}<style>${css}</style>${structured}</head><body class="ezar-seo-page"><header class="ezar-seo-site-header"><a href="${escapeHtml(config.siteUrl)}"><strong>${escapeHtml(name)}</strong></a><nav class="ezar-seo-nav" aria-label="Gezinme"><a href="${escapeHtml(config.siteUrl)}">Ana sayfa</a><a href="${escapeHtml(publicUrl(config))}">İçerik merkezi</a></nav></header><main class="ezar-seo-main">${body}</main><footer class="ezar-seo-site-footer">${escapeHtml(name)} · <a href="${escapeHtml(config.siteUrl)}">Web sitesine dön</a></footer></body></html>`;
}
export function renderArticle(config, item) {
  const url = publicUrl(config, item.type, item.slug), title = plain(item.title), description = plain(item.meta?.description || item.excerpt || title);
  const cover = editorialCoverUrl(item.coverImage);
  const article = { '@context': 'https://schema.org', '@type': item.type === 'blog' ? 'BlogPosting' : 'Article', headline: title, url, mainEntityOfPage: url };
  if (item.publishedAt && Number.isFinite(Date.parse(item.publishedAt))) article.datePublished = new Date(item.publishedAt).toISOString();
  if (cover) article.image = [cover];
  const structured = item.noindex ? '' : `<script type="application/ld+json">${JSON.stringify(article).replace(/[<>&\u2028\u2029]/g, char => '\\u' + char.charCodeAt(0).toString(16).padStart(4, '0'))}</script>`;
  const body = `<article class="ezar-seo-editorial" data-ezar-seo-id="${escapeHtml(item.id)}"><header class="ezar-seo-title"><h1>${escapeHtml(title)}</h1>${item.excerpt ? `<p class="ezar-seo-lead">${escapeHtml(plain(item.excerpt))}</p>` : ''}</header><div class="ezar-seo-article">${item.noindex ? '<p class="ezar-seo-notice">Bu sayfa teknik yayın doğrulaması için hazırlanmıştır.</p>' : ''}${cover ? `<figure class="ezar-seo-cover"><img src="${escapeHtml(cover)}" alt="${escapeHtml(title)}" decoding="async" loading="eager"></figure>` : ''}<div class="ezar-seo-prose">${cleanHtml(item.html, config.siteUrl)}</div></div><p class="ezar-seo-back"><a href="${escapeHtml(publicUrl(config))}">Tüm içerikleri incele</a></p></article>`;
  return shell(config, plain(item.meta?.title || title), description, url, body, { noindex: item.noindex === true, id: item.id, structured: structured + trackingScript(config,item,url) });
}
export function renderHub(config, items) {
  const entries = items.filter(item => item.status === 'published' && !item.noindex).map(item => `<article class="ezar-seo-entry"><span class="ezar-seo-kind">${escapeHtml(labels[item.type] || 'Rehber')}</span><div><h2><a href="${escapeHtml(publicUrl(config, item.type, item.slug))}">${escapeHtml(plain(item.title))}</a></h2>${item.excerpt ? `<p>${escapeHtml(plain(item.excerpt).slice(0, 320))}</p>` : ''}</div></article>`).join('');
  return shell(config, 'İçerik merkezi', 'Yayınlanan yazılar, şehir rehberleri ve teknik bilgiler.', publicUrl(config), `<div class="ezar-seo-editorial"><header class="ezar-seo-title"><h1>İçerik merkezi</h1></header><section class="ezar-seo-list" aria-label="Yayınlanan içerikler">${entries || '<p>Henüz yayınlanmış içerik bulunmuyor.</p>'}</section></div>`);
}
export function renderSitemap(config, items) {
  const urls = [publicUrl(config), ...items.filter(item => item.status === 'published' && !item.noindex).map(item => publicUrl(config, item.type, item.slug))];
  return '<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + [...new Set(urls)].map(url => `<url><loc>${escapeHtml(url)}</loc></url>`).join('') + '</urlset>';
}

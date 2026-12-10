<?php
/** Optional article media and scoped editorial styles; no brand-image fallback or network calls. */
declare(strict_types=1);

function seoEditorialCoverUrl(mixed $value, string $base=''): string {
    if (!is_string($value) || trim($value)==='') return '';
    $value=trim(html_entity_decode($value,ENT_QUOTES|ENT_HTML5,'UTF-8'));
    if (preg_match('/[\x00-\x20\x7f<>"\'\\\\]/u',$value) || str_starts_with($value,'//')) return '';
    if (!preg_match('#^https://#i',$value)) {
        if ($base==='' || preg_match('#^[a-z][a-z0-9+.-]*:#i',$value)) return '';
        $origin=parse_url($base);
        if (($origin['scheme']??'')!=='https' || empty($origin['host'])) return '';
        $value='https://'.$origin['host'].'/'.ltrim($value,'/');
    }
    $url=parse_url($value);
    if (!$url || ($url['scheme']??'')!=='https' || empty($url['host']) || isset($url['user']) || isset($url['pass']) || (isset($url['port']) && $url['port']!==443)) return '';
    $host=strtolower($url['host']);
    if ($host==='localhost' || preg_match('/\.(?:local|internal|localhost)$/D',$host)) return '';
    if (filter_var($host,FILTER_VALIDATE_IP) && !filter_var($host,FILTER_VALIDATE_IP,FILTER_FLAG_NO_PRIV_RANGE|FILTER_FLAG_NO_RES_RANGE)) return '';
    $path=rawurldecode((string)($url['path']??''));
    $file=strtolower(basename($path));
    if ($file==='' || preg_match('/logo|favicon|placeholder|(?:no|default)[-_]?image|brand[-_]?mark|site[-_]?icon/i',$file)) return '';
    return $value;
}

function seoEditorialEscape(string $value): string {
    return htmlspecialchars($value,ENT_QUOTES|ENT_SUBSTITUTE,'UTF-8');
}

function seoEditorialCoverFigure(mixed $value,string $title,string $base='',string $class='ezar-seo-cover'): string {
    $image=seoEditorialCoverUrl($value,$base);
    return $image==='' ? '' : '<figure class="'.seoEditorialEscape($class).'"><img src="'.seoEditorialEscape($image).'" alt="'.seoEditorialEscape($title).'" decoding="async" loading="eager"></figure>';
}

function seoEditorialCss(): string {
    return <<<'CSS'
/* Scoped article presentation. Customer headers, footers and page-wide tokens are untouched. */
.ezar-seo-page{margin:0;background:#f5f8fc;color:#173455;font:17px/1.8 "Segoe UI",Arial,sans-serif}
.ezar-seo-page,.ezar-seo-page :where(*){box-sizing:border-box}
.ezar-seo-page .ezar-seo-site-header,.ezar-seo-page .ezar-seo-main,.ezar-seo-page .ezar-seo-site-footer{width:min(1120px,calc(100% - 48px));margin-inline:auto}
.ezar-seo-page .ezar-seo-site-header{display:flex;align-items:center;justify-content:space-between;gap:24px;padding:26px 0;border-bottom:1px solid #dce5ef}
.ezar-seo-page .ezar-seo-site-header a{text-decoration:none;color:#173455}
.ezar-seo-page .ezar-seo-nav{display:flex;gap:22px;flex-wrap:wrap;font-size:.88rem}
.ezar-seo-page .ezar-seo-main{padding-block:42px 16px}
.ezar-seo-page .ezar-seo-site-footer{padding-block:24px 32px;margin-top:48px;border-top:1px solid #dce5ef;color:#526881;font-size:.85rem}
.ezar-seo-editorial,.ezar-seo-editorial :where(*){box-sizing:border-box}
.ezar-seo-editorial{--ezar-ink:#173455;--ezar-muted:#536a84;--ezar-line:#dce5ef;--ezar-accent:#2459bd;color:var(--ezar-ink);min-width:0}
.ezar-seo-editorial :where(a){color:var(--ezar-accent);text-underline-offset:.2em}
.ezar-seo-editorial :where(a,button):focus-visible{outline:3px solid #2459bd;outline-offset:4px}
.ezar-seo-editorial .ezar-seo-title{width:min(900px,100%);margin:0 auto 32px}
.ezar-seo-editorial .ezar-seo-title h1{font-size:clamp(2rem,3.5vw,3.15rem);line-height:1.16;font-weight:700;letter-spacing:-.035em;max-width:30ch;margin:0 0 22px;overflow-wrap:anywhere;text-wrap:pretty}
.ezar-seo-editorial .ezar-seo-lead{font-size:clamp(1.05rem,1.5vw,1.2rem);line-height:1.75;color:var(--ezar-muted);max-width:70ch;margin:0}
.ezar-seo-editorial .ezar-seo-article{width:min(900px,100%);margin-inline:auto;background:#fff;border:1px solid var(--ezar-line);border-radius:12px;padding:clamp(24px,4.5vw,52px);min-width:0}
.ezar-seo-editorial .ezar-seo-cover{display:block;width:fit-content;max-width:100%;margin:0 auto 32px;overflow:hidden;border-radius:10px;background:#f0f5fa}
.ezar-seo-editorial .ezar-seo-cover img{display:block;width:auto;max-width:100%;height:auto;max-height:420px;object-fit:contain;margin-inline:auto}
.ezar-seo-editorial .ezar-seo-prose{max-width:72ch;width:100%;min-width:0;margin-inline:auto;font-size:1.0625rem;line-height:1.85;overflow-wrap:anywhere;word-break:normal;text-align:left}
.ezar-seo-editorial .ezar-seo-prose :where(p){margin:0 0 1.35em;line-height:inherit;font-size:inherit}
.ezar-seo-editorial .ezar-seo-prose :where(h2,h3,h4){font-family:inherit;font-weight:700;line-height:1.35;letter-spacing:-.018em;margin:1.8em 0 .7em;max-width:100%;scroll-margin-top:110px;text-wrap:pretty}
.ezar-seo-editorial .ezar-seo-prose h2{font-size:clamp(1.4rem,2vw,1.8rem)}
.ezar-seo-editorial .ezar-seo-prose h3{font-size:clamp(1.18rem,1.55vw,1.4rem)}
.ezar-seo-editorial .ezar-seo-prose h4{font-size:1.1rem}
.ezar-seo-editorial .ezar-seo-prose :where(ul,ol){display:block;margin:0 0 1.45em;padding-left:1.45em;line-height:inherit}
.ezar-seo-editorial .ezar-seo-prose ul{list-style:disc}.ezar-seo-editorial .ezar-seo-prose ol{list-style:decimal}
.ezar-seo-editorial .ezar-seo-prose :where(li){display:list-item;margin:.45em 0;padding-left:.15em;font-size:inherit;line-height:inherit}
.ezar-seo-editorial .ezar-seo-prose :where(img){display:block;max-width:100%;max-height:480px;width:auto;height:auto;object-fit:contain;margin:24px auto}
.ezar-seo-editorial .ezar-seo-prose :where(figure){max-width:100%;margin:28px 0}
.ezar-seo-editorial .ezar-seo-prose :where(figcaption){color:var(--ezar-muted);font-size:.86rem;line-height:1.6;margin-top:10px}
.ezar-seo-editorial .ezar-seo-prose :where(table){display:block;width:max-content;min-width:0;max-width:100%;overflow-x:auto;border-collapse:collapse;margin:24px 0;overscroll-behavior-inline:contain}
.ezar-seo-editorial .ezar-seo-prose :where(th,td){border:1px solid var(--ezar-line);padding:10px 14px;vertical-align:top;min-width:120px;line-height:1.65;text-align:left}
.ezar-seo-editorial .ezar-seo-prose :where(th){background:#eef4fa;font-weight:700}
.ezar-seo-editorial .ezar-seo-prose :where(pre){max-width:100%;overflow:auto;white-space:pre;margin:24px 0;padding:18px;background:#eef4fa;border-radius:8px;font-size:.9em}
.ezar-seo-editorial .ezar-seo-prose :where(blockquote){border-left:3px solid #7294bf;margin:28px 0;padding:4px 0 4px 22px;color:var(--ezar-muted)}
.ezar-seo-editorial .ezar-seo-back{width:min(900px,100%);margin:28px auto}
.ezar-seo-editorial .ezar-seo-notice{font-size:.9rem;border-left:3px solid var(--ezar-accent);padding-left:16px;margin-bottom:26px;color:var(--ezar-muted)}
.ezar-seo-editorial .ezar-seo-list{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:26px;width:100%}
.ezar-seo-editorial .ezar-seo-entry,.ezar-seo-editorial .ezar-seo-card{min-width:0;padding:28px;border:1px solid var(--ezar-line);border-radius:12px;background:#fff;color:var(--ezar-ink)}
.ezar-seo-editorial .ezar-seo-entry h2,.ezar-seo-editorial .ezar-seo-card h2{font-size:clamp(1.2rem,1.8vw,1.5rem);line-height:1.35;letter-spacing:-.02em;margin:10px 0 14px;text-wrap:pretty;overflow-wrap:anywhere}
.ezar-seo-editorial .ezar-seo-entry h2 a,.ezar-seo-editorial .ezar-seo-card h2 a{color:inherit;text-decoration:none}
.ezar-seo-editorial .ezar-seo-entry p,.ezar-seo-editorial .ezar-seo-card p{font-size:1rem;line-height:1.75;margin:0;color:var(--ezar-muted)}
.ezar-seo-editorial .ezar-seo-kind,.ezar-seo-editorial .ezar-seo-card-meta{display:flex;gap:16px;flex-wrap:wrap;color:var(--ezar-muted);font-size:.82rem;line-height:1.6}
.ezar-seo-editorial .ezar-seo-card-cover{display:block;margin:0 0 22px;overflow:hidden;border-radius:8px;background:#eef4fa;max-width:100%}
.ezar-seo-editorial .ezar-seo-card-cover img{display:block;width:100%;height:220px;max-height:240px;object-fit:contain}
.ezar-seo-editorial .ezar-seo-card-link{display:inline-block;margin-top:22px;font-size:.9rem;font-weight:600}
.ezar-seo-native{background:#fff}
.ezar-seo-editorial.ezar-seo-native>.pg-head.ezar-seo-title{width:100%;max-width:none;margin:0;padding:142px 24px 34px;background:linear-gradient(135deg,#0c2138,#102e4b);border-bottom:1px solid #284360;color:#f4f8ff}
.ezar-seo-editorial.ezar-seo-native>.pg-head.ezar-seo-title h1{color:#fff}
.ezar-seo-editorial.ezar-seo-native>.pg-head.ezar-seo-title .ezar-seo-lead{color:#d8e5f3}
.ezar-seo-native>.pg-head.ezar-seo-title>.container{width:min(900px,100%);margin:auto}
.ezar-seo-editorial.ezar-seo-native .ezar-seo-title .blog-back,.ezar-seo-editorial.ezar-seo-native .ezar-seo-title .blog-cat,.ezar-seo-editorial.ezar-seo-native .ezar-seo-title .blog-meta{color:#cbdcf0}
.ezar-seo-native .ezar-seo-title .blog-back{display:inline-flex;margin-bottom:22px}
.ezar-seo-native .ezar-seo-title .blog-cat{margin-left:16px}
.ezar-seo-native .ezar-seo-title .blog-meta{font-size:.85rem;margin:18px 0 0}
.ezar-seo-native .ezar-seo-article-body{padding:36px 24px 56px}
.ezar-seo-native .ezar-seo-article-body>.ezar-seo-prose{width:min(72ch,100%);max-width:72ch}
.ezar-seo-native>.ezar-seo-cover{margin:32px auto 0;max-width:min(900px,calc(100% - 48px))}
.ezar-seo-native .ezar-seo-prose .pg-text{max-width:100%;font-size:inherit;line-height:inherit}
.ezar-seo-editorial.ezar-seo-native .article-header{padding:28px 0 0;background:#f4f7fb;color:#173455}
.ezar-seo-editorial.ezar-seo-native .article-header__inner{max-width:1120px;padding-block:0}
.ezar-seo-editorial.ezar-seo-native .article-header .breadcrumbs{margin:0 0 18px;font-size:.82rem;line-height:1.5}
.ezar-seo-editorial.ezar-seo-native .article-header__grid{display:grid;grid-template-columns:minmax(0,1.3fr) minmax(0,.85fr);gap:40px;align-items:center;min-height:0;padding:0 0 30px}
.ezar-seo-editorial.ezar-seo-native .article-header__copy{max-width:76ch;min-width:0;margin:0}
.ezar-seo-editorial.ezar-seo-native .article-header__meta{gap:14px;flex-wrap:wrap;margin:0 0 12px;font-size:.78rem;line-height:1.5}
.ezar-seo-editorial.ezar-seo-native .article-header h1{font-size:clamp(2rem,3vw,2.7rem);line-height:1.16;letter-spacing:-.035em;max-width:30ch;min-width:0;overflow-wrap:anywhere;margin:0 0 18px;color:#173455}
.ezar-seo-editorial.ezar-seo-native .article-header__excerpt{font-size:1.0625rem;line-height:1.65;max-width:70ch;margin:0;color:#536a84}
.ezar-seo-editorial.ezar-seo-native .article-byline{margin-top:20px;gap:12px}
.ezar-seo-editorial.ezar-seo-native .article-header__visual.ezar-seo-cover{width:fit-content;max-width:100%;height:auto;aspect-ratio:auto;min-height:0;margin:0 auto;padding:0;border-radius:10px}
.ezar-seo-editorial.ezar-seo-native .article-header__visual.ezar-seo-cover img{position:static;display:block;width:auto;max-width:100%;height:auto;max-height:340px;object-fit:contain}
.ezar-seo-editorial.ezar-seo-native .article-layout{max-width:1120px;grid-template-columns:180px minmax(0,72ch);justify-content:center;gap:36px;padding-block:32px 64px}

.ezar-seo-editorial.ezar-seo-native .article-header__copy:only-child{grid-column:1/-1;margin-inline:auto}
.ezar-seo-editorial.ezar-seo-native .article-header__visual.ezar-seo-cover picture{display:block;max-width:100%}
.ezar-seo-editorial.ezar-seo-native .article-aside{min-width:0;font-size:.85rem}
.ezar-seo-index .post-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:26px}
.ezar-seo-index .ezar-seo-card.post-card--featured{grid-column:auto;display:block}
.ezar-seo-index .ezar-seo-card .post-card__media{position:static;display:block;max-width:100%;height:auto;min-height:0;aspect-ratio:auto;margin:0 0 22px;border-radius:8px;background:#eef4fa;overflow:hidden}
.ezar-seo-index .ezar-seo-card .post-card__media img{position:static;width:100%;height:220px;max-height:240px;object-fit:contain}
.ezar-seo-index .ezar-seo-card picture{display:block;max-width:100%}
@media(max-width:900px){.ezar-seo-index .post-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:600px){.ezar-seo-page .ezar-seo-site-header,.ezar-seo-page .ezar-seo-main,.ezar-seo-page .ezar-seo-site-footer{width:calc(100% - 32px)}.ezar-seo-page .ezar-seo-site-header{align-items:flex-start;flex-direction:column;gap:12px}.ezar-seo-page .ezar-seo-main{padding-top:30px}.ezar-seo-editorial .ezar-seo-article{padding:22px 18px;border-radius:10px}.ezar-seo-editorial .ezar-seo-title{margin-bottom:26px}.ezar-seo-editorial .ezar-seo-cover img{max-height:280px}.ezar-seo-editorial .ezar-seo-prose{font-size:1rem;line-height:1.85}.ezar-seo-editorial .ezar-seo-list,.ezar-seo-index .post-grid{grid-template-columns:minmax(0,1fr)}.ezar-seo-editorial .ezar-seo-entry,.ezar-seo-editorial .ezar-seo-card{padding:22px}.ezar-seo-editorial.ezar-seo-native>.pg-head.ezar-seo-title{padding:122px 20px 30px}.ezar-seo-native .ezar-seo-article-body{padding:28px 20px 40px}.ezar-seo-native>.ezar-seo-cover{max-width:calc(100% - 40px)}}
@media(max-width:900px){.ezar-seo-editorial.ezar-seo-native .article-header__grid{grid-template-columns:minmax(0,1fr);gap:20px}.ezar-seo-editorial.ezar-seo-native .article-header__visual.ezar-seo-cover img{max-height:210px}.ezar-seo-editorial.ezar-seo-native .article-layout{grid-template-columns:minmax(0,72ch);gap:22px}.ezar-seo-editorial.ezar-seo-native .article-aside{order:2}}
@media(max-width:600px){.ezar-seo-editorial.ezar-seo-native .article-header{padding-top:18px}.ezar-seo-editorial.ezar-seo-native .article-header .breadcrumbs{margin-bottom:16px}.ezar-seo-editorial.ezar-seo-native .article-header .breadcrumbs li:last-child{display:none}.ezar-seo-editorial.ezar-seo-native .article-header__grid{gap:16px;padding-bottom:24px}.ezar-seo-editorial.ezar-seo-native .article-header h1{font-size:1.875rem;margin-bottom:16px}.ezar-seo-editorial.ezar-seo-native .article-header__excerpt{font-size:1rem;line-height:1.65}.ezar-seo-editorial.ezar-seo-native .article-byline{margin-top:14px}.ezar-seo-editorial.ezar-seo-native .article-byline__avatar{width:36px;height:36px}.ezar-seo-editorial.ezar-seo-native .article-header__visual.ezar-seo-cover img{max-height:160px}.ezar-seo-editorial.ezar-seo-native .article-layout{padding-block:24px 44px}}
@media(max-width:360px){.ezar-seo-editorial.ezar-seo-native .article-header{padding-top:16px}.ezar-seo-editorial.ezar-seo-native .article-header .breadcrumbs{margin-bottom:12px}.ezar-seo-editorial.ezar-seo-native .article-header h1{font-size:1.75rem;margin-bottom:14px}.ezar-seo-editorial.ezar-seo-native .article-header__grid{gap:16px;padding-bottom:20px}.ezar-seo-editorial.ezar-seo-native .article-header__visual.ezar-seo-cover img{max-height:120px}.ezar-seo-editorial.ezar-seo-native .article-layout{padding-top:24px}}
@media(prefers-reduced-motion:reduce){.ezar-seo-editorial :where(*){scroll-behavior:auto}}

CSS;
}


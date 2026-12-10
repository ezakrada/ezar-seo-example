<?php
/** Escaped page chrome and DOM-sanitized content, using the existing site's own origin. */
declare(strict_types=1);
require_once __DIR__.'/performance-tracking.php';
require_once __DIR__.'/editorial.php';

function seoEscape(string $value): string { return htmlspecialchars($value,ENT_QUOTES|ENT_SUBSTITUTE,'UTF-8'); }
function seoPublicBase(array $config): string { return $config['publicUrlBase'] ?: $config['siteUrl'].$config['urlPrefix']; }
function seoPublicUrl(array $config,?array $item=null): string { return seoPublicBase($config).($item ? '/'.$item['type'].'/'.$item['slug'] : '/'); }
function seoPagePlain(mixed $value): string { return trim(preg_replace('/\s+/u',' ',strip_tags((string)$value)) ?? ''); }
function seoPageStyle(): string { return seoEditorialCss(); }
function seoPageShell(array $config,string $title,string $description,string $url,string $body,bool $noindex=false,string $id='',string $structured=''): string {
    $name = $config['siteName'] ?: (parse_url($config['siteUrl'],PHP_URL_HOST) ?: 'Web sitesi');
    return '<!doctype html><html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>'.seoEscape($title).'</title><meta name="description" content="'.seoEscape($description).'"><meta name="robots" content="'.($noindex ? 'noindex, nofollow' : 'index, follow').'"><link rel="canonical" href="'.seoEscape($url).'">'.($id!=='' ? '<meta name="ezar-seo-content-id" content="'.seoEscape($id).'">' : '').'<style>'.seoPageStyle().'</style>'.$structured.'</head><body class="ezar-seo-page"><header class="ezar-seo-site-header"><a href="'.seoEscape($config['siteUrl']).'"><strong>'.seoEscape($name).'</strong></a><nav class="ezar-seo-nav" aria-label="Gezinme"><a href="'.seoEscape($config['siteUrl']).'">Ana sayfa</a><a href="'.seoEscape(seoPublicUrl($config)).'">İçerik merkezi</a></nav></header><main class="ezar-seo-main">'.$body.'</main><footer class="ezar-seo-site-footer">'.seoEscape($name).' · <a href="'.seoEscape($config['siteUrl']).'">Web sitesine dön</a></footer></body></html>';
}
function seoRenderArticle(array $config,array $item): string {
    $title = seoPagePlain($item['title']);
    $description = seoPagePlain($item['meta']['description'] ?: ($item['excerpt'] ?: $title));
    $url = seoPublicUrl($config,$item);
    $cover = seoEditorialCoverUrl($item['coverImage'] ?? null);
    $noindex = ($item['noindex'] ?? false)===true;
    $article = ['@context'=>'https://schema.org','@type'=>$item['type']==='blog' ? 'BlogPosting' : 'Article','headline'=>$title,'url'=>$url,'mainEntityOfPage'=>$url];
    if (is_string($item['publishedAt'] ?? null) && strtotime($item['publishedAt'])!==false) $article['datePublished']=date(DATE_ATOM,strtotime($item['publishedAt']));
    if ($cover!=='') $article['image']=[$cover];
    $structured = $noindex ? '' : '<script type="application/ld+json">'.json_encode($article,JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES|JSON_HEX_TAG|JSON_HEX_AMP|JSON_HEX_APOS|JSON_HEX_QUOT|JSON_THROW_ON_ERROR).'</script>';
    $body = '<article class="ezar-seo-editorial" data-ezar-seo-id="'.seoEscape($item['id']).'"><header class="ezar-seo-title"><h1>'.seoEscape($title).'</h1>'.(!empty($item['excerpt']) ? '<p class="ezar-seo-lead">'.seoEscape(seoPagePlain($item['excerpt'])).'</p>' : '').'</header><div class="ezar-seo-article">'.($noindex ? '<p class="ezar-seo-notice">Bu sayfa teknik yayın doğrulaması için hazırlanmıştır.</p>' : '').seoEditorialCoverFigure($cover,$title).'<div class="ezar-seo-prose">'.seoSanitizeHtml($item['html']).'</div></div><p class="ezar-seo-back"><a href="'.seoEscape(seoPublicUrl($config)).'">Tüm içerikleri incele</a></p></article>';
    return seoPageShell($config,seoPagePlain($item['meta']['title'] ?: $title),$description,$url,$body,$noindex,$item['id'],$structured.seoTrackingScript($config,$item,$url));
}
function seoRenderHub(array $config,array $items): string {
    $labels = ['blog'=>'Yazılar','city'=>'Şehir rehberleri','page'=>'Rehberler']; $rows='';
    foreach ($items as $item) {
        if (($item['status'] ?? '')!=='published' || ($item['noindex'] ?? false)) continue;
        $rows .= '<article class="ezar-seo-entry"><span class="ezar-seo-kind">'.seoEscape($labels[$item['type']] ?? 'Rehber').'</span><div><h2><a href="'.seoEscape(seoPublicUrl($config,$item)).'">'.seoEscape(seoPagePlain($item['title'])).'</a></h2>'.(!empty($item['excerpt']) ? '<p>'.seoEscape(seoPagePlain($item['excerpt'])).'</p>' : '').'</div></article>';
    }
    return seoPageShell($config,'İçerik merkezi','Yayınlanan yazılar, şehir rehberleri ve teknik bilgiler.',seoPublicUrl($config),'<div class="ezar-seo-editorial"><header class="ezar-seo-title"><h1>İçerik merkezi</h1></header><section class="ezar-seo-list" aria-label="Yayınlanan içerikler">'.($rows ?: '<p>Henüz yayınlanmış içerik bulunmuyor.</p>').'</section></div>');
}
function seoRenderSitemap(array $config,array $items): string {
    $urls=[seoPublicUrl($config)];
    foreach ($items as $item) if (($item['status'] ?? '')==='published' && !($item['noindex'] ?? false)) $urls[]=seoPublicUrl($config,$item);
    return '<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'.implode('',array_map(fn(string $url):string=>'<url><loc>'.seoEscape($url).'</loc></url>',array_unique($urls))).'</urlset>';
}

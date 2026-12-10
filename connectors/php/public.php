<?php
/** Read-only public router. Route identity comes from the URL, never a disk path. */
declare(strict_types=1);
define('SEO_CONNECTOR_LIBRARY',true);
require __DIR__.'/connector.php';
require __DIR__.'/public-renderer.php';
header('X-Content-Type-Options: nosniff');
header('Cache-Control: no-store');
header("Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; img-src https:; base-uri 'none'; frame-ancestors 'none'");
try {
    if (!in_array($_SERVER['REQUEST_METHOD'] ?? '',['GET','HEAD'],true)) { http_response_code(405); header('Allow: GET, HEAD'); exit; }
    if (!seoSafeUrl($seoConfig['siteUrl'],false) || !seoSameOrigin($seoConfig['siteUrl'],seoPublicBase($seoConfig))) throw new RuntimeException('Public configuration is not ready.');
    seoPrepareStorage($seoConfig['storage']);
    $pathname = parse_url($_SERVER['REQUEST_URI'] ?? '',PHP_URL_PATH) ?: '/';
    $base = rtrim(parse_url(seoPublicBase($seoConfig),PHP_URL_PATH) ?: '', '/');
    if ($pathname!==$base && !str_starts_with($pathname,$base.'/')) { http_response_code(404); echo 'İçerik bulunamadı.'; exit; }
    $route = trim(substr($pathname,strlen($base)),'/');
    $items = seoListItems($seoConfig['storage']);
    if ($route==='sitemap.xml') { header('Content-Type: application/xml; charset=utf-8'); $html=seoRenderSitemap($seoConfig,$items); }
    elseif ($route==='') { header('Content-Type: text/html; charset=utf-8'); $html=seoRenderHub($seoConfig,$items); }
    elseif (preg_match('~^(blog|city|page)/([a-z0-9]+(?:-[a-z0-9]+)*)$~D',$route,$parts) && ($item=seoFindPublishedItem($seoConfig['storage'],$parts[1],$parts[2]))!==null) { header('Content-Type: text/html; charset=utf-8'); $html=seoRenderArticle($seoConfig,$item); header("Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; img-src https:; base-uri 'none'; frame-ancestors 'none'".seoTrackingCsp($seoConfig,$item,seoPublicUrl($seoConfig,$item))); }
    else { http_response_code(404); echo 'İçerik bulunamadı.'; exit; }
    if (($_SERVER['REQUEST_METHOD'] ?? '')!=='HEAD') echo $html;
} catch (Throwable $error) {
    http_response_code(503); header('Content-Type: text/plain; charset=utf-8'); echo 'İçerik şu anda görüntülenemiyor.';
}

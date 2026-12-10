<?php
/** Integrate this route into your site's existing layout; do not replace its homepage. */
declare(strict_types=1);
define('SEO_CONNECTOR_LIBRARY', true);
require __DIR__.'/connector.php';
require_once __DIR__.'/public-renderer.php';

// Rewrite /icerik/{blog|city|page}/{slug} here, preserving the query values.
$item=seoFindPublishedItem($seoConfig['storage'],(string)($_GET['type']??''),(string)($_GET['slug']??''));
if ($item===null) {
    http_response_code(404);
    echo 'İçerik bulunamadı.';
    exit;
}
header('Content-Type: text/html; charset=utf-8');
echo seoRenderArticle($seoConfig,$item);

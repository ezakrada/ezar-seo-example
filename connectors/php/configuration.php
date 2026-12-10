<?php
/** Private configuration loader; no configuration is ever accepted from HTTP input. */
declare(strict_types=1);

function seoLoadConfiguration(): array {
    $values = [];
    $documentRoot = (string)($_SERVER['DOCUMENT_ROOT'] ?? '');
    $root = $documentRoot !== '' ? realpath($documentRoot) : false;
    $file = getenv('SEO_CONNECTOR_CONFIG') ?: ($root ? dirname($root) . '/.ezar-seo-config.php' : '');
    if ($file !== '' && is_file($file)) {
        $resolved = realpath($file);
        if ($resolved === false || ($root && ($resolved === $root || str_starts_with($resolved, $root . DIRECTORY_SEPARATOR)))) {
            throw new RuntimeException('Configuration must be outside the public document root.');
        }
        $loaded = require $resolved;
        if (!is_array($loaded)) throw new RuntimeException('Private configuration must return an array.');
        $values = $loaded;
    }
    $config = ['secret'=>'','storage'=>'','siteUrl'=>'','publicUrlBase'=>'','siteName'=>'','trackingSiteId'=>'','trackingKey'=>'','trackingBaseUrl'=>'','urlPrefix'=>'/icerik','maxBodyBytes'=>1048576,'clockSkewSeconds'=>300];
    foreach (['secret'=>'SEO_CONNECTOR_SECRET','storage'=>'SEO_CONNECTOR_STORAGE','siteUrl'=>'SEO_SITE_URL','publicUrlBase'=>'SEO_PUBLIC_URL_BASE','siteName'=>'SEO_SITE_NAME','trackingSiteId'=>'SEO_TRACKING_SITE_ID','trackingKey'=>'SEO_TRACKING_KEY','trackingBaseUrl'=>'SEO_TRACKING_BASE_URL'] as $key=>$env) {
        $config[$key] = getenv($env) !== false ? (string)getenv($env) : (string)($values[$key] ?? $config[$key]);
    }
    $config['siteUrl'] = rtrim($config['siteUrl'], '/');
    $config['publicUrlBase'] = rtrim($config['publicUrlBase'], '/');
    return $config;
}

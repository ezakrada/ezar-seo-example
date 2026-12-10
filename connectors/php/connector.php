<?php
/**
 * EZAR.TR SEO Connector 2.0 — PHP 8.1+ / managed public pages, no database access.
 * Configure the private PHP file outside public_html, or environment variables.
 * Storage MUST be outside the public web root; the secret is never sent to clients.
 */
declare(strict_types=1);

require_once __DIR__ . '/configuration.php';
try { $seoConfig = seoLoadConfiguration(); }
catch (Throwable $error) {
    http_response_code(503);
    header('Content-Type: application/json; charset=utf-8');
    echo '{"ok":false,"error":{"code":"not_configured","message":"Private configuration could not be loaded."}}';
    exit;
}

// A site integration may include this file for its read/render functions.
// Define SEO_CONNECTOR_LIBRARY=true before requiring it to disable HTTP handling.
if (!defined('SEO_CONNECTOR_LIBRARY') || SEO_CONNECTOR_LIBRARY !== true) {
    seoConnectorMain($seoConfig);
}

function seoRespond(int $status, array $payload): never {
    http_response_code($status);
    header('Content-Type: application/json; charset=utf-8');
    header('Cache-Control: no-store');
    header('X-Content-Type-Options: nosniff');
    echo json_encode($payload, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_THROW_ON_ERROR);
    exit;
}

function seoFailure(int $status, string $code, string $message): never {
    seoRespond($status, ['ok' => false, 'error' => ['code' => $code, 'message' => $message]]);
}

function seoConnectorMain(array $config): never {
    if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') {
        header('Allow: POST');
        seoFailure(405, 'method_not_allowed', 'Use POST.');
    }
    if (strlen($config['secret']) < 32 || $config['storage'] === '' || !seoSafeUrl($config['siteUrl'], false)
        || ($config['publicUrlBase'] !== '' && (!seoSafeUrl($config['publicUrlBase'], false) || !seoSameOrigin($config['siteUrl'],$config['publicUrlBase'])))
        || parse_url($config['siteUrl'],PHP_URL_QUERY) || parse_url($config['siteUrl'],PHP_URL_FRAGMENT)
        || parse_url($config['publicUrlBase'],PHP_URL_QUERY) || parse_url($config['publicUrlBase'],PHP_URL_FRAGMENT)) {
        seoFailure(503, 'not_configured', 'Connector configuration is incomplete.');
    }
    $action = $_GET['action'] ?? '';
    if (!in_array($action, ['status', 'inventory', 'publish'], true)) {
        seoFailure(404, 'unknown_action', 'Unknown connector action.');
    }
    $raw = file_get_contents('php://input', false, null, 0, $config['maxBodyBytes'] + 1);
    if ($raw === false || strlen($raw) > $config['maxBodyBytes']) {
        seoFailure(413, 'body_too_large', 'Maximum request size is 1 MiB.');
    }
    $timestamp = $_SERVER['HTTP_X_SEO_TIMESTAMP'] ?? '';
    $nonce = $_SERVER['HTTP_X_SEO_NONCE'] ?? '';
    $signature = $_SERVER['HTTP_X_SEO_SIGNATURE'] ?? '';
    if (!preg_match('/^[0-9]{10}$/D', $timestamp) || abs(time() - (int)$timestamp) > $config['clockSkewSeconds']
        || !preg_match('/^[A-Za-z0-9_-]{16,128}$/D', $nonce) || !preg_match('/^[a-f0-9]{64}$/D', $signature)) {
        seoFailure(401, 'invalid_signature', 'Authentication failed.');
    }
    $expected = hash_hmac('sha256', $timestamp . "\n" . $nonce . "\n" . $raw, $config['secret']);
    if (!hash_equals($expected, $signature)) {
        seoFailure(401, 'invalid_signature', 'Authentication failed.');
    }
    try {
        $body = json_decode($raw, true, 32, JSON_THROW_ON_ERROR);
        if (!is_array($body) || !str_starts_with(ltrim($raw), '{')) {
            seoFailure(400, 'invalid_json', 'A JSON object is required.');
        }
        seoPrepareStorage($config['storage']);
        $lock = fopen($config['storage'] . '/.lock', 'c');
        if ($lock === false || !flock($lock, LOCK_EX)) {
            throw new RuntimeException('Could not lock storage.');
        }
        // Keep the lock through the write: concurrent requests cannot reuse nonces or keys.
        $statePath = $config['storage'] . '/state.json';
        $state = is_file($statePath) ? seoReadJson($statePath) : ['nonces' => [], 'keys' => []];
        foreach ($state['nonces'] as $key => $expiresAt) {
            if ($expiresAt < time()) unset($state['nonces'][$key]);
        }
        $nonceHash = hash('sha256', $nonce);
        if (isset($state['nonces'][$nonceHash])) {
            seoFailure(409, 'replayed_request', 'Nonce has already been used.');
        }
        $state['nonces'][$nonceHash] = time() + 2 * $config['clockSkewSeconds'];
        seoWriteJson($statePath, $state);

        if ($action === 'status') {
            $base = ($config['publicUrlBase'] ?: $config['siteUrl'] . $config['urlPrefix']);
            seoRespond(200, ['ok' => true, 'version' => '2.0.0', 'contractVersion'=>'2.0', 'site' => ['url' => $config['siteUrl']],
                'runtime' => 'php', 'capabilities' => ['inventory' => true, 'publish' => true,
                    'htmlSanitization' => class_exists('DOMDocument'), 'nativeCmsWrites' => false,
                    'managedPages'=>class_exists('DOMDocument'),'publicDetail'=>class_exists('DOMDocument'),'publicHub'=>true,'sitemap'=>true,'noindex'=>true,'inventoryPagination'=>true],
                'publicUrlBase' => $base,'publicRoutes'=>['baseUrl'=>$base,'hubUrl'=>$base.'/','sitemapUrl'=>$base.'/sitemap.xml'],
                'publicLive' => false, 'requiresVerification' => true, 'serverTime' => gmdate('c')]);
        }
        if ($action === 'inventory') {
            $items = seoListItems($config['storage'], false);
            $catalog = is_file($config['storage'] . '/catalog.json') ? seoReadJson($config['storage'] . '/catalog.json') : [];
            seoRespond(200, seoInventoryPage($config,$body,$items,$catalog));
        }
        $idempotencyKey = $_SERVER['HTTP_X_SEO_IDEMPOTENCY_KEY'] ?? '';
        if (!preg_match('/^[A-Za-z0-9_-]{16,128}$/D', $idempotencyKey)) {
            seoFailure(400, 'invalid_idempotency_key', 'Publish requires X-SEO-Idempotency-Key (16–128 URL-safe characters).');
        }
        if (isset($body['idempotencyKey']) && $body['idempotencyKey'] !== $idempotencyKey) {
            seoFailure(400, 'idempotency_mismatch', 'Body and header idempotency keys differ.');
        }
        $bodyHash = hash('sha256', $raw);
        $keyHash = hash('sha256', $idempotencyKey);
        if (isset($state['keys'][$keyHash])) {
            if (!hash_equals($state['keys'][$keyHash]['bodyHash'], $bodyHash)) {
                seoFailure(409, 'idempotency_conflict', 'This key belongs to a different request.');
            }
            seoRespond(200, ['ok' => true, 'item' => $state['keys'][$keyHash]['item'], 'duplicate' => true, 'publicLive' => false, 'requiresVerification' => true]);
        }
        $item = seoValidateItem($body, $config);
        $itemPath = $config['storage'] . '/' . $item['type'] . '/' . $item['slug'] . '.json';
        // Recover safely if the process stopped between content and idempotency state writes.
        if (is_file($itemPath)) {
            $existing = seoReadJson($itemPath);
            if (($existing['_idempotencyKeyHash'] ?? '') === $keyHash && ($existing['_requestHash'] ?? '') === $bodyHash) {
                $item = $existing;
            } else {
                seoFailure(409, 'slug_exists', 'This slug already exists. Use a new slug; existing pages are never overwritten.');
            }
        } else {
            $item['_idempotencyKeyHash'] = $keyHash;
            $item['_requestHash'] = $bodyHash;
            seoWriteJson($itemPath, $item);
        }
        $publicItem = seoPublicItem($item, true);
        $state['keys'][$keyHash] = ['bodyHash' => $bodyHash, 'item' => $publicItem];
        seoWriteJson($statePath, $state);
        seoRespond(201, ['ok' => true, 'item' => $publicItem, 'duplicate' => false, 'publicLive' => false, 'requiresVerification' => true]);
    } catch (JsonException $e) {
        seoFailure(400, 'invalid_json', 'Malformed JSON.');
    } catch (InvalidArgumentException $e) {
        seoFailure(422, 'invalid_content', $e->getMessage());
    } catch (Throwable $e) {
        error_log('EZAR.TR SEO connector: ' . $e->getMessage());
        seoFailure(500, 'storage_error', 'The connector could not finish this request.');
    }
}

function seoPrepareStorage(string $storage): void {
    if ($storage === '' || !preg_match('~^(?:/|[A-Za-z]:[\\\\/])~', $storage)) {
        throw new RuntimeException('Storage must be an absolute path.');
    }
    if (!is_dir($storage) && !mkdir($storage, 0700, true) && !is_dir($storage)) {
        throw new RuntimeException('Could not create private storage.');
    }
    $resolved = realpath($storage);
    $docroot = realpath($_SERVER['DOCUMENT_ROOT'] ?? '');
    if ($resolved === false || ($docroot && ($resolved === $docroot || str_starts_with($resolved . '/', $docroot . '/')))) {
        throw new RuntimeException('Storage must be outside the public document root.');
    }
    foreach (['blog', 'city', 'page'] as $type) {
        $dir = $storage . '/' . $type;
        if (!is_dir($dir) && !mkdir($dir, 0700) && !is_dir($dir)) throw new RuntimeException('Storage directory failed.');
    }
}

function seoReadJson(string $path): array {
    $data = file_get_contents($path);
    if ($data === false) throw new RuntimeException('Could not read storage.');
    $decoded = json_decode($data, true, 64, JSON_THROW_ON_ERROR);
    if (!is_array($decoded)) throw new RuntimeException('Invalid storage data.');
    return $decoded;
}

function seoWriteJson(string $path, array $data): void {
    $temp = tempnam(dirname($path), '.seo-tmp-');
    if ($temp === false) throw new RuntimeException('Could not create temporary file.');
    try {
        chmod($temp, 0600);
        $bytes = json_encode($data, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_THROW_ON_ERROR);
        if (file_put_contents($temp, $bytes, LOCK_EX) !== strlen($bytes) || !rename($temp, $path)) {
            throw new RuntimeException('Atomic write failed.');
        }
    } finally {
        if (is_file($temp)) unlink($temp);
    }
}

function seoValidateItem(array $body, array $config): array {
    $type = $body['type'] ?? '';
    $slug = $body['slug'] ?? '';
    if (!is_string($type) || !in_array($type, ['blog', 'city', 'page'], true)) throw new InvalidArgumentException('Unsupported content type.');
    if (!is_string($slug) || !preg_match('/^[a-z0-9]+(?:-[a-z0-9]+)*$/D', $slug) || strlen($slug) > 160) throw new InvalidArgumentException('Slug must contain lowercase ASCII letters, digits, and single hyphens.');
    $title = seoText($body['title'] ?? '', 240, true);
    $excerpt = seoText($body['excerpt'] ?? '', 1000);
    $html = $body['html'] ?? '';
    if (!is_string($html) || strlen($html) > 800000) throw new InvalidArgumentException('HTML must be a string under 800 kB.');
    $status = $body['status'] ?? 'draft';
    if (!in_array($status, ['draft', 'published'], true)) throw new InvalidArgumentException('Status must be draft or published.');
    $meta = $body['meta'] ?? [];
    if (!is_array($meta)) throw new InvalidArgumentException('Meta must be an object.');
    $requestedCanonical = $meta['canonical'] ?? '';
    if (!is_string($requestedCanonical) || ($requestedCanonical !== '' && !seoSafeUrl($requestedCanonical, false))) throw new InvalidArgumentException('Canonical must be an HTTPS URL.');
    $cover = $body['coverImage'] ?? null;
    if (is_string($cover) && trim($cover)==='') $cover=null;
    if ($cover !== null && (!is_string($cover) || !seoSafeUrl($cover, false))) throw new InvalidArgumentException('Cover image must be an HTTPS URL.');
    $now = gmdate('c');
    if (array_key_exists('noindex',$body) && !is_bool($body['noindex'])) throw new InvalidArgumentException('noindex must be boolean.');
    $publishedAt = $status === 'published' ? ($body['publishedAt'] ?? $now) : null;
    if ($publishedAt !== null && (!is_string($publishedAt) || strtotime($publishedAt) === false)) throw new InvalidArgumentException('publishedAt must be an ISO date.');
    $publicBase = ($config['publicUrlBase'] ?? '') ?: $config['siteUrl'] . $config['urlPrefix'];
    $canonical = $publicBase . '/' . $type . '/' . $slug;
    return ['id' => $type . '/' . $slug, 'type' => $type, 'slug' => $slug, 'title' => $title,
        'excerpt' => $excerpt, 'html' => seoSanitizeHtml($html), 'status' => $status, 'noindex'=>($body['noindex'] ?? false),
        'meta' => ['title' => seoText($meta['title'] ?? $title, 240), 'description' => seoText($meta['description'] ?? '', 500), 'canonical' => $canonical] + (($body['noindex'] ?? false) ? ['robots'=>'noindex, nofollow'] : []),
        'coverImage' => $cover, 'url' => $publicBase . '/' . $type . '/' . $slug,
        'publishedAt' => $publishedAt, 'updatedAt' => $now];
}

function seoText(mixed $value, int $max, bool $required = false): string {
    if (!is_string($value) || strlen($value) > $max * 4 || ($required && trim($value) === '')) throw new InvalidArgumentException('Invalid or too long text field.');
    return trim(strip_tags($value));
}

function seoSafeUrl(string $url, bool $relative = true): bool {
    if (preg_match('/[\x00-\x20\x7f]/', $url)) return false;
    if ($relative && str_starts_with($url, '/') && !str_starts_with($url, '//') && !str_contains($url, '\\')) return true;
    $parts = parse_url($url);
    return $parts !== false && ($parts['scheme'] ?? '') === 'https' && isset($parts['host']) && !isset($parts['user']) && !isset($parts['pass']);
}

function seoSameOrigin(string $left,string $right): bool {
    $a = parse_url($left); $b = parse_url($right);
    return $a && $b && ($a['scheme'] ?? '')===($b['scheme'] ?? '') && strtolower($a['host'] ?? '')===strtolower($b['host'] ?? '') && ($a['port'] ?? 443)===($b['port'] ?? 443);
}

function seoInventoryPage(array $config,array $body,array $items,array $export): array {
    $catalogComplete = isset($export['items']) && ($export['complete'] ?? false)===true;
    $catalog = isset($export['items']) ? $export['items'] : $export;
    if (!is_array($catalog) || !array_is_list($catalog)) throw new InvalidArgumentException('Catalog export must contain an items array.');
    $limit = $body['limit'] ?? 100;
    if (!is_int($limit) || $limit<1 || $limit>200 || array_diff(array_keys($body),['limit','cursor'])) throw new InvalidArgumentException('Use limit 1..200 and an optional cursor.');
    $snapshotId = hash('sha256',json_encode([$items,$catalog],JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES|JSON_THROW_ON_ERROR));
    $offset = 0;
    if (isset($body['cursor'])) {
        if (!is_string($body['cursor']) || strlen($body['cursor'])>500 || !preg_match('/^([A-Za-z0-9_-]+)\.([a-f0-9]{64})$/D',$body['cursor'],$parts) || !hash_equals(hash_hmac('sha256',$parts[1],$config['secret']),$parts[2])) throw new InvalidArgumentException('Invalid inventory cursor.');
        $cursor = json_decode(base64_decode(strtr($parts[1],'-_','+/'),true) ?: '',true,8,JSON_THROW_ON_ERROR);
        if (($cursor['snapshotId'] ?? '')!==$snapshotId) seoFailure(409,'inventory_snapshot_changed','Inventory changed; start a new complete snapshot.');
        if (!is_int($cursor['offset'] ?? null) || $cursor['offset']<0 || $cursor['offset']>count($items)+count($catalog)) throw new InvalidArgumentException('Invalid inventory cursor.');
        $offset = $cursor['offset'];
    }
    $end = min($offset+$limit,count($items)+count($catalog));
    $next = null;
    if ($end<count($items)+count($catalog)) {
        $encoded = rtrim(strtr(base64_encode(json_encode(['snapshotId'=>$snapshotId,'offset'=>$end],JSON_THROW_ON_ERROR)),'+/','-_'),'=');
        $next = $encoded.'.'.hash_hmac('sha256',$encoded,$config['secret']);
    }
    return ['ok'=>true,'items'=>array_slice($items,$offset,max(0,min($end,count($items))-$offset)),'catalog'=>array_slice($catalog,max(0,$offset-count($items)),max(0,$end-max($offset,count($items)))),'nextCursor'=>$next,'snapshotId'=>$snapshotId,'complete'=>$next===null,'coverage'=>['managedPagesComplete'=>true,'catalogComplete'=>$catalogComplete],'site'=>['url'=>$config['siteUrl']]];
}

function seoSanitizeHtml(string $html): string {
    if (!class_exists('DOMDocument')) throw new InvalidArgumentException('PHP DOM extension is required for safe content publishing.');
    $dom = new DOMDocument('1.0', 'UTF-8');
    $previous = libxml_use_internal_errors(true);
    $dom->loadHTML('<?xml encoding="utf-8" ?><div id="seo-content-root">' . $html . '</div>', LIBXML_HTML_NOIMPLIED | LIBXML_HTML_NODEFDTD | LIBXML_NONET);
    libxml_clear_errors();
    libxml_use_internal_errors($previous);
    $allowed = ['p', 'h2', 'h3', 'h4', 'ul', 'ol', 'li', 'strong', 'em', 'b', 'i', 'a', 'img', 'blockquote', 'table', 'thead', 'tbody', 'tr', 'th', 'td', 'br', 'hr', 'figure', 'figcaption', 'code', 'pre', 'div', 'span'];
    $nodes = [];
    foreach ($dom->getElementsByTagName('*') as $node) $nodes[] = $node;
    foreach ($nodes as $node) {
        if (!in_array(strtolower($node->tagName), $allowed, true)) {
            $node->parentNode?->removeChild($node);
            continue;
        }
        $attributes = [];
        foreach ($node->attributes as $attribute) $attributes[] = $attribute->name;
        foreach ($attributes as $attribute) {
            $tag = strtolower($node->tagName);
            $keep = in_array($attribute, ['alt', 'title'], true)
                || ($tag === 'a' && $attribute === 'href' && seoSafeUrl($node->getAttribute($attribute)))
                || ($tag === 'img' && $attribute === 'src' && seoSafeUrl($node->getAttribute($attribute)))
                || ($attribute === 'id' && $node->getAttribute('id') === 'seo-content-root');
            if (!$keep) $node->removeAttribute($attribute);
        }
        if (strtolower($node->tagName) === 'img') $node->setAttribute('loading', 'lazy');
        if (strtolower($node->tagName) === 'a') $node->setAttribute('rel', 'noopener');
    }
    $root = $dom->getElementById('seo-content-root');
    if ($root === null) throw new InvalidArgumentException('HTML could not be parsed.');
    $result = '';
    foreach ($root->childNodes as $child) $result .= $dom->saveHTML($child);
    return $result;
}

function seoPublicItem(array $item, bool $withHtml = false): array {
    unset($item['_idempotencyKeyHash'], $item['_requestHash']);
    if (!$withHtml) unset($item['html']);
    return $item;
}

function seoListItems(string $storage, bool $publishedOnly = true): array {
    $items = [];
    foreach (['blog', 'city', 'page'] as $type) {
        foreach (glob($storage . '/' . $type . '/*.json') ?: [] as $path) {
            $item = seoReadJson($path);
            if (!preg_match('/^[a-z0-9]+(?:-[a-z0-9]+)*$/D',(string)($item['slug'] ?? '')) || ($item['type'] ?? '')!==$type || basename($path)!==$item['slug'].'.json') throw new RuntimeException('Stored content identity is invalid.');
            if (!$publishedOnly || ($item['status'] ?? '') === 'published') $items[] = seoPublicItem($item);
        }
    }
    usort($items, fn(array $a, array $b): int => strcmp($b['updatedAt'] ?? '', $a['updatedAt'] ?? '') ?: strcmp($a['id'] ?? $a['slug'],$b['id'] ?? $b['slug']));
    return $items;
}

function seoFindPublishedItem(string $storage, string $type, string $slug): ?array {
    if (!in_array($type, ['blog', 'city', 'page'], true) || !preg_match('/^[a-z0-9]+(?:-[a-z0-9]+)*$/D', $slug) || strlen($slug) > 160) return null;
    $path = $storage . '/' . $type . '/' . $slug . '.json';
    if (!is_file($path)) return null;
    $item = seoReadJson($path);
    return ($item['status'] ?? '') === 'published' ? seoPublicItem($item, true) : null;
}

<?php
/** Run with `php connectors/php/self-test.php`; never expose this file over HTTP. */
declare(strict_types=1);
if (PHP_SAPI !== 'cli') { http_response_code(404); exit; }
define('SEO_CONNECTOR_LIBRARY', true);
require __DIR__ . '/connector.php';
function verify(bool $condition, string $message): void {
    if (!$condition) throw new RuntimeException('FAIL: ' . $message);
}
verify(class_exists('DOMDocument'), 'PHP DOM extension is required.');
$clean = seoSanitizeHtml('<p onclick="alert(1)">Merhaba <strong>dünya</strong></p><script>alert(2)</script><a href="javascript:alert(3)">x</a><img src="https://example.test/a.jpg" onerror="alert(4)"><iframe src="https://example.test"></iframe>');
verify(str_contains($clean, '<strong>dünya</strong>'), 'Allowed rich text is retained.');
verify(!preg_match('/onclick|onerror|javascript:|<script|<iframe/i', $clean), 'Active markup is removed.');
verify(!seoSafeUrl('//attacker.test/a'), 'Protocol-relative URLs are rejected.');
verify(!seoSafeUrl('/\\attacker.test/a'), 'Backslash URLs are rejected.');
verify(!seoSafeUrl("https://example.test/\nfoo"), 'Control characters are rejected.');
verify(seoSafeUrl('/blog/istanbul-rehberi'), 'Internal links are retained.');
$config = ['siteUrl' => 'https://example.test', 'urlPrefix' => '/icerik'];
$item = seoValidateItem(['type' => 'city', 'slug' => 'istanbul', 'title' => 'İstanbul', 'html' => '<p>Şehir</p>', 'status' => 'published'], $config);
verify($item['url'] === 'https://example.test/icerik/city/istanbul', 'Canonical URL construction.');
$invalidRejected = false;
try { seoValidateItem(['type' => 'blog', 'slug' => '../../escape', 'title' => 'Test', 'html' => ''], $config); }
catch (InvalidArgumentException $e) { $invalidRejected = true; }
verify($invalidRejected, 'Path traversal is rejected.');
$storage = sys_get_temp_dir() . '/ezar-seo-php-test-' . bin2hex(random_bytes(8));
try {
    seoPrepareStorage($storage);
    seoWriteJson($storage . '/blog/test.json', ['type' => 'blog', 'slug' => 'test', 'status' => 'draft', 'html' => 'private', 'updatedAt' => gmdate('c')]);
    verify(count(seoListItems($storage)) === 0, 'Drafts are not publicly listed.');
    verify(seoFindPublishedItem($storage, 'blog', 'test') === null, 'Drafts cannot be publicly rendered.');
    verify(count(seoListItems($storage, false)) === 1, 'Authenticated inventory can see drafts.');
    verify(seoFindPublishedItem($storage, 'blog', '../../escape') === null, 'Public lookup rejects traversal.');
} finally {
    @unlink($storage . '/blog/test.json');
    foreach (['blog', 'city', 'page'] as $type) @rmdir($storage . '/' . $type);
    @rmdir($storage);
}
echo "PASS: sanitizer, URL validation, slug safety, atomic storage and draft isolation.\n";

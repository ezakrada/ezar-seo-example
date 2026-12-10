<?php
/** Optional article-only measurement. Signing keys stay in private server configuration. */
declare(strict_types=1);

function seoTrackingUrl(string $value): ?array {
    if (strlen($value)>2500 || preg_match('/[\x00-\x20\x7f\\\\]/',$value)) return null;
    $parts=parse_url($value);
    if (!is_array($parts) || strtolower($parts['scheme'] ?? '')!=='https' || empty($parts['host']) || isset($parts['user']) || isset($parts['pass']) || isset($parts['fragment'])) return null;
    if (!preg_match('~\Ahttps://([^/?#]+)([^?#]*)(?:\?([^#]*))?\z~iD',$value,$match)) return null;
    $pairs=[];
    foreach (explode('&',$parts['query'] ?? '') as $pair) {
        if ($pair==='') continue;
        $entry=explode('=',$pair,2); $key=urldecode($entry[0]); $val=urldecode($entry[1] ?? ''); $lower=strtolower($key);
        if (str_starts_with($lower,'utm_') || in_array($lower,['gclid','fbclid','msclkid','dclid','_ga'],true)) continue;
        $pairs[]=[$key,$val];
    }
    usort($pairs,fn(array $left,array $right):int=>strcmp($left[0],$right[0]) ?: strcmp($left[1],$right[1]));
    $quote=fn(string $text):string=>str_replace('%7E','~',urlencode($text));
    $query=implode('&',array_map(fn(array $pair):string=>$quote($pair[0]).'='.$quote($pair[1]),$pairs));
    $authority=strtolower($match[1]); $path=$match[2]!=='' ? $match[2] : '/';
    $decoded=rawurldecode(rawurldecode($path));
    if (preg_match('~(?:\A|/)\.{1,2}(?:/|\z)~',$decoded)) return null;
    return ['url'=>'https://'.$authority.$path.($query!=='' ? '?'.$query : ''),'origin'=>'https://'.$authority,
            'host'=>strtolower($parts['host']),'port'=>$parts['port'] ?? 443,'path'=>$path];
}

function seoTrackingSettings(array $config,string $url): ?array {
    $id=$config['trackingSiteId'] ?? ''; $key=$config['trackingKey'] ?? ''; $base=$config['trackingBaseUrl'] ?? '';
    if (!is_string($id) || !preg_match('/\A[A-Za-z0-9_-]{1,100}\z/D',$id) || !is_string($key) || strlen($key)<32 || strlen($key)>1000 || !is_string($base)) return null;
    $own=seoTrackingUrl((string)($config['siteUrl'] ?? '')); $public=seoTrackingUrl($url); $collector=seoTrackingUrl(rtrim($base,'/'));
    if (!$own || !$public || !$collector || str_contains($base,'?') || $own['host']!==$public['host'] || $own['port']!==$public['port']) return null;
    $prefix=rtrim($own['path'],'/');
    if ($public['path']!==$prefix && !str_starts_with($public['path'],$prefix.'/')) return null;
    return ['siteId'=>$id,'key'=>$key,'url'=>$public['url'],'base'=>rtrim($collector['url'],'/'),'origin'=>$collector['origin']];
}

function seoTrackingScript(array $config,array $item,string $url): string {
    if (($item['status'] ?? '')!=='published' || ($item['noindex'] ?? false)===true || !in_array($item['type'] ?? '',['blog','city','page'],true)
        || preg_match('/\b(?:noindex|none)\b/i',(string)($item['meta']['robots'] ?? ''))) return '';
    $settings=seoTrackingSettings($config,$url);
    if (!$settings) return '';
    $token=hash_hmac('sha256',"ezar-performance-v1\n".$settings['siteId']."\n".$settings['url'],$settings['key']);
    $escape=fn(string $value):string=>htmlspecialchars($value,ENT_QUOTES|ENT_SUBSTITUTE,'UTF-8');
    return '<script defer src="'.$escape($settings['base'].'/public/performance/tracker.js').'" data-site="'.$escape($settings['siteId']).'" data-url="'.$escape($settings['url']).'" data-token="'.$token.'"></script>';
}

function seoTrackingCsp(array $config,array $item,string $url): string {
    if (seoTrackingScript($config,$item,$url)==='') return '';
    $settings=seoTrackingSettings($config,$url);
    return '; script-src '.$settings['base'].'/public/performance/tracker.js; connect-src '.$settings['origin'];
}

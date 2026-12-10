/** Optional private-key article signing; this module performs no network calls. */
import { createHmac } from 'node:crypto';

const escape = value => String(value).replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const quote = value => encodeURIComponent(value).replace(/[!'()*]/g, char => '%'+char.charCodeAt(0).toString(16).toUpperCase()).replace(/%20/g,'+');
const compare = (left,right) => {
  const a=[...left],b=[...right];
  for(let i=0;i<Math.min(a.length,b.length);i++){const difference=a[i].codePointAt(0)-b[i].codePointAt(0);if(difference)return difference;}
  return a.length-b.length;
};
export function trackingUrl(value) {
  if(typeof value!=='string'||value.length>2500||/[\u0000-\u0020\u007f\\]/.test(value))return null;
  try {
    const parsed=new URL(value),match=value.match(/^https:\/\/([^/?#]+)([^?#]*)(?:\?([^#]*))?$/i);
    if(!match||parsed.protocol!=='https:'||parsed.username||parsed.password||value.includes('#'))return null;
    const pairs=[...new URLSearchParams(match[3]||'')].filter(([key])=>!key.toLowerCase().startsWith('utm_')&&!['gclid','fbclid','msclkid','dclid','_ga'].includes(key.toLowerCase()));
    pairs.sort((a,b)=>compare(a[0],b[0])||compare(a[1],b[1]));
    const authority=match[1].toLowerCase(),path=match[2]||'/',query=pairs.map(([key,val])=>quote(key)+'='+quote(val)).join('&');
    if(/(?:^|\/)\.{1,2}(?:\/|$)/.test(decodeURIComponent(decodeURIComponent(path))))return null;
    return {url:'https://'+authority+path+(query?'?'+query:''),origin:'https://'+authority,host:parsed.hostname,port:parsed.port||'443',path};
  } catch {return null;}
}
function settings(config,url) {
  const id=config.trackingSiteId,key=config.trackingKey,base=config.trackingBaseUrl;
  if(typeof id!=='string'||!/^[A-Za-z0-9_-]{1,100}$/.test(id)||typeof key!=='string'||Buffer.byteLength(key)<32||Buffer.byteLength(key)>1000||typeof base!=='string'||base.includes('?'))return null;
  const own=trackingUrl(config.siteUrl),target=trackingUrl(url),collector=trackingUrl(base.replace(/\/+$/,''));
  if(!own||!target||!collector||own.host!==target.host||own.port!==target.port)return null;
  const prefix=own.path.replace(/\/+$/,'');if(target.path!==prefix&&!target.path.startsWith(prefix+'/'))return null;
  return {id,key,url:target.url,base:collector.url.replace(/\/+$/,''),origin:collector.origin};
}
export function trackingScript(config,item,url) {
  if(item.status!=='published'||item.noindex===true||!['blog','city','page'].includes(item.type)||/\b(?:noindex|none)\b/i.test(String(item.meta?.robots||'')))return '';
  const value=settings(config,url);if(!value)return '';
  const token=createHmac('sha256',value.key).update('ezar-performance-v1\n'+value.id+'\n'+value.url,'utf8').digest('hex');
  return `<script defer src="${escape(value.base+'/public/performance/tracker.js')}" data-site="${escape(value.id)}" data-url="${escape(value.url)}" data-token="${token}"></script>`;
}
export function trackingCsp(config,item,url) {
  if(!trackingScript(config,item,url))return '';
  const value=settings(config,url);return '; script-src '+value.base+'/public/performance/tracker.js; connect-src '+value.origin;
}

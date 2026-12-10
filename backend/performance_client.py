"""Public, key-free article measurement client. No customer credentials enter it.

Host sites retain control of script loading/consent. Browser privacy signals,
anonymous session storage, visible reading time and bot exclusions also apply
to clicks. Destination titles/types are resolved from trusted server inventory.
"""

TRACKER_JS = r'''(()=>{
'use strict';
const el=document.currentScript;
const privacyBlocked=()=>navigator.globalPrivacyControl||navigator.doNotTrack==='1';
if(!el||navigator.webdriver||/bot|spider|crawler|headless|preview/i.test(navigator.userAgent)||privacyBlocked())return;
const site=el.dataset.site,url=el.dataset.url,token=el.dataset.token,contentId=el.dataset.content||'';
if(!site||!url||!token)return;
let target;
const clean=u=>{
  for(const k of [...u.searchParams.keys()])if(/^utm_/i.test(k)||['gclid','fbclid','msclkid','dclid','_ga'].includes(k.toLowerCase()))u.searchParams.delete(k);
  u.searchParams.sort();u.hash='';return u.href;
};
try{
  target=new URL(url);
  if(clean(target)!==clean(new URL(location.href)))return;
}catch(_){return;}
const endpoint=new URL('./'+encodeURIComponent(site)+'/events',el.src).href;
const randomId=()=>Array.from(crypto.getRandomValues(new Uint8Array(16)),x=>x.toString(16).padStart(2,'0')).join('');
let sid;
try{
  const key='ezar-reading-session',saved=JSON.parse(sessionStorage.getItem(key)||'null');
  if(saved&&typeof saved.id==='string'&&/^[A-Za-z0-9_-]{22,80}$/.test(saved.id)&&Date.now()-saved.at>=0&&Date.now()-saved.at<1800000)sid=saved.id;
  else{sid=Array.from(crypto.getRandomValues(new Uint8Array(18)),x=>x.toString(16).padStart(2,'0')).join('');sessionStorage.setItem(key,JSON.stringify({id:sid,at:Date.now()}));}
  // Duplicate inclusion must not install another click listener for this article.
  const keyForPage=site+'\n'+target.href,started=globalThis.__ezarReadingV2||(globalThis.__ezarReadingV2=new Set());
  if(started.has(keyForPage))return;
  started.add(keyForPage);
}catch(_){return;}
let seconds=0,scroll=0,sent=false,last=performance.now(),lastInput=Date.now(),lastSend=0;
const activity=()=>{lastInput=Date.now();};
for(const event of ['pointerdown','pointermove','keydown','scroll','touchstart'])addEventListener(event,activity,{passive:true});
function send(event,extra){
  if(privacyBlocked())return;
  const body=JSON.stringify({url,contentId,token,sessionId:sid,event,activeSeconds:Math.min(1800,Math.floor(seconds)),scrollPercent:scroll,trackerVersion:2,...extra});
  try{if(navigator.sendBeacon&&navigator.sendBeacon(endpoint,new Blob([body],{type:'text/plain'})))return;}catch(_){}
  try{fetch(endpoint,{method:'POST',body,mode:'cors',credentials:'omit',keepalive:true,referrerPolicy:'origin'}).catch(()=>{});}catch(_){}
}
function tick(){
  const clock=performance.now();
  if(!privacyBlocked()&&document.visibilityState==='visible'){
    if(!sent){sent=true;send('view');}
    if(Date.now()-lastInput<60000)seconds+=Math.min(5,(clock-last)/1000);
    const extent=Math.max(1,document.documentElement.scrollHeight-innerHeight);
    scroll=Math.max(scroll,Math.min(100,Math.round(scrollY/extent*100)));
    if(seconds-lastSend>=15){lastSend=seconds;send('read');}
  }
  last=clock;
}
const identityKeys=new Set(['id','slug','product_id','service_id']);
function destination(anchor){
  const raw=anchor.getAttribute('href');
  if(!raw||raw.trim().startsWith('#')||/[\x00-\x1f\x7f]/.test(raw)||anchor.hasAttribute('download'))return null;
  let to;
  try{to=new URL(raw,location.href);}catch(_){return null;}
  if(to.protocol!=='https:'||to.origin!==target.origin||to.username||to.password)return null;
  if(clean(new URL(to.href))===target.href)return null;
  try{
    const path=decodeURIComponent(to.pathname);
    if(path.includes('@')||/(?:^|\/)(?:account|login|logout|checkout|cart|search|arama|hesap|giris|sepet|odeme|unsubscribe|password|reset)(?:\/|\.|$)/i.test(path))return null;
    if(/\.(?:pdf|zip|rar|7z|jpe?g|png|gif|svg|webp|avif|mp4|mp3|xml|json|js|css)$/i.test(path))return null;
  }catch(_){return null;}
  for(const key of [...to.searchParams.keys()]){
    if(!identityKeys.has(key)){to.searchParams.delete(key);continue;}
    const values=to.searchParams.getAll(key);
    if(values.length!==1||!/^[A-Za-z0-9_-]{1,150}$/.test(values[0]))return null;
  }
  to.searchParams.sort();to.hash='';
  // Same article / same-page fragments are navigation aids, not destinations.
  if(to.href===target.href||to.href.length>2400)return null;
  return to.href;
}
const handled=new WeakSet();
function click(event){
  if(!event.isTrusted||privacyBlocked()||document.visibilityState!=='visible'||handled.has(event))return;
  if(event.type==='auxclick'?event.button!==1:event.button!==0)return;
  const element=event.target instanceof Element?event.target:event.target?.parentElement;
  const anchor=element?.closest('a[href]');
  if(!anchor||!anchor.closest('.ezar-seo-prose,[data-article-body],article.article .prose,article .entry-content,article .wp-block-post-content,[itemprop="articleBody"]'))return;
  if(anchor.closest('header,footer,nav,aside,[role="navigation"],[data-article-toc],.article-toc,.toc,[data-no-track]'))return;
  const targetUrl=destination(anchor);
  if(!targetUrl)return;
  handled.add(event);
  // A first real activation before the first timer still follows its view.
  tick();
  if(!sent)return;
  try{send('click',{eventId:randomId(),targetUrl});}catch(_){}
}
document.addEventListener('click',click,{passive:true});
document.addEventListener('auxclick',click,{passive:true});
setInterval(tick,2000);
document.addEventListener('visibilitychange',()=>{tick();if(sent)send('read');});
addEventListener('pagehide',()=>{tick();if(sent)send('read');});
tick();
})();'''

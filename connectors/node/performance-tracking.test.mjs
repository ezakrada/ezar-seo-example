import test from 'node:test';
import assert from 'node:assert/strict';
import {createHmac,randomBytes} from 'node:crypto';
import {mkdtemp,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import path from 'node:path';
import {createConnector} from './adapter.mjs';
import {trackingScript} from './performance-tracking.mjs';

const secret='connector-private-fixture-key-over-thirty-two-bytes';
const tracking={trackingSiteId:'project-alpha',trackingKey:'private-tracking-fixture-key-1234567890',trackingBaseUrl:'https://center.example'};
test('actual Node runtime emits private-key-free scoped tracking only on published indexable articles',async()=>{
 const storage=await mkdtemp(path.join(tmpdir(),'seo-tracking-'));
 const server=await createConnector({secret,storage,siteUrl:'https://alpha.example',...tracking});
 await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));const base=`http://127.0.0.1:${server.address().port}`;
 const send=async(action,body={},key='')=>{const raw=JSON.stringify(body),timestamp=String(Math.floor(Date.now()/1000)),nonce=randomBytes(16).toString('hex');const r=await fetch(base+'/v1/'+action,{method:'POST',body:raw,headers:{'content-type':'application/json','x-seo-timestamp':timestamp,'x-seo-nonce':nonce,'x-seo-signature':createHmac('sha256',secret).update(timestamp+'\n'+nonce+'\n'+raw).digest('hex'),...(key?{'x-seo-idempotency-key':key}:{})}});return{status:r.status,data:await r.json()};};
 const item=(slug,extra={})=>({type:'blog',slug,title:'Verified article',html:'<p>Actual server-rendered merchant content.</p><script>alert(1)</script>',status:'published',...extra});
 try{
  assert.equal((await send('publish',item('real-article'),'node-tracked-fixture-001')).status,201);
  assert.equal((await send('publish',item('real-article'),'node-tracked-fixture-001')).data.duplicate,true);
  const response=await fetch(base+'/icerik/blog/real-article'),html=await response.text(),url='https://alpha.example/icerik/blog/real-article';
  assert.ok(html.includes(trackingScript({siteUrl:'https://alpha.example',...tracking},item('real-article'),url)));
  assert.match(html,/data-site="project-alpha"/);assert.doesNotMatch(html,/data-content=|alert\(1\)/);assert.ok(!html.includes(tracking.trackingKey));
  assert.match(response.headers.get('content-security-policy'),/script-src https:\/\/center\.example\/public\/performance\/tracker\.js; connect-src https:\/\/center\.example/);
  await send('publish',item('probe',{noindex:true}),'node-tracked-fixture-002');await send('publish',item('draft',{status:'draft'}),'node-tracked-fixture-003');
  for(const route of ['/icerik/','/icerik/sitemap.xml','/icerik/blog/probe']){const r=await fetch(base+route),body=await r.text();assert.ok(!body.includes('/public/performance/tracker.js'));assert.ok(!body.includes(tracking.trackingKey));assert.ok(!r.headers.get('content-security-policy').includes('script-src'));}
  assert.equal((await fetch(base+'/icerik/blog/draft')).status,404);
  for(const action of ['status','inventory'])assert.ok(!JSON.stringify((await send(action)).data).includes(tracking.trackingKey));
 }finally{await new Promise(resolve=>server.close(resolve));await rm(storage,{recursive:true,force:true});}
});
test('private config comes from environment, while noindex and probe types never sign',async()=>{
 const previous={};for(const [env,value] of Object.entries({SEO_TRACKING_SITE_ID:tracking.trackingSiteId,SEO_TRACKING_KEY:tracking.trackingKey,SEO_TRACKING_BASE_URL:tracking.trackingBaseUrl})){previous[env]=process.env[env];process.env[env]=value;}
 const storage=await mkdtemp(path.join(tmpdir(),'seo-tracking-env-'));let server;
 try{
  server=await createConnector({secret,storage,siteUrl:'https://alpha.example'});await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const base=`http://127.0.0.1:${server.address().port}`,raw=JSON.stringify({type:'blog',slug:'environment-article',title:'Environment article',html:'<p>Real publication</p>',status:'published'}),timestamp=String(Math.floor(Date.now()/1000)),nonce=randomBytes(16).toString('hex');
  const published=await fetch(base+'/v1/publish',{method:'POST',body:raw,headers:{'content-type':'application/json','x-seo-timestamp':timestamp,'x-seo-nonce':nonce,'x-seo-signature':createHmac('sha256',secret).update(timestamp+'\n'+nonce+'\n'+raw).digest('hex'),'x-seo-idempotency-key':'node-tracked-env-fixture-001'}});
  assert.equal(published.status,201);assert.match(await(await fetch(base+'/icerik/blog/environment-article')).text(),/data-site="project-alpha"/);
  const config={siteUrl:'https://alpha.example',...tracking};
  for(const item of [{status:'draft',type:'blog'},{status:'published',type:'probe'},{status:'published',type:'blog',noindex:true},{status:'published',type:'blog',meta:{robots:'noindex, follow'}}])assert.equal(trackingScript(config,item,'https://alpha.example/icerik/blog/example'),'');
 }finally{if(server)await new Promise(resolve=>server.close(resolve));await rm(storage,{recursive:true,force:true});for(const [key,value] of Object.entries(previous)){if(value===undefined)delete process.env[key];else process.env[key]=value;}}
});

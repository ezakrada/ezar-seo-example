import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { mkdtemp, rm, writeFile, access, readdir } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { createConnector } from './adapter.mjs';

// Public, deliberately low-entropy fixtures; these are not credentials.
const key='a'.repeat(32);
const other='b'.repeat(32);
const secret='indexnow-fixture-connector-secret-over-thirty-two-bytes';
async function fixture(run,options={}){
  const storage=await mkdtemp(path.join(tmpdir(),'seo-indexnow-'));
  const config={secret,storage,siteUrl:'https://alpha.example',indexNowKey:key,...options};
  if(options.fromEnvironment)delete config.indexNowKey;
  const server=await createConnector(config);await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const base=`http://127.0.0.1:${server.address().port}`;
  try{await run({storage,server,base});}finally{await new Promise(resolve=>server.close(resolve));assert.equal(path.dirname(storage),tmpdir());await rm(storage,{recursive:true,force:true});}
}
const rawGet=(base,pathname)=>new Promise((resolve,reject)=>{
  const url=new URL(base);const request=http.request({host:url.hostname,port:url.port,path:pathname,method:'GET'},response=>{let body='';response.on('data',chunk=>{body+=chunk});response.on('end',()=>resolve({status:response.statusCode,body}));});request.on('error',reject);request.end();
});

test('only configured root key is public UTF-8 plaintext; HEAD is bodyless and no auth is required',async()=>fixture(async({base,storage})=>{
  // Corrupt private content cannot be read or consulted by this ownership route.
  await writeFile(path.join(storage,'catalog.json'),'not valid JSON');
  const before=await readdir(storage);const response=await fetch(`${base}/${key}.txt`);
  assert.equal(response.status,200);assert.equal(response.headers.get('content-type'),'text/plain; charset=utf-8');assert.equal(response.headers.get('x-content-type-options'),'nosniff');assert.equal(await response.text(),key);
  const head=await fetch(`${base}/${key}.txt`,{method:'HEAD'});assert.equal(head.status,200);assert.equal(head.headers.get('content-length'),'32');assert.equal(await head.text(),'');
  assert.deepEqual(await readdir(storage),before);await assert.rejects(access(path.join(storage,'state.json')));
}));
test('disabled key has no route, even if a similarly named private file exists',async()=>fixture(async({base,storage})=>{
  await writeFile(path.join(storage,key+'.txt'),'PRIVATE DATA');const response=await fetch(`${base}/${key}.txt`);assert.equal(response.status,404);assert.doesNotMatch(await response.text(),/PRIVATE DATA/);
},{indexNowKey:''}));
test('query, encoded, traversal, wrong key and prefixed paths never become ownership aliases',async()=>fixture(async({base})=>{
  for(const route of [`/${other}.txt`,`/v1/${key}.txt`,`/icerik/${key}.txt`,`/${key}.txt?key=${key}`,`/x/../${key}.txt`,`/%61${key.slice(1)}.txt`,`//${key}.txt`,`/${key}.txt/`,`/.env`,`/state.json`]){
    const response=await rawGet(base,route);assert.equal(response.status,404,route);assert.notEqual(response.body,key,route);
  }
}));
test('key route accepts no write method',async()=>fixture(async({base,storage})=>{
  const before=await readdir(storage);for(const method of ['POST','PUT','DELETE','PATCH']){const response=await fetch(`${base}/${key}.txt`,{method,body:'untrusted'});assert.equal(response.status,405);assert.equal(response.headers.get('allow'),'GET, HEAD');}
  assert.deepEqual(await readdir(storage),before);
}));
test('malformed key fails before creating private storage and never echoes supplied values',async()=>{
  const parent=await mkdtemp(path.join(tmpdir(),'seo-indexnow-invalid-'));
  try{let n=0;for(const value of [key.toUpperCase(),key.slice(1),key+'0','../'+key,' '+key,key+'\n',null,123,{}]){const storage=path.join(parent,String(n++));await assert.rejects(createConnector({secret,storage,siteUrl:'https://alpha.example',indexNowKey:value}),error=>{assert.match(error.message,/SEO_INDEXNOW_KEY/);assert.equal(error.message.includes(String(value)),false);return true;});await assert.rejects(access(storage));}}
  finally{assert.equal(path.dirname(parent),tmpdir());await rm(parent,{recursive:true,force:true});}
});
test('environment key enables exactly the same route and remains independent from connector secret',async()=>{
  const old=process.env.SEO_INDEXNOW_KEY;process.env.SEO_INDEXNOW_KEY=other;
  try{await fixture(async({base})=>{assert.equal(await(await fetch(`${base}/${other}.txt`)).text(),other);assert.equal((await fetch(`${base}/${key}.txt`)).status,404);assert.notEqual(other,secret);},{fromEnvironment:true});}
  finally{if(old===undefined)delete process.env.SEO_INDEXNOW_KEY;else process.env.SEO_INDEXNOW_KEY=old;}
});
test('two project runtimes cannot expose each other ownership route',async()=>fixture(async({base:first})=>fixture(async({base:second})=>{
  assert.equal((await fetch(`${first}/${other}.txt`)).status,404);assert.equal((await fetch(`${second}/${key}.txt`)).status,404);
  assert.equal(await(await fetch(`${first}/${key}.txt`)).text(),key);assert.equal(await(await fetch(`${second}/${other}.txt`)).text(),other);
},{indexNowKey:other,siteUrl:'https://beta.example'})));

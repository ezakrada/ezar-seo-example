"""Cursor checkpoints and complete-snapshot lifecycle for ordinary connectors."""
import hashlib
import json
import time

from .db import db,dump,now
from .network import NetworkError

MAX_PAGES_PER_PASS=8
MAX_SECONDS=35


def init_schema():
    with db() as con:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS catalog_sync_state(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,source TEXT NOT NULL,fingerprint TEXT NOT NULL,snapshot TEXT NOT NULL,cursor TEXT NOT NULL,data TEXT NOT NULL,updated_at TEXT NOT NULL,PRIMARY KEY(site_id,source));
        CREATE TABLE IF NOT EXISTS catalog_sync_seen(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,source TEXT NOT NULL,snapshot TEXT NOT NULL,url TEXT NOT NULL,scope TEXT NOT NULL,PRIMARY KEY(site_id,source,snapshot,url));
        ''')


def _fingerprint(site):
    return hashlib.sha256(dump([site['id'],site['url'],site.get('connectionType'),site.get('connectorUrl'),site.get('wpUser'),site.get('_secrets',{})]).encode()).hexdigest()


def _source_identity(site):
    # Ownership survives a credential rotation, while every write/retirement
    # still checks the separate current configuration fingerprint.
    return hashlib.sha256(dump([site['id'],site['url'],site.get('connectionType'),site.get('connectorUrl'),site.get('wpUser')]).encode()).hexdigest()


def _current(site,fingerprint):
    from . import engine
    if _fingerprint(engine.get_site(site['id'],True))!=fingerprint:raise ValueError('Katalog bağlantısı değişti; eski snapshot uygulanmadı.')


def _record(site,item,source,scope,fingerprint):
    from . import engine
    if not isinstance(item,dict) or not isinstance(item.get('url'),str) or not engine.same_origin(site['url'],item['url']):return None
    engine.validate_url(item['url'])
    status=item.get('status','published')
    active=status in ('published','publish','active','VISIBLE') and item.get('active') is not False
    meta=dict(item.get('meta')) if isinstance(item.get('meta'),dict) else {}
    if item.get('noindex') is True or 'noindex' in str(meta.get('robots','')).lower():active=False
    meta['authoritativeCatalog']={'source':source,'scope':scope,'fingerprint':fingerprint,'sourceIdentity':_source_identity(site)}
    if isinstance(item.get('id'),(str,int)) and not isinstance(item.get('id'),bool):meta['catalogRecordId']=str(item['id'])[:200]
    return {'url':engine.canonical_url(item['url']),'title':engine.content_text(str(item.get('title') or ''))[:500],'text':engine.content_text(str(next((item[key] for key in ('text','description','html','excerpt') if key in item), '') or ''))[:20000],'type':str(item.get('type') or item.get('kind') or 'page')[:50],'source':source,'active':active,'meta':meta,'image':str(item.get('image') or item.get('coverImage') or '')[:2000]}


def _retire(con,site,source,snapshot,fingerprint,scopes,confirmed=None):
    from . import engine
    changed=0
    rows=con.execute('SELECT data FROM inventory WHERE site_id=?',(site['id'],)).fetchall()
    for row in rows:
        item=json.loads(row['data'])
        proof=(item.get('meta') or {}).get('authoritativeCatalog') or {}
        owned=proof.get('sourceIdentity')==_source_identity(site) or proof.get('fingerprint')==fingerprint
        if proof.get('source')!=source or not owned or proof.get('scope') not in scopes or item.get('active') is False:continue
        if con.execute('SELECT 1 FROM catalog_sync_seen WHERE site_id=? AND source=? AND snapshot=? AND url=?',(site['id'],source,snapshot,item['url'])).fetchone():continue
        if confirmed is not None and item['url'] not in confirmed:continue
        item['active']=False
        engine.put_inventory(site['id'],item,_con=con,_catalog_snapshot=True)
        changed+=1
    return changed


def connector_snapshot(site):
    from . import engine
    init_schema()
    fingerprint=_fingerprint(site)
    with db() as con:
        saved=con.execute("SELECT * FROM catalog_sync_state WHERE site_id=? AND source='connector'",(site['id'],)).fetchone()
    saved=dict(saved) if saved else {}
    cursor=saved.get('cursor','') if saved.get('fingerprint')==fingerprint else ''
    snapshot=saved.get('snapshot','') if cursor else ''
    seen_count=json.loads(saved['data']).get('recordsSeen',0) if cursor else 0
    changes={'new':0,'changed':0,'unchanged':0}
    started=time.monotonic()
    last_coverage={}
    legacy=False
    for page in range(MAX_PAGES_PER_PASS):
        _current(site,fingerprint)
        payload={'limit':200}
        if cursor:payload['cursor']=cursor
        try:result=engine.connector_call(site,'inventory',payload)
        except NetworkError as exc:
            if cursor and '409' in str(exc):
                with db() as con:con.execute("UPDATE catalog_sync_state SET cursor='' WHERE site_id=? AND source='connector'",(site['id'],))
                return {'changes':changes,'coverage':{'mode':'partial_api','complete':False,'moreAvailable':True,'reason':'Katalog tarama sırasında değişti; sonraki geçiş yeni snapshot ile başlayacak.'}}
            raise
        if not isinstance(result,dict) or not isinstance(result.get('items',[]),list) or not isinstance(result.get('catalog',[]),list):raise ValueError('Connector geçerli katalog listesi döndürmedi.')
        identity=result.get('site') or {}
        if identity and identity.get('url','').rstrip('/')!=site['url'].rstrip('/'):raise ValueError('Connector katalog yanıtı bu projenin adresiyle eşleşmiyor.')
        new_snapshot=result.get('snapshotId')
        new_cursor=result.get('nextCursor')
        if cursor and new_cursor==cursor:raise ValueError('Katalog sayfalaması ilerlemiyor; aynı sayfa tekrar edilmedi.')
        legacy=not isinstance(new_snapshot,str) or not new_snapshot or not identity
        if legacy:
            if cursor:raise ValueError('Katalog sayfalama sözleşmesi değişti; eksik yanıt tamamlanmış sayılmadı.')
            new_snapshot=engine.ident()
            new_cursor=None
        elif len(new_snapshot)>200 or new_cursor is not None and (not isinstance(new_cursor,str) or not new_cursor or len(new_cursor)>2000):raise ValueError('Katalog snapshot veya sayfalama belirteci geçersiz.')
        if snapshot and new_snapshot!=snapshot:
            with db() as con:con.execute("UPDATE catalog_sync_state SET cursor='' WHERE site_id=? AND source='connector'",(site['id'],))
            return {'changes':changes,'coverage':{'mode':'partial_api','complete':False,'moreAvailable':True,'reason':'Katalog sürümü değişti; eksik snapshot ile ürün kaldırılmadı.'}}
        snapshot=new_snapshot
        complete=not legacy and result.get('complete') is True and new_cursor is None
        last_coverage=result.get('coverage') if isinstance(result.get('coverage'),dict) else {}
        staged=[]
        for scope,key in (('managed','items'),('catalog','catalog')):
            values=result.get(key,[])
            if len(values)>1000:raise ValueError('Tek katalog sayfası sınırı aşıldı; sayfalama kullanın.')
            for item in values:
                clean=_record(site,item,'connector',scope,fingerprint)
                if clean is None:
                    raise ValueError('Katalog kaydının geçerli ve bu siteye ait URL bilgisi eksik; tamamlanmamış veri silinme kanıtı sayılmadı.')
                staged.append((scope,clean))
        _current(site,fingerprint)
        with db() as con:
            con.execute('BEGIN IMMEDIATE')
            if not cursor:
                con.execute("DELETE FROM catalog_sync_seen WHERE site_id=? AND source='connector'",(site['id'],))
                seen_count=0
            for scope,clean in staged:
                changes[engine.put_inventory(site['id'],clean,_con=con,_catalog_snapshot=True)]+=1
                con.execute("INSERT OR REPLACE INTO catalog_sync_seen(site_id,source,snapshot,url,scope) VALUES(?,'connector',?,?,?)",(site['id'],snapshot,clean['url'],scope))
            seen_count+=len(staged)
            scopes=[]
            if complete and last_coverage.get('managedPagesComplete') is True:scopes.append('managed')
            if complete and last_coverage.get('catalogComplete') is True:scopes.append('catalog')
            retired=_retire(con,site,'connector',snapshot,fingerprint,scopes) if scopes else 0
            changes['changed']+=retired
            data={'recordsSeen':seen_count,'complete':complete,'scopes':scopes,'lastCompleteAt':now() if complete else None}
            con.execute("INSERT INTO catalog_sync_state(site_id,source,fingerprint,snapshot,cursor,data,updated_at) VALUES(?,'connector',?,?,?,?,?) ON CONFLICT(site_id,source) DO UPDATE SET fingerprint=excluded.fingerprint,snapshot=excluded.snapshot,cursor=excluded.cursor,data=excluded.data,updated_at=excluded.updated_at",(site['id'],fingerprint,snapshot,new_cursor or '',dump(data),now()))
        cursor=new_cursor or ''
        if not cursor:break
        if time.monotonic()-started>=MAX_SECONDS:break
    full=not legacy and not cursor and complete and last_coverage.get('catalogComplete') is True
    return {'changes':changes,'coverage':{'mode':'complete_api' if full else 'partial_api','complete':full,'managedPagesComplete':not legacy and not cursor and complete and last_coverage.get('managedPagesComplete') is True,'moreAvailable':bool(cursor),'recordsSeen':seen_count,'snapshotId':snapshot,'lastCompleteAt':now() if full else None,'reason':'Katalog okuyucusu tam envanter bildirmedi; eksik kayıtlar silinmez.' if not full and not cursor else None}}


def _wordpress_page(site,kind,page):
    """Read real total-page headers, including an exact multiple of 100 posts.

    https://developer.wordpress.org/rest-api/using-the-rest-api/pagination/
    """
    from . import engine
    url=site['url'].rstrip('/')+'/wp-json/wp/v2/'+kind+f'?per_page=100&page={page}&context=edit&status=publish&orderby=id&order=asc&_fields=id,link,title,content,status,modified'
    response=engine.request(url,headers=engine.wp_headers(site),timeout=20,max_bytes=5*1024*1024)
    values=json.loads(response['body'])
    if not isinstance(values,list):raise ValueError('WordPress envanteri liste döndürmedi.')
    raw=response.get('headers',{}).get('x-wp-totalpages')
    total=int(raw) if raw is not None and str(raw).isdigit() else None
    return values,total


def _wordpress_missing(site,snapshot,fingerprint):
    from . import engine
    with db() as con:
        rows=[json.loads(row['data']) for row in con.execute("SELECT data FROM inventory WHERE site_id=? AND NOT EXISTS(SELECT 1 FROM catalog_sync_seen s WHERE s.site_id=inventory.site_id AND s.source='wordpress' AND s.snapshot=? AND s.url=inventory.url)",(site['id'],snapshot))]
    rows=[item for item in rows if ((item.get('meta') or {}).get('authoritativeCatalog') or {}).get('source')=='wordpress' and (((item.get('meta') or {}).get('authoritativeCatalog') or {}).get('sourceIdentity')==_source_identity(site) or ((item.get('meta') or {}).get('authoritativeCatalog') or {}).get('fingerprint')==fingerprint) and item.get('active') is not False and type((item.get('meta') or {}).get('wordpressId')) is int and (item.get('meta') or {}).get('wordpressId',0)>0]
    confirmed=set()
    for item in rows[:25]:
        proof=(item.get('meta') or {}).get('authoritativeCatalog') or {}
        identifier=(item.get('meta') or {}).get('wordpressId')
        if type(identifier) is not int or identifier<1:continue
        try:
            value=engine.json_request(site['url'].rstrip('/')+'/wp-json/wp/v2/'+proof['scope']+'/'+str(identifier)+'?context=edit',headers=engine.wp_headers(site),timeout=12)
            if isinstance(value,dict) and value.get('id')==identifier:
                status=value.get('status')
                if status in ('draft','pending','private','future','trash','auto-draft'):
                    confirmed.add(item['url'])
                elif status in ('publish','published') and isinstance(value.get('link'),str) and engine.same_origin(site['url'],value['link']):
                    replacement=engine.canonical_url(value['link'])
                    if replacement!=item['url']:
                        with db() as con:
                            seen=con.execute("SELECT 1 FROM catalog_sync_seen WHERE site_id=? AND source='wordpress' AND snapshot=? AND url=?",(site['id'],snapshot,replacement)).fetchone()
                        if seen:confirmed.add(item['url'])
        except NetworkError as exc:
            if 'HTTP 404' in str(exc) or 'HTTP 410' in str(exc):confirmed.add(item['url'])
    return confirmed


def wordpress_snapshot(site):
    from . import engine
    init_schema()
    changes={'new':0,'changed':0,'unchanged':0}
    fingerprint=_fingerprint(site)
    with db() as con:saved=con.execute("SELECT * FROM catalog_sync_state WHERE site_id=? AND source='wordpress'",(site['id'],)).fetchone()
    resume=bool(saved and saved['fingerprint']==fingerprint and saved['cursor'])
    cursor=json.loads(saved['cursor']) if resume else {'kind':'posts','page':1,'scopes':[]}
    snapshot=saved['snapshot'] if resume else engine.ident()
    seen_count=json.loads(saved['data']).get('recordsSeen',0) if resume else 0
    started=time.monotonic()
    complete=False
    for attempt in range(MAX_PAGES_PER_PASS):
        kind,page=cursor['kind'],cursor['page']
        values,total=_wordpress_page(site,kind,page)
        if len(values)>100:raise ValueError('WordPress sayfa sınırı aşıldı.')
        staged=[]
        for item in values:
            if not isinstance(item,dict) or type(item.get('id')) is not int or item['id']<1 or item.get('status')!='publish':
                raise ValueError('WordPress katalog kaydı eksik; tamamlanmış tarama olarak işaretlenmedi.')
            clean=_record(site,{'url':item.get('link'),'title':(item.get('title') or {}).get('rendered',''),'html':(item.get('content') or {}).get('rendered',''),'type':'blog' if kind=='posts' else 'page','status':item.get('status','publish'),'meta':{'wordpressId':item.get('id')}},'wordpress',kind,fingerprint)
            if clean is None:raise ValueError('WordPress katalog kaydının bu siteye ait geçerli bağlantısı eksik.')
            staged.append(clean)
        terminal=page>=total if total is not None else len(values)<100
        if terminal:
            cursor['scopes'].append(kind)
            if kind=='posts':cursor.update(kind='pages',page=1)
            else:complete=True
        else:cursor['page']=page+1
        _current(site,fingerprint)
        with db() as con:
            con.execute('BEGIN IMMEDIATE')
            if not resume and attempt==0:con.execute("DELETE FROM catalog_sync_seen WHERE site_id=? AND source='wordpress'",(site['id'],))
            for clean in staged:
                changes[engine.put_inventory(site['id'],clean,_con=con,_catalog_snapshot=True)]+=1
                con.execute("INSERT OR REPLACE INTO catalog_sync_seen(site_id,source,snapshot,url,scope) VALUES(?,'wordpress',?,?,?)",(site['id'],snapshot,clean['url'],kind))
            seen_count+=len(staged)
            data={'recordsSeen':seen_count,'complete':complete,'scopes':cursor['scopes'],'lastCompleteAt':now() if complete else None}
            con.execute("INSERT INTO catalog_sync_state(site_id,source,fingerprint,snapshot,cursor,data,updated_at) VALUES(?,'wordpress',?,?,?,?,?) ON CONFLICT(site_id,source) DO UPDATE SET fingerprint=excluded.fingerprint,snapshot=excluded.snapshot,cursor=excluded.cursor,data=excluded.data,updated_at=excluded.updated_at",(site['id'],fingerprint,snapshot,'' if complete else dump(cursor),dump(data),now()))
        if complete:break
        if time.monotonic()-started>=MAX_SECONDS:break
    if complete:
        confirmed=_wordpress_missing(site,snapshot,fingerprint)
        _current(site,fingerprint)
        with db() as con:
            con.execute('BEGIN IMMEDIATE')
            changes['changed']+=_retire(con,site,'wordpress',snapshot,fingerprint,['posts','pages'],confirmed=confirmed)
    return {'changes':changes,'coverage':{'mode':'complete_api' if complete else 'partial_api','complete':complete,'moreAvailable':not complete,'scopes':cursor['scopes'],'recordsSeen':seen_count,'lastCompleteAt':now() if complete else None,'reason':'WordPress yazı ve sayfaları; özel ürün türleri için ayrıca katalog bağlantısı gerekir.'}}

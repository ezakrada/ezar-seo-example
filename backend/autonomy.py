"""Project-owned unattended setup checks and recovery, separate from publishing."""
import hashlib
import json
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from . import engine,providers,visibility,ikas
from .db import db,dump,now,site_record,activity
from .network import NetworkError
from .security import decrypt


def init_schema():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS autonomy_states(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,fingerprint TEXT NOT NULL,data TEXT NOT NULL DEFAULT '{}',next_check REAL NOT NULL DEFAULT 0,updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS autonomy_failures(job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,kind TEXT NOT NULL,ref_id TEXT NOT NULL,fingerprint TEXT NOT NULL,error_class TEXT NOT NULL,error_hash TEXT NOT NULL DEFAULT '',recorded_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS autonomy_recoveries(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,local_date TEXT NOT NULL,job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,recovered_at TEXT NOT NULL,PRIMARY KEY(site_id,local_date,job_id));
        """)
        if 'error_hash' not in {row['name'] for row in con.execute('PRAGMA table_info(autonomy_failures)')}:
            con.execute("ALTER TABLE autonomy_failures ADD COLUMN error_hash TEXT NOT NULL DEFAULT ''")


def configuration_fingerprint(site_id):
    providers.init_schema()
    with db() as con:
        return _fingerprint_read(con,site_id)


def _fingerprint_read(con,site_id):
    """Pure reads: safe inside the caller's existing SQLite transaction."""
    row=con.execute('SELECT data,secrets FROM sites WHERE id=?',(site_id,)).fetchone()
    if not row:raise ValueError('Site bulunamadı.')
    site=json.loads(row['data'])
    config={key:site.get(key) for key in ('url','connectionType','connectorUrl','wpUser','ikasStorefrontId','ikasAuthMode','aiRouting','autopilot','publishMode','runHour','runHours','dailyLimit','timezone','monitorEnabled','scanIntervalMinutes')}
    # Usage counters, health stamps and discovered model caches are observations,
    # not configuration; changing them must not trigger a watchdog loop.
    provider_rows=[]
    for value in con.execute('SELECT id,data,secret FROM ai_providers ORDER BY id'):
        provider=json.loads(value['data'])
        provider_rows.append([value['id'],{key:provider.get(key) for key in ('baseUrl','model','enabled','priority')},value['secret']])
    setting_rows=[tuple(value) for value in con.execute("SELECT key,value FROM settings WHERE key IN ('aiRouting','aiBaseUrl','aiKey','aiModel','tavilyKey','firecrawlKey') ORDER BY key")]
    return hashlib.sha256(dump([site_id,config,row['secrets'],provider_rows,setting_rows]).encode()).hexdigest()


def _current_transaction(con,site_id,fingerprint):
    if _fingerprint_read(con,site_id)!=fingerprint:
        raise ValueError('Proje ayarları değişti; önceki bağlantıyla otomasyon sürdürülmedi.')


def _state(site_id):
    init_schema()
    with db() as con:
        row=con.execute('SELECT * FROM autonomy_states WHERE site_id=?',(site_id,)).fetchone()
    return dict(row) if row else None


def _routes(site_id):
    result=[]
    for stage in ('profile','research','content'):
        try:
            chain,_=providers._route(stage,site_id,None)
            usable=[{'providerId':identifier,'providerName':value.get('name',''),'model':model or value.get('model')} for value,model,identifier in chain if value and value.get('enabled',True) and value.get('_apiKey') and (model or value.get('model'))]
        except (ValueError,KeyError):usable=[]
        result.append({'id':stage,'ready':bool(usable),'models':usable})
    return result


def report(site_id):
    site=engine.get_site(site_id)
    state=_state(site_id)
    routes=_routes(site_id)
    publication=engine.publication_readiness(site_id)
    schedule=engine.automation_schedule_status(site)
    with db() as con:
        rows=con.execute('SELECT data FROM inventory WHERE site_id=?',(site_id,)).fetchall()
        active=[json.loads(row['data']) for row in rows if json.loads(row['data']).get('active') is not False]
        work=[dict(row) for row in con.execute("SELECT id,kind,status,created_at,last_error FROM jobs WHERE site_id=? AND status IN ('queued','running','waiting_config') ORDER BY created_at DESC LIMIT 12",(site_id,))]
        counts={row['status']:row['n'] for row in con.execute('SELECT status,count(*) n FROM contents WHERE site_id=? GROUP BY status',(site_id,))}
    stored=json.loads(state['data']) if state else {}
    checks=[{'id':'inventory','label':'Siteyi öğrenme','ready':bool(active),'detail':f'{len(active)} aktif kaynak kaydı','state':'ready' if active else 'waiting_sources'},
            {'id':'ai','label':'Yapay zekâ görevleri','ready':all(value['ready'] for value in routes),'detail':'Siteyi tanıma, araştırma ve içerik için seçili modeller','state':'ready' if all(value['ready'] for value in routes) else 'waiting_config'},
            {'id':'publication','label':'Sitede yayınlama','ready':publication['ready'],'detail':publication.get('reason',''),'state':publication['state']},
            {'id':'schedule','label':'Günlük çalışma','ready':bool(site.get('autopilot')),'detail':' / '.join(f'{hour:02}:00' for hour in schedule['runHours']),'state':schedule['state']}]
    blockers=[{'code':item['id'],'message':item['detail'],'state':item['state']} for item in checks if not item['ready']]
    ready=not blockers and site.get('publishMode')=='auto'
    return {'siteId':site_id,'state':'paused' if not site.get('autopilot') else 'ready' if ready else 'needs_setup','checks':checks,'blockers':blockers,'canResearch':bool(active) and all(value['ready'] for value in routes),'canPublish':publication['ready'],'publication':publication,'schedule':schedule,'modelRoutes':routes,'catalog':{'activeSources':len(active),'products':sum(item.get('type')=='product' for item in active),'coverage':site.get('catalogCoverage') or {'mode':'sampled_html','complete':False},'crawl':site.get('crawlProgress') or {},'lastScan':site.get('lastScan'),'lastError':site.get('crawlError')},'counts':counts,'work':work,'lastCheck':stored,'nextCheckAt':datetime.fromtimestamp(state['next_check'],ZoneInfo('UTC')).isoformat() if state else None,'scope':{'siteUrl':site['url'],'paidAdsRequired':False,'searchConsoleRequired':False},'limitations':['URL eklemek okuma ve araştırmayı başlatır; siteye yayınlamak için bir defalık çalışan bağlantı gerekir.','AI sistemlerinin kaynak seçimi veya sıralaması garanti edilmez.']}


def queue_due(site_id,*,force=False):
    site=engine.get_site(site_id)
    if not site.get('autopilot') and not force:return {'state':'paused'}
    fingerprint=configuration_fingerprint(site_id)
    current=_state(site_id)
    if not force and current and current['fingerprint']==fingerprint and current['next_check']>time.time():return {'state':'not_due'}
    reference='autonomy-'+site_id
    with db() as con:
        con.execute('BEGIN IMMEDIATE')
        _current_transaction(con,site_id,fingerprint)
        existing=con.execute("SELECT id,status FROM jobs WHERE kind='autonomy' AND ref_id=?",(reference,)).fetchone()
        if existing and existing['status'] in ('queued','running'):return {'state':existing['status'],'jobId':existing['id']}
        data=current['data'] if current else '{}'
        con.execute("INSERT INTO autonomy_states(site_id,fingerprint,data,next_check,updated_at) VALUES(?,?,?,?,?) ON CONFLICT(site_id) DO UPDATE SET fingerprint=excluded.fingerprint,next_check=excluded.next_check,updated_at=excluded.updated_at",(site_id,fingerprint,data,time.time()+900,now()))
        identifier=existing['id'] if existing else engine.ident()
        con.execute("INSERT INTO jobs(id,site_id,kind,ref_id,status,attempts,due_at,created_at) VALUES(?,?,'autonomy',?,'queued',0,?,?) ON CONFLICT(kind,ref_id) DO UPDATE SET status='queued',attempts=0,due_at=excluded.due_at,last_error=NULL",(identifier,site_id,reference,time.time(),now()))
    return {'state':'queued','jobId':identifier}


def _current(site_id,fingerprint):
    if configuration_fingerprint(site_id)!=fingerprint:raise ValueError('Proje ayarları değişti; önceki bağlantıyla otomasyon sürdürülmedi.')


def record_job_failure(job,exc):
    """Classify only new, typed terminal failures; never guess from old text."""
    if job.get('kind') not in ('run','publish'):return
    init_schema()
    with db() as con:
        con.execute('DELETE FROM autonomy_failures WHERE job_id=? AND site_id=?',(job['id'],job['site_id']))
    if not isinstance(exc,NetworkError):return
    message=str(exc)
    if isinstance(exc,providers.TransientProvidersFailed):
        category='transient_provider'
    elif re.search(r'\bHTTP (?:408|429|5\d\d)\b',message):
        category='transient_http'
    elif 'Uzak sunucuya bağlantı kurulamadı veya zaman aşımı oluştu.' in message or 'Adres çözümlenemedi veya geçerli değil.' in message:
        category='transient_transport'
    else:return
    fingerprint=configuration_fingerprint(job['site_id'])
    with db() as con:
        con.execute('BEGIN IMMEDIATE')
        _current_transaction(con,job['site_id'],fingerprint)
        row=con.execute("SELECT status,site_id,kind,ref_id,last_error FROM jobs WHERE id=?",(job['id'],)).fetchone()
        if not row or row['status']!='failed' or any(row[key]!=job[key] for key in ('site_id','kind','ref_id')):return
        error_hash=hashlib.sha256(str(row['last_error'] or '').encode()).hexdigest()
        con.execute("INSERT INTO autonomy_failures(job_id,site_id,kind,ref_id,fingerprint,error_class,error_hash,recorded_at) VALUES(?,?,?,?,?,?,?,?)",(job['id'],job['site_id'],job['kind'],job['ref_id'],fingerprint,category,error_hash,now()))


def _connection_recheck_due(site,prior):
    stamps=[site.get('lastConnection'),(site.get('publicationConnection') or {}).get('verifiedAt'),(site.get('ikasConnection') or {}).get('verifiedAt'),prior.get('lastConnectionCheckAt')]
    observed=[]
    for value in stamps:
        try:
            parsed=datetime.fromisoformat(str(value).replace('Z','+00:00'))
            if parsed.tzinfo:observed.append(parsed.timestamp())
        except ValueError:pass
    return not observed or time.time()-max(observed)>=6*3600


def _known_publication(site,content_id):
    """Recover only a positively reconciled record, never an unknown CREATE."""
    item=engine.fetch_content(content_id)
    if item['siteId']!=site['id'] or not item.get('approvedAt') or not item.get('publicationTimestamp'):return False
    if not engine.publication_readiness(site,item['type'])['ready']:return False
    if site.get('connectionType')=='ikas':
        row=ikas._row(site['id'],content_id)
        return bool(row and row['status']!='uncertain' and row['data'].get('kind')=='content' and row['data'].get('scriptId') and row['data'].get('fingerprint')==ikas._fingerprint(site))
    if site.get('connectionType')=='wordpress':
        kind='pages' if item['type'] in ('city','page') else 'posts'
        from urllib.parse import urlencode
        endpoint=site['url'].rstrip('/')+'/wp-json/wp/v2/'+kind
        slug=item['slug'][:130]+'-'+content_id[:10]
        values=engine.json_request(endpoint+'?'+urlencode({'slug':slug,'context':'edit','status':'publish,draft,pending,future,private'}),headers=engine.wp_headers(site),timeout=12)
        return bool(isinstance(values,list) and len(values)==1 and type(values[0].get('id')) is int and '<!-- ezar-seo-content:'+content_id+' -->' in values[0].get('content',{}).get('raw','') and engine.same_origin(site['url'],values[0].get('link','')))
    if site.get('connectionType')=='connector':
        caps=(site.get('publicationConnection') or {}).get('capabilities') or {}
        if caps.get('managedPages') is not True or caps.get('nativeCmsWrites') is not False:return False
        data=engine.connector_call(site,'inventory',{'limit':200})
        identity=data.get('site') or {}
        values=data.get('items')
        if identity.get('url','').rstrip('/')!=site['url'].rstrip('/') or not isinstance(values,list) or len(values)>200:return False
        kind=item['type'] if item['type'] in ('blog','city','page') else 'blog'
        return any(isinstance(value,dict) and value.get('id')==kind+'/'+item['slug'] and value.get('slug')==item['slug'] and value.get('type')==kind and value.get('status')=='published' and value.get('title')==item['title'] and engine.same_origin(site['url'],value.get('url','')) for value in values)
    return False


def _recover_failed(site,fingerprint):
    day=datetime.fromtimestamp(time.time(),ZoneInfo(site.get('timezone','Europe/Istanbul'))).date().isoformat()
    with db() as con:
        used=con.execute('SELECT count(*) FROM autonomy_recoveries WHERE site_id=? AND local_date=?',(site['id'],day)).fetchone()[0]
        candidates=[dict(row) for row in con.execute("SELECT j.*,f.fingerprint AS failure_fingerprint,f.error_hash FROM jobs j JOIN autonomy_failures f ON f.job_id=j.id AND f.site_id=j.site_id AND f.kind=j.kind AND f.ref_id=j.ref_id WHERE j.site_id=? AND j.status='failed' ORDER BY f.recorded_at LIMIT 20",(site['id'],))]
    recovered=[]
    for job in candidates:
        if used>=2:break
        if job['failure_fingerprint']!=fingerprint or job['error_hash']!=hashlib.sha256(str(job['last_error'] or '').encode()).hexdigest():continue
        _current(site['id'],fingerprint)
        if job['kind']=='publish':
            try:
                if not _known_publication(site,job['ref_id']):continue
            except (ValueError,NetworkError):continue
        with db() as con:
            con.execute('BEGIN IMMEDIATE')
            _current_transaction(con,site['id'],fingerprint)
            if con.execute('SELECT count(*) FROM autonomy_recoveries WHERE site_id=? AND local_date=?',(site['id'],day)).fetchone()[0]>=2:break
            if con.execute('SELECT 1 FROM autonomy_recoveries WHERE site_id=? AND local_date=? AND job_id=?',(site['id'],day,job['id'])).fetchone():continue
            if job['kind']=='run':
                run=con.execute("SELECT id,kind,result FROM runs WHERE id=? AND site_id=? AND status='failed'",(job['ref_id'],site['id'])).fetchone()
                if not run:continue
                if con.execute("SELECT 1 FROM runs WHERE site_id=? AND kind=? AND status IN ('queued','running') AND id!=?",(site['id'],run['kind'],run['id'])).fetchone():continue
                if run['kind']=='optimization' and not json.loads(run['result']).get('contentId') and con.execute("SELECT count(*) FROM contents WHERE site_id=? AND status IN ('draft','approved','scheduled','publishing')",(site['id'],)).fetchone()[0]>=7:continue
            else:
                content=con.execute("SELECT status FROM contents WHERE id=? AND site_id=?",(job['ref_id'],site['id'])).fetchone()
                if not content or content['status']!='failed':continue
            updated=con.execute("UPDATE jobs SET status='queued',attempts=0,last_error=NULL,due_at=? WHERE id=? AND site_id=? AND kind=? AND ref_id=? AND status='failed'",(time.time(),job['id'],site['id'],job['kind'],job['ref_id']))
            if not updated.rowcount:continue
            con.execute('INSERT INTO autonomy_recoveries(site_id,local_date,job_id,recovered_at) VALUES(?,?,?,?)',(site['id'],day,job['id'],now()))
            if job['kind']=='run':con.execute("UPDATE runs SET status='queued',error=NULL,finished_at=NULL WHERE id=? AND site_id=?",(job['ref_id'],site['id']))
            else:con.execute("UPDATE contents SET status='publishing',last_error=NULL,updated_at=? WHERE id=? AND site_id=?",(now(),job['ref_id'],site['id']))
        recovered.append({'jobId':job['id'],'kind':job['kind'],'refId':job['ref_id']})
        used+=1
    return recovered


def _queue_ikas_probe(site):
    if site.get('ikasPublication',{}).get('state')=='uncertain':return {'state':'uncertain','message':'Önceki dosya işleminin sonucu uzlaştırılmalı; yeni dosya gönderilmedi.'}
    if not ikas.connection_ready(site):return {'state':'waiting_config'}
    with db() as con:
        con.execute('BEGIN IMMEDIATE')
        existing=con.execute("SELECT id,status FROM jobs WHERE kind='ikas_probe' AND ref_id=?",(site['id'],)).fetchone()
        if existing and existing['status'] in ('queued','running'):return {'state':existing['status']}
        row=con.execute('SELECT data FROM sites WHERE id=?',(site['id'],)).fetchone()
        data=json.loads(row['data'])
        data['ikasPublication']={**data.get('ikasPublication',{}),'state':'queued','verified':False,'lastError':None,'queuedAt':now()}
        con.execute('UPDATE sites SET data=? WHERE id=?',(dump(data),site['id']))
        con.execute("INSERT INTO jobs(id,site_id,kind,ref_id,status,attempts,due_at,created_at) VALUES(?,?,'ikas_probe',?,'queued',0,?,?) ON CONFLICT(kind,ref_id) DO UPDATE SET status='queued',attempts=0,due_at=excluded.due_at,last_error=NULL",(existing['id'] if existing else engine.ident(),site['id'],site['id'],time.time(),now()))
    return {'state':'queued'}


def _ensure_measurements(site):
    config=visibility.get_config(site['id'])
    if visibility.list_probes(site['id']) or config.get('version',1)!=1:return {'state':'preferences_preserved'}
    active={item['url'] for item in engine.inventory(site['id']) if item.get('active') is not False}
    suggestions=[item for item in visibility.suggested_probes(site['id']) if item['source'].get('url') in active][:2]
    if not suggestions:return {'state':'waiting_category_sources'}
    chain,_=providers._route('research',site['id'],None)
    models=[]
    for provider,model,identifier in chain:
        value={'providerId':identifier,'model':model or (provider or {}).get('model')}
        if provider and provider.get('enabled',True) and provider.get('_apiKey') and value['model'] and value not in models:models.append(value)
        if len(models)==2:break
    if not models:return {'state':'waiting_models'}
    probes=[visibility.save_probe(site['id'],{'query':value['query'],'kind':'category_recommendation','label':value['label'],'enabled':True})['id'] for value in suggestions]
    visibility.update_config(site['id'],{'enabled':True,'runHour':10,'queryIds':probes,'modelRoutes':[{'id':'automatic-category','models':models,'webSearch':False}]})
    return {'state':'enabled','queries':len(probes),'sources':[value['source'] for value in suggestions]}


def execute_job(site_id,reference):
    if reference!='autonomy-'+site_id:raise ValueError('Otomasyon işi bu projeyle eşleşmiyor.')
    state=_state(site_id)
    if not state:raise ValueError('Otomasyon kaydı bulunamadı.')
    fingerprint=state['fingerprint']
    _current(site_id,fingerprint)
    site=engine.get_site(site_id,True)
    if not site.get('autopilot'):return {'state':'paused'}
    prior=json.loads(state['data'])
    result={'checkedAt':now(),'actions':[],'errors':[]}
    if prior.get('lastConnectionCheckAt'):result['lastConnectionCheckAt']=prior['lastConnectionCheckAt']
    if isinstance(prior.get('draftCursor'),dict):result['draftCursor']=prior['draftCursor']
    credentials=site.get('_secrets',{})
    can_connect=(site.get('connectionType')=='connector' and site.get('connectorUrl') and credentials.get('secret')) or (site.get('connectionType')=='wordpress' and site.get('wpUser') and credentials.get('wpPassword')) or (site.get('connectionType')=='ikas' and (credentials.get('ikasMcpToken') or credentials.get('ikasClientId') and credentials.get('ikasClientSecret')))
    readiness=engine.publication_readiness(site)
    connection_failed=False
    if can_connect and (not readiness['ready'] or _connection_recheck_due(site,prior)):
        try:
            _current(site_id,fingerprint)
            engine.test_connection(site_id)
            refreshed=engine.publication_readiness(site_id)
            result['actions'].append({'kind':'connection','state':'verified' if refreshed['ready'] else 'waiting_publication_proof'})
        except Exception as exc:
            connection_failed=True
            result['errors'].append({'kind':'connection','message':'Bağlantı doğrulanamadı; adres, anahtar ve hedef kurulumunu kontrol edin.','errorType':type(exc).__name__})
        result['lastConnectionCheckAt']=now()
    _current(site_id,fingerprint)
    site=engine.get_site(site_id,True)
    if site.get('connectionType')=='ikas' and ikas.connection_ready(site) and not ikas.file_ready(site):result['actions'].append({'kind':'publication_proof',**_queue_ikas_probe(site)})
    pages=engine.inventory(site_id)
    if not pages or not site.get('profile'):
        result['actions'].append({'kind':'learning','runId':engine.new_run(site_id,'discovery'),'state':'queued'})
    elif (site.get('catalogCoverage') or {}).get('moreAvailable'):
        result['actions'].append({'kind':'catalog_continuation','runId':engine.new_run(site_id,'scan'),'state':'queued'})
    try:result['actions'].append({'kind':'ai_measurement',**_ensure_measurements(site)})
    except (ValueError,KeyError):result['actions'].append({'kind':'ai_measurement','state':'waiting_sources'})
    routes_ready=all(value['ready'] for value in _routes(site_id))
    if routes_ready:
        # Resume durable configuration waits after settings are repaired. Never
        # reconstruct a new content operation or re-create an uncertain publish.
        with db() as con:
            con.execute('BEGIN IMMEDIATE')
            _current_transaction(con,site_id,fingerprint)
            waiting=con.execute("SELECT id,kind,ref_id FROM jobs WHERE site_id=? AND status='waiting_config' AND kind IN ('run','publish')",(site_id,)).fetchall()
            resumed=0
            for job in waiting:
                if job['kind']=='publish':
                    content=con.execute('SELECT type,status,approved_at FROM contents WHERE id=? AND site_id=?',(job['ref_id'],site_id)).fetchone()
                    if connection_failed or not content or not content['approved_at'] or content['status']=='published' or not engine.publication_readiness(site,content['type'])['ready']:continue
                con.execute("UPDATE jobs SET status='queued',attempts=0,last_error=NULL,due_at=? WHERE id=? AND status='waiting_config'",(time.time(),job['id']))
                if job['kind']=='run':con.execute("UPDATE runs SET status='queued',error=NULL WHERE id=? AND status='waiting_config'",(job['ref_id'],))
                resumed+=1
            if resumed:result['actions'].append({'kind':'resume_configuration_wait','count':resumed,'state':'queued'})
        if not connection_failed and (not can_connect or engine.publication_readiness(site)['ready']):
            recovered=_recover_failed(site,fingerprint)
            if recovered:result['actions'].append({'kind':'recover_transient_failure','count':len(recovered),'jobs':recovered,'state':'queued'})
        if not connection_failed and engine.publication_readiness(site)['ready'] and site.get('publishMode')=='auto':
            cursor=prior.get('draftCursor') if isinstance(prior.get('draftCursor'),dict) else {}
            with db() as con:
                sql="SELECT id,created_at,data FROM contents WHERE site_id=? AND status='draft' AND json_extract(data,'$.origin')='ai'"
                params=[site_id]
                if isinstance(cursor.get('createdAt'),str) and isinstance(cursor.get('id'),str):
                    sql+=' AND (created_at>? OR (created_at=? AND id>?))'
                    params.extend([cursor['createdAt'],cursor['createdAt'],cursor['id']])
                drafts=[dict(row) for row in con.execute(sql+' ORDER BY created_at,id LIMIT 20',params)]
                if not drafts and cursor:
                    drafts=[dict(row) for row in con.execute("SELECT id,created_at,data FROM contents WHERE site_id=? AND status='draft' AND json_extract(data,'$.origin')='ai' ORDER BY created_at,id LIMIT 20",(site_id,))]
            queued_drafts=0
            for draft in drafts:
                identifier=draft['id']
                _current(site_id,fingerprint)
                result['draftCursor']={'createdAt':draft['created_at'],'id':identifier}
                try:
                    outcome=engine.queue_automatic_content(site_id,identifier)
                except (NetworkError,engine.NeedsConfig):
                    result['actions'].append({'kind':'publication','contentId':identifier,'state':'waiting_config','reason':'Kaynak/bağlantı kontrolü geçici olarak tamamlanamadı; taslak korunuyor.'})
                    continue
                except ValueError:
                    # A retired link or invalid old draft must not starve the
                    # later valid drafts; its quality gate is never bypassed.
                    reason='Otomatik kaynak/kalite kontrolü başarısız; içerik korunarak incelemeye ayrıldı ve otomatik onaylanmadı.'
                    with db() as con:
                        con.execute('BEGIN IMMEDIATE')
                        _current_transaction(con,site_id,fingerprint)
                        changed=con.execute("UPDATE contents SET status='failed',last_error=?,updated_at=? WHERE id=? AND site_id=? AND status='draft' AND data=? AND json_extract(data,'$.origin')='ai'",(reason,now(),identifier,site_id,draft['data']))
                    result['actions'].append({'kind':'publication','contentId':identifier,'state':'manual_review' if changed.rowcount else 'changed','reason':reason if changed.rowcount else 'İçerik işlem sırasında değişti; güncel kayıt korunuyor.'})
                    continue
                if outcome.get('queued'):
                    result['actions'].append({'kind':'publication','contentId':identifier,'state':'queued'})
                    queued_drafts+=1
                    if queued_drafts>=5:break
    _current(site_id,fingerprint)
    result['state']='ready' if engine.publication_readiness(site)['ready'] and all(value['ready'] for value in _routes(site_id)) else 'needs_setup'
    with db() as con:
        interval=300 if (site.get('catalogCoverage') or {}).get('moreAvailable') else 3600 if result['state']=='ready' else 900
        con.execute('UPDATE autonomy_states SET data=?,next_check=?,updated_at=? WHERE site_id=? AND fingerprint=?',(dump(result),time.time()+interval,now(),site_id,fingerprint))
    if result['actions']!=prior.get('actions') or result['errors']!=prior.get('errors'):activity(site_id,'Otomatik proje kontrolü',f"{len(result['actions'])} adım değerlendirildi · {result['state']}",'info' if not result['errors'] else 'warning')
    return result

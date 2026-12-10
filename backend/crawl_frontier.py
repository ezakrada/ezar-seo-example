"""Bounded durable URL frontier; repeated scans advance instead of resampling."""
import re
import time
from urllib.parse import parse_qsl,urlsplit,unquote

from .db import db,now

MAX_PAGES=20000
MAX_SITEMAPS=500


def init_schema():
    with db() as con:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS crawl_frontier(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,url TEXT NOT NULL,kind TEXT NOT NULL,role INTEGER NOT NULL DEFAULT 4,depth INTEGER NOT NULL DEFAULT 0,first_seen TEXT NOT NULL,last_attempt REAL NOT NULL DEFAULT 0,last_success REAL NOT NULL DEFAULT 0,last_error TEXT,PRIMARY KEY(site_id,url,kind));
        CREATE INDEX IF NOT EXISTS crawl_frontier_next ON crawl_frontier(site_id,kind,last_attempt);
        ''')


def open_frontier(site):
    with db() as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sites'").fetchone():return None
        row=con.execute('SELECT id FROM sites WHERE id=?',(site['id'],)).fetchone()
    # The extraction helpers also support ephemeral callers and test fixtures.
    if not row:return None
    init_schema()
    return Frontier(site)


class Frontier:
    def __init__(self,site):
        self.site=site
        self.site_id=site['id']
        self.records={}
        self._refresh()

    def _refresh(self):
        with db() as con:
            self.records={(row['url'],row['kind']):dict(row) for row in con.execute('SELECT * FROM crawl_frontier WHERE site_id=?',(self.site_id,))}

    def _url(self,url):
        from . import engine
        try:
            parsed=urlsplit(url)
            if not engine.same_origin(self.site['url'],url) or parsed.username or parsed.password or len(url)>2000:return None
            if any(re.search(r'pass|secret|token|session|auth|nonce|api.?key',key,re.I) for key,_ in parse_qsl(parsed.query)):return None
            path=unquote(unquote(parsed.path)).casefold()
            if re.search(r'/(?:cart|basket|checkout|sepet|odeme|ödeme|login|logout|wp-admin|wp-login(?:\.php)?|hesabim|hesabım|account|oauth|auth|session|register|kayit|uye-girisi|password|reset-password|password-reset|sifre-sifirla|şifre-sıfırla)(?:/|$)',path,re.I):return None
            if re.search(r'\.(?:jpe?g|png|gif|svg|webp|pdf|zip|mp4|css|js|woff2?)$',parsed.path,re.I):return None
            return engine.canonical_url(url)
        except (ValueError,TypeError):return None

    def admit(self,urls,*,hints=None,kind='page',depth=0):
        from . import site_fetch
        existing=sum(record['kind']==kind for record in self.records.values())
        limit=MAX_PAGES if kind=='page' else MAX_SITEMAPS
        added=[]
        with db() as con:
            for candidate in urls:
                url=self._url(candidate)
                if not url or (url,kind) in self.records:continue
                if existing>=limit:break
                if kind=='sitemap' and depth>site_fetch.SITEMAP_MAX_DEPTH:continue
                record={'url':url,'kind':kind,'role':site_fetch.page_role(url,hints),'depth':depth,'last_attempt':0,'last_success':0,'last_error':None}
                con.execute('INSERT OR IGNORE INTO crawl_frontier(site_id,url,kind,role,depth,first_seen) VALUES(?,?,?,?,?,?)',(self.site_id,url,kind,record['role'],depth,now()))
                self.records[(url,kind)]=record
                added.append(url)
                existing+=1
        return added

    def attempted(self,url,*,kind='page',success=False,error=None):
        url=self._url(url)
        if not url:return
        if (url,kind) not in self.records:self.admit([url],kind=kind)
        stamp=time.time()
        with db() as con:
            con.execute('UPDATE crawl_frontier SET last_attempt=?,last_success=CASE WHEN ? THEN ? ELSE last_success END,last_error=? WHERE site_id=? AND url=? AND kind=?',(stamp,int(success),stamp,None if success else str(error or 'Sayfa doğrulanamadı.')[:250],self.site_id,url,kind))
        if (url,kind) in self.records:self.records[(url,kind)].update(last_attempt=stamp,last_success=stamp if success else self.records[(url,kind)]['last_success'],last_error=None if success else str(error or '')[:250])

    def sitemap_candidates(self):
        return [(record['url'],record['depth']) for record in self.records.values() if record['kind']=='sitemap']

    def rank(self,url,kind='page'):
        record=self.records.get((url,kind),{})
        return record.get('last_attempt',0)

    def candidates(self,limit=1000):
        records=[record for record in self.records.values() if record['kind']=='page']
        return [record['url'] for record in sorted(records,key=lambda record:(record['last_attempt'],record['role'],record['url']))[:limit]]

    def select(self,urls,counts,hints=None):
        from . import site_fetch
        available=list(dict.fromkeys(urls))
        if not available:raise ValueError('Tarama kuyruğu boş.')
        # Unseen URLs come before an already visited homepage or product. After
        # coverage, select the oldest attempt while retaining first-pass roles.
        unseen=[url for url in available if not self.rank(url)]
        if unseen:return site_fetch.next_crawl_url(unseen,counts,hints)
        oldest=min(self.rank(url) for url in available)
        window=[url for url in available if self.rank(url)<=oldest+1]
        return site_fetch.next_crawl_url(window,counts,hints)

    def progress(self):
        records=[record for record in self.records.values() if record['kind']=='page']
        return {'mode':'progressive_public_crawl','discovered':len(records),'read':sum(record['last_success']>0 for record in records),'pending':sum(record['last_success']==0 for record in records),'attempted':sum(record['last_attempt']>0 for record in records),'urlLimit':MAX_PAGES,'limitReached':len(records)>=MAX_PAGES,'complete':False,'notice':'Keşfedilen herkese açık URL’ler aşamalı okunur. Robots, oturum, erişim ve kaynak sınırları nedeniyle tüm internet içeriğinin okunduğu varsayılmaz.'}


def report(site_id):
    from . import engine
    frontier=open_frontier(engine.get_site(site_id))
    return frontier.progress() if frontier else {}

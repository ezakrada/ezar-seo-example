"""Kurgusal, dış servise bağlanmayan ilk kurulum verileri."""
from .db import db, dump, now

def seed_demo():
    stamp = now()
    site = {"name":"EZAR.TR Demo Mağaza","url":"https://store.example.test","platform":"custom","industry":"Örnek ev ürünleri","description":"Tamamen kurgusal mağaza ve içerik çalışma alanı.","locations":[],"keywords":["örnek ürün rehberi"],"competitors":[],"connectionType":"readonly","connectorUrl":"","wpUser":"","autopilot":False,"monitorEnabled":False,"scanIntervalMinutes":60,"lastMonitorAt":None,"publishMode":"review","dailyLimit":1,"runHour":9,"runHours":[9],"timezone":"Europe/Istanbul","status":"pending","lastScan":None,"healthScore":None,"ikasStorefrontId":"","ikasAuthMode":"oauth","aiRouting":{}}
    content = {"title":"Demo ürün seçimi rehberi","slug":"demo-urun-secimi","html":"<h2>Örnek içerik</h2><p>Bu taslak, EZAR.TR örnek uygulamasının içerik düzenleme akışını göstermek için hazırlanmıştır. Ürün, müşteri veya performans iddiası içermez.</p>","excerpt":"Kurgusal ürün kataloğu için örnek içerik taslağı.","metaTitle":"Demo ürün seçimi rehberi","metaDescription":"EZAR.TR örnek çalışma alanında içerik inceleme ve yayın takvimi akışlarını gösteren kurgusal bir taslak.","coverImage":"","sources":[]}
    with db() as con:
        if con.execute("SELECT 1 FROM sites LIMIT 1").fetchone(): return
        con.execute("INSERT INTO sites(id,data,secrets,created_at) VALUES(?,?,?,?)", ("demo-store",dump(site),"{}",stamp))
        con.execute("INSERT INTO contents(id,site_id,status,type,data,body_hash,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)", ("demo-article","demo-store","draft","blog",dump(content),"demo-only",stamp,stamp))
        con.execute("INSERT INTO activities(site_id,title,detail,kind,created_at) VALUES(?,?,?,?,?)", ("demo-store","Örnek çalışma alanı hazır","Tüm kayıtlar kurgusaldır. Ağ erişimi ve otomatik yayın kapalıdır.","info",stamp))

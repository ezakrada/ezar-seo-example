"""Beyaz etiketli aylık müşteri raporu.

Ajans markası (ad, logo, renk, iletişim) tüm müşteri raporlarında kullanılır;
her site için müşteri adı ve kısa bir ay notu ayrıca saklanabilir. Rapor yalnızca
panelde zaten bulunan verilerden üretilir, hiçbir dış servise istek atmaz ve
yazdırılabilir (PDF olarak kaydedilebilir) bir HTML sayfası olarak sunulur.
"""
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from html import escape
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .db import db, dump, now

MONTHS = ("Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık")
DEFAULT_BRANDING = {"agencyName": "EZAR.TR", "logoUrl": "", "primaryColor": "#2556d8", "contactEmail": "", "contactPhone": "",
                    "website": "", "footerNote": "Bu rapor EZAR.TR SEO Paneli verileriyle hazırlanmıştır."}
BRANDING_LIMITS = {"agencyName": 80, "logoUrl": 500, "primaryColor": 7, "contactEmail": 120, "contactPhone": 40, "website": 200, "footerNote": 300}
SITE_LIMITS = {"clientName": 120, "monthNote": 1500}
EVENT_NAMES = {"new": "Yeni sayfa/ürün", "changed": "Güncellenen sayfa/ürün", "retired": "Yayından kalkan sayfa/ürün"}


class ReportError(ValueError):
    pass


class NotFound(LookupError):
    pass


def init_schema():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS report_branding(id TEXT PRIMARY KEY,data TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS site_report_settings(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,data TEXT NOT NULL,updated_at TEXT NOT NULL);
        """)


def _https_url(value, field):
    if not value:
        return ""
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or any(ord(ch) < 33 for ch in value):
        raise ReportError(f"{field} https:// ile başlayan geçerli bir adres olmalıdır.")
    return value


def _clean_text(payload, limits):
    if not isinstance(payload, dict) or set(payload) - set(limits):
        raise ReportError("Beklenmeyen alanlar: " + ", ".join(sorted(set(payload or {}) - set(limits))) if isinstance(payload, dict) else "Geçersiz veri.")
    cleaned = {}
    for key, value in payload.items():
        if not isinstance(value, str):
            raise ReportError(f"{key} metin olmalıdır.")
        value = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", value).strip()
        if len(value) > limits[key]:
            raise ReportError(f"{key} en fazla {limits[key]} karakter olabilir.")
        cleaned[key] = value
    return cleaned


def branding():
    init_schema()
    with db() as con:
        row = con.execute("SELECT data FROM report_branding WHERE id='agency'").fetchone()
    return {**DEFAULT_BRANDING, **(json.loads(row["data"]) if row else {})}


def save_branding(payload):
    cleaned = _clean_text(payload, BRANDING_LIMITS)
    if "primaryColor" in cleaned and not re.fullmatch(r"#[0-9a-fA-F]{6}", cleaned["primaryColor"]):
        raise ReportError("Ana renk #RRGGBB biçiminde olmalıdır.")
    if "logoUrl" in cleaned:
        cleaned["logoUrl"] = _https_url(cleaned["logoUrl"], "Logo adresi")
    if "website" in cleaned:
        cleaned["website"] = _https_url(cleaned["website"], "Web sitesi")
    if cleaned.get("contactEmail") and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", cleaned["contactEmail"]):
        raise ReportError("İletişim e-postası geçerli değil.")
    if "agencyName" in cleaned and not cleaned["agencyName"]:
        raise ReportError("Ajans adı boş olamaz.")
    merged = {**branding(), **cleaned}
    with db() as con:
        con.execute("INSERT INTO report_branding VALUES('agency',?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at",
                    (dump({key: merged[key] for key in BRANDING_LIMITS}), now()))
    return branding()


def _site(con, site_id):
    row = con.execute("SELECT id,data FROM sites WHERE id=?", (site_id,)).fetchone()
    if not row:
        raise NotFound("Site bulunamadı.")
    return {**json.loads(row["data"]), "id": row["id"]}


def site_settings(site_id):
    init_schema()
    with db() as con:
        site = _site(con, site_id)
        row = con.execute("SELECT data FROM site_report_settings WHERE site_id=?", (site_id,)).fetchone()
    return {"clientName": site.get("name") or "", "monthNote": "", **(json.loads(row["data"]) if row else {})}


def save_site_settings(site_id, payload):
    cleaned = _clean_text(payload, SITE_LIMITS)
    merged = {**site_settings(site_id), **cleaned}
    with db() as con:
        con.execute("INSERT INTO site_report_settings VALUES(?,?,?) ON CONFLICT(site_id) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at",
                    (site_id, dump({key: merged[key] for key in SITE_LIMITS}), now()))
    return site_settings(site_id)


def _zone(site):
    try:
        return ZoneInfo(site.get("timezone") or "Europe/Istanbul")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Europe/Istanbul")


def _month(value, zone):
    if value in (None, ""):
        today = datetime.now(zone).date().replace(day=1)
        start = (today - timedelta(days=1)).replace(day=1)  # Varsayılan: tamamlanan son ay.
    else:
        if not isinstance(value, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value):
            raise ReportError("Ay YYYY-AA biçiminde olmalıdır (ör. 2026-11).")
        start = date(int(value[:4]), int(value[5:]), 1)
        if start > datetime.now(zone).date():
            raise ReportError("Gelecekteki bir ay için rapor hazırlanamaz.")
    end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return start, end


def _utc(day, zone):
    return datetime(day.year, day.month, day.day, tzinfo=zone).astimezone(timezone.utc).isoformat()


def _search_console(con, site_id, start, end):
    row = con.execute("SELECT binding,data FROM google_sc_snapshots WHERE site_id=?", (site_id,)).fetchone() if _has_table(con, "google_sc_snapshots") else None
    if not row:
        return {"available": False}
    from . import google_integration
    if row["binding"] != google_integration.binding(site_id):
        # Mülk veya hesap değiştiyse eski görüntü bu siteye ait sayılmaz (Search Console özetiyle aynı kural).
        return {"available": False, "stale": True}
    rows = json.loads(row["data"]).get("rows") or []
    previous_start = (start - timedelta(days=1)).replace(day=1)

    def window(first, last):
        totals, pages, queries = defaultdict(float), defaultdict(lambda: defaultdict(float)), defaultdict(lambda: defaultdict(float))
        days = set()
        for item in rows:
            dims = item.get("dimensions") or {}
            day = dims.get("date")
            if not isinstance(day, str) or not first.isoformat() <= day < last.isoformat():
                continue
            days.add(day)
            for key in ("clicks", "impressions"):
                totals[key] += item.get(key) or 0
            totals["positionWeight"] += (item.get("position") or 0) * (item.get("impressions") or 0)
            for bucket, name in ((pages, dims.get("page")), (queries, dims.get("query"))):
                if name:
                    bucket[name]["clicks"] += item.get("clicks") or 0
                    bucket[name]["impressions"] += item.get("impressions") or 0
        clicks, impressions = totals["clicks"], totals["impressions"]
        top = lambda bucket: [{"name": name, "clicks": int(value["clicks"]), "impressions": int(value["impressions"])}  # noqa: E731
                              for name, value in sorted(bucket.items(), key=lambda pair: (-pair[1]["clicks"], -pair[1]["impressions"]))[:10]]
        return {"days": len(days), "clicks": int(clicks), "impressions": int(impressions),
                "ctr": round(clicks / impressions, 4) if impressions else None,
                "position": round(totals["positionWeight"] / impressions, 1) if impressions else None,
                "topPages": top(pages), "topQueries": top(queries)}

    current, previous = window(start, end), window(previous_start, start)
    return {"available": current["days"] > 0, "current": current, "previous": previous if previous["days"] else None}


def _has_table(con, name):
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def _commerce(con, site_id):
    if not _has_table(con, "commerce_snapshots"):
        return None
    row = con.execute("SELECT data,synced_at,source FROM commerce_snapshots WHERE site_id=?", (site_id,)).fetchone()
    if not row:
        return None
    from .commerce import catalog
    data = json.loads(row["data"])
    audit = catalog.audit(data["products"], data["categories"])
    return {"syncedAt": row["synced_at"], "source": row["source"], "score": audit["summary"]["score"], "summary": audit["summary"],
            "topIssues": [{"title": issue["title"], "count": issue["count"], "severity": issue["severity"]} for issue in audit["issues"][:5]]}


def build(site_id, month=None):
    """Seçilen ay için müşteri raporunun verisini hazırlar (JSON)."""
    init_schema()
    with db() as con:
        site = _site(con, site_id)
        zone = _zone(site)
        start, end = _month(month, zone)
        since, until = _utc(start, zone), _utc(end, zone)
        published = [dict(row) for row in con.execute(
            "SELECT id,data,published_at,published_url FROM contents WHERE site_id=? AND status='published' AND published_at>=? AND published_at<? ORDER BY published_at",
            (site_id, since, until))]
        created = con.execute("SELECT COUNT(*) FROM contents WHERE site_id=? AND created_at>=? AND created_at<?", (site_id, since, until)).fetchone()[0]
        approved = con.execute("SELECT COUNT(*) FROM contents WHERE site_id=? AND approved_at>=? AND approved_at<?", (site_id, since, until)).fetchone()[0]
        scheduled = con.execute("SELECT COUNT(*) FROM contents WHERE site_id=? AND status='scheduled' AND scheduled_at>=?", (site_id, until)).fetchone()[0]
        events = {row["event"]: row["total"] for row in con.execute(
            "SELECT event,COUNT(*) AS total FROM inventory_events WHERE site_id=? AND detected_at>=? AND detected_at<? GROUP BY event", (site_id, since, until))}
        runs = {row["status"]: row["total"] for row in con.execute(
            "SELECT status,COUNT(*) AS total FROM runs WHERE site_id=? AND created_at>=? AND created_at<? GROUP BY status", (site_id, since, until))}
        activities = [{"title": row["title"], "detail": row["detail"], "at": row["created_at"]} for row in con.execute(
            "SELECT title,detail,created_at FROM activities WHERE site_id=? AND created_at>=? AND created_at<? AND kind!='error' ORDER BY id DESC LIMIT 8",
            (site_id, since, until))]
        search = _search_console(con, site_id, start, end)
        commerce = _commerce(con, site_id)
    settings = site_settings(site_id)
    items = []
    for row in published:
        data = json.loads(row["data"])
        items.append({"title": str(data.get("title") or "Başlıksız içerik")[:200], "url": row["published_url"] or "", "publishedAt": row["published_at"]})
    highlights = []
    if items:
        highlights.append(f"{len(items)} yeni içerik yayımlandı.")
    if search.get("available") and search.get("previous") and search["previous"]["clicks"]:
        change = (search["current"]["clicks"] - search["previous"]["clicks"]) / search["previous"]["clicks"]
        highlights.append(f"Organik tıklamalar önceki aya göre %{abs(change) * 100:.0f} {'arttı' if change >= 0 else 'azaldı'}.")
    if events.get("new"):
        highlights.append(f"Sitede {events['new']} yeni sayfa veya ürün tespit edilip izlemeye alındı.")
    if commerce and commerce.get("score") is not None:
        highlights.append(f"Katalog SEO puanı {commerce['score']}/100.")
    return {
        "siteId": site_id, "siteName": site.get("name") or "", "siteUrl": site.get("url") or "", "clientName": settings["clientName"],
        "monthNote": settings["monthNote"], "month": start.strftime("%Y-%m"), "monthLabel": f"{MONTHS[start.month - 1]} {start.year}",
        "timezone": str(zone), "generatedAt": now(), "branding": branding(), "highlights": highlights,
        "content": {"published": items, "publishedCount": len(items), "created": created, "approved": approved, "scheduledNext": scheduled},
        "inventory": {key: events.get(key, 0) for key in EVENT_NAMES},
        "runs": {"completed": runs.get("completed", 0), "failed": runs.get("failed", 0), "total": sum(runs.values())},
        "searchConsole": search, "commerce": commerce, "activities": activities,
        "limitations": ["Arama verileri Google Search Console'un panelde eşitlenen son görüntüsünden hesaplanır; Google verileri 2–3 gün gecikmeli olabilir.",
                        "Katalog puanı raporun hazırlandığı andaki son katalog görüntüsünü yansıtır."],
    }


def _number(value, digits=0):
    if value is None:
        return "—"
    text = f"{value:,.{digits}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return text


def _local(value, zone):
    try:
        moment = datetime.fromisoformat(value).astimezone(ZoneInfo(zone))
    except (TypeError, ValueError):
        return ""
    return f"{moment.day} {MONTHS[moment.month - 1]} {moment.year}"


def _delta(current, previous):
    if not previous:
        return ""
    change = (current - previous) / previous * 100
    arrow = "▲" if change >= 0 else "▼"
    return f'<small class="{"up" if change >= 0 else "down"}">{arrow} %{abs(change):.0f} önceki aya göre</small>'


def render_html(report):
    """Raporu kendi içinde stil barındıran, yazdırılabilir HTML olarak üretir. Tüm değerler kaçışlanır."""
    e = lambda value: escape(str(value if value is not None else ""), quote=True)  # noqa: E731
    brand = report["branding"]
    color = brand["primaryColor"] if re.fullmatch(r"#[0-9a-fA-F]{6}", brand.get("primaryColor") or "") else "#2556d8"
    logo = f'<img src="{e(brand["logoUrl"])}" alt="{e(brand["agencyName"])}" class="logo" referrerpolicy="no-referrer">' if brand.get("logoUrl") else f'<div class="wordmark">{e(brand["agencyName"])}</div>'
    search = report["searchConsole"]
    parts = []
    if report["highlights"]:
        parts.append('<section><h2>Ayın özeti</h2><ul class="highlights">' + "".join(f"<li>{e(item)}</li>" for item in report["highlights"]) + "</ul></section>")
    if report["monthNote"]:
        parts.append(f'<section class="note"><h2>Ajans notu</h2><p>{e(report["monthNote"]).replace(chr(10), "<br>")}</p></section>')
    if search.get("available"):
        current, previous = search["current"], search.get("previous") or {}
        parts.append('<section><h2>Organik arama performansı</h2><div class="kpis">'
                     f'<div><span>Tıklama</span><strong>{_number(current["clicks"])}</strong>{_delta(current["clicks"], previous.get("clicks"))}</div>'
                     f'<div><span>Gösterim</span><strong>{_number(current["impressions"])}</strong>{_delta(current["impressions"], previous.get("impressions"))}</div>'
                     f'<div><span>Tıklama oranı</span><strong>{"—" if current["ctr"] is None else "%" + _number(current["ctr"] * 100, 1)}</strong></div>'
                     f'<div><span>Ortalama konum</span><strong>{_number(current["position"], 1)}</strong></div></div>')
        for key, label in (("topQueries", "En çok tıklanan aramalar"), ("topPages", "En çok tıklanan sayfalar")):
            if current[key]:
                parts.append(f'<h3>{label}</h3><table><thead><tr><th>{"Arama" if key == "topQueries" else "Sayfa"}</th><th>Tıklama</th><th>Gösterim</th></tr></thead><tbody>'
                             + "".join(f'<tr><td>{e(item["name"])}</td><td>{_number(item["clicks"])}</td><td>{_number(item["impressions"])}</td></tr>' for item in current[key][:5])
                             + "</tbody></table>")
        parts.append("</section>")
    else:
        parts.append('<section><h2>Organik arama performansı</h2><p class="muted">Bu ay için Search Console verisi bulunmuyor. Google bağlantısı kurulduğunda tıklama, gösterim ve konum bilgileri bu bölümde yer alır.</p></section>')
    content = report["content"]
    rows = "".join(f'<tr><td>{e(item["title"])}</td><td>{e(_local(item["publishedAt"], report["timezone"]))}</td><td class="url">{e(item["url"])}</td></tr>' for item in content["published"][:30])
    parts.append('<section><h2>İçerik çalışmaları</h2><div class="kpis">'
                 f'<div><span>Yayımlanan</span><strong>{content["publishedCount"]}</strong></div><div><span>Hazırlanan taslak</span><strong>{content["created"]}</strong></div>'
                 f'<div><span>Onaylanan</span><strong>{content["approved"]}</strong></div><div><span>Sonraki aya planlı</span><strong>{content["scheduledNext"]}</strong></div></div>'
                 + (f'<table><thead><tr><th>Başlık</th><th>Tarih</th><th>Adres</th></tr></thead><tbody>{rows}</tbody></table>' if rows else '<p class="muted">Bu ay yayımlanan içerik yok.</p>')
                 + "</section>")
    inventory = report["inventory"]
    parts.append('<section><h2>Site takibi</h2><div class="kpis">' + "".join(f'<div><span>{e(label)}</span><strong>{inventory[key]}</strong></div>' for key, label in EVENT_NAMES.items())
                 + f'<div><span>Tamamlanan otomasyon</span><strong>{report["runs"]["completed"]}</strong></div></div></section>')
    commerce = report.get("commerce")
    if commerce:
        issues = "".join(f'<li><b>{e(item["count"])}</b> {e(item["title"])}</li>' for item in commerce["topIssues"])
        parts.append(f'<section><h2>E-ticaret katalog sağlığı</h2><div class="kpis"><div><span>Katalog SEO puanı</span><strong>{e(commerce["score"] if commerce["score"] is not None else "—")}</strong></div>'
                     f'<div><span>Aktif ürün</span><strong>{e(commerce["summary"]["activeProducts"])}</strong></div></div>'
                     + (f'<h3>Öncelikli düzeltmeler</h3><ul class="issues">{issues}</ul>' if issues else "") + "</section>")
    if report["activities"]:
        parts.append('<section><h2>Öne çıkan çalışmalar</h2><ul class="activities">' + "".join(
            f'<li><b>{e(item["title"])}</b>{(" · " + e(item["detail"][:200])) if item["detail"] else ""}<small>{e(_local(item["at"], report["timezone"]))}</small></li>' for item in report["activities"]) + "</ul></section>")
    contact = " · ".join(e(value) for value in (brand.get("contactEmail"), brand.get("contactPhone"), brand.get("website")) if value)
    title = f'{report["clientName"] or report["siteName"]} · {report["monthLabel"]} SEO raporu'
    return f"""<!doctype html><html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<title>{e(title)}</title><style>
:root{{--brand:{color}}}*{{box-sizing:border-box}}body{{margin:0;font-family:Inter,system-ui,-apple-system,"Segoe UI",sans-serif;color:#14213d;background:#f4f6fa}}
main{{max-width:900px;margin:24px auto;background:#fff;border-radius:18px;overflow:hidden;box-shadow:0 10px 40px #14213d14}}
header{{padding:36px 44px;background:var(--brand);color:#fff;display:flex;justify-content:space-between;align-items:center;gap:24px}}
header h1{{margin:6px 0 0;font-size:28px;letter-spacing:-.5px}}header p{{margin:4px 0 0;opacity:.85}}.logo{{max-height:48px;max-width:180px;background:#fff;border-radius:8px;padding:6px}}.wordmark{{font-weight:800;font-size:20px}}
.content{{padding:32px 44px}}section{{margin-bottom:30px;break-inside:avoid}}h2{{font-size:18px;margin:0 0 14px;padding-bottom:8px;border-bottom:2px solid var(--brand)}}h3{{font-size:14px;margin:18px 0 8px;color:#41536b}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}}.kpis div{{border:1px solid #e3e8f0;border-radius:12px;padding:12px 14px}}.kpis span{{display:block;font-size:12px;color:#5b6b82}}.kpis strong{{font-size:24px}}
small.up{{display:block;color:#0f7a4a;font-size:11px}}small.down{{display:block;color:#b42318;font-size:11px}}table{{width:100%;border-collapse:collapse;font-size:13px}}th{{text-align:left;color:#5b6b82;font-size:11px;text-transform:uppercase;padding:6px 8px;border-bottom:1px solid #e3e8f0}}
td{{padding:7px 8px;border-bottom:1px solid #f0f3f8;vertical-align:top}}td.url{{word-break:break-all;color:#5b6b82;font-size:12px}}ul{{padding-left:20px}}li{{margin:5px 0}}.activities li small{{display:block;color:#7a889c;font-size:11px}}
.highlights li{{font-size:15px}}.note p{{background:#f6f8fc;border-left:4px solid var(--brand);padding:12px 16px;border-radius:8px;margin:0}}.muted{{color:#6b7a90}}
footer{{padding:20px 44px;border-top:1px solid #e3e8f0;font-size:12px;color:#6b7a90;display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap}}.limits{{font-size:11px;color:#8794a8;padding:0 44px 24px}}
.print{{text-align:center;font-size:12px;color:#6b7a90;margin:0 0 24px}}
@media print{{body{{background:#fff}}main{{margin:0;box-shadow:none;border-radius:0;max-width:none}}.print{{display:none}}header{{-webkit-print-color-adjust:exact;print-color-adjust:exact}}}}
</style></head><body><main><header><div><p>{e(report["monthLabel"])} · Aylık SEO raporu</p><h1>{e(report["clientName"] or report["siteName"])}</h1><p>{e(report["siteUrl"])}</p></div>{logo}</header>
<div class="content">{"".join(parts)}</div><div class="limits">{"<br>".join(e(item) for item in report["limitations"])}</div>
<footer><span>{e(brand["agencyName"])}{(" · " + contact) if contact else ""}</span><span>{e(brand["footerNote"])}</span></footer></main>
<p class="print">Yazdırmak veya PDF olarak kaydetmek için tarayıcının Yazdır komutunu kullanın (Ctrl+P / ⌘P).</p></body></html>"""

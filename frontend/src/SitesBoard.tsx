import { useEffect, useId, useMemo, useRef, useState } from 'react'
import type { CSSProperties } from 'react'
import { Activity, ArrowDownUp, ArrowUpRight, Check, ChevronDown, CircleAlert, Clock3, Compass, Globe2, Grid2X2, Layers3, List, LoaderCircle, Minus, Pause, Play, Plus, RefreshCw, Search, ShieldCheck, Sparkles, Star, X } from 'lucide-react'
import { api, date, domain, patch, post } from './api'
import './site-board.css'

type Row = Record<string, any>
type BulkAction = 'discover' | 'scan' | 'pause' | 'resume' | 'optimize'
type BulkResult = { siteId: string; ok?: boolean; status: string; runId?: string; message?: string; error?: string }
type Props = { sites: Row[]; loading: boolean; onAdd: () => void; onSite: (site: Row) => void; onChanged: () => void; onRun?: (site: Row, action: string) => void }

const ACTIONS: Record<BulkAction, { label: string; title: string; description: string; note: string; icon: typeof Compass }> = {
  discover: { label: 'Araştır', title: 'Siteleri yeniden tanı', description: 'Seçtiğin sitelerin sayfaları, ürünleri ve hizmetleri kendi kaynaklarından incelenir. Her site için ayrı bir araştırma kaydı açılır.', note: 'Yapılandırılmış AI ve çıkarım servisleri kullanılabilir. Sağlayıcı kullanımına göre ücret oluşabilir.', icon: Compass },
  scan: { label: 'Tara', title: 'Site envanterlerini yenile', description: 'Seçtiğin sitelerin sayfaları ve bağlı içerik envanterleri kontrol edilir. Yeni ürünler ve içerik değişiklikleri sitelerin kendi alanına kaydedilir.', note: 'Gerekirse yapılandırılmış çıkarım servisleri kullanılabilir. Her sitenin tarama kurallarına uyulur.', icon: RefreshCw },
  pause: { label: 'Duraklat', title: 'Günlük akışı duraklat', description: 'Seçtiğin sitelerin zamanlanmış izleme ve otomatik çalışma ayarları duraklatılır.', note: 'Başlamış çalışmalar ve elle kuyruğa aldığın işlemler devam eder. İçerikler silinmez.', icon: Pause },
  resume: { label: 'Sürdür', title: 'Günlük akışı sürdür', description: 'Daha önce duraklattığın sitelerin izleme ve otomatik çalışma ayarları önceki durumuna döner.', note: 'Yayın modu değiştirilmez. Önceden etkin olmayan bir ayar kendiliğinden açılmaz.', icon: Play },
  optimize: { label: 'SEO çalışması', title: 'Siteye özel SEO çalışması başlat', description: 'Her site için ayrı kaynak araştırması, rakip değerlendirmesi ve içerik çalışması hazırlanır.', note: 'Seçili sağlayıcıların kullanımına göre ücret oluşabilir. İşlem sonuçları site bazında takip edilir.', icon: Sparkles },
}

function measured(value: unknown): number | null { return typeof value === 'number' && Number.isFinite(value) ? value : null }
function profileProducts(site: Row): number | null { return Array.isArray(site.profile?.products) ? site.profile.products.length : null }
function hasAttention(site: Row) { return !!(site.profileError || site.crawlError || site.connectionError || ['error', 'failed', 'pending'].includes(site.status)) }
function automationActive(site: Row) { return !!(site.autopilot || site.monitorEnabled) }
function initials(site: Row) { return String(site.name || domain(site.url) || 'S').trim().split(/\s+/).map((part: string) => part[0]).slice(0, 2).join('').toLocaleUpperCase('tr') }
function siteStatus(site: Row) {
  if (['error', 'failed'].includes(site.status) || site.crawlError || site.connectionError) return { label: 'Kontrol gerekiyor', tone: 'attention' }
  if (site.status === 'connected') return { label: 'Bağlı', tone: 'connected' }
  if (site.status === 'readonly') return { label: 'Okuma bağlı', tone: 'connected' }
  if (site.profile?.status === 'ready') return { label: 'Bilgisi öğrenildi', tone: 'learned' }
  return { label: site.profile ? 'Öğrenmeye devam ediyor' : 'Kurulum bekliyor', tone: 'pending' }
}
function resultSuccess(result: BulkResult) { return result.ok === true || (result.ok !== false && ['queued', 'paused', 'resumed'].includes(result.status)) }

function Choice({ checked, mixed, label, onClick, disabled = false }: { checked: boolean; mixed?: boolean; label: string; onClick: () => void; disabled?: boolean }) {
  return <button type="button" role="checkbox" aria-checked={mixed ? 'mixed' : checked} aria-label={label} disabled={disabled} onClick={onClick} className={`sb-choice ${checked || mixed ? 'is-checked' : ''}`}>{mixed ? <Minus size={13} strokeWidth={3} /> : checked ? <Check size={13} strokeWidth={3} /> : null}</button>
}

function ReviewDialog({ action, sites, busy, onClose, onConfirm }: { action: BulkAction; sites: Row[]; busy: boolean; onClose: () => void; onConfirm: () => void }) {
  const ref = useRef<HTMLDivElement>(null), previousFocus = useRef<HTMLElement | null>(null), titleId = useId(), copy = ACTIONS[action], Icon = copy.icon
  useEffect(() => {
    previousFocus.current = document.activeElement as HTMLElement
    ref.current?.focus()
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    function handleKey(event: KeyboardEvent) {
      if (event.key === 'Escape' && !busy) onClose()
      if (event.key !== 'Tab') return
      const controls = ref.current?.querySelectorAll<HTMLElement>('button:not([disabled]),a[href],[tabindex="0"]')
      if (!controls?.length) { event.preventDefault(); return }
      const first = controls[0], last = controls[controls.length - 1]
      if (event.shiftKey && (document.activeElement === first || document.activeElement === ref.current)) { event.preventDefault(); last.focus() }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus() }
    }
    document.addEventListener('keydown', handleKey)
    return () => { document.body.style.overflow = previousOverflow; document.removeEventListener('keydown', handleKey); previousFocus.current?.focus() }
  }, [busy, onClose])
  return <div className="sb-dialog-backdrop" onMouseDown={event => event.target === event.currentTarget && !busy && onClose()}><div className="sb-dialog" ref={ref} role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1}>
    <div className="sb-dialog-top"><span className="sb-dialog-symbol"><Icon size={25} /></span><button className="sb-icon" type="button" onClick={onClose} disabled={busy} aria-label="İşlem penceresini kapat"><X size={19} /></button></div>
    <h2 id={titleId}>{copy.title}</h2><p>{copy.description}</p>
    <div className="sb-review-sites"><span>{sites.length} web sitesi seçildi</span><div>{sites.map(site => <span key={site.id}><i>{initials(site)}</i>{site.name || domain(site.url)}{action === 'optimize' && <small>{site.publishMode === 'auto' ? 'Otomatik yayın' : 'Onay ile yayın'}</small>}</span>)}</div></div>
    <div className="sb-review-note"><ShieldCheck size={19} /><p>{copy.note}</p></div>
    {action === 'optimize' && <p className="sb-review-policy">Seçili {sites.filter(site => site.publishMode === 'auto').length} sitede otomatik yayın, {sites.filter(site => site.publishMode !== 'auto').length} sitede onay ile yayın ayarı var. Her sitenin mevcut yayın kuralları uygulanır; otomatik moddaki uygun içerikler hedef sitede yayımlanabilir.</p>}
    <footer><button type="button" className="sb-button sb-button--quiet" onClick={onClose} disabled={busy}>Vazgeç</button><button type="button" className="sb-button sb-button--mint" onClick={onConfirm} disabled={busy}>{busy ? <LoaderCircle size={16} className="sb-spin" /> : <Icon size={16} />}{busy ? 'İşlemler hazırlanıyor' : `${sites.length} site için ${action === 'pause' ? 'duraklat' : action === 'resume' ? 'sürdür' : 'başlat'}`}</button></footer>
  </div></div>
}

function identityColor(site: Row) { const value = String(site.id || site.url); return ['#245be8', '#267389', '#6257bf', '#3874bc'][Array.from(value).reduce((sum, char) => sum + char.charCodeAt(0), 0) % 4] }
function platformLabel(site: Row) { return ({ wordpress: 'WordPress', php: 'PHP', react: 'React', node: 'Node.js', ikas: 'ikas', static: 'Statik' } as Record<string,string>)[site.platform] || 'Özel altyapı' }
function workSchedule(site: Row) {
  if (site.autopilot) { const hour=measured(site.runHour); return hour===null?'Çalışma saati seçilmedi':`Her gün ${String(hour).padStart(2,'0')}:00` }
  if (site.monitorEnabled) { const minutes=measured(site.scanIntervalMinutes); return minutes===null?'Envanter izleme açık':minutes===1440?'Günde bir tarama':minutes>=60&&minutes%60===0?`${minutes/60} saatte bir tarama`:`${minutes} dakikada bir tarama` }
  return 'Günlük akış kapalı'
}

export default function SitesBoard({ sites, loading, onAdd, onSite, onChanged }: Props) {
  const [query, setQuery] = useState(''), [filter, setFilter] = useState('all'), [view, setView] = useState<'grid' | 'list'>('list'), [sort, setSort] = useState('recent')
  const [favorites, setFavorites] = useState<string[]>([]), [preferencesReady, setPreferencesReady] = useState(false), [favoriteBusy, setFavoriteBusy] = useState<string[]>([])
  const [selected, setSelected] = useState<string[]>([]), [error, setError] = useState(''), [reviewAction, setReviewAction] = useState<BulkAction | null>(null), [busy, setBusy] = useState(false), [results, setResults] = useState<BulkResult[]>([])
  const [resultAction, setResultAction] = useState<BulkAction>('discover'), [showResults, setShowResults] = useState(true)
  const favoriteSet = useMemo(() => new Set(favorites), [favorites]), selectionSet = useMemo(() => new Set(selected), [selected])
  const selectedSites = sites.filter(site => selectionSet.has(site.id))
  const favoriteCount = sites.filter(site => favoriteSet.has(site.id)).length, activeCount = sites.filter(automationActive).length, attentionCount = sites.filter(hasAttention).length
  useEffect(() => {
    let live = true
    api('/preferences').then(response => { if (!live) return; const prefs = response.preferences || response; setFavorites(Array.isArray(prefs.favoriteSiteIds) ? prefs.favoriteSiteIds : []); setView(prefs.siteView === 'grid' ? 'grid' : 'list'); setPreferencesReady(true) }).catch(reason => { if (live) setError(`Tercihlerin yüklenemedi: ${reason.message}`) })
    return () => { live = false }
  }, [])
  useEffect(() => { const existing = new Set(sites.map(site => site.id)); setSelected(previous => previous.filter(id => existing.has(id))) }, [sites])
  const visible = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase('tr')
    return sites.filter(site => (!needle || `${site.name || ''} ${site.url || ''} ${site.industry || ''}`.toLocaleLowerCase('tr').includes(needle)) && (filter === 'all' || filter === 'favorites' && favoriteSet.has(site.id) || filter === 'automation' && automationActive(site) || filter === 'attention' && hasAttention(site))).sort((a, b) => sort === 'name' ? String(a.name || a.url).localeCompare(String(b.name || b.url), 'tr') : sort === 'scan' ? (new Date(b.lastScan || 0).getTime() || 0) - (new Date(a.lastScan || 0).getTime() || 0) : sort === 'favorites' ? Number(favoriteSet.has(b.id)) - Number(favoriteSet.has(a.id)) : 0)
  }, [sites, query, filter, sort, favoriteSet])
  const allVisibleSelected = visible.length > 0 && visible.every(site => selectionSet.has(site.id)), someVisibleSelected = visible.some(site => selectionSet.has(site.id))
  function selectOne(id: string) { setSelected(previous => { if (previous.includes(id)) return previous.filter(item => item !== id); if (previous.length >= 50) { setError('Tek işlemde en fazla 50 site seçebilirsin.'); return previous } return [...previous, id] }) }
  function selectVisible() { if (allVisibleSelected) { const visibleIds = new Set(visible.map(site => site.id)); setSelected(previous => previous.filter(id => !visibleIds.has(id))); return } const next = [...new Set([...selected, ...visible.map(site => site.id)])]; if (next.length > 50) setError('Tek işlem sınırı 50 site. Görünen sitelerden ilk 50 seçimde tutuldu.'); setSelected(next.slice(0, 50)) }
  async function favorite(site: Row) {
    if (favoriteBusy.includes(site.id)) return
    const action = favoriteSet.has(site.id) ? 'remove' : 'add'
    setFavoriteBusy(previous => [...previous, site.id]); setError('')
    try { const response = await post('/preferences/favorites', { kind: 'sites', action, items: [site.id] }); const prefs = response.preferences || response; if (!Array.isArray(prefs.favoriteSiteIds)) throw new Error('Favori tercihi doğrulanamadı.'); setFavorites(previous => action === 'add' ? [...new Set([...previous, site.id])] : previous.filter(id => id !== site.id)); setPreferencesReady(true) }
    catch (reason) { setError((reason as Error).message) }
    finally { setFavoriteBusy(previous => previous.filter(id => id !== site.id)) }
  }
  async function changeView(next: 'grid' | 'list') { setView(next); try { await patch('/preferences', { siteView: next }) } catch (reason) { setError(`Görünüm tercihi kaydedilemedi: ${(reason as Error).message}`) } }
  async function runBulk() {
    if (!reviewAction || !selectedSites.length) return
    const action = reviewAction, siteIds = selectedSites.map(site => site.id)
    setBusy(true); setError(''); setResults([]); setResultAction(action)
    try {
      const response = await post('/sites/bulk', { siteIds, action })
      if (!Array.isArray(response.results)) throw new Error('Sunucu site bazında işlem sonucu döndürmedi. İşlem merkezinden durumu kontrol et.')
      const returned = response.results as BulkResult[]
      const complete = siteIds.map(siteId => returned.find(item => item.siteId === siteId) || { siteId, status: 'error', ok: false, error: 'Bu site için sonuç alınamadı. İşlem merkezini kontrol et.' })
      setResults(complete); setShowResults(true); setReviewAction(null); onChanged()
    } catch (reason) { setError((reason as Error).message); setReviewAction(null) }
    finally { setBusy(false) }
  }
  return <section className={`sites-board sb-view-${view}`} aria-label="Web sitesi portföyü">
    <header className="sb-heading"><div><h1>Web siteleri</h1><p>Her sitenin araştırmasını, yayınlarını ve günlük çalışma planını kendi alanında yönet.</p></div><button className="sb-button sb-button--mint" type="button" onClick={onAdd}><Plus size={17} />Web sitesi ekle</button></header>
    <div className="sb-portfolio-line"><span><Globe2 size={16} /><strong>{sites.length}</strong> çalışma alanı</span><span><Star size={15} /><strong>{favoriteCount}</strong> favori</span><span><Activity size={16} /><strong>{activeCount}</strong> günlük akış açık</span><span className={attentionCount ? 'has-attention' : ''}><CircleAlert size={16} /><strong>{attentionCount}</strong> kontrol bekliyor</span></div>
    {error && <div className="sb-alert" role="alert"><CircleAlert size={18} /><p>{error}</p><button type="button" className="sb-icon" onClick={() => setError('')} aria-label="Hata mesajını kapat"><X size={16} /></button></div>}
    <div className="sb-workbench"><label className="sb-search"><Search size={18} /><input value={query} onChange={event => setQuery(event.target.value)} placeholder="Site adı, alan adı veya sektör ara" aria-label="Web sitesi ara" />{query && <button className="sb-icon" type="button" aria-label="Aramayı temizle" onClick={() => setQuery('')}><X size={15} /></button>}</label><div className="sb-sort"><ArrowDownUp size={15} /><select aria-label="Web sitelerini sırala" value={sort} onChange={event => setSort(event.target.value)}><option value="recent">Son eklenen</option><option value="name">Ada göre</option><option value="scan">Son tarama</option><option value="favorites">Favoriler önce</option></select><ChevronDown size={13} /></div><div className="sb-view-switch" aria-label="Görünüm"><button type="button" title="Ayrıntılı liste" aria-label="Ayrıntılı liste" aria-pressed={view === 'grid'} onClick={() => void changeView('grid')}><Grid2X2 size={17} /></button><button type="button" title="Kompakt liste" aria-label="Kompakt liste" aria-pressed={view === 'list'} onClick={() => void changeView('list')}><List size={19} /></button></div></div>
    <div className="sb-filter-row"><div className="sb-filters">{[{ id: 'all', label: 'Tüm siteler', count: sites.length, icon: Globe2 }, { id: 'favorites', label: 'Favoriler', count: favoriteCount, icon: Star }, { id: 'automation', label: 'Günlük akış', count: activeCount, icon: Activity }, { id: 'attention', label: 'Kontrol gereken', count: attentionCount, icon: CircleAlert }].map(item => <button type="button" key={item.id} aria-pressed={filter === item.id} className={filter === item.id ? 'is-active' : ''} onClick={() => setFilter(item.id)}><item.icon size={15} /><span>{item.label}</span><small>{item.count}</small></button>)}</div></div>
    <div className="sb-selection-line"><div><Choice checked={allVisibleSelected} mixed={!allVisibleSelected && someVisibleSelected} disabled={!visible.length || busy} label={allVisibleSelected ? 'Görünen sitelerin seçimini kaldır' : 'Görünen siteleri seç'} onClick={selectVisible} /><button type="button" disabled={!visible.length || busy} onClick={selectVisible}>{allVisibleSelected ? 'Görünenlerin seçimini kaldır' : 'Görünenleri seç'}</button>{selected.length > 0 && <span>{selected.length} seçili</span>}</div><span>{visible.length} web sitesi</span></div>
    {results.length > 0 && <section className="sb-results" aria-label="Toplu işlem sonuçları" aria-live="polite"><button type="button" className="sb-results-summary" aria-expanded={showResults} onClick={() => setShowResults(previous => !previous)}><span className={`sb-results-icon ${results.some(item => !resultSuccess(item)) ? 'is-warning' : ''}`}>{results.some(item => !resultSuccess(item)) ? <CircleAlert size={19} /> : <Check size={19} />}</span><span><strong>{ACTIONS[resultAction].label}: {results.filter(resultSuccess).length} / {results.length} site için işlendi</strong><small>{results.filter(item => item.status === 'queued').length ? 'Kuyruğa alınan çalışmaların ayrıntıları işlem merkezinde.' : 'Her sitenin sonucu aşağıda ayrı gösterilir.'}{results.some(item => !resultSuccess(item)) ? ' Bazı siteler için kontrol gerekiyor.' : ''}</small></span><ChevronDown size={17} className={showResults ? 'is-open' : ''} /></button>{showResults && <div className="sb-result-list">{results.map(item => { const site = sites.find(candidate => candidate.id === item.siteId), success = resultSuccess(item); return <div key={item.siteId}><span className={success ? 'sb-result-ok' : 'sb-result-error'}>{success ? <Check size={14} /> : <CircleAlert size={15} />}</span><strong>{site?.name || site?.url || item.siteId}</strong><span>{item.error || item.message || (item.status === 'queued' ? 'Çalışma kuyruğa alındı' : item.status === 'paused' ? 'Günlük akış duraklatıldı' : item.status === 'resumed' ? 'Önceki akış ayarları geri yüklendi' : 'Sonuç doğrulanamadı')}</span></div> })}</div>}</section>}
    {loading ? <div className="sb-loading"><LoaderCircle size={25} className="sb-spin" /><span>Web siteleri yükleniyor…</span></div> : visible.length ? <div className="sb-site-collection"><div className="sb-table-heading" aria-hidden="true"><span>Seç</span><span>Web sitesi</span><span>Bağlantı ve yayın</span><span>Çalışma planı</span><span>Envanter</span><span /></div>{visible.map(site => {
      const status = siteStatus(site), picked = selectionSet.has(site.id), favored = favoriteSet.has(site.id), inventoryCount = measured(site.inventoryCount), contentCount = measured(site.contentCount ?? site.contentsCount), summary = site.profile?.summary || site.description
      const dailyLimit = measured(site.dailyLimit)
      return <article className={`sb-site-card ${picked ? 'is-selected' : ''} ${favored ? 'is-favorite' : ''}`} key={site.id} style={{'--site-color':identityColor(site)} as CSSProperties}>
        <div className="sb-card-control"><Choice checked={picked} label={`${site.name || domain(site.url)} sitesini ${picked ? 'seçimden çıkar' : 'seç'}`} onClick={() => selectOne(site.id)} disabled={busy} /><button type="button" className={`sb-favorite ${favored ? 'is-active' : ''}`} aria-label={`${site.name || domain(site.url)} ${favored ? 'favorilerden çıkar' : 'favorilere ekle'}`} aria-pressed={favored} onClick={() => void favorite(site)} disabled={!preferencesReady || favoriteBusy.includes(site.id)}>{favoriteBusy.includes(site.id) ? <LoaderCircle size={16} className="sb-spin" /> : <Star size={17} fill={favored ? 'currentColor' : 'none'} />}</button></div>
        <div className="sb-card-identity"><span className="sb-site-emblem" aria-hidden="true">{initials(site)}</span><div><h2>{site.name || domain(site.url)}</h2><a href={site.url} target="_blank" rel="noreferrer" className="sb-site-domain">{domain(site.url)}<ArrowUpRight size={12} /></a><span className="sb-platform">{platformLabel(site)}{site.industry && <small>{site.industry}</small>}</span></div></div>
        <div className="sb-site-health"><span className={`sb-status sb-status--${status.tone}`}><i />{status.label}</span><span>{site.publishMode==='auto'?'Otomatik yayın':'Onay ile yayın'}</span></div>
        <div className="sb-site-schedule"><span><Clock3 size={14}/>{workSchedule(site)}</span><small>{site.autopilot?dailyLimit===null?'Günlük limit ayarlanmadı':`En fazla ${dailyLimit} yayın / gün`:site.monitorEnabled?'Yalnızca izleme açık':'Elle yönetiliyor'}</small></div>
        <div className="sb-card-metrics"><span><strong>{inventoryCount===null?'—':inventoryCount.toLocaleString('tr-TR')}</strong><small>kayıt</small></span><span><strong>{contentCount===null?'—':contentCount.toLocaleString('tr-TR')}</strong><small>içerik</small></span></div>
        <button type="button" className="sb-open-site" onClick={() => onSite(site)} aria-label={`${site.name || domain(site.url)} çalışma alanını aç`}><span>Siteyi aç</span><ArrowUpRight size={16} /></button>
        {view==='grid'&&<div className="sb-row-detail"><p>{summary || 'İlk araştırma tamamlandığında bu sitenin ürün ve hizmet özeti burada görünür.'}</p><span><RefreshCw size={13}/>{site.lastScan?`Son tarama ${date(site.lastScan,{day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'})}`:'Henüz taranmadı'}{profileProducts(site)!==null&&` · ${profileProducts(site)} öğrenilen ürün`}</span></div>}
      </article>
    })}</div> : <div className="sb-empty"><span><Globe2 size={34} strokeWidth={1} /></span><h2>{sites.length ? 'Bu görünümde henüz bir site yok.' : 'İlk markana yer aç.'}</h2><p>{query ? 'Başka bir marka adı, sektör veya alan adıyla ara.' : filter === 'favorites' ? 'Site kartındaki yıldızla sık çalıştığın markaları buraya al.' : sites.length ? 'Filtreni değiştirerek diğer çalışma alanlarını görebilirsin.' : 'Bir web sitesi ekle. Ürünleri, kaynakları ve araştırmaları kendine ait bir çalışma alanında toplansın.'}</p><button type="button" className="sb-button sb-button--mint" onClick={sites.length ? () => { setFilter('all'); setQuery('') } : onAdd}>{sites.length ? <Layers3 size={16} /> : <Plus size={16} />}{sites.length ? 'Tüm siteleri göster' : 'Web sitesi ekle'}</button></div>}
    {selectedSites.length > 0 && <div className="sb-selection-tray" aria-label="Seçili siteler için toplu işlemler"><div className="sb-tray-count"><span>{selectedSites.length}</span><div><strong>site seçildi</strong><small>Her biri kendi alanında çalışır</small></div></div><div className="sb-tray-actions">{(['discover', 'scan', 'optimize', 'pause', 'resume'] as BulkAction[]).map(action => { const Icon = ACTIONS[action].icon; return <button type="button" key={action} className={action === 'discover' ? 'sb-tray-primary' : ''} onClick={() => setReviewAction(action)} disabled={busy}><Icon size={16} /><span>{ACTIONS[action].label}</span></button> })}</div><button type="button" className="sb-tray-clear" aria-label="Tüm seçimleri temizle" title="Seçimi temizle" onClick={() => setSelected([])} disabled={busy}><X size={18} /></button></div>}
    {reviewAction && <ReviewDialog action={reviewAction} sites={selectedSites} busy={busy} onClose={() => { if (!busy) setReviewAction(null) }} onConfirm={() => void runBulk()} />}
  </section>
}

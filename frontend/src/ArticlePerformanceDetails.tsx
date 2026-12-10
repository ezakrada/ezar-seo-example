import {useEffect,useId,useMemo,useRef,useState} from 'react'
import {ArrowRight,BarChart3,ChevronDown,ExternalLink,FileText,Info,Link2,LoaderCircle,MousePointer2,RefreshCw,Search,X} from 'lucide-react'
import {api,date,list} from './api'
import './article-performance.css'

type Row=Record<string,any>
const measured=(value:any):value is number=>typeof value==='number'&&Number.isFinite(value)&&value>=0
const number=(value:any,digits=0)=>measured(value)?value.toLocaleString('tr-TR',{maximumFractionDigits:digits}):'—'
const rate=(value:any)=>measured(value)&&value<=1?number(value*100,1)+'%':'—'
const seconds=(value:any)=>!measured(value)?'—':value<60?number(value)+' sn':value<3600?number(value/60,1)+' dk':number(value/3600,1)+' sa'
const day=(value:any)=>typeof value==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(value)?new Date(value+'T12:00:00Z').toLocaleDateString('tr-TR',{day:'numeric',month:'short'}):'Tarih belirtilmedi'
const kindNames:Record<string,string>={product:'Ürün',service:'Hizmet',category:'Kategori',page:'Sayfa',internal_page:'Sayfa',internal:'Site içi sayfa',article:'Yazı',blog:'Yazı',external:'Dış kaynak',external_source:'Dış kaynak',contact:'İletişim',phone:'Telefon',whatsapp:'WhatsApp'}

export function safeAnalyticsUrl(value:any,siteUrl?:string){
 if(typeof value!=='string')return ''
 try{
  const url=new URL(value)
  if(url.protocol!=='https:'||url.username||url.password||url.hash)return ''
  if(/^(?:localhost|0\.0\.0\.0|127\.|10\.|192\.168\.|169\.254\.|172\.(?:1[6-9]|2\d|3[01])\.|\[)/i.test(url.hostname)||/\.(?:localhost|local|internal)$/i.test(url.hostname))return ''
  if(siteUrl&&url.origin!==new URL(siteUrl).origin)return ''
  return url.href
 }catch{return ''}
}

function useArticlePerformance(siteId:string,url:string,days:number){
 const [data,setData]=useState<Row>({}),[loading,setLoading]=useState(true),[error,setError]=useState(''),[revision,setRevision]=useState(0)
 useEffect(()=>{
  let active=true
  const controller=new AbortController()
  setData({});setError('');setLoading(true)
  if(!url){setError('Bu yazının güvenli adresi doğrulanamadı.');setLoading(false);return()=>{active=false;controller.abort()}}
  void api(`/sites/${encodeURIComponent(siteId)}/performance/article?url=${encodeURIComponent(url)}&days=${days}`,{signal:controller.signal}).then(value=>{
   if(!active)return
   if(value.siteId!==siteId||safeAnalyticsUrl(value.article?.url)!==safeAnalyticsUrl(url))throw Error('Yazı ölçümü seçili proje ve adresle eşleşmiyor.')
   setData(value)
  }).catch(error=>{if(active&&(error as Error).name!=='AbortError')setError((error as Error).message)}).finally(()=>{if(active)setLoading(false)})
  return()=>{active=false;controller.abort()}
 },[siteId,url,days,revision])
 return {data,loading,error,reload:()=>setRevision(value=>value+1)}
}

export default function ArticlePerformanceDetails({site,article,initialDays,onClose,measurementDisabled=false}:{site:Row;article:Row;initialDays:number;onClose:()=>void;measurementDisabled?:boolean}){
 const [days,setDays]=useState([7,28,90].includes(initialDays)?initialDays:28),[search,setSearch]=useState(''),[kind,setKind]=useState('all')
 const url=safeAnalyticsUrl(article.url,site.url),report=useArticlePerformance(site.id,url,days),detail=report.data,totals=detail.totals||{},period=detail.period||{}
 const ref=useRef<HTMLDivElement>(null),close=useRef(onClose),titleId=useId(),descriptionId=useId()
 close.current=onClose
 useEffect(()=>{
  const previous=document.activeElement as HTMLElement,overflow=document.body.style.overflow
  document.body.style.overflow='hidden';ref.current?.focus()
  function keydown(event:KeyboardEvent){
   if(event.key==='Escape')close.current()
   if(event.key==='Tab'&&ref.current){
    const items=Array.from(ref.current.querySelectorAll<HTMLElement>('button:not(:disabled),a[href],select:not(:disabled),input:not(:disabled),summary')).filter(item=>item.getClientRects().length>0)
    const first=items[0],last=items.at(-1)
    if(!first){event.preventDefault();ref.current.focus()}
    else if(event.shiftKey&&(document.activeElement===first||document.activeElement===ref.current)){event.preventDefault();last?.focus()}
    else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus()}
   }
  }
  document.addEventListener('keydown',keydown)
  return()=>{document.body.style.overflow=overflow;document.removeEventListener('keydown',keydown);if(previous?.isConnected)previous.focus()}
 },[])
 const clicked=detail.clickTrackingState==='observed',read=detail.trackingState==='observed',title=String(detail.article?.title||article.title||'Yazı ayrıntısı')
 const links=list(detail.links),daily=list(detail.daily),filtered=useMemo(()=>links.filter(row=>{
  const matchesKind=kind==='all'||(kind==='other'?!['product','service'].includes(row.kind):row.kind===kind)
  return matchesKind&&`${row.title||''} ${row.url||''} ${kindNames[row.kind]||''}`.toLocaleLowerCase('tr-TR').includes(search.toLocaleLowerCase('tr-TR'))
 }),[links,kind,search])
 return <div className="pae-backdrop" onMouseDown={event=>event.target===event.currentTarget&&onClose()}>
  <div className="pae-dialog" role="dialog" aria-modal="true" aria-labelledby={titleId} aria-describedby={descriptionId} tabIndex={-1} ref={ref}>
   <header className="pae-header"><div><span className="pae-symbol"><FileText size={23}/></span><div><h2 id={titleId}>Yazı ayrıntıları</h2><p id={descriptionId}>{site.name} içinde okuma ve yazıdan yapılan bağlantı tıklamaları.</p></div></div><button className="pae-icon-button" onClick={onClose} aria-label="Yazı ayrıntılarını kapat"><X size={20}/></button></header>
   <div className="pae-controls"><div className="pae-period" role="group" aria-label="Yazı ölçüm dönemi">{[7,28,90].map(value=><button key={value} aria-pressed={days===value} className={days===value?'selected':''} onClick={()=>setDays(value)}>Son {value} gün</button>)}</div><button className="pae-refresh" onClick={report.reload} disabled={report.loading}><RefreshCw size={15} className={report.loading?'spin':''}/><span>Yenile</span></button></div>
   <div className="pae-body" aria-busy={report.loading}>
    <section className="pae-identity"><h3>{title}</h3>{url?<a href={url} target="_blank" rel="noreferrer"><span>{url.replace(/^https:\/\//,'')}</span><ExternalLink size={14}/></a>:<p>Yazının adresi doğrulanamadı.</p>}{period.startDate&&period.endDate&&<p className="pae-date">{day(period.startDate)} – {day(period.endDate)} <span>{period.timezone||'UTC'}</span></p>}</section>
    {measurementDisabled&&<div className="pae-message warning"><Info size={18}/><p>Bu projede yeni okuma ve tıklama sayımı kapalı. Alınmış ölçümler geçmiş kayıtlar olarak gösterilir.</p></div>}
    {report.error?<div className="pae-error" role="alert"><Info size={20}/><div><strong>Yazı ölçümleri alınamadı.</strong><p>{report.error}</p><button onClick={report.reload}>Yeniden dene</button></div></div>:report.loading?<div className="pae-loading"><LoaderCircle size={23} className="spin"/><span>Bu yazının ölçümleri yükleniyor</span></div>:<>
     <div className="pae-metrics"><Metric label="Görüntüleme" value={totals.views} note="Ölçülen sayfa açılışları"/><Metric label="Etkileşimli okuma" value={totals.engagedReads} note="Okuma ölçütünü karşılayan oturumlar"/><Metric label="Bağlantı tıklaması" value={totals.linkClicks} note="Yazı içinden yapılan tıklamalar" emphasis/><Metric label="Tıklayan oturum" value={totals.clickingSessions} note="En az bir bağlantıya yönelen oturumlar"/></div>
     <section className="pae-reading"><div><h4>Okuma ve yönelme</h4><p>Bir oturum birden fazla bağlantıya tıklayabilir. Tıklama sayısı ile tıklayan oturum sayısı ayrı tutulur.</p></div><dl><div><dt>Toplam etkin süre</dt><dd>{seconds(totals.activeSeconds)}</dd></div><div><dt>Ortalama etkin süre</dt><dd>{seconds(totals.averageActiveSeconds)}</dd></div><div><dt>Ortalama kaydırma</dt><dd>{measured(totals.averageScrollPercent)?number(totals.averageScrollPercent,1)+'%':'—'}</dd></div><div><dt>Bağlantıya yönelme oranı</dt><dd>{rate(totals.linkClickRate)}</dd><small>{number(totals.clickingSessions)} / {number(totals.clickEligibleSessions)} takip edilen oturum</small></div></dl><p className="pae-definition">Oran, bağlantı takibi açıkken ölçülen oturumlar üzerinden hesaplanır. Eski görüntülemeler bu oranın paydasına eklenmez.</p></section>
     {!read&&<div className="pae-message"><Info size={18}/><p>Bu yazı için ilk gerçek okuma sinyali bekleniyor. Geçmiş ziyaretler tahmin edilmez.</p></div>}
     {!clicked?<div className="pae-message"><MousePointer2 size={18}/><p>Bağlantı takibinin ilk sinyali bekleniyor. Önceki tıklamalar geriye dönük hesaplanmaz; ölçülmeyen alanlar boş kalır.</p></div>:<p className="pae-started"><span className="pae-source-dot"/>Bağlantı takibi başlangıcı: {date(detail.clickTrackingStartedAt)}. {detail.trackingStartedAt&&<span>Okuma başlangıcı: {date(detail.trackingStartedAt)}.</span>}</p>}
     <section className="pae-destinations"><header><div><h4>Hangi bağlantılara gidildi?</h4><p>Hedef adı ve türü bu projenin kayıtlarından gelir.</p></div><span>{links.length} hedef</span></header><div className="pae-filters"><div className="pae-kind-filter" role="group" aria-label="Tıklanan bağlantı türü">{[{id:'all',label:'Tümü'},{id:'product',label:'Ürünler'},{id:'service',label:'Hizmetler'},{id:'other',label:'Diğer'}].map(value=><button key={value.id} aria-pressed={kind===value.id} className={kind===value.id?'selected':''} onClick={()=>setKind(value.id)}>{value.label}</button>)}</div><label className="pae-search"><Search size={16}/><input aria-label="Tıklanan hedeflerde ara" placeholder="Hedeflerde ara" value={search} onChange={event=>setSearch(event.target.value)}/></label></div>
      {filtered.length?<div className="pae-table-scroll" tabIndex={0} role="region" aria-label="Yazıdan tıklanan hedefler"><table className="pae-table"><thead><tr><th>Hedef sayfa</th><th>Tür</th><th>Tıklama</th><th>Tıklayan oturum</th><th>Son tıklama</th></tr></thead><tbody>{filtered.map((row,index)=>{const target=safeAnalyticsUrl(row.url);return <tr key={row.url||index}><td>{target?<a href={target} target="_blank" rel="noreferrer"><strong>{String(row.title||row.url)}</strong><ExternalLink size={13}/></a>:<strong>{String(row.title||'Hedef adresi doğrulanmadı')}</strong>}<small>{String(row.url||'')}</small>{row.currentlyKnown===false&&<span className="pae-historical">Geçmiş hedef; güncel kaynak kaydında bulunmuyor</span>}</td><td><span className={`pae-kind pae-kind-${['product','service'].includes(row.kind)?row.kind:'other'}`}>{kindNames[row.kind]||'Bağlantı'}</span></td><td>{number(row.clicks)}</td><td>{number(row.clickingSessions)}</td><td>{row.lastClickedAt?date(row.lastClickedAt):'Henüz yok'}</td></tr>})}</tbody></table></div>:<div className="pae-empty"><Link2 size={27}/><h5>{links.length?'Bu filtreye uyan hedef yok.':clicked?'Bu dönemde bağlantı tıklaması kaydedilmedi.':'İlk bağlantı ölçümü bekleniyor.'}</h5><p>{links.length?'Başka bir bağlantı türü seçin veya arama metnini değiştirin.':clicked?'Ürün, hizmet ve diğer bağlantılar tıklandıkça burada ayrı ayrı görünür.':'Takip başladıktan sonra ürün ve hizmet bağlantılarına yapılan tıklamalar bu yazıya bağlanır.'}</p></div>}
     </section>
     <DailyActivity rows={daily}/>
     <details className="pae-limitations"><summary><Info size={16}/>Ölçüm hakkında<ChevronDown size={15}/></summary><p>Rakamlar anonim tarayıcı oturumlarını gösterir; tekil kişi kimliği belirlenmez. Aynı kişinin farklı cihazları veya yeni oturumları ayrı sayılabilir. İzleyici çerez yazmaz; oturum için geçici tarayıcı depolaması kullanır ve DNT/GPC tercihlerine uyar. Gerekli izinler sitenin çerez/izin yönetiminde sağlanmalıdır. Google arama tıklamaları bu yazı içi ölçümlere eklenmez.</p>{list(detail.limitations).length>0&&<ul>{list(detail.limitations).map((value,index)=><li key={index}>{String(value)}</li>)}</ul>}</details>
    </>}
   </div>
   <footer className="pae-footer"><span><BarChart3 size={15}/>Yalnız bu yazının kayıtları</span><button onClick={onClose}>Kapat</button></footer>
  </div>
 </div>
}

function Metric({label,value,note,emphasis=false}:{label:string;value:any;note:string;emphasis?:boolean}){return <div className={emphasis?'pae-metric emphasis':'pae-metric'}><span>{label}</span><strong>{number(value)}</strong><small>{note}</small></div>}

function DailyActivity({rows}:{rows:Row[]}){
 const [selected,setSelected]=useState<string|null>(null)
 const values=rows.filter(row=>typeof row.date==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(row.date)).sort((a,b)=>a.date.localeCompare(b.date))
 const active=values.find(row=>row.date===selected)||values.at(-1)
 const maximum=Math.max(1,...values.flatMap(row=>[measured(row.views)?row.views:0,measured(row.linkClicks)?row.linkClicks:0]))
 useEffect(()=>setSelected(null),[rows])
 if(!values.length)return <section className="pae-daily"><header><h4>Günlük hareket</h4><p>Bu dönem için günlük ölçüm kaydı yok.</p></header></section>
 return <section className="pae-daily"><header><div><h4>Günlük hareket</h4><p>Yalnız dönen günler gösterilir; ölçülmeyen günler sıfır olarak tamamlanmaz.</p></div><div className="pae-legend"><span><i/>Görüntüleme</span><span><i/>Bağlantı tıklaması</span></div></header><div className="pae-day-active"><strong>{day(active?.date)}</strong><span>{number(active?.views)} görüntüleme <ArrowRight size={13}/> {number(active?.linkClicks)} bağlantı tıklaması</span></div><div className="pae-daily-bars" role="group" aria-label="Günlük okuma ve bağlantı tıklama kayıtları">{values.map(row=><button key={row.date} className={active?.date===row.date?'selected':''} onFocus={()=>setSelected(row.date)} onMouseEnter={()=>setSelected(row.date)} onClick={()=>setSelected(row.date)} aria-label={`${day(row.date)}: ${number(row.views)} görüntüleme, ${number(row.linkClicks)} bağlantı tıklaması`}><span>{measured(row.views)&&<i style={{height:`${Math.max(row.views>0?3:0,row.views/maximum*100)}%`}}/>}{measured(row.linkClicks)&&<i className="pae-click-bar" style={{height:`${Math.max(row.linkClicks>0?3:0,row.linkClicks/maximum*100)}%`}}/>}</span><small>{new Date(row.date+'T12:00:00Z').getUTCDate()}</small></button>)}</div><details className="pae-daily-details"><summary>Günlük tabloyu aç<ChevronDown size={14}/></summary><div className="pae-table-scroll" tabIndex={0} role="region" aria-label="Günlük yazı ölçümleri"><table className="pae-table"><thead><tr><th>Gün</th><th>Görüntüleme</th><th>Etkileşimli okuma</th><th>Bağlantı tıklaması</th><th>Tıklayan oturum</th></tr></thead><tbody>{values.map(row=><tr key={row.date}><td>{day(row.date)}</td><td>{number(row.views)}</td><td>{number(row.engagedReads)}</td><td>{number(row.linkClicks)}</td><td>{number(row.clickingSessions)}</td></tr>)}</tbody></table></div></details></section>
}

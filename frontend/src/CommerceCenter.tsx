import {lazy,Suspense,useEffect,useState} from 'react'
import {AlertTriangle,CheckCircle2,ChevronDown,ExternalLink,Info,KeyRound,LoaderCircle,PackageSearch,RefreshCw,Search,ShieldCheck,ShoppingBag,Trash2} from 'lucide-react'
import {api,date,post} from './api'
import './commerce-center.css'

const MarketplaceStudio=lazy(()=>import('./MarketplaceStudio'))

type Row=Record<string,any>
const platforms=[{id:'ticimax',name:'Ticimax',hint:'Web servis üye kodu ile UrunServis (SOAP) üzerinden okunur.'},{id:'ideasoft',name:'IdeaSoft',hint:'Admin API (OAuth 2.0) ile yalnızca okuma izni istenir.'}]
const severityNames:Record<string,string>={critical:'Kritik',warning:'Uyarı',info:'Bilgi'}
const percent=(value:any)=>typeof value==='number'?Math.round(value*100)+'%':'—'
const put=(path:string,data:unknown)=>api(path,{method:'PUT',body:JSON.stringify(data)})
const safeUrl=(value:any)=>{try{const url=new URL(String(value));return url.protocol==='https:'||url.protocol==='http:'?url.href:''}catch{return ''}}

function ConnectionForm({site,connection,exampleMode,onSaved}:{site:Row;connection:Row;exampleMode:boolean;onSaved:(value:Row)=>void}){
  const [form,setForm]=useState<Row>({platform:connection.platform||'ticimax',apiBaseUrl:connection.apiBaseUrl||site.url||'',memberCode:'',clientId:'',clientSecret:'',productUrlPattern:connection.productUrlPattern||'/urun/{slug}',categoryUrlPattern:connection.categoryUrlPattern||'/kategori/{slug}'})
  const [busy,setBusy]=useState(''),[error,setError]=useState(''),[message,setMessage]=useState('')
  const change=(key:string,value:any)=>setForm(current=>({...current,[key]:value}))
  const base=`/sites/${encodeURIComponent(site.id)}/commerce`
  const save=async(event:React.FormEvent)=>{event.preventDefault();setBusy('save');setError('');setMessage('')
    const payload:Row={platform:form.platform,apiBaseUrl:form.apiBaseUrl.trim()}
    if(form.platform==='ticimax'){if(form.memberCode.trim())payload.memberCode=form.memberCode.trim()}
    else{payload.productUrlPattern=form.productUrlPattern.trim();payload.categoryUrlPattern=form.categoryUrlPattern.trim();if(form.clientId.trim())payload.clientId=form.clientId.trim();if(form.clientSecret.trim())payload.clientSecret=form.clientSecret.trim()}
    try{const saved=await put(base+'/connection',payload);setForm(current=>({...current,memberCode:'',clientId:'',clientSecret:''}));setMessage('Bağlantı kaydedildi. Kimlik bilgileri şifreli saklanır ve bir daha gösterilmez.');onSaved(saved)}catch(err:any){setError(err.message)}finally{setBusy('')}}
  const authorize=async()=>{setBusy('auth');setError('');try{const result=await post(base+'/ideasoft/authorize');const target=safeUrl(result.authorizeUrl);if(target)window.location.assign(target);else setError('Yetkilendirme adresi geçersiz.')}catch(err:any){setError(err.message);setBusy('')}}
  const remove=async()=>{if(!window.confirm('Bağlantı ve kayıtlı kimlik bilgileri kaldırılsın mı? Mağazadaki verilere dokunulmaz.'))return;setBusy('delete');setError('');try{await api(base+'/connection',{method:'DELETE'});onSaved({platform:null,configured:false});setMessage('Bağlantı kaldırıldı.')}catch(err:any){setError(err.message)}finally{setBusy('')}}
  const stored=connection.platform===form.platform?connection.credentials||{}:{}
  return <form className="cc-panel cc-connection" onSubmit={save}>
    <div className="cc-panel-heading"><KeyRound size={18}/><div><h3>Mağaza bağlantısı</h3><p>Yalnızca okuma yapılır; ürünler, fiyatlar ve stoklar değiştirilmez.</p></div></div>
    <div className="cc-platforms" role="radiogroup" aria-label="E-ticaret altyapısı">{platforms.map(item=><button type="button" role="radio" aria-checked={form.platform===item.id} key={item.id} className={form.platform===item.id?'selected':''} onClick={()=>change('platform',item.id)}><strong>{item.name}</strong><small>{item.hint}</small></button>)}</div>
    <label className="cc-field"><span>Mağaza API adresi</span><input type="url" value={form.apiBaseUrl} onChange={e=>change('apiBaseUrl',e.target.value)} placeholder="https://magaza.com" required/><small>{form.platform==='ideasoft'?'Mağazanın kendi alan adı veya magaza.myideasoft.com adresi.':'Mağazanın kendi alan adı; servis yolu otomatik eklenir.'}</small></label>
    {form.platform==='ticimax'?<label className="cc-field"><span>Web servis üye kodu {stored.memberCode&&<em>kayıtlı</em>}</span><input type="password" autoComplete="new-password" value={form.memberCode} onChange={e=>change('memberCode',e.target.value)} placeholder={stored.memberCode?'Değiştirmek için yeni kodu girin':'Ticimax yönetim panelindeki web servis yetki kodu'}/></label>
    :<><div className="cc-two"><label className="cc-field"><span>İstemci kimliği {stored.clientId&&<em>kayıtlı</em>}</span><input type="password" autoComplete="new-password" value={form.clientId} onChange={e=>change('clientId',e.target.value)} placeholder={stored.clientId?'Kayıtlı değeri koru':'Client ID'}/></label><label className="cc-field"><span>İstemci sırrı {stored.clientSecret&&<em>kayıtlı</em>}</span><input type="password" autoComplete="new-password" value={form.clientSecret} onChange={e=>change('clientSecret',e.target.value)} placeholder={stored.clientSecret?'Kayıtlı değeri koru':'Client Secret'}/></label></div>
      <div className="cc-two"><label className="cc-field"><span>Ürün adresi kalıbı</span><input value={form.productUrlPattern} onChange={e=>change('productUrlPattern',e.target.value)}/></label><label className="cc-field"><span>Kategori adresi kalıbı</span><input value={form.categoryUrlPattern} onChange={e=>change('categoryUrlPattern',e.target.value)}/></label></div>
      <p className="cc-note"><Info size={15}/>IdeaSoft panelinde API tanımı oluştururken geri dönüş adresi olarak <code>{window.location.origin}/public/commerce/ideasoft/callback</code> girin ve yalnızca ürün ile kategori okuma izni verin.</p></>}
    {exampleMode&&<p className="cc-note"><ShieldCheck size={15}/>Örnek kipte dış servislere bağlanılmaz; eşitleme kurgusal bir katalogla çalışır.</p>}
    {error&&<div className="cc-error" role="alert">{error}</div>}{message&&<div className="cc-success" role="status">{message}</div>}
    <div className="cc-actions"><button className="cc-button" disabled={!!busy}>{busy==='save'?<LoaderCircle className="spin" size={16}/>:<CheckCircle2 size={16}/>}Bağlantıyı kaydet</button>
      {connection.platform==='ideasoft'&&form.platform==='ideasoft'&&<button type="button" className="cc-button secondary" disabled={!!busy||exampleMode||!stored.clientId} onClick={authorize}>{busy==='auth'?<LoaderCircle className="spin" size={16}/>:<ExternalLink size={16}/>}{connection.authorized?'Yeniden yetkilendir':'IdeaSoft ile yetkilendir'}</button>}
      {connection.platform&&<button type="button" className="cc-button ghost" disabled={!!busy} onClick={remove}><Trash2 size={16}/>Bağlantıyı kaldır</button>}</div>
  </form>
}

function Issue({issue}:{issue:Row}){
  const [open,setOpen]=useState(false)
  return <li className={'cc-issue '+issue.severity}><button type="button" aria-expanded={open} onClick={()=>setOpen(!open)}><span className="cc-severity">{severityNames[issue.severity]||issue.severity}</span><strong>{issue.title}</strong><span className="cc-count">{issue.count}</span><ChevronDown size={16} className={open?'open':''}/></button>
    {open&&<div className="cc-issue-body"><p>{issue.recommendation}</p><ul>{(issue.items||[]).map((item:Row)=><li key={item.id}>{safeUrl(item.url)?<a href={safeUrl(item.url)} target="_blank" rel="noopener noreferrer">{item.name||item.id}<ExternalLink size={12}/></a>:<span>{item.name||item.id}</span>}<code>{item.id}</code></li>)}</ul>{issue.truncated&&<small>İlk 50 kayıt gösteriliyor.</small>}</div>}</li>
}

export default function CommerceCenter({site}:{site:Row}){
  const [state,setState]=useState<Row|null>(null),[audit,setAudit]=useState<Row|null>(null),[error,setError]=useState(''),[syncing,setSyncing]=useState(false)
  const [query,setQuery]=useState(''),[products,setProducts]=useState<Row[]|null>(null),[filter,setFilter]=useState('all'),[studioProduct,setStudioProduct]=useState(''),[revision,setRevision]=useState(0)
  const base=`/sites/${encodeURIComponent(site.id)}/commerce`
  const load=async()=>{setError('');try{const [overview,report]=await Promise.all([api(base),api(base+'/audit')]);setState(overview);setAudit(report)}catch(err:any){setError(err.message)}}
  useEffect(()=>{void load()},[site.id])
  const sync=async()=>{setSyncing(true);setError('');try{await post(base+'/sync');await load();setRevision(value=>value+1)}catch(err:any){setError(err.message)}finally{setSyncing(false)}}
  const search=async(event:React.FormEvent)=>{event.preventDefault();try{const result=await api(base+'/products?'+new URLSearchParams({q:query.trim(),limit:'50'}));setProducts(result.products||[])}catch(err:any){setError(err.message)}}
  if(!state&&!error)return <div className="cc-loading"><LoaderCircle className="spin" size={20}/>E-ticaret bilgileri yükleniyor</div>
  const summary=audit?.summary,issues:Row[]=(audit?.issues||[]).filter((issue:Row)=>filter==='all'||issue.severity===filter)
  const canSync=state?.exampleMode||state?.connection?.configured
  return <div className="commerce-center">
    <header className="cc-heading"><div className="cc-heading-symbol"><ShoppingBag size={24}/></div><div><h2>E-ticaret katalog denetimi</h2><p>Ticimax veya IdeaSoft kataloğunu okuyup ürün ve kategori sayfalarındaki SEO eksiklerini önceliklendirir.</p></div>
      <button className="cc-button" onClick={sync} disabled={syncing||!canSync} title={canSync?'':'Önce bağlantıyı tamamlayın'}>{syncing?<LoaderCircle className="spin" size={16}/>:<RefreshCw size={16}/>}{syncing?'Katalog okunuyor':'Kataloğu eşitle'}</button></header>
    {error&&<div className="cc-error" role="alert">{error}</div>}
    {state&&<ConnectionForm key={(state.connection?.platform||'none')+(state.connection?.updatedAt||'')} site={site} connection={state.connection||{}} exampleMode={!!state.exampleMode} onSaved={connection=>setState(current=>({...current,connection}))}/>}
    {!audit?.synced?<div className="cc-panel cc-empty"><PackageSearch size={30}/><h3>Henüz katalog okunmadı</h3><p>Bağlantıyı kaydedip "Kataloğu eşitle" ile ürünleri ve kategorileri okuyun. Denetim yalnızca son okunan görüntü üzerinde çalışır.</p></div>:<>
      <section className="cc-summary" aria-label="Katalog özeti">
        <div className="cc-score"><span>Katalog SEO puanı</span><strong>{summary?.score??'—'}</strong><small>{audit.source==='example'?'Kurgusal örnek katalog':'Son eşitleme '+date(audit.syncedAt)}</small></div>
        <div className="cc-metric"><span>Aktif ürün</span><strong>{summary?.activeProducts}</strong><small>{summary?.products} ürün · {summary?.categories} kategori</small></div>
        {[['seoTitle','Uygun SEO başlığı'],['metaDescription','Uygun meta açıklama'],['description','Yeterli açıklama'],['images','Görselli ürün']].map(([key,label])=><div className="cc-metric" key={key}><span>{label}</span><strong>{percent(summary?.completeness?.[key])}</strong><div className="cc-bar"><i style={{width:percent(summary?.completeness?.[key]).replace('—','0%')}}/></div></div>)}
      </section>
      {audit.truncated&&<p className="cc-note warning"><AlertTriangle size={15}/>Katalog süre veya sayfa sınırı nedeniyle kısmen okundu; sonuçlar ilk kayıtları kapsar.</p>}
      <section className="cc-panel"><div className="cc-panel-heading"><AlertTriangle size={18}/><div><h3>Öncelikli düzeltmeler</h3><p>Önem derecesine ve etkilenen kayıt sayısına göre sıralanır.</p></div>
        <div className="cc-filter" role="group" aria-label="Önem filtresi">{['all','critical','warning','info'].map(level=><button key={level} type="button" aria-pressed={filter===level} className={filter===level?'selected':''} onClick={()=>setFilter(level)}>{level==='all'?'Tümü':severityNames[level]} {level!=='all'&&<b>{summary?.bySeverity?.[level]||0}</b>}</button>)}</div></div>
        {issues.length?<ul className="cc-issues">{issues.map(issue=><Issue key={issue.code} issue={issue}/>)}</ul>:<p className="cc-muted">Bu filtrede sorun bulunmadı.</p>}
        <ul className="cc-limitations">{(audit.limitations||[]).map((item:string)=><li key={item}>{item}</li>)}</ul></section>
      <section className="cc-panel"><div className="cc-panel-heading"><Search size={18}/><div><h3>Ürün ara</h3><p>Son katalog görüntüsünde ada veya stok koduna göre arayın.</p></div></div>
        <form className="cc-search" onSubmit={search}><input value={query} onChange={e=>setQuery(e.target.value)} placeholder="Ürün adı veya stok kodu" aria-label="Ürün ara" maxLength={100}/><button className="cc-button secondary">Ara</button></form>
        {products&&(products.length?<table className="cc-table"><thead><tr><th>Ürün</th><th>SEO başlığı</th><th>Meta</th><th>Açıklama</th><th>Görsel</th><th>Stok</th><th/></tr></thead><tbody>{products.map(item=><tr key={item.id}><td>{safeUrl(item.url)?<a href={safeUrl(item.url)} target="_blank" rel="noopener noreferrer">{item.name}</a>:item.name}<small>{item.sku||item.id}</small></td><td>{item.seoTitle.length} kr.</td><td>{item.metaDescription.length} kr.</td><td>{item.description.length} kr.</td><td>{item.imageCount}</td><td>{item.stock??'—'}</td><td><button type="button" className="cc-button ghost" onClick={()=>{setStudioProduct(item.id);document.getElementById('marketplace-studio-'+site.id)?.scrollIntoView({behavior:'smooth'})}}>Pazaryeri</button></td></tr>)}</tbody></table>:<p className="cc-muted">Eşleşen ürün yok.</p>)}</section>
      <div id={'marketplace-studio-'+site.id}><Suspense fallback={<div className="cc-loading"><LoaderCircle className="spin" size={18}/>Pazaryeri stüdyosu yükleniyor</div>}><MarketplaceStudio key={revision} site={site} productId={studioProduct}/></Suspense></div>
    </>}
  </div>
}

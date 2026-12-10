import {useEffect,useRef,useState} from 'react'
import {ArrowRight,Check,ChevronDown,Clock3,ExternalLink,Globe2,Info,Link2,LoaderCircle,RefreshCw,ShieldCheck} from 'lucide-react'
import {api,date,list} from './api'
import './project-ai-discovery.css'

type Row=Record<string,any>
const platforms=[{agent:'OAI-SearchBot',name:'OpenAI arama',description:'OAI-SearchBot'},{agent:'Googlebot',name:'Google',description:'Googlebot'},{agent:'bingbot',name:'Bing',description:'Bingbot'},{agent:'Claude-SearchBot',name:'Claude arama',description:'Claude-SearchBot'},{agent:'PerplexityBot',name:'Perplexity',description:'PerplexityBot'},{agent:'Applebot',name:'Apple',description:'Applebot'}]
const measured=(value:any):value is number=>typeof value==='number'&&Number.isFinite(value)&&value>=0
const number=(value:any)=>measured(value)?value.toLocaleString('tr-TR'):'—'
const stamp=(value:any)=>{const time=typeof value==='number'&&Number.isFinite(value)&&value>0?value*1000:typeof value==='string'?Date.parse(value):NaN;return Number.isFinite(time)&&Number.isFinite(new Date(time).getTime())?date(new Date(time).toISOString()):'Henüz yok'}
const http=(value:any)=>typeof value==='number'&&Number.isInteger(value)&&value>=100&&value<=599?value:null
const sourceUrl=(value:any,siteUrl:string)=>{try{const url=new URL(value),site=new URL(siteUrl);return url.protocol==='https:'&&url.origin===site.origin&&!url.username&&!url.password?url.href:''}catch{return ''}}
const pending=(value:any)=>['queued','running'].includes(value)
const jobNames:Record<string,string>={queued:'Kontrol sırada',running:'Kontrol sürüyor',retry_wait:'Yeniden deneme bekleniyor',disabled:'Otomatik kontrol kapalı',idle:'Sıradaki kontrol bekleniyor',completed:'Kontrol tamamlandı',done:'Kontrol tamamlandı',not_checked:'İlk kontrol bekleniyor',failed:'Son kontrol tamamlanamadı'}
const indexNames:Record<string,string>={disabled:'Bildirimler kapalı',waiting_key:'Doğrulama dosyası bekleniyor',ready:'Bildirim için hazır',accepted:'URL bildirimi alındı',key_validation_pending:'Anahtar doğrulaması bekleniyor',retry_wait:'Yeniden deneme bekleniyor',daily_limit:'Günlük bildirim sınırı doldu',unavailable:'Bildirim sonucu alınamadı'}

function useDiscovery(siteId:string,revision:number){
 const [report,setReport]=useState<Row|null>(null),[loading,setLoading]=useState(true),[error,setError]=useState('')
 useEffect(()=>{
  let active=true,timer:ReturnType<typeof setTimeout>|undefined
  const controller=new AbortController()
  setLoading(true);setError('')
  async function load(){let interval=60000;try{
   const value=await api(`/sites/${encodeURIComponent(siteId)}/ai-discovery`,{signal:controller.signal})
   if(!active)return
   if(value.siteId!==siteId)throw Error('Keşif raporu seçili projeyle eşleşmiyor.')
   setReport(value);setError('')
   if(pending(value.job?.state))interval=3000
   else if(value.job?.state==='retry_wait')interval=30000
  }catch(error){if(active&&(error as Error).name!=='AbortError'){setError((error as Error).message);interval=15000}}
  finally{if(active){setLoading(false);timer=setTimeout(()=>void load(),interval)}}}
  void load();return()=>{active=false;controller.abort();clearTimeout(timer)}
 },[siteId,revision])
 return {report,loading,error}
}

export default function ProjectAiDiscovery({site}:{site:Row}){return <DiscoveryWorkspace key={site.id} site={site}/>}

function DiscoveryWorkspace({site}:{site:Row}){
 const [revision,setRevision]=useState(0),[busy,setBusy]=useState(''),[actionError,setActionError]=useState(''),[notice,setNotice]=useState('')
 const {report,loading,error}=useDiscovery(site.id,revision),live=useRef(true),busyRef=useRef(false),controllers=useRef(new Set<AbortController>())
 const config=report?.config||{},job=report?.job||{},access=report?.access||{},index=report?.indexNow||{},robots=access.robots||{},root=`/sites/${encodeURIComponent(site.id)}/ai-discovery`
 useEffect(()=>{live.current=true;return()=>{live.current=false;for(const controller of controllers.current)controller.abort()}},[])
 async function act(key:string,body:Row){
  if(busyRef.current)return
  busyRef.current=true;setBusy(key);setActionError('');setNotice('')
  const controller=new AbortController();controllers.current.add(controller)
  try{
   const result=await api(root+(key==='check'?'/check':'/config'),{method:key==='check'?'POST':'PATCH',body:JSON.stringify(body),signal:controller.signal})
   if(!live.current)return
   if(result.siteId&&result.siteId!==site.id)throw Error('İşlem yanıtı seçili projeyle eşleşmiyor.')
   setNotice(key==='check'?(result.state==='disabled'?'Kontroller kapalı. Önce otomatik erişim kontrollerini açın.':result.state==='retry_wait'?'Yeni istek gönderilmedi; sunucunun yeniden deneme zamanı bekleniyor.':result.queued===false?'Bu projeye ait bekleyen kontrol izleniyor.':'Kontrol sıraya alındı. Sonuç bu alanda otomatik yenilenecek.'):'Bu projenin keşif tercihleri kaydedildi.')
   setRevision(value=>value+1)
  }catch(error){if(live.current&&(error as Error).name!=='AbortError')setActionError((error as Error).message)}
  finally{controllers.current.delete(controller);if(live.current){setBusy('');busyRef.current=false}}
 }
 const activeJob=pending(job.state),probes=list(access.probes),checked=typeof access.checkedAt==='string',proofTime=Date.parse(index.keyVerifiedAt||''),keyFresh=Number.isFinite(proofTime)&&Date.now()-proofTime>=0&&Date.now()-proofTime<24*3600*1000
 const indexState=index.lastHttpStatus===202&&index.state==='accepted'?'key_validation_pending':index.state
 return <section className="aid-workspace" aria-label="Bu projenin AI erişimi ve keşfi">
  <header className="aid-heading"><div><span className="aid-heading-symbol"><Globe2 size={25} strokeWidth={1.6}/></span><div><h2>Platformların erişimini kaynaklarıyla izle.</h2><p>robots.txt izinleri, sayfa yanıtları ve IndexNow bildirimleri yalnız bu proje için tutulur.</p></div></div><button className="aid-primary" disabled={!!busy||activeJob||!report||config.enabled===false} onClick={()=>void act('check',{})}>{busy==='check'||activeJob?<LoaderCircle size={16} className="spin"/>:<RefreshCw size={16}/>}<span>{activeJob?'Kontrol sürüyor':'Erişimi yeniden kontrol et'}</span></button></header>
  {(error||actionError)&&<div className="aid-feedback error" role="alert"><Info size={18}/><p>{actionError||error}</p>{error&&<button onClick={()=>setRevision(value=>value+1)}>Raporu yeniden al</button>}</div>}
  {notice&&<div className="aid-feedback success" role="status"><Check size={17}/><p>{notice}</p></div>}
  {loading&&!report?<div className="aid-loading"><LoaderCircle size={23} className="spin"/>Bu projenin kayıtlı keşif raporu yükleniyor.</div>:report?<>
   <div className="aid-check-ledger"><div className={'aid-job '+(activeJob?'active':'')}><span className="aid-dot"/><strong>{config.enabled===false?jobNames.disabled:jobNames[job.state]||(checked?'Kayıtlı kontrol sonucu':'İlk kontrol bekleniyor')}</strong>{activeJob?<small>Sonuç beklenirken önceki kayıtlar korunur.</small>:site.autopilot===false&&<small>Otopilot kapalı. Erişim kontrolünü elle başlatabilirsiniz.</small>}</div><dl><div><dt>Son erişim kontrolü</dt><dd>{stamp(access.checkedAt)}</dd></div><div><dt>Sıradaki çalışma</dt><dd>{config.enabled===false?'Kapalı':site.autopilot===false?'Otopilot kapalı':stamp(job.nextCheckAt)}</dd></div></dl></div>
   <div className="aid-main-grid"><section className="aid-access"><header className="aid-section-heading"><div><h3>Hangi tarayıcıya hangi izin veriliyor?</h3><p>İzin ve yanıt iki ayrı bulgudur. Ayrıntıyı açarak denenen adresi ve alınan sinyalleri görün.</p></div><span className="aid-source">Doğrudan site kontrolü</span></header>
    <div className="aid-probe-boundary"><Info size={17}/><p>HTTP denemeleri, belirtilen User-Agent ile bizim gönderdiğimiz isteklerdir. Gerçek bot ziyareti veya platformun sitenizi önerdiği anlamına gelmez.</p></div>
    <div className="aid-platform-head" aria-hidden="true"><span>Platform / tarayıcı</span><span>robots.txt izni</span><span>HTTP denemesi</span></div>
    <div className="aid-platforms">{platforms.map(platform=><PlatformProbe key={platform.agent} platform={platform} probe={probes.find(row=>row.agent===platform.agent)} sampleUrl={sourceUrl(access.sampleUrl,site.url)} checkedAt={access.checkedAt}/>)}</div>
    <footer className="aid-access-source"><div><ShieldCheck size={17}/><span>İzin kaynağı</span><SourceLink value={robots.url} siteUrl={site.url} label="robots.txt"/></div><p>{http(robots.status)?`HTTP ${robots.status} · `:''}Son alım: {stamp(robots.fetchedAt)}</p>{!checked&&<p>İlk kontrol tamamlanana kadar tarayıcı sonuçları bilinmiyor olarak kalır.</p>}</footer>
   </section>
   <aside className="aid-indexnow"><header className="aid-section-heading"><div><span className="aid-index-symbol"><Link2 size={23}/></span><h3>Yeni URL’lerin keşfi</h3><p>IndexNow, destekleyen arama motorlarına değişen URL’leri bildirir.</p></div></header><div className="aid-index-body"><span className={'aid-index-state '+(['accepted','ready'].includes(indexState)?'ready':['waiting_key','key_validation_pending','retry_wait','daily_limit'].includes(indexState)?'waiting':'')}>{indexNames[indexState]||'Henüz kontrol edilmedi'}</span>
    {indexState==='key_validation_pending'?<p className="aid-index-explanation">HTTP 202: bildirim anahtar doğrulaması için bekliyor. Alındı sayısına eklenmez; indekslenme kanıtı değildir.</p>:indexState==='accepted'?<p className="aid-index-explanation">HTTP 200: URL bildirimi alındı. Bu yanıt, URL’nin tarandığı veya indekslendiği anlamına gelmez.</p>:indexState==='waiting_key'?<p className="aid-index-explanation">Herkese açık doğrulama dosyası doğrulanmalı. Dosya yerleştirildikten sonra erişim kontrolünü çalıştırın.</p>:indexState==='disabled'?<p className="aid-index-explanation">Bildirimler kapalı. Önce doğrulama dosyasının bu sitenin kendi adresinde okunabildiği doğrulanmalıdır.</p>:<p className="aid-index-explanation">Bildirim durumu, sunucudan alınan yanıtla tutulur. İndekslenme ve görünürlük sonucu ayrıca ölçülmelidir.</p>}
    <dl className="aid-index-counts"><div><dt>Alınan URL bildirimi</dt><dd>{number(index.acceptedUrlCount)}</dd></div><div><dt>Doğrulama bekleyen URL</dt><dd>{number(index.keyValidationPendingUrlCount)}</dd></div><div><dt>Bildirim kuyruğu</dt><dd>{number(index.pendingCount)}</dd></div></dl>
    <dl className="aid-index-times"><div><dt>Anahtar doğrulaması</dt><dd>{stamp(index.keyVerifiedAt)}</dd></div><div><dt>Son alınan bildirim</dt><dd>{stamp(index.lastAcceptedAt)}</dd></div>{index.nextRetryAt&&<div><dt>Yeniden deneme</dt><dd>{stamp(index.nextRetryAt)}</dd></div>}</dl>
    <details className="aid-settings"><summary>Doğrulama dosyası ve tercihler<ChevronDown size={16}/></summary><div><label className="aid-toggle"><input type="checkbox" checked={config.enabled===true} disabled={!!busy} onChange={event=>void act('config',{enabled:event.target.checked})}/><span><strong>Otomatik erişim kontrolleri</strong><small>Projenin otopilot akışı açıksa raporu düzenli güncelle.</small></span></label><label className="aid-toggle"><input type="checkbox" checked={config.indexNowEnabled===true} disabled={!!busy||(!config.indexNowEnabled&&!keyFresh)} onChange={event=>void act('config',{indexNowEnabled:event.target.checked})}/><span><strong>IndexNow bildirimleri</strong><small>{keyFresh?'Doğrulanmış anahtarla URL değişikliklerini bildir.':'Açmak için son 24 saatte doğrulanmış genel anahtar gerekir.'}</small></span></label><div className="aid-key-location"><strong>Genel doğrulama dosyası</strong><SourceLink value={config.keyLocation} siteUrl={site.url} label={config.keyLocation||'Adres henüz oluşmadı'}/>{config.key&&<label><span>Genel doğrulama anahtarı</span><input readOnly value={String(config.key)} aria-label="Genel doğrulama anahtarı" onFocus={event=>event.target.select()}/></label>}<p>Bu anahtar herkese açık doğrulama içindir. Tercihi açmak dosyayı siteye yüklemez.</p></div></div></details>
   </div></aside></div>
   <section className="aid-history"><header className="aid-section-heading"><div><h3>Son URL bildirimleri</h3><p>Alındı, doğrulama bekliyor ve yeniden deneme sonuçları ayrı tutulur.</p></div><span className="aid-source">IndexNow yanıtları</span></header>{list(report.recent).length?<div className="aid-table-scroll" tabIndex={0} role="region" aria-label="Son IndexNow bildirimleri"><table><thead><tr><th>Zaman</th><th>Sonuç</th><th>URL sayısı</th><th>HTTP</th><th>Yeniden deneme</th></tr></thead><tbody>{list(report.recent).map((row,index)=><tr key={row.at+'-'+index}><td>{stamp(row.at)}</td><td>{row.httpStatus===202?'Anahtar doğrulaması bekleniyor':indexNames[row.state]||'Sonuç alınamadı'}</td><td>{number(row.urlCount)}</td><td>{http(row.httpStatus)||'—'}</td><td>{row.retryAt?stamp(row.retryAt):'—'}</td></tr>)}</tbody></table></div>:<div className="aid-empty"><Clock3 size={24}/><div><strong>Henüz URL bildirim kaydı yok.</strong><p>Bildirimler açılıp doğrulanmış URL değişiklikleri gönderildiğinde gerçek yanıtlar burada görünür.</p></div></div>}</section>
   <footer className="aid-limitations"><Info size={18}/><div><p>Bu alan erişim ve keşif koşullarını ölçer. Tarama izni, HTTP yanıtı veya URL bildirimi; indekslenme, sıralama, alıntılanma ya da herhangi bir AI platformunda önerilme garantisi vermez.</p>{list(report.limitations).map((value,index)=><p key={index}>{String(value)}</p>)}</div></footer>
  </>:<div className="aid-empty"><Globe2 size={28}/><div><strong>Keşif raporu henüz alınamadı.</strong><p>Raporu yeniden alarak bu projenin kayıtlı kontrol durumunu görüntüleyebilirsiniz.</p><button className="aid-text-button" onClick={()=>setRevision(value=>value+1)}>Raporu yeniden al<ArrowRight size={15}/></button></div></div>}
 </section>
}

function SourceLink({value,siteUrl,label}:{value:any;siteUrl:string;label:string}){const url=sourceUrl(value,siteUrl);return url?<a href={url} target="_blank" rel="noreferrer"><span>{label}</span><ExternalLink size={13}/></a>:<span className="aid-unknown-source">{value?'Kaynak adresi doğrulanamadı':'Kaynak henüz alınmadı'}</span>}

function Flag({value,yes,no}:{value:any;yes:string;no:string}){return <span className={'aid-flag '+(value===true?'positive':value===false?'negative':'unknown')}>{value===true?yes:value===false?no:'Bilinmiyor'}</span>}

function PlatformProbe({platform,probe,sampleUrl,checkedAt}:{platform:Row;probe?:Row;sampleUrl:string;checkedAt:any}){
 const code=http(probe?.httpStatus)
 return <details className="aid-platform"><summary><span className="aid-platform-name"><span>{platform.name}</span><small>{platform.description}</small></span><span className="aid-platform-robots"><i>robots.txt</i><Flag value={probe?.robotsAllowed} yes="İzin var" no="Engelli"/></span><span className="aid-platform-http"><i>HTTP</i><span className={'aid-http '+(code&&code>=200&&code<300?'positive':code?'negative':'unknown')}>{code?`${code} yanıtı`:probe?.state==='unavailable'?'Ölçülemedi':'Bilinmiyor'}</span><ChevronDown size={16}/></span></summary><div className="aid-probe-details"><dl><div><dt>Kullandığımız User-Agent</dt><dd><code>{probe?.userAgent||platform.agent}</code></dd></div><div><dt>Denenen sayfa</dt><dd>{sampleUrl?<a href={sampleUrl} target="_blank" rel="noreferrer">{sampleUrl}<ExternalLink size={13}/></a>:'Henüz seçilmedi'}</dd></div><div><dt>Canonical adres eşleşmesi</dt><dd><Flag value={probe?.canonicalMatches} yes="Eşleşiyor" no="Eşleşmiyor"/></dd></div><div><dt>Yanıttaki indeks izni</dt><dd><Flag value={probe?.indexable} yes="Engel gözlenmedi" no="Engel gözlendi"/></dd></div><div><dt>Kontrol zamanı</dt><dd>{stamp(checkedAt)}</dd></div></dl>{probe?.note&&<p>{String(probe.note)}</p>}<p className="aid-probe-note">Bu istek gerçek {platform.description} botuna ait trafik olarak doğrulanmamıştır.</p></div></details>
}

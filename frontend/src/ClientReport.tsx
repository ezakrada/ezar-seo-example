import {useEffect,useState} from 'react'
import {CalendarRange,ExternalLink,LoaderCircle,Palette,Save,FileBarChart2} from 'lucide-react'
import {api} from './api'
import './commerce-center.css'
import './client-report.css'

type Row=Record<string,any>
const put=(path:string,data:unknown)=>api(path,{method:'PUT',body:JSON.stringify(data)})
const lastMonth=()=>{const now=new Date();const value=new Date(now.getFullYear(),now.getMonth()-1,1);return value.getFullYear()+'-'+String(value.getMonth()+1).padStart(2,'0')}
const thisMonth=()=>{const now=new Date();return now.getFullYear()+'-'+String(now.getMonth()+1).padStart(2,'0')}
const number=(value:any,digits=0)=>typeof value==='number'?value.toLocaleString('tr-TR',{maximumFractionDigits:digits}):'—'
const brandingFields:[string,string,string][]=[['agencyName','Ajans adı','text'],['logoUrl','Logo adresi (https)','url'],['primaryColor','Ana renk','color'],['contactEmail','İletişim e-postası','email'],['contactPhone','Telefon','tel'],['website','Web sitesi (https)','url'],['footerNote','Alt bilgi notu','text']]

export default function ClientReport({site}:{site:Row}){
  const base=`/sites/${encodeURIComponent(site.id)}/reports`
  const [month,setMonth]=useState(lastMonth()),[report,setReport]=useState<Row|null>(null),[settings,setSettings]=useState<Row|null>(null),[branding,setBranding]=useState<Row|null>(null)
  const [busy,setBusy]=useState(''),[error,setError]=useState(''),[message,setMessage]=useState('')
  const load=async()=>{setError('');try{setReport(await api(base+'/monthly?month='+encodeURIComponent(month)))}catch(err:any){setError(err.message);setReport(null)}}
  useEffect(()=>{Promise.all([api(base+'/settings'),api('/reports/branding')]).then(([siteSettings,brand])=>{setSettings(siteSettings);setBranding(brand)}).catch(err=>setError(err.message))},[base])
  useEffect(()=>{void load()},[base,month])
  const save=async(kind:'settings'|'branding')=>{setBusy(kind);setError('');setMessage('');try{if(kind==='settings')setSettings(await put(base+'/settings',settings));else setBranding(await put('/reports/branding',branding));setMessage(kind==='settings'?'Müşteri bilgileri kaydedildi.':'Ajans markası kaydedildi; tüm müşteri raporlarında kullanılır.');await load()}catch(err:any){setError(err.message)}finally{setBusy('')}}
  const htmlUrl='/api'+base+'/monthly.html?month='+encodeURIComponent(month)
  const search=report?.searchConsole
  return <div className="client-report">
    <header className="cr-heading"><div className="cr-symbol"><FileBarChart2 size={24}/></div><div><h2>Beyaz etiketli aylık rapor</h2><p>Müşterinize kendi markanızla, yazdırılabilir ve PDF olarak kaydedilebilir bir aylık SEO raporu hazırlayın.</p></div>
      <label className="cr-month"><CalendarRange size={16}/><span className="sr-only">Rapor ayı</span><input type="month" value={month} max={thisMonth()} onChange={e=>e.target.value&&setMonth(e.target.value)}/></label>
      <a className="cc-button" href={htmlUrl} target="_blank" rel="noopener noreferrer"><ExternalLink size={16}/>Raporu aç</a></header>
    {error&&<div className="cc-error" role="alert">{error}</div>}{message&&<div className="cc-success" role="status">{message}</div>}
    {report?<section className="cr-preview" style={{'--brand':report.branding?.primaryColor||'#2556d8'} as React.CSSProperties}>
      <div className="cr-preview-head"><div><small>{report.monthLabel} · Aylık SEO raporu</small><strong>{report.clientName||report.siteName}</strong></div><span>{report.branding?.agencyName}</span></div>
      {report.highlights?.length?<ul className="cr-highlights">{report.highlights.map((item:string)=><li key={item}>{item}</li>)}</ul>:<p className="cc-muted">Bu ay için öne çıkan bir gelişme kaydedilmedi.</p>}
      <div className="cr-kpis"><div><span>Yayımlanan içerik</span><b>{report.content.publishedCount}</b></div><div><span>Yeni sayfa/ürün</span><b>{report.inventory.new}</b></div><div><span>Organik tıklama</span><b>{search?.available?number(search.current.clicks):'—'}</b></div><div><span>Gösterim</span><b>{search?.available?number(search.current.impressions):'—'}</b></div><div><span>Katalog puanı</span><b>{report.commerce?.score??'—'}</b></div></div>
      {!search?.available&&<p className="cc-note">{search?.stale?'Search Console mülkü değiştiği için eski arama verisi rapora alınmadı; yeniden eşitleyin.':'Bu ay için Search Console verisi yok; Google bağlantısı kurulduğunda arama performansı rapora eklenir.'}</p>}
    </section>:<div className="cc-loading"><LoaderCircle className="spin" size={18}/>Rapor hazırlanıyor</div>}
    <div className="cr-forms">
      {settings&&<form className="cc-panel" onSubmit={e=>{e.preventDefault();void save('settings')}}><div className="cc-panel-heading"><Save size={18}/><div><h3>Bu müşteri</h3><p>Raporun başlığında görünen ad ve bu aya özel notunuz.</p></div></div>
        <label className="cc-field"><span>Müşteri adı</span><input value={settings.clientName} maxLength={120} onChange={e=>setSettings({...settings,clientName:e.target.value})}/></label>
        <label className="cc-field"><span>Ajans notu</span><textarea rows={4} maxLength={1500} value={settings.monthNote} onChange={e=>setSettings({...settings,monthNote:e.target.value})} placeholder="Bu ay öne çıkan çalışmalar ve sonraki adımlar"/></label>
        <div className="cc-actions"><button className="cc-button" disabled={!!busy}>{busy==='settings'?<LoaderCircle className="spin" size={16}/>:<Save size={16}/>}Kaydet</button></div></form>}
      {branding&&<form className="cc-panel" onSubmit={e=>{e.preventDefault();void save('branding')}}><div className="cc-panel-heading"><Palette size={18}/><div><h3>Ajans markası</h3><p>Tüm müşteri raporlarında kullanılır. Logo herkese açık bir https adresinden yüklenir.</p></div></div>
        <div className="cr-brand-grid">{brandingFields.map(([key,label,type])=><label className="cc-field" key={key}><span>{label}</span><input type={type} value={branding[key]||''} onChange={e=>setBranding({...branding,[key]:e.target.value})} required={key==='agencyName'}/></label>)}</div>
        <div className="cc-actions"><button className="cc-button" disabled={!!busy}>{busy==='branding'?<LoaderCircle className="spin" size={16}/>:<Palette size={16}/>}Markayı kaydet</button></div></form>}
    </div>
  </div>
}

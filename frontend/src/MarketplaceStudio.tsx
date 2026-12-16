import {useEffect,useState} from 'react'
import {CheckCircle2,ClipboardCopy,LoaderCircle,RotateCcw,Settings2,Store,XCircle} from 'lucide-react'
import {api,post} from './api'

type Row=Record<string,any>
const limitNames:Record<string,string>={titleMin:'Başlık en az',titleIdealMin:'İdeal en az',titleIdealMax:'İdeal en çok',titleMax:'Başlık en çok',descriptionMin:'Açıklama en az'}
const severityNames:Record<string,string>={error:'Hata',warning:'Uyarı',info:'Bilgi'}

function Issues({result}:{result:Row}){
  if(!result)return null
  return <div className="ms-validation"><div className={'ms-score '+(result.ready?'ok':'bad')}>{result.ready?<CheckCircle2 size={15}/>:<XCircle size={15}/>}<b>{result.score}</b><span>{result.ready?'Yayına uygun':'Düzeltme gerekli'}</span></div>
    {result.issues?.length?<ul>{result.issues.map((issue:Row)=><li key={issue.code} className={issue.severity}><span>{severityNames[issue.severity]}</span>{issue.message}</li>)}</ul>:<p className="cc-muted">Kural ihlali bulunmadı.</p>}</div>
}

function MarketCard({item,base,brand}:{item:Row;base:string;brand:string}){
  const [title,setTitle]=useState(item.suggestion.title),[description,setDescription]=useState(item.suggestion.description)
  const [check,setCheck]=useState<Row>(item.suggestion.validation),[busy,setBusy]=useState(false),[copied,setCopied]=useState('')
  const limits=item.limits
  const validate=async()=>{setBusy(true);try{setCheck(await post(base+'/marketplace/validate',{marketplace:item.marketplace,title,description,brand}))}finally{setBusy(false)}}
  const copy=async(label:string,text:string)=>{try{await navigator.clipboard.writeText(text);setCopied(label);setTimeout(()=>setCopied(''),1600)}catch{setCopied('')}}
  const over=title.length>limits.titleMax||title.length<limits.titleMin
  return <article className="ms-card">
    <header><h4>{item.name}</h4><small title={item.source}>{item.customized?'Özel sınırlar':'Varsayılan sınırlar'} · {limits.titleMin}–{limits.titleMax} karakter</small></header>
    <div className="ms-compare"><div><span>Mevcut</span><b>{item.current.score}</b></div><div><span>Öneri</span><b>{check.score}</b></div></div>
    <label className="cc-field"><span>Başlık <em className={over?'bad':''}>{title.length}/{limits.titleMax}</em></span><input value={title} onChange={e=>setTitle(e.target.value)} maxLength={1000}/></label>
    <label className="cc-field"><span>Açıklama <em>{description.length} karakter</em></span><textarea rows={6} value={description} onChange={e=>setDescription(e.target.value)} maxLength={30000}/></label>
    {item.suggestion.notes?.map((note:string)=><p className="cc-note" key={note}>{note}</p>)}
    <div className="cc-actions"><button type="button" className="cc-button secondary" onClick={validate} disabled={busy}>{busy?<LoaderCircle className="spin" size={15}/>:<CheckCircle2 size={15}/>}Kurallara göre kontrol et</button>
      <button type="button" className="cc-button ghost" onClick={()=>copy('title',title)}><ClipboardCopy size={15}/>{copied==='title'?'Kopyalandı':'Başlığı kopyala'}</button>
      <button type="button" className="cc-button ghost" onClick={()=>copy('description',description)}><ClipboardCopy size={15}/>{copied==='description'?'Kopyalandı':'Açıklamayı kopyala'}</button></div>
    <Issues result={check}/>
    <details className="ms-current"><summary>Mevcut ürün bilgisinin denetimi</summary><Issues result={item.current}/></details>
  </article>
}

function RulesEditor({base,onSaved}:{base:string;onSaved:()=>void}){
  const [profiles,setProfiles]=useState<Row|null>(null),[draft,setDraft]=useState<Row>({}),[error,setError]=useState(''),[busy,setBusy]=useState(false)
  useEffect(()=>{api(base+'/marketplace/rules').then(data=>{setProfiles(data.profiles);setDraft(data.profiles)}).catch(err=>setError(err.message))},[base])
  const save=async(reset=false)=>{setBusy(true);setError('');try{const payload:Row={};if(!reset)for(const [key,values] of Object.entries(draft)){const changed:Row={};for(const name of Object.keys(limitNames)){const value=Number((values as Row)[name]);if(value!==profiles?.[key]?.[name]||profiles?.[key]?.customized)changed[name]=value}if(Object.keys(changed).length)payload[key]=changed}
    const data=await api(base+'/marketplace/rules',{method:'PUT',body:JSON.stringify(payload)});setProfiles(data.profiles);setDraft(data.profiles);onSaved()}catch(err:any){setError(err.message)}finally{setBusy(false)}}
  if(!profiles)return error?<div className="cc-error">{error}</div>:null
  return <details className="ms-rules"><summary><Settings2 size={15}/>Pazaryeri sınırlarını düzenle</summary>
    <p className="cc-note">Varsayılanlar sektör kaynaklarından alınmıştır ve pazaryerleri kurallarını sık değiştirir. Satıcı panelinizdeki kategoriye özel değerleri girin.</p>
    <div className="ms-rules-grid">{Object.entries(draft).map(([key,values])=><fieldset key={key}><legend>{(values as Row).name}{(values as Row).customized&&<em>özel</em>}</legend><small>{(values as Row).source}</small>
      {Object.entries(limitNames).map(([name,label])=><label key={name}><span>{label}</span><input type="number" min={0} max={5000} value={(values as Row)[name]} onChange={e=>setDraft(current=>({...current,[key]:{...current[key],[name]:e.target.value}}))}/></label>)}</fieldset>)}</div>
    {error&&<div className="cc-error" role="alert">{error}</div>}
    <div className="cc-actions"><button type="button" className="cc-button" disabled={busy} onClick={()=>save(false)}>Sınırları kaydet</button><button type="button" className="cc-button ghost" disabled={busy} onClick={()=>save(true)}><RotateCcw size={15}/>Varsayılanlara dön</button></div>
  </details>
}

export default function MarketplaceStudio({site,productId}:{site:Row;productId?:string}){
  const base=`/sites/${encodeURIComponent(site.id)}/commerce`
  const [products,setProducts]=useState<Row[]>([]),[selected,setSelected]=useState(productId||''),[preview,setPreview]=useState<Row|null>(null)
  const [markets,setMarkets]=useState<string[]>(['trendyol','hepsiburada','n11','amazon_tr']),[busy,setBusy]=useState(false),[error,setError]=useState(''),[revision,setRevision]=useState(0)
  useEffect(()=>{api(base+'/products?limit=200').then(data=>{setProducts(data.products||[]);if(!selected&&data.products?.[0])setSelected(data.products[0].id)}).catch(err=>setError(err.message))},[base])
  useEffect(()=>{if(productId)setSelected(productId)},[productId])
  const generate=async()=>{if(!selected||!markets.length)return;setBusy(true);setError('');try{setPreview(await post(base+'/marketplace/preview',{productId:selected,marketplaces:markets}))}catch(err:any){setError(err.message)}finally{setBusy(false)}}
  useEffect(()=>{if(selected)void generate()},[selected,revision])
  const brand=products.find(item=>item.id===selected)?.brand||''
  const names:Record<string,string>={trendyol:'Trendyol',hepsiburada:'Hepsiburada',n11:'n11',amazon_tr:'Amazon.com.tr'}
  return <section className="cc-panel marketplace-studio"><div className="cc-panel-heading"><Store size={18}/><div><h3>Pazaryeri içerik stüdyosu</h3><p>Ürün bilgisinden her pazaryerinin kurallarına uygun başlık ve açıklama taslağı hazırlar. Hiçbir şey pazaryerine gönderilmez.</p></div></div>
    <div className="ms-controls"><label className="cc-field"><span>Ürün</span><select value={selected} onChange={e=>setSelected(e.target.value)}>{products.map(item=><option key={item.id} value={item.id}>{item.name||item.id}{item.sku?' · '+item.sku:''}</option>)}</select></label>
      <div className="ms-markets" role="group" aria-label="Pazaryerleri">{Object.entries(names).map(([key,label])=><label key={key}><input type="checkbox" checked={markets.includes(key)} onChange={e=>setMarkets(current=>e.target.checked?[...current,key]:current.filter(item=>item!==key))}/>{label}</label>)}</div>
      <button type="button" className="cc-button" onClick={generate} disabled={busy||!selected||!markets.length}>{busy?<LoaderCircle className="spin" size={15}/>:<Store size={15}/>}Taslak hazırla</button></div>
    {error&&<div className="cc-error" role="alert">{error}</div>}
    {preview&&<><p className="cc-note">{preview.notice}</p><div className="ms-cards">{preview.results.map((item:Row)=><MarketCard key={preview.productId+item.marketplace+revision} item={item} base={base} brand={brand}/>)}</div></>}
    <RulesEditor base={base} onSaved={()=>setRevision(value=>value+1)}/>
  </section>
}

import {useEffect,useMemo,useRef,useState} from 'react'
import {ArrowUpRight,Command,Compass,FileText,Globe2,Layers3,LoaderCircle,Plus,Search,Sparkles,X} from 'lucide-react'
import type {LucideIcon} from 'lucide-react'
import {api,domain,list} from './api'
import {modelCatalog} from './ModelPicker'
import './command-search.css'

type Row=Record<string,any>
type Entry={id:string;title:string;detail:string;group:string;icon:LucideIcon;run:()=>void}
export default function CommandPalette({sites,onClose,onNavigate,onSite,onModel,onAdd,onContent}:{sites:Row[];onClose:()=>void;onNavigate:(view:string)=>void;onSite:(site:Row)=>void;onModel:(query:string)=>void;onAdd:()=>void;onContent:(content:Row)=>void}) {
  const [query,setQuery]=useState(''),[index,setIndex]=useState(0),[providers,setProviders]=useState<Row[]>([]),[contents,setContents]=useState<Row[]>([]),[loading,setLoading]=useState(true),[loadError,setLoadError]=useState('')
  const panel=useRef<HTMLDivElement>(null),input=useRef<HTMLInputElement>(null)
  useEffect(()=>{let alive=true;Promise.allSettled([api('/providers'),api('/contents')]).then(results=>{if(!alive)return;if(results[0].status==='fulfilled')setProviders(list(results[0].value,'providers'));if(results[1].status==='fulfilled')setContents(list(results[1].value,'contents'));if(results.some(result=>result.status==='rejected'))setLoadError('Bazı sonuçlar yüklenemedi. Açık çalışma alanların kullanılabilir.');setLoading(false)});return()=>{alive=false}},[])
  useEffect(()=>{const previous=document.activeElement as HTMLElement;const old=document.body.style.overflow;document.body.style.overflow='hidden';input.current?.focus();return()=>{document.body.style.overflow=old;previous?.focus()}},[])
  const entries=useMemo(()=>{
    const commands:Entry[]=[
      {id:'add',title:'Web sitesi ekle',detail:'Yeni bir marka için çalışma alanı',group:'Hızlı işlemler',icon:Plus,run:onAdd},
      {id:'models',title:'Model kütüphanesini aç',detail:'Modeller, favoriler ve görev seçimleri',group:'Hızlı işlemler',icon:Sparkles,run:()=>onNavigate('models')},
      {id:'sites',title:'Web sitelerini aç',detail:'Çoklu seçim ve toplu işlemler',group:'Hızlı işlemler',icon:Globe2,run:()=>onNavigate('sites')},
      {id:'research',title:'Araştırma ve GEO',detail:'Her siteye özel görünürlük çalışmaları',group:'Hızlı işlemler',icon:Compass,run:()=>onNavigate('research')},
      {id:'runs',title:'İşlem merkezini aç',detail:'Çalışan işler ve geçmiş kayıtları',group:'Hızlı işlemler',icon:Layers3,run:()=>onNavigate('runs')}
    ]
    const needle=query.trim().toLocaleLowerCase('tr')
    const match=(value:string)=>value.toLocaleLowerCase('tr').includes(needle)
    const websiteEntries=sites.filter(site=>!needle||match(`${site.name} ${site.url}`)).slice(0,6).map(site=>({id:`site-${site.id}`,title:site.name,detail:domain(site.url),group:'Web sitelerin',icon:Globe2,run:()=>onSite(site)}))
    const modelEntries=needle?modelCatalog(providers).filter(model=>match(`${model.name} ${model.model} ${model.providerName}`)).slice(0,6).map(model=>({id:model.key,title:model.name,detail:model.providerName,group:'Modeller',icon:Sparkles,run:()=>onModel(model.model)})):[]
    const contentEntries=needle?contents.filter(content=>match(`${content.title} ${content.slug||''}`)).slice(0,4).map(content=>({id:`content-${content.id}`,title:content.title,detail:sites.find(site=>site.id===content.siteId)?.name||'İçerik stüdyosu',group:'İçerikler',icon:FileText,run:()=>onContent(content)})):[]
    return [...commands.filter(item=>!needle||match(`${item.title} ${item.detail}`)),...websiteEntries,...modelEntries,...contentEntries]
  },[query,sites,providers,contents,onAdd,onNavigate,onSite,onModel,onContent])
  useEffect(()=>{setIndex(0)},[query])
  useEffect(()=>{panel.current?.querySelector(`[data-command-index="${index}"]`)?.scrollIntoView({block:'nearest'})},[index])
  function choose(entry:Entry){onClose();entry.run()}
  return <div className="command-backdrop" onMouseDown={event=>{if(event.target===event.currentTarget)onClose()}}>
    <div className="command-panel" role="dialog" aria-modal="true" aria-label="Hızlı komutlar" ref={panel} onKeyDown={event=>{
      if(event.key==='Escape'){event.preventDefault();onClose()}
      if(event.key==='ArrowDown'){event.preventDefault();setIndex(value=>Math.min(entries.length-1,value+1))}
      if(event.key==='ArrowUp'){event.preventDefault();setIndex(value=>Math.max(0,value-1))}
      if(event.key==='Enter'&&event.target===input.current&&entries[index]){event.preventDefault();choose(entries[index])}
      if(event.key==='Tab'){const controls=Array.from(panel.current?.querySelectorAll<HTMLElement>('input,button')||[]);if(event.shiftKey&&document.activeElement===controls[0]){event.preventDefault();controls.at(-1)?.focus()}else if(!event.shiftKey&&document.activeElement===controls.at(-1)){event.preventDefault();controls[0]?.focus()}}
    }}>
      <div className="command-search"><Search size={22}/><input ref={input} value={query} onChange={event=>setQuery(event.target.value)} placeholder="Bir site, model veya işlem bul…" aria-label="Hızlı komutlarda ara" aria-controls="command-results"/><button type="button" onClick={onClose} aria-label="Hızlı komutları kapat"><X size={20}/></button></div>
      <div className="command-results" id="command-results" aria-live="polite">
        {entries.map((entry,position)=><div key={entry.id}>{(position===0||entries[position-1].group!==entry.group)&&<h3>{entry.group}</h3>}<button className={`command-result ${position===index?'is-current':''}`} data-command-index={position} onMouseMove={()=>setIndex(position)} onClick={()=>choose(entry)}><span className="command-result-symbol"><entry.icon size={20}/></span><span><strong>{entry.title}</strong><small>{entry.detail}</small></span><ArrowUpRight size={17}/></button></div>)}
        {!entries.length&&<div className="command-empty"><Search size={27}/><strong>Eşleşen sonuç yok.</strong><span>Başka bir model, site adı veya işlem ara.</span></div>}
        {loading&&<div className="command-loading"><LoaderCircle size={15} className="spin"/>Kütüphanen aranıyor…</div>}
        {loadError&&<p className="command-load-error">{loadError}</p>}
      </div>
      <footer><span><Command size={15}/>Hızlı erişim</span><span><kbd>↑</kbd><kbd>↓</kbd>gezin <kbd>↵</kbd>aç <kbd>esc</kbd>kapat</span></footer>
    </div>
  </div>
}

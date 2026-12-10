import {useMemo} from 'react'
import DOMPurify from 'dompurify'
import './editorial-preview.css'

function editorialImage(value:string){
  try{
    const url=new URL(value)
    const path=decodeURIComponent(url.pathname+' '+url.search)
    return url.protocol==='https:'&&!/(?:^|[\/_.\s=-])(?:logo|favicon|wordmark|brandmark|placeholder|sprite|no[-_]?image|default[-_]?image)(?:[\/_.\s?=&-]|$)/i.test(path)
  }catch{return false}
}

export default function EditorialPreview({content}:{content:Record<string,unknown>}){
  const title=String(content.title||'İçerik başlığı')
  const cover=String(content.coverImage||'')
  const result=useMemo(()=>{
    const safe=DOMPurify.sanitize(String(content.html||''),{FORBID_TAGS:['style','form','input','button','iframe'],FORBID_ATTR:['style','class','id']})
    const node=document.createElement('div');node.innerHTML=safe
    let omitted=0
    for(const image of node.querySelectorAll('img')){
      if(!editorialImage(image.getAttribute('src')||'')||/\b(?:logo|favicon|wordmark)\b/i.test(image.getAttribute('alt')||'')){image.remove();omitted++}
      else image.setAttribute('loading','lazy')
    }
    for(const heading of node.querySelectorAll('h1')){
      if(heading.textContent?.trim()===title.trim())heading.remove()
      else{const replacement=document.createElement('h2');replacement.textContent=heading.textContent;heading.replaceWith(replacement)}
    }
    for(const figure of node.querySelectorAll('figure'))if(!figure.querySelector('img'))figure.remove()
    const repeatedCover=Array.from(node.querySelectorAll('img')).some(image=>image.getAttribute('src')===cover)
    return {html:node.innerHTML,omitted,repeatedCover}
  },[content.html,title,cover])
  const validCover=cover&&editorialImage(cover)
  return <div className="editorial-preview-wrap">
    {((cover&&!validCover)||result.omitted>0)&&<p className="editorial-preview-warning" role="status">Logo ve yer tutucular yazı görseli olarak gösterilmez. Konuyla ilgili bir görsel seçin veya kapak alanını boş bırakın.</p>}
    <article className="editorial-preview" aria-label="Yazı önizlemesi">
      <header><h1>{title}</h1>{content.excerpt?<p>{String(content.excerpt)}</p>:null}</header>
      {validCover&&!result.repeatedCover&&<figure><img src={cover} alt={title} decoding="async"/></figure>}
      <div className="editorial-preview-prose" dangerouslySetInnerHTML={{__html:result.html}}/>
    </article>
  </div>
}

export class APIError extends Error { status: number; constructor(message:string,status:number) {super(message);this.status=status} }
export async function api<T=any>(path:string,options:RequestInit={}):Promise<T> {
  const response=await fetch('/api'+path,{credentials:'same-origin',...options,headers:{...(options.body?{'Content-Type':'application/json'}:{}),...options.headers}})
  let data:any={}; try {data=await response.json()} catch {data={error:'Sunucudan geçerli bir yanıt alınamadı.'}}
  if(!response.ok) {if(response.status===401&&!path.startsWith('/auth/'))window.dispatchEvent(new Event('session-expired'));throw new APIError(typeof data.error==='string'?data.error:data.error?.message||data.message||(typeof data.detail==='string'?data.detail:Array.isArray(data.detail)?data.detail.map((d:any)=>d.msg||'Geçersiz alan').join('; '):'İşlem tamamlanamadı.'),response.status)}
  return data
}
export const post=<T=any>(path:string,data:unknown={})=>api<T>(path,{method:'POST',body:JSON.stringify(data)})
export const patch=<T=any>(path:string,data:unknown)=>api<T>(path,{method:'PATCH',body:JSON.stringify(data)})
export const list=(data:any,key?:string):any[]=>Array.isArray(data)?data:Array.isArray(data?.[key||'items'])?data[key||'items']:Array.isArray(data?.items)?data.items:Array.isArray(data?.data)?data.data:[]
export const date=(value:any,opts:Intl.DateTimeFormatOptions={day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'})=>value?new Date(value).toLocaleString('tr-TR',opts):'Henüz yok'
export const domain=(url:string='')=>url.replace(/^https?:\/\//,'').replace(/\/$/,'')

import { Globe2, ShieldCheck } from 'lucide-react'

type Row = Record<string, any>

export function ProviderResearchStatus({provider,busy,onChange}:{provider:Row;busy:boolean;onChange:(mode:string)=>void}) {
  const models=Array.isArray(provider.models)?provider.models:[]
  const model=models.find((item:Row)=>item.id===provider.model)
  const checked=provider.webResearch?.[provider.model]
  const mode=provider.webResearchMode||'auto'
  const proof=mode==='disabled'?'Kapalı':checked?.status==='supported'?'Kaynaklarla doğrulandı':checked?.status==='temporary_error'?'Tekrar denenecek':checked?.status==='unsupported'?'Destek doğrulanmadı':'Henüz doğrulanmadı'
  const message=mode==='disabled'?'Yerleşik arama kapalı. Diğer araştırma kaynakları kullanılabilir.'
    :checked?.status==='supported'?'Bu modelin yerleşik web araması doğrulandı.'
    :checked?.status==='temporary_error'?'Yerleşik arama geçici olarak yanıt vermedi. Yardımcı kaynaklarla devam edilir.'
    :checked?.status==='unsupported'?'Bu bağlantıda yerleşik arama doğrulanamadı. Diğer kaynaklarla devam edilir.'
    :model?.capabilities?.search?'Model arama desteği bildiriyor. İlk araştırmada gerçek kaynaklarıyla doğrulanır.'
    :'Model arama desteği bildirmiyorsa site verisi ve yardımcı kaynaklar kullanılır.'
  return <div className="provider-native-research">
    <div className="provider-research-proof"><span><Globe2 size={16}/>Modelin web araştırması</span><strong className={checked?.status==='supported'&&mode!=='disabled'?'verified':''}>{proof}</strong></div>
    <label><span>Arama yöntemi</span><select aria-label={`${provider.name} web araştırması`} value={mode} disabled={busy} onChange={event=>onChange(event.target.value)}>
      <option value="auto">Otomatik</option>
      <option value="responses">Yerleşik web aramasını dene</option>
      <option value="disabled">Yerleşik web aramasını kapat</option>
    </select></label>
    <p><ShieldCheck size={14}/><span>{message}</span></p><small className="provider-research-scope">Bu durum sağlayıcının varsayılan modeli içindir. Görevde seçilen model ayrıca doğrulanır.</small>
  </div>
}

import {X} from 'lucide-react'
import './working-hours.css'

export default function WorkingHours({value,onChange}:{value:number[];onChange:(value:number[])=>void}){
 const hours=[...value].sort((a,b)=>a-b)
 function toggle(hour:number){if(hours.includes(hour)){if(hours.length>1)onChange(hours.filter(value=>value!==hour))}else if(hours.length<3)onChange([...hours,hour].sort((a,b)=>a-b))}
 return <div className="working-hours"><div className="working-hours-presets">{[{hour:9,name:'Sabah'},{hour:13,name:'Öğlen'},{hour:19,name:'Akşam'}].map(item=><button type="button" key={item.hour} className={hours.includes(item.hour)?'selected':''} aria-pressed={hours.includes(item.hour)} onClick={()=>toggle(item.hour)}><span>{item.name}</span><strong>{String(item.hour).padStart(2,'0')}:00</strong></button>)}</div><div className="working-hours-custom">{hours.filter(hour=>![9,13,19].includes(hour)).map(hour=><button type="button" key={hour} onClick={()=>toggle(hour)}>{String(hour).padStart(2,'0')}:00<X size={13}/></button>)}<select aria-label="Başka çalışma saati ekle" value="" disabled={hours.length>=3} onChange={event=>{if(event.target.value!=='')toggle(Number(event.target.value))}}><option value="">Başka saat ekle</option>{Array.from({length:24},(_,hour)=>hour).filter(hour=>!hours.includes(hour)).map(hour=><option key={hour} value={hour}>{String(hour).padStart(2,'0')}:00</option>)}</select></div><small>Günde en fazla üç çalışma. Saatler projenin saat dilimine göredir; günlük yayın üst sınırı ayrıca uygulanır.</small></div>
}

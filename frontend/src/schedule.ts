export function siteHours(site:Record<string,any>):number[]{
  const hours=Array.isArray(site.runHours)&&site.runHours.length?site.runHours:[site.runHour??9]
  return [...new Set<number>(hours.map(Number))].filter(hour=>Number.isInteger(hour)&&hour>=0&&hour<=23).sort((a,b)=>a-b)
}
export function scheduleLabel(site:Record<string,any>):string{return siteHours(site).map(hour=>`${String(hour).padStart(2,'0')}:00`).join(' / ')}

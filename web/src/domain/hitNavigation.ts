import { cloneQuery, validateQuery, type CatalogueQuery } from './catalogue'
import type { PanelTab } from './panels'

export interface SearchContext { version:1; query:CatalogueQuery; pages:number[]; documentRevision?:number }
export interface HitNavigatorState { open:boolean; collapsed:boolean; x?:number; y?:number; dockedExpanded?:boolean }
export function readSearchContext(tab:PanelTab):SearchContext|null {
  const value=tab.state.searchContext as SearchContext|undefined
  if(!value||value.version!==1||!Array.isArray(value.pages)||!value.query)return null
  try { validateQuery(value.query) } catch { return null }
  const pages=[...new Set(value.pages.filter((page)=>Number.isInteger(page)&&page>0))].sort((a,b)=>a-b)
  return pages.length?{version:1,query:cloneQuery(value.query),pages,...(Number.isInteger(value.documentRevision) ? {documentRevision:value.documentRevision}: {})}:null
}
export function adjacentHitPage(pages:number[],current:number,direction:-1|1):number|null {
  return direction===1?pages.find((page)=>page>current)??null:[...pages].reverse().find((page)=>page<current)??null
}

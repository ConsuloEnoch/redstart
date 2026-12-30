export type FieldKind = 'text' | 'date' | 'number' | 'choice'
export interface FieldOption { id?: string; name: string; active: boolean }
export interface CatalogueField { id: string; name: string; kind: FieldKind; active: boolean; revision: number; options: FieldOption[] }
export interface FieldSchema { fields: CatalogueField[]; labels: Record<string,string> }
export interface ItemTime {
  rawText: string
  calendar: 'gregorian' | 'lunar' | 'unspecified'
  precision: 'year' | 'month' | 'day' | 'range'
  startDay: number
  endDay: number
  startIso: string
  endIso: string
  source?: string
  updatedAt?: string
}
export interface EntryDetail { id: number; uuid: string; metadata: Record<string,string>; custom: Record<string,{value:string;display:string}>; itemTime?: ItemTime | null; origin:string; version:string }
export interface CustomCondition {fieldId:string;op:'eq'|'contains'|'prefix'|'range';value?:string;min?:string;max?:string}
export const fieldKinds:Record<FieldKind,string> = {text:'文本',number:'精确数值',date:'历史日期',choice:'单选'}
export function catalogueRequest<T>(generation:string,operation:string,args:Record<string,unknown>={}) {
  const api=window.shiliao?.cataloguing
  if(!api)throw new Error('当前宿主未连接编目服务。')
  return api.request<T>(generation,operation,JSON.parse(JSON.stringify(args)))
}

export interface PageAddress {
  libraryUuid?:string; documentUuid:string; versionUuid:string; pageUuid:string; revisionId:string|null; highlight?:{from:number;to:number}
}
export interface EditionHit { version:string; name:string; adopted:boolean; hitPages:number; count:number; firstPage:string; revision:string|null; firstLocation?:{from:number;to:number;range?:{start:number;end:number}} }
export interface BodyVersion {id:number;version_uuid:string;kind:'manual'|'ocr'|'imported_text'|'curated';name:string;is_adopted:number;pages:number}
export interface BodyPage {pageUuid:string;pageId:number;pageNo:number;head:string|null;status:string}
export interface BodyRevision {id:string;content_hash:string;char_count:number;created_at:string}
export interface BodyMark {id:string;kind:string;exact:string;note?:string;ranges:Array<{start:number;end:number}>;status:string}
export interface BodyContent extends BodyPage {
  text:string;totalChars:number;nextOffset:number;revisionId:string|null;contentHash:string;label:string|null
  location:PageAddress;source:{file_id:number;source_page_no:number}|null
  links:Array<{pageUuid:string;versionUuid:string;pageNo:number}>;notes:BodyMark[]
}
export interface EditionCatalogue {versions:BodyVersion[];files:Array<{id:number;name:string;file_ext:string}>;jobs:Array<{id:number;kind:string;status:string;version:string}>}

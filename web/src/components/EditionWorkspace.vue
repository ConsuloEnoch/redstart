<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { Button } from './ui/button'
import { Input } from './ui/input'
import { Textarea } from './ui/textarea'
import { Checkbox } from './ui/checkbox'
import { Field, FieldLabel } from './ui/field'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from './ui/select'
import { AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from './ui/alert-dialog'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from './ui/dialog'
import ReaderImage from './reader/ReaderImage.vue'
import ReaderPdf from './reader/ReaderPdf.vue'
import { catalogueRequest, type BodyContent, type BodyPage, type BodyRevision, type EditionCatalogue, type PageAddress } from '../catalogueAdmin'
import { defaultIngestion, ingestionForSubmission, ingestionRevisions } from '../domain/ingestion'
import { suppressNativeViews } from '../nativeViews'
import { invalidateReaderPages, registerReaderFlusher } from '../readerData'
import { useLibraryStore } from '../stores/library'
import { useModelStore } from '../stores/models'
import { useVectorSearchStore } from '../stores/vectorSearch'
import { useWorkbenchStore } from '../stores/workbench'

const props=defineProps<{document:{id:number;uuid:string;title:string}; location?:Partial<PageAddress>}>()
const emit=defineEmits<{close:[]}>()
const library=useLibraryStore(), models=useModelStore(), store=useWorkbenchStore()
const vector = useVectorSearchStore()
const generation=library.value.generation, doc=props.document
const selection=ref<EditionCatalogue>({versions:[],files:[],jobs:[]})
const versions=computed(()=>selection.value.versions)
const version=ref(''), pages=ref<BodyPage[]>([]), pageTotal=ref(0)
const activePage=ref<BodyContent|null>(null), revisions=ref<BodyRevision[]>([])
const textArea = ref<InstanceType<typeof Textarea> | null>(null)
const editor = computed<HTMLTextAreaElement | null>(() => textArea.value?.$el ?? null)
const text=ref(''), label=ref(''), baseText=ref(''), baseLabel=ref('')
const dirty=computed(()=>text.value!==baseText.value||label.value!==baseLabel.value)
const original=ref<{url:string;format:string;page:number}|null>(null)
const otherVersion=ref(''), comparison=ref<BodyContent|null>(null)
const collated=ref<Array<{version:string;page:string;revision:string;caption:string}>>([])
const derive=ref(true), jobKind=ref<'ocr'|'embed'|''>(''), jobFile=ref(''), jobService=ref(''), authorized=ref(false)
const mode=ref<'read'|'manual'|'link'>('read')
const newName=ref('手录稿'), manualPages=ref([{text:'',label:''}])
const linkInput=ref(''), markKind=ref<'highlight'|'underline'|'note'>('highlight'), markNote=ref('')
const error=ref(''), status=ref(''), busy=ref(false)
const pendingUploads=new Set<string>()
const uploadTokens=new Map<string,string>()
const requestIds=new Map<string,string>()
let unregisterFlusher:(()=>void)|undefined
const reason='edition-workspace-'+crypto.randomUUID()
const currentVersion=computed(()=>versions.value.find(v=>v.version_uuid===version.value))
const adopted=computed(()=>versions.value.find(v=>v.is_adopted))
const docItemTime=computed(()=>store.documentById(doc.id)?.itemTime??null)
const currentNo=computed(()=>activePage.value?.pageNo??0)
const currentRevision=computed(()=>activePage.value?.revisionId===activePage.value?.head)
const eligibleServices=computed(()=>models.services.filter(s=>s.enabled&&!s.archived&&s.type===(jobKind.value==='ocr'?'ocr':'embedding')))
const canEdit=computed(()=>!busy.value&&!library.active&&currentRevision.value)
function assertSession() {
  if(generation!==library.value.generation)throw new Error('资料库已切换，请重新打开文献。')
}
function request<T>(operation:string,args:Record<string,unknown>={}) {
  assertSession()
  return catalogueRequest<T>(generation,'edition-'+operation,{...args,id:doc.id,uuid:doc.uuid})
}
async function write(operation:string,args:Record<string,unknown>) {
  const serialized=JSON.stringify([operation,args])
  const requestId=requestIds.get(serialized)??crypto.randomUUID()
  requestIds.set(serialized,requestId)
  const response=await request<Record<string,unknown>>(operation,{...args,requestId})
  requestIds.delete(serialized)
  if (['manual', 'adopt', 'split', 'edit', 'collate'].includes(operation)) {
    await invalidateReaderPages(generation, doc.id)
    vector.markLibraryChanged(generation)
  }
  return response
}
async function run(fn:()=>Promise<void>) {
  if(busy.value)return
  busy.value=true;error.value=''
  try {await fn()} catch(e){error.value=e instanceof Error?e.message:String(e)} finally{busy.value=false}
}
function hasPendingInput() {
  return dirty.value || (mode.value === 'manual' && manualPages.value.some(p => p.text.trim() || p.label.trim()))
}
const confirm = ref<{ title: string; description: string; label: string; action: () => void } | null>(null)
function proceed() {
  const callback = confirm.value?.action
  confirm.value = null
  callback?.()
}
function leave(action: () => void) {
  if (busy.value) return
  if (!hasPendingInput()) return action()
  confirm.value = {
    title: '放弃尚未保存的内容？',
    description: '继续操作将丢弃版本窗口里未保存的文字或页码。',
    label: '放弃修改',
    action: () => {
      manualPages.value = [{ text: '', label: '' }]
      text.value = baseText.value
      label.value = baseLabel.value
      action()
    },
  }
}
function close() { leave(() => emit('close')) }
function changeMode(target: typeof mode.value) {
  if (target === mode.value) return
  leave(() => { mode.value = target })
}
function reload() {
  leave(() => run(async () => {
    await refresh()
    if (version.value) await openPage(version.value, undefined, undefined, Math.max(1, currentNo.value))
  }))
}
async function refresh() {selection.value=await request<EditionCatalogue>('list')}
async function pageWindow(ident:string, offset=0) {
  return request<{rows:BodyPage[];total:number}>('pages',{version:ident,offset,limit:100})
}
async function pageIdentity(ident:string, number:number) {
  if(number<1)return undefined
  const response=await pageWindow(ident,Math.floor((number-1)/100)*100)
  return response.rows.find(p=>p.pageNo===number)
}
async function readPage(ident:string,page:string,revision?:string|null) {
  const data=await request<BodyContent>('read',{version:ident,page,revision})
  if(data.revisionId&&data.nextOffset<data.totalChars){
    const chunks=[data.text]
    let n=data.nextOffset
    while(n<data.totalChars){
      const part=await request<Pick<BodyContent,'text'|'nextOffset'>>('read',{version:ident,page,revision:data.revisionId,offset:n})
      if(part.nextOffset<=n)throw new Error('正文分段未完整返回。')
      chunks.push(part.text);n=part.nextOffset
    }
    data.text=chunks.join('')
  }
  assertSession();return data
}
async function loadOriginal(data:BodyContent) {
  original.value=null
  if(data.source===null || !window.shiliao?.catalogue.sources)return
  let offset=0
  while(true){
    const listing=await window.shiliao.catalogue.sources(generation,[doc.id],offset)
    const f=listing.rows.find(item=>item.file_id===data.source?.file_id)
    if(f){original.value={url:f.url,format:f.format,page:data.source.source_page_no};return}
    offset+=listing.rows.length
    if(offset>=listing.total || listing.rows.length===0)return
  }
}
async function openPage(ident:string,page?:string,revision?:string|null,number=1) {
  if (version.value !== ident) {
    updateComparison('')
    collated.value = []
  }
  version.value=ident;mode.value='read'
  const windowed=await pageWindow(ident,Math.floor((number-1)/100)*100)
  pages.value=windowed.rows;pageTotal.value=windowed.total
  activePage.value=null;original.value=null
  const selected=page??windowed.rows.find(p=>p.pageNo===number)?.pageUuid
  if(!selected){text.value=baseText.value='';label.value=baseLabel.value='';return}
  const data=await readPage(ident,selected,revision)
  if(!windowed.rows.some(p=>p.pageUuid===selected)){
    const nearby=await pageWindow(ident,Math.floor((data.pageNo-1)/100)*100)
    pages.value=nearby.rows;pageTotal.value=nearby.total
  }
  activePage.value=data
  text.value=baseText.value=data.text
  label.value=baseLabel.value=data.label??''
  revisions.value=(await request<{rows:BodyRevision[]}>('revisions',{version:ident,page:selected})).rows
  try{await loadOriginal(data)}catch(e){status.value=e instanceof Error?e.message:String(e)}
}
function changeVersion(ident: string) {
  if (ident && ident !== version.value) leave(() => run(() => openPage(ident)))
}
function changePage(event: Event) {
  const field = event.target as HTMLInputElement
  const no = field.valueAsNumber
  field.value = String(currentNo.value)
  if (!Number.isInteger(no) || no < 1 || no > pageTotal.value || no === currentNo.value) return
  leave(() => run(() => openPage(version.value, undefined, undefined, no)))
}
function chooseComparisonPage(event: Event) {
  const number = (event.target as HTMLInputElement).valueAsNumber
  if (!Number.isInteger(number) || number < 1) return
  void run(async () => {
    comparison.value = null
    const page = await pageIdentity(otherVersion.value, number)
    if (page) comparison.value = await readPage(otherVersion.value, page.pageUuid)
    else error.value = '该版本没有这一页。'
  })
}
async function upload(value:string) {
  const previous=uploadTokens.get(value)
  if(previous)return previous
  const stream=value.match(/[\s\S]{1,60000}/gu)??['']
  let token:string|undefined,offset=0
  for(let i=0;i<stream.length;i++){
    const result=await request<{upload:string;next:number}>('upload',{upload:token,offset,text:stream[i],complete:i===stream.length-1})
    token=result.upload;pendingUploads.add(token);offset=result.next
  }
  uploadTokens.set(value,token!)
  return token!
}
async function cleanupUploads() {
  uploadTokens.clear()
  if (generation !== library.value.generation) return
  for(const token of pendingUploads) {
    await request('upload',{upload:token,discard:true}).catch(()=>{})
    pendingUploads.delete(token)
  }
}
function createManual() {
  void run(async()=>{
    const entries=[]
    for(const p of manualPages.value){
      entries.push(p.text.length>60000?{upload:await upload(p.text),label:p.label}:{text:p.text,label:p.label})
    }
    const saved=await write('manual',{name:newName.value,pages:entries})
    manualPages.value=[{text:'',label:''}]
    await cleanupUploads()
    await refresh();await openPage(String(saved.versionUuid));await store.refreshReal()
    status.value='手录正文已保存'
  })
}
function save() {
  const p=activePage.value
  if(!p || !canEdit.value)return
  void run(async()=>{
    try{
      const payload=text.value.length>60000?{upload:await upload(text.value)}:{text:text.value}
      await write('edit',{...payload,version:version.value,page:p.pageUuid,expected:p.head,label:label.value})
      await openPage(version.value,p.pageUuid,undefined,p.pageNo);await store.refreshReal();status.value='正文已保存'
    }finally{await cleanupUploads()}
  })
}
function splitHere() {
  const p=activePage.value,field=editor.value
  if(!p||!field||!canEdit.value||dirty.value)return
  const offset=[...text.value.slice(0,field.selectionStart)].length
  void run(async()=>{
    const result=await write('split',{version:version.value,page:p.pageUuid,offset,expected:p.head})
    await refresh();await openPage(version.value,String(result.rightPage),undefined,p.pageNo+1);await store.refreshReal()
  })
}
function adopt() {
  leave(() => run(async()=>{
    await write('adopt',{version:version.value,expected:adopted.value?.version_uuid})
    await refresh();await store.refreshReal();status.value='已切换采用版本'
  }))
}
function addOriginal() {
  void run(async()=>{
    const action=await window.shiliao!.cataloguing!.attachOriginal(generation,doc.id,doc.uuid)
    if(action){await refresh();status.value=action.attached?'原件已登记':'本条已登记该原件'}
  })
}
function showJob(kind:'ocr'|'embed') {
  jobKind.value=kind;jobService.value='';authorized.value=false
  if(kind==='ocr')jobFile.value=String(selection.value.files.find(f=>scan(f.file_ext))?.id??'')
  void run(async()=>{await models.reload()})
}
function scan(ext:string) {return ['.pdf','.png','.jpg','.jpeg','.tif','.tiff'].includes(ext.toLowerCase())}
function startJob() {
  void run(async()=>{
    const operation=jobKind.value
    if(!operation||!authorized.value||!jobService.value||hasPendingInput())return
    const config=defaultIngestion()
    config.parser.enabled=operation==='ocr'
    config.parser.model_id=operation==='ocr'?jobService.value:null
    config.embedding.enabled=operation==='embed'
    config.embedding.model_id=operation==='embed'?jobService.value:null
    const prepared=ingestionForSubmission(config,models.services)
    const saved=await write(operation,{version:version.value,fileId:Number(jobFile.value),processing:{
      ingestion:prepared,service_revisions:ingestionRevisions(prepared,models.services),remote_confirmed:true}})
    jobKind.value='';await refresh()
    if(operation==='ocr')await openPage(String(saved.versionUuid))
    status.value='任务已提交，可在文献管理查看进度'
  })
}
function continueJob(jobId:number) {
  confirm.value = {
    title: '继续版本任务？',
    description: '任务将按原先确认的范围调用原模型服务，可能产生费用。',
    label: '继续任务',
    action: () => run(async () => {
      await write('resume', { jobId, remoteConfirmed: true })
      await refresh()
      status.value = '已提交续传任务'
    }),
  }
}
function updateComparison(ident:string) {
  otherVersion.value=ident;comparison.value=null
}
function comparePage(page:string,ident=otherVersion.value) {
  if (page) void run(async () => {
    otherVersion.value = ident
    comparison.value = await readPage(ident, page)
  })
}
function linkPage(remove=false) {
  const p=activePage.value,r=comparison.value
  if(!p||!r)return
  void run(async()=>{await write('link',{version:version.value,page:p.pageUuid,expected:p.head,
    otherVersion:r.location.versionUuid,otherPage:r.pageUuid,remove})
    await openPage(version.value,p.pageUuid,undefined,p.pageNo)
  })
}
function collate() {
  const p=activePage.value
  if (!collated.value.length || dirty.value) return
  confirm.value = {
    title: derive.value ? '派生校勘稿并采纳？' : '采纳到当前版本？',
    description: '目标为当前页，依次合并' + collated.value.map(item => item.caption).join('、') + '。',
    label: '确认采纳',
    action: () => run(async () => {
      const result = await write('collate', {
        version: version.value, targetNo: p?.pageNo, expected: p?.head, derive: derive.value, sources: collated.value,
      })
      collated.value = []
      await refresh()
      await openPage(String(result.versionUuid), undefined, undefined, p?.pageNo ?? 1)
      await store.refreshReal()
    }),
  }
}
function addMark() {
  const p=activePage.value,f=editor.value
  if(!p||!f||dirty.value||!canEdit.value)return
  const start=[...text.value.slice(0,f.selectionStart)].length,end=[...text.value.slice(0,f.selectionEnd)].length
  if(start>=end){error.value='请先在当前正文中选取文字。';return}
  void run(async()=>{
    await write('mark',{version:version.value,page:p.pageUuid,expected:p.head,annotation:{kind:markKind.value,note:markNote.value,ranges:[{start,end}]}})
    markNote.value='';await openPage(version.value,p.pageUuid,undefined,p.pageNo)
  })
}
function removeMark(id:string) {
  const p=activePage.value
  if(!p||!canEdit.value||dirty.value)return
  void run(async()=>{await write('unmark',{version:version.value,page:p.pageUuid,expected:p.head,ids:[id]});await openPage(version.value,p.pageUuid,undefined,p.pageNo)})
}
function openRevision(value:string) {
  const p=activePage.value
  if (p) leave(() => run(() => openPage(version.value, p.pageUuid, value === 'current' ? null : value, p.pageNo)))
}
function copyLocation() {
  const p=activePage.value
  if(!p)return
  const pos=p.label?'原书第 '+p.label+' 页':p.source?'扫描第 '+p.source.source_page_no+' 页':currentVersion.value?.kind==='manual'?'手录第 '+p.pageNo+' 页':'第 '+p.pageNo+' 页'
  const address='shiliao:edition/'+encodeURIComponent(JSON.stringify(p.location))
  void run(async()=>{await navigator.clipboard.writeText(doc.title+' · '+currentVersion.value?.name+' · '+pos+'\n'+address);status.value='已复制出处及修订链接'})
}
function followLink() {
  void run(async()=>{
    const match=linkInput.value.match(/shiliao:edition\/([^\s]+)/)
    if(!match)throw new Error('请粘贴来自此库的修订链接。')
    const address=JSON.parse(decodeURIComponent(match[1])) as PageAddress
    const found=await request<PageAddress>('locate',{address})
    await openPage(found.versionUuid,found.pageUuid,found.revisionId)
  })
}
onMounted(()=>{
  suppressNativeViews(true,reason)
  unregisterFlusher=registerReaderFlusher(reason,async()=>{
    if(hasPendingInput())throw new Error('版本窗口有未保存的文字或页码，请先保存或放弃再切换。')
  })
  void run(async()=>{
    await refresh()
    const ident=props.location?.versionUuid||adopted.value?.version_uuid||versions.value[0]?.version_uuid
    if(ident)await openPage(ident,props.location?.pageUuid,props.location?.revisionId)
    else mode.value='manual'
    await nextTick()
    const selection=props.location?.highlight
    if(selection&&editor.value){
      const characters=[...text.value]
      const start=characters.slice(0,selection.from).join('').length
      const end=characters.slice(0,selection.to).join('').length
      editor.value.focus()
      editor.value.setSelectionRange(start,end)
    }
  })
})
onBeforeUnmount(()=>{unregisterFlusher?.();suppressNativeViews(false,reason);void cleanupUploads()})
</script>

<template>
  <Dialog :open="true" @update:open="!$event && close()">
    <DialogContent
      class="import-modern reader-modern flex min-w-0 max-w-2xl flex-col gap-4"
      @pointer-down-outside.prevent
      @escape-key-down.prevent="close"
    >
      <DialogHeader class="shrink-0">
        <DialogTitle class="line-clamp-2 wrap-anywhere" :title="doc.title">{{ doc.title }}</DialogTitle>
        <DialogDescription>
          正文版本、原件和修订<template v-if="docItemTime"> · 条目时间：{{ docItemTime.rawText }}</template>
        </DialogDescription>
      </DialogHeader>
      <div class="@container min-h-0 space-y-4 overflow-y-auto text-sm leading-6 wrap-anywhere">
        <div v-if="!jobKind" class="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="outline" :disabled="busy || library.active || mode === 'manual'" @click="changeMode('manual')">新建手录版</Button>
          <Button size="sm" variant="outline" :disabled="busy || library.active" @click="addOriginal">补入原件</Button>
          <Button
            size="sm"
            variant="outline"
            :disabled="busy || library.active || hasPendingInput() || !selection.files.some(f => scan(f.file_ext))"
            @click="showJob('ocr')"
          >生成 OCR 版</Button>
          <Button size="sm" variant="outline" :disabled="busy || library.active || hasPendingInput() || !currentVersion?.is_adopted" @click="showJob('embed')">
            向量化采用版
          </Button>
          <Button size="sm" variant="outline" :disabled="busy" @click="changeMode('link')">打开修订链接</Button>
          <Button size="sm" variant="ghost" :disabled="busy" @click="reload">刷新</Button>
        </div>
        <form v-if="jobKind" class="space-y-4 rounded-lg border border-border p-4" @submit.prevent="startJob">
          <Field v-if="jobKind === 'ocr'">
            <FieldLabel for="edition-file">扫描原件</FieldLabel>
            <Select v-model="jobFile" :disabled="busy" @update:model-value="authorized = false">
              <SelectTrigger id="edition-file" class="max-w-full"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem v-for="f in selection.files.filter(f => scan(f.file_ext))" :key="f.id" :value="String(f.id)">
                  {{ f.name }}
                </SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field>
            <FieldLabel for="edition-service">模型服务</FieldLabel>
            <Select v-model="jobService" :disabled="busy || !eligibleServices.length" @update:model-value="authorized = false">
              <SelectTrigger id="edition-service" class="max-w-full">
                <SelectValue :placeholder="eligibleServices.length ? '选择模型服务' : '请先到设置中添加可用服务'" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem v-for="m in eligibleServices" :key="m.id" :value="m.id">{{ m.name }}</SelectItem>
              </SelectContent>
            </Select>
            <span v-if="jobService" class="text-xs wrap-anywhere">{{ eligibleServices.find(m => m.id === jobService)?.base_url }}</span>
          </Field>
          <label class="flex items-center gap-2">
            <Checkbox v-model="authorized" :disabled="busy || !jobService" />
            同意将{{ jobKind === 'ocr' ? '所选原件的分片' : '已采用版本的正文' }}发送至所选服务
          </label>
          <div class="flex flex-wrap gap-2">
            <Button
              type="submit"
              size="sm"
              :disabled="busy || library.active || !jobService || !authorized || hasPendingInput() || (jobKind === 'ocr' && !jobFile)"
            >提交任务</Button>
            <Button type="button" size="sm" variant="ghost" :disabled="busy" @click="jobKind = ''">返回</Button>
          </div>
        </form>
        <form v-else-if="mode === 'manual'" id="edition-manual-form" class="space-y-4" @submit.prevent="createManual">
          <Field>
            <FieldLabel for="manual-name">版本名称</FieldLabel>
            <Input id="manual-name" v-model="newName" :disabled="busy" />
          </Field>
          <section v-for="(p, index) in manualPages" :key="index" class="space-y-4 border-t border-border pt-4">
            <Field>
              <FieldLabel :for="'manual-label-' + index">第 {{ index + 1 }} 页的原书页码</FieldLabel>
              <Input :id="'manual-label-' + index" v-model="p.label" :disabled="busy" />
            </Field>
            <Field>
              <FieldLabel :for="'manual-body-' + index">正文</FieldLabel>
              <Textarea :id="'manual-body-' + index" v-model="p.text" class="field-sizing-fixed font-serif text-lg leading-8" rows="7" :disabled="busy" />
            </Field>
            <Button v-if="manualPages.length > 1" size="sm" type="button" variant="ghost" :disabled="busy" @click="manualPages.splice(index, 1)">
              移除此页
            </Button>
          </section>
          <Button variant="outline" size="sm" type="button" :disabled="busy" @click="manualPages.push({ text: '', label: '' })">新增一页</Button>
        </form>
        <form v-else-if="mode === 'link'" id="edition-link-form" @submit.prevent="followLink">
          <Field>
            <FieldLabel for="edition-link">修订链接</FieldLabel>
            <Input id="edition-link" v-model="linkInput" :disabled="busy" />
          </Field>
        </form>
        <template v-else>
          <div class="flex flex-wrap items-end gap-2">
            <label class="grid min-w-0 max-w-full flex-1 gap-2">
              正文版本
              <Select :model-value="version" :disabled="busy" @update:model-value="changeVersion(String($event))">
                <SelectTrigger class="w-full min-w-0" aria-label="正文版本"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem v-for="v in versions" :key="v.version_uuid" :value="v.version_uuid">{{ v.name }}{{ v.is_adopted ? ' · 已采用' : '' }}</SelectItem>
                </SelectContent>
              </Select>
            </label>
            <Button v-if="currentVersion && !currentVersion.is_adopted" variant="outline" :disabled="busy || library.active" @click="adopt">
              采用此版本
            </Button>
            <label v-if="activePage" class="flex items-center gap-2 tabular-nums">
              页
              <Input type="number" min="1" :max="pageTotal" :disabled="busy" :model-value="currentNo" class="w-24" aria-label="正文版本页码" @change="changePage" />
              / {{ pageTotal }}
            </label>
            <Field v-if="activePage && revisions.length > 1">
              <FieldLabel for="edition-revision">修订</FieldLabel>
              <Select
                :model-value="currentRevision ? 'current' : activePage.revisionId ?? undefined"
                :disabled="busy"
                @update:model-value="openRevision(String($event))"
              >
                <SelectTrigger id="edition-revision"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="current">当前正文</SelectItem>
                  <SelectItem v-for="r in revisions.filter(r => r.id !== activePage?.head)" :key="r.id" :value="r.id">
                    {{ r.created_at }} · {{ r.id.slice(0, 8) }}
                  </SelectItem>
                </SelectContent>
              </Select>
            </Field>
          </div>
          <div v-if="activePage" class="grid gap-4" :class="{ '@xl:grid-cols-2': original || comparison }">
            <section class="min-w-0 space-y-4">
              <Field>
                <FieldLabel for="edition-label">原书页码</FieldLabel>
                <Input id="edition-label" v-model="label" :disabled="!canEdit" />
              </Field>
              <Field>
                <FieldLabel for="edition-content">{{ currentRevision ? '正文' : '历史修订（只读）' }}</FieldLabel>
                <Textarea
                  id="edition-content"
                  ref="textArea"
                  v-model="text"
                  aria-label="版本正文"
                  class="field-sizing-fixed min-h-56 font-serif text-lg leading-8"
                  spellcheck="false"
                  :readonly="!canEdit"
                />
              </Field>
              <div class="flex flex-wrap gap-2">
                <Button
                  v-if="currentVersion?.kind === 'manual' || currentVersion?.kind === 'curated'"
                  size="sm"
                  variant="outline"
                  :disabled="dirty || !canEdit"
                  @click="splitHere"
                >从光标拆页</Button>
                <Button size="sm" variant="outline" :disabled="busy" @click="copyLocation">复制出处</Button>
              </div>
              <div class="flex flex-wrap items-center gap-2">
                <label for="edition-mark">标记类型</label>
                <Select v-model="markKind" :disabled="!canEdit">
                  <SelectTrigger id="edition-mark" size="sm"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="highlight">高亮</SelectItem>
                    <SelectItem value="underline">划线</SelectItem>
                    <SelectItem value="note">备注</SelectItem>
                  </SelectContent>
                </Select>
                <Field v-if="markKind === 'note'">
                  <FieldLabel for="edition-mark-note">备注</FieldLabel>
                  <Input id="edition-mark-note" v-model="markNote" />
                </Field>
                <Button size="sm" variant="outline" :disabled="dirty || !canEdit" @click="addMark">标记选中文字</Button>
              </div>
              <ul v-if="activePage.notes.length" class="space-y-2">
                <li v-for="mark in activePage.notes" :key="mark.id" class="flex items-center gap-2 rounded border border-border p-2">
                  <span>{{ mark.exact }}{{ mark.note ? ' · ' + mark.note : '' }}{{ mark.status === 'resolved' ? '' : ' · 待核对' }}</span>
                  <Button v-if="canEdit" size="sm" variant="ghost" :disabled="dirty" @click="removeMark(mark.id)">移除</Button>
                </li>
              </ul>
            </section>
            <section v-if="original || comparison" class="min-w-0 space-y-2">
              <div v-if="original" class="h-72 overflow-hidden rounded border border-border">
                <ReaderPdf v-if="original.format === '.pdf'" :key="original.url" :url="original.url" :page="original.page" :linked="true" />
                <ReaderImage v-else-if="['.jpeg', '.jpg', '.png'].includes(original.format)" :url="original.url" />
                <p v-else class="p-4">该原件格式可保存，当前没有内置图像预览。</p>
              </div>
              <div v-if="comparison" class="space-y-2">
                <p>对照 · 第 {{ comparison.pageNo }} 页</p>
                <pre class="max-h-64 overflow-auto rounded border border-border p-2 font-serif text-lg leading-8 whitespace-pre-wrap">{{ comparison.text }}</pre>
                <div class="flex flex-wrap gap-2">
                  <Button size="sm" variant="outline" :disabled="busy || dirty || library.active" @click="linkPage()">建立页对照</Button>
                  <Button
                    v-if="activePage.links.some(x => x.pageUuid === comparison?.pageUuid)"
                    size="sm"
                    variant="outline"
                    :disabled="busy || dirty || library.active"
                    @click="linkPage(true)"
                  >移除页对照</Button>
                  <Button
                    v-if="comparison.revisionId"
                    size="sm"
                    variant="outline"
                    :disabled="busy"
                    @click="collated.push({
                      version: comparison.location.versionUuid, page: comparison.pageUuid,
                      revision: comparison.revisionId, caption: '第 ' + comparison.pageNo + ' 页',
                    })"
                  >加入采纳顺序</Button>
                </div>
              </div>
            </section>
          </div>
          <div v-if="activePage && versions.length > 1" class="flex flex-wrap items-center gap-2">
            <label for="compare-version">对照版本</label>
            <Select :model-value="otherVersion || 'none'" :disabled="busy" @update:model-value="updateComparison($event === 'none' ? '' : String($event))">
              <SelectTrigger id="compare-version" class="max-w-full" size="sm"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="none">选择版本</SelectItem>
                <SelectItem v-for="v in versions.filter(v => v.version_uuid !== version)" :key="v.version_uuid" :value="v.version_uuid">
                  {{ v.name }}
                </SelectItem>
              </SelectContent>
            </Select>
            <label v-if="otherVersion" class="flex items-center gap-2">
              对照页
              <Input
                :key="otherVersion"
                type="number"
                min="1"
                :max="versions.find(v => v.version_uuid === otherVersion)?.pages"
                class="h-8 w-24"
                aria-label="对照页"
                :disabled="busy"
                @change="chooseComparisonPage"
              />
            </label>
            <Button v-for="item in activePage.links" :key="item.pageUuid" size="sm" variant="ghost" :disabled="busy" @click="comparePage(item.pageUuid, item.versionUuid)">
              已对照 · 第 {{ item.pageNo }} 页
            </Button>
          </div>
          <div v-if="collated.length" class="flex flex-wrap items-center gap-2">
            <span>采纳顺序</span>
            <Button
              v-for="(item, i) in collated"
              :key="i"
              size="sm"
              variant="ghost"
              :disabled="busy"
              :aria-label="'从采纳顺序移除' + item.caption"
              @click="collated.splice(i, 1)"
            >{{ i + 1 }}. {{ item.caption }}</Button>
            <label class="flex items-center gap-2"><Checkbox v-model="derive" :disabled="busy" />派生校勘稿</label>
            <Button size="sm" variant="outline" :disabled="busy || library.active || dirty" @click="collate">预览并采纳</Button>
          </div>
        </template>
        <div v-if="selection.jobs.length" class="flex flex-wrap gap-2">
          <Button v-for="job in selection.jobs" :key="job.id" size="sm" variant="outline" :disabled="busy || library.active" @click="continueJob(job.id)">
            继续{{ job.kind === 'edition-embed' ? '向量化' : 'OCR' }} {{ job.id }}
          </Button>
        </div>
      </div>
      <p v-if="error" class="m-0 max-h-24 overflow-y-auto text-sm wrap-anywhere text-destructive" role="alert">{{ error }}</p>
      <p v-else-if="status" class="m-0 max-h-24 overflow-y-auto text-sm wrap-anywhere" role="status">{{ status }}</p>
      <div class="flex shrink-0 flex-wrap justify-end gap-2">
        <Button type="button" variant="outline" :disabled="busy" @click="close">关闭</Button>
        <template v-if="!jobKind">
          <Button v-if="version && mode !== 'read'" type="button" variant="ghost" :disabled="busy" @click="changeMode('read')">返回正文</Button>
          <Button
            v-if="mode === 'manual'"
            type="submit"
            form="edition-manual-form"
            :disabled="busy || library.active || !newName.trim() || !manualPages.some(p => p.text.trim())"
          >保存手录版</Button>
          <Button v-else-if="mode === 'link'" type="submit" form="edition-link-form" :disabled="busy || !linkInput.trim()">打开</Button>
          <Button v-else-if="activePage" :disabled="!dirty || !canEdit" @click="save">保存修订</Button>
        </template>
      </div>
    </DialogContent>
  </Dialog>
  <AlertDialog :open="!!confirm" @update:open="!$event && (confirm = null)">
    <AlertDialogContent class="import-modern reader-modern">
      <AlertDialogHeader>
        <AlertDialogTitle>{{ confirm?.title }}</AlertDialogTitle>
        <AlertDialogDescription class="max-h-64 overflow-y-auto wrap-anywhere">{{ confirm?.description }}</AlertDialogDescription>
      </AlertDialogHeader>
      <AlertDialogFooter>
        <AlertDialogCancel>取消</AlertDialogCancel>
        <Button :variant="confirm?.label === '放弃修改' ? 'destructive' : 'default'" @click="proceed">{{ confirm?.label }}</Button>
      </AlertDialogFooter>
    </AlertDialogContent>
  </AlertDialog>
</template>

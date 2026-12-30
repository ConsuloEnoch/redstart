<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Button } from './ui/button'
import { Input } from './ui/input'
import { Checkbox } from './ui/checkbox'
import { Field, FieldLabel } from './ui/field'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from './ui/select'
import { AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from './ui/alert-dialog'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from './ui/dialog'
import { catalogueRequest, fieldKinds, type CatalogueField, type EntryDetail, type FieldKind, type FieldSchema, type FieldOption, type CustomCondition } from '../catalogueAdmin'
import { useLibraryStore } from '../stores/library'
import { useWorkbenchStore } from '../stores/workbench'
import { usePanelStore } from '../stores/panels'
import { suppressNativeViews } from '../nativeViews'

const props = defineProps<{ manage?:boolean; vectorRules?:CustomCondition[] }>()
const emit = defineEmits<{ vectorFilter: [conditions: CustomCondition[]] }>()
const currentRules = computed(() => props.vectorRules ?? store.draft.customConditions ?? [])
const library = useLibraryStore(), store = useWorkbenchStore(), panels = usePanelStore()
const enabled = computed(()=>Boolean(window.shiliao?.cataloguing && library.ready))
const modal = ref<''|'entry'|'fields'|'export'|'filter'>('')
const labels = ref<Record<string,string>>({}), meta = ref<Record<string,string>>({}), values = ref<Record<string,string>>({})
const itemTimeInput = ref('')
const detail = ref<EntryDetail|null>(null), requestId = ref(''), inputAtOpen = ref('')
const editor = ref<{id?:string;revision?:number;name:string;kind:FieldKind;active:boolean;options:FieldOption[]}>({name:'',kind:'text',active:true,options:[]})
const removePreview = ref<{token:string;name:string;affected:number}|null>(null)
const error = ref(''), busy = ref(false), notice = ref('')
const schemaFailed = ref(false)
const epoch = ref(''), fieldId = ref(''), filterOp = ref<CustomCondition['op']>('contains'), low=ref(''), high=ref('')
const exportScope = ref<'all'|'filtered'|'selected'>('all'), exportRaw = ref(false), exportColumns = ref<string[]>([])
const activeFields = computed(()=>store.customFields.filter(f=>f.active))
const exportLabels = computed(()=>({id:'文献 ID',uuid:'文献 UUID',...labels.value,item_time:'条目时间',source_collection:'全宗',tags:'标签',source_links:'原件页对应',...Object.fromEntries(activeFields.value.map(f=>['custom.'+f.id,f.name]))}))
const filterField = computed(()=>store.customFields.find(f=>f.id===fieldId.value))
const title = computed(()=>({entry:detail.value?'编辑题录':'新建条目', fields:'本库著录字段',export:'导出文献目录',filter:'筛选著录字段','':''})[modal.value])
const formState=()=>modal.value==='fields'?JSON.stringify(editor.value):JSON.stringify([meta.value,values.value,itemTimeInput.value])
const discard = ref(false)
const descriptions = {
  entry: '仅题名必填，可以先登记资料再补原件。',
  fields: '字段属于当前资料库，停用后保留既有取值。',
  filter: '新增条件与已应用的字段条件同时匹配。',
  export: '每篇文献导出一行，完整结果覆盖全部分页。',
  '': '',
}
let serial=0
let schemaSerial=0
const reason='catalogue-tools-'+crypto.randomUUID()
async function loadSchema(generation=library.value.generation) {
  if (!enabled.value) return
  schemaFailed.value = false
  const ticket = ++schemaSerial
  const fields:CatalogueField[]=[]
  let offset=0
  do {
    const data=await catalogueRequest<FieldSchema & {nextOffset:number|null}>(generation,'fields',{offset}).catch(cause => {
      if (generation === library.value.generation && ticket === schemaSerial) schemaFailed.value = true
      if (String(cause).includes('sidecar 请求超时：catalogue.admin')) throw new Error('著录字段读取超时。')
      throw cause
    })
    if(generation!==library.value.generation || schemaSerial !== ticket)return
    labels.value=data.labels
    fields.push(...data.fields)
    if(data.nextOffset===null || data.nextOffset===undefined)break
    offset=data.nextOffset
  } while(true)
  store.installFields(fields)
}
watch([() => library.value.generation, enabled], () => {
  ++serial;modal.value='';notice.value='';error.value='';busy.value=false
  removePreview.value=null;discard.value=false;exportRaw.value=false
  if(enabled.value)void run(loadSchema)
},{immediate:true})
watch(modal,value=>suppressNativeViews(Boolean(value),reason))
onBeforeUnmount(()=>{++serial;++schemaSerial;suppressNativeViews(false,reason)})
async function run(work:()=>Promise<void>) {
  if(busy.value)return
  const ticket=serial
  error.value='';busy.value=true
  try { await work() } catch(e) {if(ticket===serial)error.value=e instanceof Error?e.message:String(e)}
  finally {if(ticket===serial)busy.value=false}
}
function close() {
  if(busy.value)return
  if ((modal.value === 'entry' || modal.value === 'fields') && inputAtOpen.value !== formState()) {
    discard.value = true
    return
  }
  modal.value=''
}
function resetField(f?:CatalogueField) {
  removePreview.value=null
  editor.value=f?JSON.parse(JSON.stringify(f)):{name:'',kind:'text',active:true,options:[]}
  inputAtOpen.value=JSON.stringify(editor.value)
}
async function open(kind:Exclude<typeof modal.value,''>,id?:number) {
  if(busy.value)return
  notice.value=''
  epoch.value=library.value.generation
  await run(async()=>{
    await loadSchema(epoch.value)
    if(epoch.value!==library.value.generation)return
    if(kind==='entry'){
      const current=id?await catalogueRequest<EntryDetail>(epoch.value,'read',{id}):null
      if(epoch.value!==library.value.generation)return
      detail.value=current
      meta.value=Object.fromEntries(Object.keys(labels.value).map(key=>[key,current?.metadata[key]??'']))
      values.value=Object.fromEntries(Object.entries(current?.custom??{}).map(([k,v])=>[k,v.value]))
      itemTimeInput.value=current?.itemTime?.rawText??''
      requestId.value=crypto.randomUUID()
      inputAtOpen.value=formState()
    }
    if(kind==='fields')resetField()
    if(kind==='filter'){fieldId.value=activeFields.value[0]?.id??''; resetFilter()}
    if(kind==='export'){
      exportRaw.value=false
      exportScope.value=props.manage?'all':store.checkedIds.size?'selected':'filtered'
      exportColumns.value=Object.keys(exportLabels.value).filter(k=>k!=='tags' && k!=='source_links')
    }
    modal.value=kind
  })
}
defineExpose({openEntry:(id:number)=>open('entry',id)})
async function saveEntry() {
  await run(async()=>{
    const current=detail.value
    const changes=Object.fromEntries(activeFields.value.filter(f=>(values.value[f.id]??'')!==(current?.custom[f.id]?.value??'')).map(f=>[f.id,values.value[f.id]??'']))
    const data={metadata:meta.value,values:changes,itemTime:itemTimeInput.value}
    const result=await catalogueRequest<{id:number;uuid:string}>(epoch.value,current?'edit':'create',current?{...data,id:current.id,uuid:current.uuid,expected:current.version}:{...data,requestId:requestId.value})
    if(epoch.value!==library.value.generation)return
    modal.value='';notice.value='已保存题录'
    await library.refresh()
    if(epoch.value!==library.value.generation)return
    await store.refreshReal()
    const rebuilt=await window.shiliao?.catalogue.records(epoch.value,[result.id])
    if(epoch.value===library.value.generation && rebuilt?.rows[0]){
      store.registerRecords(rebuilt.rows)
      panels.publishDocumentMetadata(epoch.value,library.value.path??'',rebuilt.rows[0])
    }
  })
}
async function saveField() {
  await run(async()=>{
    await catalogueRequest(epoch.value,'field-save',{...editor.value})
    await loadSchema(epoch.value)
    if(epoch.value!==library.value.generation)return
    resetField();notice.value='字段已保存';await store.refreshReal()
  })
}
async function removeField() {
  await run(async()=>{
    if(!removePreview.value){
      const preview=await catalogueRequest<NonNullable<typeof removePreview.value>>(epoch.value,'field-preview',{id:editor.value.id})
      if(epoch.value===library.value.generation) removePreview.value=preview
      return
    }
    const result=await catalogueRequest<{recoveryDatabase:string}>(epoch.value,'field-delete',{token:removePreview.value.token,confirmed:true})
    if(epoch.value!==library.value.generation)return
    removePreview.value=null;resetField();await loadSchema(epoch.value);await store.refreshReal();notice.value='删除前数据库副本：'+result.recoveryDatabase
  })
}
function resetFilter() {
  low.value='';high.value=''
  filterOp.value=filterField.value?.kind==='choice'?'eq':filterField.value?.kind==='text'?'contains':'range'
}
async function filter(add:boolean) {
  await run(async()=>{
    const rules=currentRules.value
    const added={fieldId:fieldId.value,op:filterOp.value,value:low.value,min:low.value,max:high.value}
    if (props.vectorRules) {
      if (add && (!filterField.value || (!low.value && (filterOp.value !== 'range' || !high.value)))) {
        error.value = '请选择字段并填写筛选值。'
        return
      }
      emit('vectorFilter', add ? [...rules, added] : [])
      modal.value = ''
      return
    }
    const ok=await store.applyCustomConditions(add?[...rules,added]:[])
    if(epoch.value!==library.value.generation)return
    if(ok)modal.value=''
    else error.value=store.validationError
  })
}
async function exportCsv(){
  await run(async()=>{
    const ids=exportScope.value==='selected'?[...store.checkedIds]:exportScope.value==='filtered'&&store.scopeIds?[...store.scopeIds]:null
    const task=await window.shiliao!.cataloguing!.exportCsv(epoch.value,JSON.parse(JSON.stringify({scope:exportScope.value,
      query:store.applied,ids,sort:store.preferences.sortKey,descending:store.preferences.descending,columns:exportColumns.value,raw:exportRaw.value})))
    if(task && epoch.value===library.value.generation){notice.value='目录导出已提交';modal.value=''}
  })
}
function toggleColumn(key: string) {
  exportColumns.value = exportColumns.value.includes(key)
    ? exportColumns.value.filter(col => col !== key)
    : [...exportColumns.value, key]
}
function changeFilter(id: unknown) {
  if (typeof id === 'string') {
    fieldId.value = id
    resetFilter()
  }
}
</script>
<template>
  <div v-if="enabled" class="flex min-w-0 flex-wrap items-center gap-2">
    <Button v-if="!vectorRules" size="sm" variant="outline" :disabled="busy" @click="open('entry')">新建条目</Button>
    <Button v-if="manage" size="sm" variant="outline" :disabled="busy" @click="open('fields')">著录字段</Button>
    <Button
      v-else-if="activeFields.length || currentRules.length"
      size="sm"
      variant="outline"
      :disabled="busy || store.loading"
      @click="open('filter')"
    >字段筛选{{ currentRules.length ? ' · ' + currentRules.length : '' }}</Button>
    <Button v-if="!vectorRules" size="sm" variant="outline" :disabled="busy" @click="open('export')">导出目录</Button>
    <span v-if="notice && !modal" role="status" class="text-sm wrap-anywhere">{{ notice }}</span>
    <span v-if="error && !modal" role="alert" class="text-sm wrap-anywhere text-destructive">{{ error }}</span>
    <Button v-if="error && schemaFailed && !modal" size="sm" variant="outline" :disabled="busy" @click="run(loadSchema)">重试读取字段</Button>
    <Dialog :open="Boolean(modal)" @update:open="!$event && close()">
      <DialogContent
        class="import-modern flex min-w-0 max-w-2xl flex-col"
        @pointer-down-outside.prevent
        @escape-key-down.prevent="close"
      >
        <DialogHeader class="shrink-0">
          <DialogTitle>{{ title }}</DialogTitle>
          <DialogDescription>{{ descriptions[modal] }}</DialogDescription>
        </DialogHeader>
        <div class="@container min-h-0 space-y-4 overflow-y-auto text-sm leading-6 wrap-anywhere">
          <div v-if="modal === 'entry'" class="grid gap-4 @xl:grid-cols-2">
            <Field v-for="(label, key) in labels" :key="key" class="min-w-0" :class="{ '@xl:col-span-2': key === 'title' }">
              <FieldLabel :for="'entry-' + key">{{ label }}</FieldLabel>
              <Input :id="'entry-' + key" v-model="meta[key]" :aria-label="label" :disabled="busy" :required="key === 'title'" />
            </Field>
            <Field class="min-w-0 @xl:col-span-2">
              <FieldLabel for="entry-item-time">条目时间</FieldLabel>
              <Input
                id="entry-item-time"
                v-model="itemTimeInput"
                aria-label="条目时间"
                :disabled="busy"
                placeholder="如 1936、1936-03-18、民国二十五年、1936–1938、公元前221年（留空清除）"
              />
              <p class="m-0 text-xs text-muted-foreground">
                独立于出版年、日期与页面年代，全篇多页多版本共用。仅接受明确起止日或年份，不收“清末”等模糊表述。
              </p>
            </Field>
            <Field v-for="f in activeFields" :key="f.id" class="min-w-0">
              <FieldLabel :for="'entry-custom-' + f.id">{{ f.name }}</FieldLabel>
              <Select
                v-if="f.kind === 'choice'"
                :model-value="values[f.id] || 'unset'"
                :disabled="busy"
                @update:model-value="values[f.id] = $event === 'unset' ? '' : String($event)"
              >
                <SelectTrigger :id="'entry-custom-' + f.id" class="max-w-full"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="unset">未填写</SelectItem>
                  <SelectItem v-for="o in f.options.filter(o => o.active || o.id === values[f.id])" :key="o.id" :value="o.id!">
                    {{ o.name }}
                  </SelectItem>
                </SelectContent>
              </Select>
              <Input
                v-else
                :id="'entry-custom-' + f.id"
                v-model="values[f.id]"
                :disabled="busy"
                :placeholder="f.kind === 'date' ? '例如 1949-10 或 公元前221' : undefined"
              />
            </Field>
          </div>
          <template v-if="modal === 'fields'">
            <div class="flex flex-wrap gap-2">
              <Button size="sm" variant="outline" :disabled="busy" @click="resetField()">新增字段</Button>
              <Button
                v-for="f in store.customFields"
                :key="f.id"
                type="button"
                size="sm"
                class="max-w-full"
                :variant="editor.id === f.id ? 'secondary' : 'ghost'"
                :aria-pressed="editor.id === f.id"
                :disabled="busy"
                @click="resetField(f)"
              ><span class="truncate" :title="f.name">{{ f.name }}{{ f.active ? '' : '（停用）' }}</span></Button>
            </div>
            <div class="grid gap-4 @xl:grid-cols-2">
              <Field>
                <FieldLabel for="field-name">字段名</FieldLabel>
                <Input id="field-name" v-model="editor.name" :disabled="busy" />
              </Field>
              <Field>
                <FieldLabel for="field-kind">类型</FieldLabel>
                <Select v-model="editor.kind" :disabled="busy || !!editor.id" @update:model-value="editor.options = []">
                  <SelectTrigger id="field-kind"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem v-for="(v, k) in fieldKinds" :key="k" :value="k">{{ v }}</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
            </div>
            <label class="flex items-center gap-2">
              <Checkbox v-model="editor.active" :disabled="busy" />启用字段
            </label>
            <template v-if="editor.kind === 'choice'">
              <div v-for="(o, i) in editor.options" :key="o.id ?? i" class="flex flex-wrap items-end gap-4">
                <Field class="min-w-0 flex-1">
                  <FieldLabel :for="'choice-' + i">选项 {{ i + 1 }}</FieldLabel>
                  <Input :id="'choice-' + i" v-model="o.name" :disabled="busy" />
                </Field>
                <label class="flex min-h-10 items-center gap-2">
                  <Checkbox v-model="o.active" :disabled="busy" />启用选项
                </label>
              </div>
              <Button size="sm" variant="outline" :disabled="busy" @click="editor.options.push({ name: '', active: true })">添加选项</Button>
            </template>
          </template>
          <template v-if="modal === 'filter'">
            <ul v-if="currentRules.length" class="space-y-2">
              <li v-for="(r, i) in currentRules" :key="i">
                {{ store.customFields.find(f => f.id === r.fieldId)?.name ?? '失效字段' }} ·
                {{ r.op === 'range' ? [r.min, r.max].join(' – ') : store.customFields.find(f => f.id === r.fieldId)?.options.find(o => o.id === r.value)?.name ?? r.value }}
              </li>
            </ul>
            <Field>
              <FieldLabel for="filter-field">字段</FieldLabel>
              <Select :model-value="fieldId" :disabled="busy || !activeFields.length" @update:model-value="changeFilter">
                <SelectTrigger id="filter-field"><SelectValue placeholder="没有启用的字段" /></SelectTrigger>
                <SelectContent>
                  <SelectItem v-for="f in activeFields" :key="f.id" :value="f.id">{{ f.name }}</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <Field v-if="filterField?.kind === 'text'">
              <FieldLabel for="filter-match">匹配</FieldLabel>
              <Select v-model="filterOp" :disabled="busy">
                <SelectTrigger id="filter-match"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="contains">包含</SelectItem>
                  <SelectItem value="eq">等于</SelectItem>
                  <SelectItem value="prefix">开头</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <div v-if="filterField" class="grid gap-4" :class="{ '@xl:grid-cols-2': filterOp === 'range' }">
              <Field>
                <FieldLabel for="filter-low">{{ filterOp === 'range' ? '下限' : '取值' }}</FieldLabel>
                <Select v-if="filterField.kind === 'choice'" v-model="low" :disabled="busy">
                  <SelectTrigger id="filter-low"><SelectValue placeholder="选择取值" /></SelectTrigger>
                  <SelectContent>
                    <SelectItem v-for="o in filterField.options.filter(x => x.active)" :key="o.id" :value="o.id!">{{ o.name }}</SelectItem>
                  </SelectContent>
                </Select>
                <Input v-else id="filter-low" v-model="low" :disabled="busy" :placeholder="filterOp === 'range' ? '可空' : ''" />
              </Field>
              <Field v-if="filterOp === 'range'">
                <FieldLabel for="filter-high">上限</FieldLabel>
                <Input id="filter-high" v-model="high" :disabled="busy" placeholder="可空" />
              </Field>
            </div>
          </template>
          <template v-if="modal === 'export'">
            <Field>
              <FieldLabel for="export-scope">导出范围</FieldLabel>
              <Select v-model="exportScope" :disabled="busy">
                <SelectTrigger id="export-scope"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">全库</SelectItem>
                  <SelectItem value="filtered">完整筛选结果</SelectItem>
                  <SelectItem value="selected" :disabled="!store.checkedIds.size">已勾选项</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <div class="grid gap-2 @xl:grid-cols-2">
              <label v-for="(v, k) in exportLabels" :key="k" class="flex min-h-8 min-w-0 items-center gap-2">
                <Checkbox :model-value="exportColumns.includes(k)" :disabled="busy" @update:model-value="toggleColumn(k)" />
                {{ v }}
              </label>
            </div>
            <label class="flex items-center gap-2">
              <Checkbox v-model="exportRaw" :disabled="busy" />原文 CSV（保留公式前缀，供按文本导入）
            </label>
          </template>
        </div>
        <p v-if="error && !removePreview" role="alert" class="m-0 max-h-24 overflow-y-auto text-sm wrap-anywhere text-destructive">{{ error }}</p>
        <p v-else-if="notice" role="status" class="m-0 max-h-24 overflow-y-auto text-sm wrap-anywhere">{{ notice }}</p>
        <DialogFooter class="shrink-0 flex-wrap">
          <Button variant="outline" :disabled="busy" @click="close">关闭</Button>
          <Button v-if="modal === 'entry'" :disabled="busy || !meta.title?.trim()" @click="saveEntry">保存题录</Button>
          <template v-if="modal === 'fields'">
            <Button v-if="editor.id" variant="destructive" :disabled="busy" @click="removeField">预览删除影响</Button>
            <Button :disabled="busy || !editor.name.trim()" @click="saveField">保存字段</Button>
          </template>
          <template v-if="modal === 'filter'">
            <Button variant="outline" :disabled="busy" @click="filter(false)">清除字段筛选</Button>
            <Button :disabled="busy || !filterField" @click="filter(true)">应用条件</Button>
          </template>
          <Button v-if="modal === 'export'" :disabled="busy || !exportColumns.length" @click="exportCsv">选择保存位置</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
    <AlertDialog :open="!!removePreview" @update:open="!busy && !$event && (removePreview = null)">
      <AlertDialogContent class="import-modern">
        <AlertDialogHeader>
          <AlertDialogTitle>删除著录字段？</AlertDialogTitle>
          <AlertDialogDescription class="wrap-anywhere">
            删除“{{ removePreview?.name }}”将移除 {{ removePreview?.affected }} 篇文献的取值，执行前保存数据库副本。
          </AlertDialogDescription>
        </AlertDialogHeader>
        <p v-if="error" role="alert" class="text-sm wrap-anywhere text-destructive">{{ error }}</p>
        <AlertDialogFooter>
          <AlertDialogCancel :disabled="busy">取消</AlertDialogCancel>
          <Button variant="destructive" :disabled="busy || !!error" @click="removeField">确认备份并删除</Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
    <AlertDialog v-model:open="discard">
      <AlertDialogContent class="import-modern">
        <AlertDialogHeader>
          <AlertDialogTitle>{{ modal === 'fields' ? '放弃字段修改？' : '放弃题录修改？' }}</AlertDialogTitle>
          <AlertDialogDescription>{{ modal === 'fields' ? '关闭后未保存的字段定义将丢失。' : '关闭后未保存的题录内容将丢失。' }}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>继续编辑</AlertDialogCancel>
          <Button variant="destructive" @click="discard = false; modal = ''">放弃修改</Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  </div>
</template>

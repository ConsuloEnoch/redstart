<script setup lang="ts">
import{computed,nextTick,ref,onMounted,onBeforeUnmount,useId,watch}from'vue'
import type{SourceResource,IngestionConfig,EmbeddingPreview,OcrPreview,ProcessingSelection}from'../../electron/contracts'
import { previewEmbedding, vectorPageError } from '../domain/embeddingPreview'
import { previewOcr } from '../domain/ocrPreview'
import { estimatedCost, estimatedDuration } from '../domain/ocrUsage'
import { Progress } from './ui/progress'
import IngestionSettings from './IngestionSettings.vue'
import { Button } from './ui/button'
import { Dialog,DialogContent,DialogDescription,DialogFooter,DialogHeader,DialogTitle } from './ui/dialog'
import { AlertDialog,AlertDialogCancel,AlertDialogContent,AlertDialogDescription,AlertDialogFooter,AlertDialogHeader,AlertDialogTitle } from './ui/alert-dialog'
import { Input } from './ui/input'
import { Checkbox } from './ui/checkbox'
import { Select,SelectContent,SelectItem,SelectTrigger,SelectValue } from './ui/select'
import { suppressNativeViews } from '../nativeViews'
import{defaultIngestion,ingestionError,ingestionRevisions,ingestionForSubmission}from'../domain/ingestion'
import{useLibraryStore}from'../stores/library'
import{useModelStore}from'../stores/models'
import{usePanelStore}from'../stores/panels'
import{useWorkbenchStore}from'../stores/workbench'
import { useDocumentManagementStore } from '../stores/documentManagement'
const management=useDocumentManagementStore()
const props=defineProps<{kind:'ocr'|'embed'|'sources'|'metadata';ids:number[]}>(),emit=defineEmits<{close:[]}>()
const library=useLibraryStore(),models=useModelStore(),panels=usePanelStore(),store=useWorkbenchStore()
const sourceRequest = ref(0)
const epoch=library.value.generation,error=ref(''),busy=ref(false),fields=ref<Record<string,string>>({}),files=ref<SourceResource[]>([]),offset=ref(0),total=ref(0)
const targetIds=[...props.ids],targetKind=props.kind,libraryPath=library.value.path||''
const originalFields=ref<Record<string,string>>({}),metadataLoaded=ref(false),closePrompt=ref(false)
const metadataDirty=computed(()=>metadataLoaded.value&&JSON.stringify(fields.value)!==JSON.stringify(originalFields.value))
const current=()=>!disposed&&epoch===library.value.generation&&libraryPath===(library.value.path||'')
const overlayReason=`catalogue-action-${useId()}`,closeReason=`metadata-close-${useId()}`
let disposed=false
function requestClose(){if(busy.value)return;if(targetKind==='metadata'&&metadataDirty.value)closePrompt.value=true;else emit('close')}
function discardMetadata(){if(!busy.value){closePrompt.value=false;emit('close')}}
function metadataOutside(event:Event){event.preventDefault();if(!closePrompt.value)requestClose()}
function metadataEscape(event:Event){event.preventDefault();if(!closePrompt.value)requestClose()}
watch(closePrompt,open=>suppressNativeViews(open,closeReason),{flush:'sync'})
const labels:Record<string,string>={title:'题名',author:'责任者',doc_type:'类型',publisher:'出版社',pub_place:'出版地',pub_year:'出版年',isbn:'ISBN',source_archive:'档案馆',identifier:'档号',date_display:'日期'}
const titles={ocr:'OCR 处理',embed:'向量化',sources:'查看源文件',metadata:'修改元数据'}
const config=ref<IngestionConfig>(defaultIngestion())
const ocrAction=ref<'pending_only'|'failed_only'|'overwrite'>('pending_only')
const includeCorrected=ref(false), confirmOverwrite=ref(false)
const submissionId=ref(''),remainingIds=ref([...props.ids]),submissionPending=ref(false)
const modern=!!window.shiliao?.catalogue.submitProcess&&(props.kind==='ocr'||props.kind==='embed')
const vectorPages = ref('')
const segmentModelId = ref('')
const allowSegmentation = ref(false)
const structured = computed(() => targetKind === 'embed' && config.value.embedding.text_chunking.mode === 'structured')
const segmentServices = computed(() => models.services.filter(item => item.type === 'llm' && item.enabled &&
  !item.paused && !item.read_only && !item.archived && item.revision))
const segmentService = computed(() => structured.value && segmentServices.value.find(item => item.id === segmentModelId.value))
const needsConsent = computed(() => structured.value && !!segmentModelId.value && (!segmentService.value || !allowSegmentation.value))
const estimated = ref<EmbeddingPreview>()
const ocrEstimate = ref<OcrPreview>()
const unitPrice = ref('')
const canEstimateOcr = Boolean(window.shiliao?.catalogue.previewOcr)
const estimateResult = ref<HTMLElement>()
const checked = ref(0)
const estimating = ref(false)
const hasIndex = ref(false)
const canEstimate = Boolean(window.shiliao?.catalogue.previewEmbedding)
let estimateController: AbortController | undefined
const targetConfig=computed(()=>ingestionForSubmission({...config.value,parser:{...config.value.parser,enabled:props.kind==='ocr'},embedding:{...config.value.embedding,enabled:props.kind==='embed'}},models.services,props.kind==='embed' && hasIndex.value))
const problem=computed(()=>ingestionError(targetConfig.value,models.services) || vectorPageError(vectorPages.value) ||
  (props.kind==='ocr' && remainingIds.value.length>50_000 ? '一次最多处理 50000 篇。请先用“待 OCR”选择本次处理数量。' : ''))
function selections(submit = false): ProcessingSelection {
  const segment = segmentService.value
  return {
    ingestion: JSON.parse(JSON.stringify(targetConfig.value)),
    service_revisions: {
      ...ingestionRevisions(targetConfig.value, models.services),
      ...(segment ? { [segment.id]: segment.revision } : {}),
    },
    ...(segment ? { segment_model_id: segment.id } : {}),
    ...(segment && submit && allowSegmentation.value ? { allow_segmentation: true } : {}),
    ...(props.kind === 'embed' && vectorPages.value.trim() ? { embedding_page_range: vectorPages.value.trim() } : {}),
  }
}
function ocrSelection(approved = false): ProcessingSelection {
  const selection = selections()
  if (ocrAction.value !== 'pending_only') {
    const replace = ocrAction.value === 'overwrite'
    selection.ocr_reprocess = {
      scope: replace ? (config.value.parser.page_range === null ? 'all' : 'selected_pages') : 'failed_only',
      include_corrected: replace && includeCorrected.value,
      confirmed: approved && replace && includeCorrected.value,
    }
  }
  return selection
}
function stopEstimate() {
  estimateController?.abort()
  estimateController = undefined
  estimating.value = false
  estimated.value = undefined
  ocrEstimate.value = undefined
}
watch([targetConfig, vectorPages, remainingIds, ocrAction, includeCorrected, segmentModelId, segmentService], () => {
  stopEstimate()
  allowSegmentation.value = false
  if (!structured.value) segmentModelId.value = ''
}, { deep: true, flush: 'sync' })
async function estimate() {
  if (busy.value || problem.value || estimating.value || !current()) return
  stopEstimate()
  const controller = estimateController = new AbortController()
  estimating.value = true
  checked.value = 0
  error.value = ''
  try {
    const report = (value: number) => { checked.value = value }
    const result = props.kind === 'ocr'
      ? await previewOcr(epoch, [...remainingIds.value], ocrSelection(), controller.signal, report)
      : await previewEmbedding(epoch, [...remainingIds.value], selections(), controller.signal, report)
    if (current() && !controller.signal.aborted) {
      if (result && 'target_pages' in result) ocrEstimate.value = result
      else estimated.value = result
      await nextTick()
      if (current() && !controller.signal.aborted) estimateResult.value?.scrollIntoView?.({ block: 'nearest' })
    }
  } catch (exc) {
    if (current() && !controller.signal.aborted) error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (controller === estimateController) estimating.value = false
  }
}
const destinations=computed(()=>models.services.filter(service=>service.id===(props.kind==='ocr'?config.value.parser.model_id:config.value.embedding.model_id)))
async function guard(action:()=>Promise<void>){if(busy.value||disposed)return;busy.value=true;error.value='';try{await action()}catch(exc){if(current())error.value=exc instanceof Error?exc.message:String(exc)}finally{if(!disposed)busy.value=false}}
async function loadSources(next=0) {
  sourceRequest.value = next
  await guard(async () => {
    const result = await window.shiliao!.catalogue.sources!(epoch, targetIds, next)
    if (!current()) return
    files.value = result.rows
    total.value = result.total
    offset.value = next
  })
}
function openSource(file: SourceResource) {
  if (!current() || busy.value) return
  const id = panels.openSource(file.document_id)
  const tab = panels.allTabs.find(item => item.id === id)
  if (!tab) { error.value = panels.openError || '原件暂时无法打开。'; return }
  tab.title = file.name
  tab.resourceKey = `source:${epoch}:${file.file_id}`
  tab.state = { docId: file.document_id, fileId: file.file_id, libraryGeneration: epoch,
    libraryPath, page: 1, documentUuid: store.documentById(file.document_id)?.uuid }
}
function openPageSources() {
  error.value = ''
  for (const file of files.value) {
    openSource(file)
    if (error.value) return
  }
  emit('close')
}
async function execute(approved=false){
 if(modern && props.kind==='ocr' && ocrAction.value==='overwrite' && includeCorrected.value && approved!==true && !submissionPending.value){
   confirmOverwrite.value=true;return
 }
 await guard(async()=>{
  if(targetKind==='metadata'){
    if(!current())throw new Error('资料库已改变，请关闭后重新打开元数据。')
    if(!metadataLoaded.value)throw new Error('请等待当前操作完成后再保存元数据。')
    if(!fields.value.title?.trim())throw new Error('请填写题名。')
    const submitted=JSON.parse(JSON.stringify(fields.value)) as Record<string,string>
    if(metadataDirty.value){
      await window.shiliao!.catalogue.metadata!(epoch,targetIds[0],submitted)
      if(!current())return
      originalFields.value={...submitted}
    }
    try{
      const refreshed=await store.refreshReal()
      if(!current())return
      const result=await window.shiliao!.catalogue.records(epoch,[targetIds[0]])
      if(!current()||result.generation!==epoch)return
      const document=result.rows.find(row=>row.id===targetIds[0])
      if(!document)throw new Error('未能读取保存后的文献。')
      panels.publishDocumentMetadata(epoch,libraryPath,document)
      if(!refreshed)throw new Error(store.validationError||'全目列表刷新失败，请重试刷新。')
    }catch(exc){throw new Error(`元数据已保存，但显示刷新未完成：${exc instanceof Error?exc.message:String(exc)}`)}
    closePrompt.value=false;emit('close')
  }else if(props.kind==='ocr'||props.kind==='embed'){
    if(problem.value&&!submissionPending.value)throw new Error(problem.value)
    if (!current() || estimating.value || (needsConsent.value && !submissionPending.value)) return
    const host=window.shiliao!,processing:ProcessingSelection={
      ...(modern && props.kind==='ocr' ? ocrSelection(approved===true) : selections(true)),
      ...(ocrEstimate.value ? { ocr_preview_id: ocrEstimate.value.token } : {}),
      remote_confirmed:true,
    }
    allowSegmentation.value = false
    if(host.catalogue.submitProcess){
      if(!submissionId.value)submissionId.value=crypto.randomUUID().replace(/-/g,'')
      const submittedIds=[...remainingIds.value]
      let receipt
      if(submissionPending.value){
        receipt=await host.imports.submission?.(epoch,submissionId.value)
        if(!receipt)throw new Error('正在确认上次受理结果；请稍后再查询，避免重复创建任务。')
      }else{
        try{receipt=await host.catalogue.submitProcess(epoch,submittedIds,props.kind,processing,submissionId.value)}
        catch(exc){
          const message=exc instanceof Error?exc.message:String(exc)
          submissionPending.value=!message.includes('未受理')
          if(!submissionPending.value){submissionId.value='';stopEstimate()}
          throw exc
        }
      }
      submissionPending.value=false
      const handled=new Set([...receipt.accepted_ids,...(receipt.skipped_ids??[])])
      remainingIds.value=submittedIds.filter(id=>!handled.has(String(id)))
      if(receipt.rejected_count){
        submissionId.value=''
        const reasons=receipt.rejected.slice(0,5).map(item=>'#'+item.id+' '+item.reason).join('。')
        throw new Error(`已创建 ${receipt.accepted_count} 个文献任务，${receipt.rejected_count} 篇未受理。${reasons}${receipt.rejected_count>5?'。仅列前 5 项，重试只含未受理文献。':''}`)
      }
      if(!receipt.accepted_count && receipt.skipped_count){
        remainingIds.value=submittedIds
        submissionId.value=''
        throw new Error('所选范围没有需要处理的页面，未创建任务。请核对页码、处理方式和校对保护。')
      }
    }else await host.catalogue.process!(epoch,[...remainingIds.value],props.kind,processing)
    management.page='import';emit('close');store.activeNav='documents'
  }
})}
onMounted(async () => {
  suppressNativeViews(true, overlayReason)
  if (props.kind === 'sources') {
    await loadSources()
    return
  }
  await guard(async () => {
    if (targetKind === 'metadata') {
      const value = await window.shiliao!.catalogue.metadata!(epoch, targetIds[0])
      if (!current()) return
      fields.value = Object.fromEntries(Object.keys(labels).map(key => [key, String(value[key] ?? '')]))
      originalFields.value = { ...fields.value }
      metadataLoaded.value = true
      return
    }
    await models.reload()
    const saved = await window.shiliao?.imports.defaults?.(epoch)
    if (!current() || (saved && saved.generation !== epoch)) return
    if (saved) config.value = JSON.parse(JSON.stringify(saved.config))
    if (targetKind === 'embed' && saved?.index_space_id && saved.index_config) {
      Object.assign(config.value.embedding, JSON.parse(JSON.stringify(saved.index_config)))
      hasIndex.value = true
    } else {
      config.value.embedding.max_input_tokens = null
    }
    config.value.parser.enabled = targetKind === 'ocr'
    config.value.embedding.enabled = targetKind === 'embed'
  })
})
onBeforeUnmount(()=>{disposed=true;stopEstimate();suppressNativeViews(false,overlayReason);suppressNativeViews(false,closeReason)})
</script>
<template>
 <template v-if="targetKind==='metadata'">
  <Dialog :open="true" @update:open="!$event&&requestClose()">
   <DialogContent class="import-modern flex min-w-0 max-w-2xl flex-col" @pointer-down-outside="metadataOutside" @escape-key-down="metadataEscape">
    <DialogHeader class="shrink-0">
     <DialogTitle>修改元数据</DialogTitle>
     <DialogDescription>保存后更新打开此窗口时选定的文献；关闭前可以保存或放弃未保存的修改。</DialogDescription>
    </DialogHeader>
    <form class="flex min-h-0 flex-col gap-6" @submit.prevent="execute()">
     <div class="grid min-h-0 min-w-0 scroll-py-4 p-2 -mx-2 grid-cols-[repeat(auto-fit,minmax(min(100%,16rem),1fr))] gap-4 overflow-auto">
      <label v-for="(_value,key) in fields" :key="key" class="grid min-w-0 gap-2 text-sm">
       {{labels[key]}}
       <Input v-model="fields[key]" :aria-label="`元数据${labels[key]}`" :disabled="busy||epoch!==library.value.generation" />
      </label>
     </div>
     <p v-if="error&&!closePrompt" class="m-0 max-h-24 overflow-y-auto wrap-anywhere text-sm text-destructive" role="alert">{{error}}</p>
     <DialogFooter class="shrink-0 flex-wrap">
      <Button type="button" variant="outline" :disabled="busy" @click="requestClose">关闭</Button>
      <Button type="submit" :disabled="busy||!metadataLoaded||epoch!==library.value.generation" :aria-busy="busy">{{busy?'正在保存…':'保存元数据'}}</Button>
     </DialogFooter>
    </form>
   </DialogContent>
  </Dialog>
  <AlertDialog :open="closePrompt" @update:open="!busy&&(closePrompt=$event)">
   <AlertDialogContent class="import-modern" @escape-key-down="busy&&$event.preventDefault()">
    <AlertDialogHeader>
     <AlertDialogTitle>{{metadataDirty?'保存元数据修改？':'元数据已保存'}}</AlertDialogTitle>
     <AlertDialogDescription>{{metadataDirty?'存在尚未保存的修改。可以保存后关闭，放弃修改，或继续编辑。':'保存已完成，可以重试刷新显示，或继续编辑。'}}</AlertDialogDescription>
    </AlertDialogHeader>
    <p v-if="error" class="m-0 text-sm text-destructive" role="alert">{{error}}</p>
    <AlertDialogFooter>
     <AlertDialogCancel class="font-sans" :disabled="busy">继续编辑</AlertDialogCancel>
     <Button type="button" :variant="metadataDirty?'destructive':'outline'" :disabled="busy" @click="discardMetadata">{{metadataDirty?'放弃修改':'关闭窗口'}}</Button>
     <Button type="button" :disabled="busy||epoch!==library.value.generation" :aria-busy="busy" @click="execute()">{{busy?'正在保存…':metadataDirty?'保存并关闭':'重试刷新'}}</Button>
    </AlertDialogFooter>
   </AlertDialogContent>
  </AlertDialog>
 </template>
 <template v-else-if="modern"><Dialog :open="true" @update:open="!$event&&!busy&&$emit('close')">
  <DialogContent class="import-modern flex min-w-0 max-w-2xl flex-col">
   <DialogHeader class="shrink-0">
     <DialogTitle>{{ kind === 'ocr' ? '补 OCR / 文档解析' : '补向量化' }}</DialogTitle>
     <DialogDescription>
       已选 {{ remainingIds.length }} 篇文献。每篇单独创建任务，统一使用下方设置。<template v-if="kind === 'ocr'">跳过无需处理的文献。</template>
     </DialogDescription>
   </DialogHeader>
   <div class="grid min-h-0 min-w-0 gap-4 overflow-auto overscroll-contain wrap-anywhere p-2 -mx-2">
    <div v-if="kind==='ocr'" class="grid gap-2">
      <label>OCR 处理方式</label>
      <Select v-model="ocrAction" :disabled="busy||submissionPending||estimating"><SelectTrigger aria-label="OCR 处理方式"><SelectValue /></SelectTrigger>
        <SelectContent class="import-modern"><SelectItem value="pending_only">补缺失与失败页</SelectItem><SelectItem value="failed_only">仅重试失败页</SelectItem><SelectItem value="overwrite">重新识别全部或指定页</SelectItem></SelectContent>
      </Select>
      <template v-if="ocrAction==='overwrite'">
        <p class="m-0 text-xs">按下方处理范围重新识别。默认跳过已人工校对页，成功替换的原正文可在“上一版本”查看。</p>
        <label class="flex items-center gap-2"><Checkbox v-model="includeCorrected" :disabled="busy||submissionPending||estimating" aria-label="含已人工校对页" />含已人工校对页</label>
      </template>
    </div>
    <template v-else>
      <p class="m-0 text-xs leading-6 text-muted-foreground">
        <template v-if="hasIndex">已载入当前检索索引的设置。</template>
        仅补采用版正文缺失或失效的向量，不执行 OCR，入库开关保持不变。
        <template v-if="structured">新建细分空间后，请在向量检索的“检索空间与索引”中切换。</template>
        <template v-else>提交后本库按所选设置检索。</template>
      </p>
      <label class="grid min-w-0 gap-2 text-sm">
        原件页码范围
        <Input
          v-model="vectorPages"
          aria-label="向量化原件页码范围"
          :disabled="busy || submissionPending || estimating"
          placeholder="留空处理全部页，例如 2,4-6"
        />
        <span class="text-xs text-muted-foreground">每个原件分别从第 1 页计数。选中范围外的正文不会发送。</span>
      </label>
    </template>
    <IngestionSettings v-model="config" modern :scope="kind==='ocr'?'ocr':'embedding'" :disabled="busy||submissionPending||estimating" @manage="store.activeNav='settings';$emit('close')" />
    <section v-if="structured" class="grid min-w-0 gap-2 text-sm leading-6" aria-label="AI 辅助切分">
      <span>AI 辅助切分（可选）</span>
      <Select
        :model-value="segmentModelId || 0"
        :disabled="busy || submissionPending || estimating"
        @update:model-value="segmentModelId = $event ? String($event) : ''"
      >
        <SelectTrigger class="w-full min-w-0" aria-label="辅助切分服务"><SelectValue /></SelectTrigger>
        <SelectContent class="import-modern max-w-[min(36rem,calc(100vw-2rem))]">
          <SelectItem :value="0">只在本地切分</SelectItem>
          <SelectItem v-if="segmentModelId && !segmentService" :value="segmentModelId" disabled>原服务不可用</SelectItem>
          <SelectItem v-for="item in segmentServices" :key="item.id" :value="item.id" class="wrap-anywhere">
            {{ item.name }} · {{ item.model }}
          </SelectItem>
        </SelectContent>
      </Select>
      <p v-if="!segmentServices.length" class="m-0 text-xs text-muted-foreground">辅助切分可使用设置中已启用的大语言模型。</p>
      <template v-if="segmentService">
        <p class="m-0 text-xs text-muted-foreground">
          {{ segmentService.name }} · {{ segmentService.model }} 仅建议分段位置。建议无效时按本地规则切分，正文保持不变。
        </p>
        <label class="flex items-start gap-2">
          <Checkbox
            v-model="allowSegmentation"
            aria-label="授权本次 AI 辅助切分"
            :disabled="busy || submissionPending || estimating"
          />
          <span>允许本次向 {{ segmentService.name }} 发送所选 {{ remainingIds.length }} 篇文献中每个原件的{{ vectorPages.trim() ? '第 ' + vectorPages.trim() + ' 页' : '全部页面' }}正文用于切分。</span>
        </label>
      </template>
      <p v-else-if="segmentModelId" class="m-0 text-xs text-warning" role="alert">请选择可用服务或改用本地切分。</p>
    </section>
    <section v-if="kind === 'ocr' && canEstimateOcr" class="grid min-w-0 gap-2 text-sm leading-6" aria-label="本地 OCR 试算">
      <div class="flex flex-wrap items-center gap-2">
        <Button v-if="estimating" type="button" variant="outline" @click="stopEstimate">停止试算</Button>
        <Button v-else type="button" variant="outline" :disabled="busy || submissionPending || !!problem" @click="estimate">
          {{ ocrEstimate ? '重新试算' : '试算 OCR 用量' }}
        </Button>
        <span class="text-xs text-muted-foreground" role="status">
          {{ estimating ? `已检查 ${checked} / ${remainingIds.length} 篇` : '只在本机核对，不创建入库任务或调用模型。' }}
        </span>
      </div>
      <Progress v-if="estimating" class="h-2" :model-value="100 * checked / remainingIds.length" aria-label="OCR 试算进度" />
      <div v-if="ocrEstimate" ref="estimateResult" class="grid min-w-0 gap-2 rounded-md bg-muted p-4 tabular-nums wrap-anywhere" role="status">
        <p class="font-medium">
          {{ ocrEstimate.model }} ·
          待处理 {{ ocrEstimate.eligible_documents.toLocaleString() }} 篇 · {{ ocrEstimate.target_pages.toLocaleString() }} 页
          · 预计新发送 {{ ocrEstimate.planned.toLocaleString() }} 页，约 {{ ocrEstimate.fragments.toLocaleString() }} 片
        </p>
        <p>
          可用本地文字 {{ ocrEstimate.local.toLocaleString() }} 页，复用识别结果 {{ ocrEstimate.cached.toLocaleString() }} 页。
          <template v-if="ocrEstimate.skipped_documents">跳过 {{ ocrEstimate.skipped_documents.toLocaleString() }} 篇无需处理的文献。</template>
          <template v-if="ocrEstimate.protected">已保护 {{ ocrEstimate.protected.toLocaleString() }} 页校对稿。</template>
        </p>
        <p v-if="ocrEstimate.resumable || ocrEstimate.unknown" class="text-warning">
          <template v-if="ocrEstimate.resumable">{{ ocrEstimate.resumable }} 页有远端编号。</template>
          <template v-if="ocrEstimate.unknown">{{ ocrEstimate.unknown }} 页提交结果未明。</template>
          请从原任务核对后继续。
        </p>
        <p v-if="ocrEstimate.excluded_documents" class="text-warning">
          {{ ocrEstimate.excluded_documents }} 篇未计入。{{ ocrEstimate.excluded[0]?.reason }}
        </p>
        <div class="grid min-w-0 items-end gap-4 [grid-template-columns:repeat(auto-fit,minmax(min(100%,12rem),1fr))]">
          <label class="grid min-w-0 gap-2">
            试算单价（元／页）
            <Input v-model="unitPrice" inputmode="decimal" class="bg-card" placeholder="可选，按服务单价填写" />
          </label>
          <div class="min-w-0">
            <p>预计费用 {{ estimatedCost(unitPrice, ocrEstimate.planned) }}</p>
            <p>预计耗时 {{ estimatedDuration(ocrEstimate.seconds) }}</p>
          </div>
        </div>
        <p class="text-xs text-muted-foreground">仅估算新请求。缺少单价或历史样本时显示未知，实际计费以服务商为准。</p>
      </div>
    </section>
    <section v-if="kind === 'embed' && canEstimate" class="grid min-w-0 gap-2" aria-label="本地向量试算">
      <div class="flex flex-wrap items-center gap-2">
        <Button v-if="estimating" type="button" variant="outline" @click="stopEstimate">停止试算</Button>
        <Button v-else type="button" variant="outline" :disabled="busy || submissionPending || !!problem" @click="estimate">
          {{ estimated ? '重新试算' : '试算向量用量' }}
        </Button>
        <span class="text-xs text-muted-foreground" role="status">
          {{ estimating ? `已检查 ${checked} / ${remainingIds.length} 篇` : '只在本机核对，不调用模型。' }}
        </span>
      </div>
      <div v-if="estimated" ref="estimateResult" class="grid gap-2 rounded-md bg-muted p-4 text-sm leading-6 tabular-nums" role="status">
        <p v-if="segmentService">
          <template v-if="estimated.segmentation_pages !== undefined">
            预计辅助切分 {{ estimated.segmentation_pages.toLocaleString() }} 页，{{ estimated.segmentation_characters?.toLocaleString() }} 字符。
          </template>
          试算仅按本地规则切分，实际块数可能不同。
        </p>
        <p>可用正文 {{ estimated.eligible_pages.toLocaleString() }} 页，复用 {{ estimated.reused_chunks.toLocaleString() }} 块，待生成 {{ estimated.pending_chunks.toLocaleString() }} 块。</p>
        <p v-if="estimated.pending_chunks">
          含重叠 {{ estimated.pending_characters.toLocaleString() }} 字符，预计 {{ estimated.estimated_batches.toLocaleString() }} 批。未计重试，实际用量以服务商为准。
        </p>
        <p v-else>本次预计无需请求向量服务。</p>
        <p v-if="estimated.pending_chunks * estimated.dim * 4 >= 1048576" class="text-xs text-muted-foreground">
          待生成向量约 {{ (estimated.pending_chunks * estimated.dim * 4 / 1048576).toFixed(1) }} MiB，另需正文、定位和数据库空间。
        </p>
        <p v-if="estimated.skipped_empty || estimated.unavailable_pages" class="text-xs text-muted-foreground">
          跳过 {{ estimated.skipped_empty }} 页空白，{{ estimated.unavailable_pages }} 页正文未就绪。
        </p>
        <p v-if="estimated.excluded_documents" class="text-warning">有 {{ estimated.excluded_documents }} 篇缺少可用原件，未计入。</p>
        <p v-if="estimated.switches_index" class="text-warning">本次设置会切换当前检索索引，保留旧索引。</p>
        <p v-if="estimated.requires_selection" class="text-warning">新细分空间需手动切换，原检索设置保持不变。</p>
      </div>
    </section>
    <p v-if="problem||error" class="m-0 text-sm text-destructive" role="alert">{{error||problem}}</p>
    <p v-if="submissionPending" class="m-0 text-sm text-warning">上次提交结果尚未确认，请查询原回执，避免重复创建任务。</p>
   </div>
   <DialogFooter class="shrink-0 flex-wrap">
    <Button variant="outline" :disabled="busy" @click="$emit('close')">取消</Button>
    <Button :disabled="busy || estimating || !submissionPending && (!!problem || needsConsent || ocrEstimate?.eligible_documents === 0)" @click="execute()">
      {{ busy ? '正在受理…' : submissionPending ? '查询上次提交结果' : ocrEstimate?.eligible_documents === 0 ? '暂无待处理页' : `创建 ${ocrEstimate?.eligible_documents ?? remainingIds.length} 个文献任务` }}
    </Button>
   </DialogFooter>
  </DialogContent>
 </Dialog>
 <AlertDialog v-model:open="confirmOverwrite">
   <AlertDialogContent class="import-modern"><AlertDialogHeader><AlertDialogTitle>覆盖已人工校对的正文？</AlertDialogTitle>
     <AlertDialogDescription>将以所选模型重新识别 {{ remainingIds.length }} 篇文献范围内的页面。成功后原正文保存到“上一版本”，相关向量需要重新生成。</AlertDialogDescription>
   </AlertDialogHeader><AlertDialogFooter><AlertDialogCancel class="font-sans">返回检查</AlertDialogCancel><Button variant="destructive" @click="confirmOverwrite=false;execute(true)">确认覆盖并开始</Button></AlertDialogFooter></AlertDialogContent>
 </AlertDialog>
 </template>
 <Dialog v-else :open="true" @update:open="!$event && !busy && $emit('close')">
  <DialogContent class="search-modern catalogue-action-dialog flex flex-col" :show-close-button="false">
   <DialogHeader class="shrink-0">
    <DialogTitle>{{ titles[kind] }}</DialogTitle>
    <DialogDescription>
      {{ kind === 'sources' ? total + ' 个原件，仅在工作区查看。' : '固定目标 ' + ids.length + ' 部。按当前参数补齐未完成内容，历史任务请从任务历史按原快照继续。' }}
    </DialogDescription>
   </DialogHeader>
   <div class="grid min-h-0 min-w-0 gap-4 overflow-auto wrap-anywhere p-2 -mx-2">
    <p v-if="error" class="text-destructive" role="alert">{{ error }}</p>
    <p v-if="kind === 'sources' && busy" role="status">正在读取原件…</p>
    <Button v-if="kind === 'sources' && error" variant="outline" class="justify-self-start" :disabled="busy" @click="loadSources(sourceRequest)">重新读取</Button>
    <div v-if="kind === 'sources'" class="source-candidate-list">
      <p v-if="!busy && !error && !total" class="text-muted-foreground">没有可显示的原件，请检查所选文献。</p>
      <div v-for="file in files" :key="file.file_id">
        <strong :title="file.name">{{ file.name }}</strong>
        <small>{{ file.title }} · {{ file.format }} · {{ (file.bytes / 1048576).toFixed(1) }} MiB</small>
        <Button type="button" size="sm" variant="outline" class="col-start-2 row-span-2 row-start-1" :disabled="busy" @click="openSource(file)">打开原件</Button>
      </div>
    </div>
    <template v-else>
      <IngestionSettings
        v-model="config"
        :scope="kind === 'ocr' ? 'ocr' : 'embedding'"
        :disabled="busy"
        @manage="store.activeNav = 'settings'; $emit('close')"
      />
      <p v-if="problem" class="text-destructive" role="alert">{{ problem }}</p>
      <p v-if="destinations.length" class="remote-processing-note">
        执行时向所选服务发送{{ kind === 'ocr' ? '待解析页或原文件' : '正文文本块' }}，取消不保证服务端停止计费。
        <small v-for="service in destinations" :key="service.id">{{ service.model }} · {{ service.base_url }}</small>
      </p>
    </template>
   </div>
   <DialogFooter class="flex-wrap">
    <Button type="button" variant="outline" aria-label="关闭条目操作" :disabled="busy" @click="$emit('close')">关闭</Button>
    <template v-if="kind === 'sources'">
      <Button type="button" variant="outline" :disabled="busy || !offset" @click="loadSources(offset - 100)">上一页</Button>
      <Button type="button" variant="outline" :disabled="busy || offset + 100 >= total" @click="loadSources(offset + 100)">下一页</Button>
      <Button type="button" :disabled="busy || !files.length" @click="openPageSources">打开本页所有原件</Button>
    </template>
    <Button v-else type="button" :disabled="busy || !!problem" @click="execute()">开始{{ kind === 'ocr' ? ' OCR' : '向量化' }}</Button>
   </DialogFooter>
  </DialogContent>
 </Dialog>
</template>

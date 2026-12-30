import { defineStore } from 'pinia'
import { ref } from 'vue'
import type { TaskConcurrencySettings } from '../../electron/contracts'

export const useTaskPreferencesStore=defineStore('task-preferences',()=>{
  const settings=ref<TaskConcurrencySettings|null>(null),loading=ref(false),saving=ref(false),error=ref('')
  let request=0,loadPromise:Promise<void>|null=null
  async function load(){
    if(settings.value||loadPromise||!window.shiliao?.tasks.concurrency)return loadPromise
    const ticket=++request;loading.value=true;error.value=''
    loadPromise=(async()=>{
      try{const value=await window.shiliao!.tasks.concurrency!();if(ticket===request)settings.value=value}
      catch(exc){if(ticket===request)error.value=exc instanceof Error?exc.message:String(exc)}
      finally{loading.value=false;loadPromise=null}
    })()
    return loadPromise
  }
  async function save(value:'auto'|number){
    if(saving.value||!window.shiliao?.tasks.setConcurrency)return null
    if(value!=='auto'&&(!Number.isInteger(value)||value<1||value>4))return null
    const ticket=++request;saving.value=true;error.value=''
    try{
      const result=await window.shiliao.tasks.setConcurrency(value==='auto'?{mode:'auto'}:{mode:'manual',limit:value})
      if(ticket===request)settings.value=result
      return result
    }catch(exc){if(ticket===request)error.value=exc instanceof Error?exc.message:String(exc);return null}
    finally{if(ticket===request)saving.value=false}
  }
  return{settings,loading,saving,error,load,save}
})

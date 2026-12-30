import { defineStore } from 'pinia'
import { ref } from 'vue'
import type { TaskSnapshot } from '../../electron/contracts'

type TaskIdentity = Pick<TaskSnapshot, 'library_generation' | 'session_id' | 'task_id'>

export const useDocumentManagementStore = defineStore('document-management', () => {
  const page = ref<'import' | 'history'>('import')
  const catalogueTarget = ref<{ generation: string; id: number } | null>(null)
  // Display choices live for this application session, independently of view mounts.
  const dismissedTaskKeys = ref(new Set<string>())
  const taskKey = (task: TaskIdentity) => JSON.stringify([
    task.library_generation ?? '', task.session_id ?? '', task.task_id,
  ])
  const isTaskDismissed = (task: TaskIdentity) => dismissedTaskKeys.value.has(taskKey(task))
  function dismissTask(task: TaskIdentity) {
    if (task.task_id) dismissedTaskKeys.value.add(taskKey(task))
  }
  return { page, catalogueTarget, dismissedTaskKeys, taskKey, isTaskDismissed, dismissTask }
})

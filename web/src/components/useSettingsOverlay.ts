import { onBeforeUnmount, useId } from 'vue'
import { suppressNativeViews } from '../nativeViews'

// Selects may overlap the closing animation of a previous popup. Each opener
// releases only its own reason, including when the parent view is unmounted.
export function useSettingsOverlay() {
  const instance = useId()
  const openReasons = new Set<string>()
  onBeforeUnmount(() => {
    for (const reason of openReasons) suppressNativeViews(false, reason)
    openReasons.clear()
  })
  return (name: string, open: boolean) => {
    const reason = name + '-' + instance
    if (open) openReasons.add(reason)
    else if (!openReasons.delete(reason)) return
    suppressNativeViews(open, reason)
  }
}

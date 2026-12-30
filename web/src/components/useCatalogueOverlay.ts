import { onBeforeUnmount, useId } from 'vue'
import { suppressNativeViews } from '../nativeViews'

// Each mounted filter group owns its native-view suppression reasons.
export function useCatalogueOverlay() {
  const prefix = 'catalogue-' + useId() + '-'
  const active = new Set<string>()

  function overlay(name: string, open: boolean) {
    const key = prefix + name
    if (open) active.add(key)
    else active.delete(key)
    suppressNativeViews(open, key)
  }

  onBeforeUnmount(() => {
    for (const key of active) suppressNativeViews(false, key)
  })
  return overlay
}
